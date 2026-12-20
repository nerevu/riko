# vim: sw=4:ts=4:expandtab
"""
Provides hosted mapping and merging helpers over a bounded worker pool.

Choosing a mapper: ``async_map`` (in ``riko.bado._map``) awaits an async ``func`` over
every item at once and returns the list. ``async_map_stream`` instead returns a bounded
stream. Use it for large or unbounded sources.

Both keep source order. Use ``ordered=False`` for higher throughput to return results in
completion order. Both are async context managers: their workers live in the
``async with`` block and end when it exits.

Examples:
    Basic usage::

        >>> from riko import async_map, async_map_stream, run
        >>>
        >>> async def double(x):
        ...     return x * 2
        >>>
        >>> async def main():
        ...     print(await async_map(double, range(4), limit=2))
        ...
        ...     async with async_map_stream(double, range(4), limit=2) as stream:
        ...         print([result async for result in stream])
        >>>
        >>> run(main)
        [0, 2, 4, 6]
        [0, 2, 4, 6]

"""

from __future__ import annotations

from collections.abc import AsyncIterable, AsyncIterator
from contextlib import AsyncExitStack, ExitStack, asynccontextmanager
from functools import partial
from typing import TYPE_CHECKING, Self

from riko.base._config import DEF_CONCURRENCY_LIMIT, Limit, settings
from riko.base._exceptions import CancelledCallError
from riko.base._funcutils import call_if_distinct, resolve_default
from riko.base._iterutils import log_failures, raise_stored, raising_first_failure
from riko.base._sentinels import MISSING, MissingType
from riko.base._tee import CLOSE_SOURCE_MSG

from ._aiterutils import aauto_close, aclose_noting, as_async, maybe_aclosing
from ._async_tee import AsyncTee, AsyncTeeBranch
from ._backend import (
    BrokenResourceError,
    CancelScope,
    Event,
    MemoryObjectSendStream,
    Semaphore,
    checkpoint,
    create_memory_object_stream,
    get_cancelled_exc_class,
)
from ._map import (
    cap_with_budget,
    gen_windows,
    raising_cancelled_call,
    validate_pool_bounds,
)
from ._util import HostedTask, UnwindScope, open_task_group

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Awaitable, Callable, Iterator
    from contextlib import AbstractAsyncContextManager

    from anyio.abc import TaskGroup, TaskStatus

    from riko.types._streams import AnyIterable, ClosableAsyncStream, CoroutineObj, Leaf

    from ._backend import MemoryObjectReceiveStream

type _Drain[T, S] = Callable[[T, MemoryObjectSendStream[S]], Awaitable[None]]
type StartSoon = Callable[[Leaf], object]


@asynccontextmanager
async def _open_source[T](
    source: AnyIterable[T],
) -> AsyncGenerator[Iterator[T] | AsyncIterator[T], None]:
    """
    Opens ``source``'s iterator, and closes ``source`` on exit when it is not its own.

    Whoever reads the iterator closes it. ``source`` closes once, after the block.

    Yields:
        The iterator opened from ``source``.

    """
    iterator = aiter(source) if isinstance(source, AsyncIterable) else iter(source)

    async with AsyncExitStack() as stack:
        if (closing := call_if_distinct(maybe_aclosing, source, iterator)) is not None:
            stack.push_async_exit(closing)

        yield iterator


async def _anext_or_missing[T](stream: AsyncIterator[T]) -> T | MissingType:
    """Gets the next item from ``stream``, or ``MISSING`` once it is exhausted."""
    return await anext(stream, MISSING)


async def send_each[T](
    source: AsyncIterator[T],
    sender: MemoryObjectSendStream[T],
    budget: Semaphore | None = None,
) -> None:
    """
    Sends each ``source`` item until the source ends.

    Keyword Args:
        budget: A shared cap on simultaneous pulls, or ``None`` to pull uncapped. A pull
            holds a slot while it reads one item, never while the item is sent (default:
            None).

    """
    if budget is None:
        pull = _anext_or_missing
    else:
        pull = cap_with_budget(_anext_or_missing, budget)

    while not isinstance(item := await pull(source), MissingType):
        await sender.send(item)


async def _start_item_tasks[T, S](
    tg: TaskGroup,
    drain: _Drain[T, S],
    source: AnyIterable[T],
    sender: MemoryObjectSendStream[S],
) -> None:
    """Starts one ``drain`` task per ``source`` item as soon as it is read."""

    async def drain_one(item: T, sender: MemoryObjectSendStream[S]) -> None:
        async with sender:
            await drain(item, sender)

    with raising_cancelled_call():
        async with sender:
            async for item in as_async(source):
                tg.start_soon(drain_one, item, sender.clone())
                await checkpoint()


def _build_reads[T](source: AnyIterable[T], start_soon: StartSoon) -> AsyncTeeBranch[T]:
    """
    Builds a stream that reads and closes ``source`` in one ``start_soon`` task.

    A generator that holds a cancel scope across a ``yield`` must resume and close in
    the task that entered that scope. A pool may read ``source`` in one task and close
    it in another. A branch whose tee already reads in its own task passes through as
    is.

    Raises:
        CancelledCallError: On the next read if it receives a cancellation no enclosing
            scope requested.

    """
    if isinstance(source, AsyncTeeBranch) and source.is_hosted:
        reads: AsyncTeeBranch[T] = source
    else:
        reads = AsyncTee(as_async(source), start_soon=start_soon).branch()

    return reads


def _queue_item_tasks[T, S](
    tg: TaskGroup,
    drain: _Drain[T, S],
    source: AnyIterable[T],
    sender: MemoryObjectSendStream[T],
) -> Callable[
    [MemoryObjectSendStream[S], MemoryObjectReceiveStream[T]], CoroutineObj[None]
]:
    async def feed() -> None:
        with raising_cancelled_call():
            async with sender:
                async for item in as_async(source):
                    try:
                        await sender.send(item)
                    except BrokenResourceError:
                        # All workers have exited. Allow a legit pool error to surface.
                        break

    async def worker(
        sender: MemoryObjectSendStream[S], stream: MemoryObjectReceiveStream[T]
    ) -> None:
        async with sender, stream:
            async for item in stream:
                await drain(item, sender)

    tg.start_soon(feed)
    return worker


def _start_pool[T, S](
    tg: TaskGroup,
    drain: _Drain[T, S],
    source: AnyIterable[T],
    *,
    limit: Limit,
    buffer: Limit,
) -> MemoryObjectReceiveStream[S]:
    """
    Starts a pool of workers on a task group that runs ``source`` through it.

    A single feeder task pushes each ``source`` item into an unbuffered input stream,
    and the workers pull from it. They call ``drain`` per ``source`` item with a
    ``buffer``-sized output stream.

    Because the input stream is unbuffered, the source advances only as workers free up.
    This bounds in-flight memory to ``limit`` open items plus ``buffer`` queued results.

    The pool reads ``source`` but never closes it. The caller closes it once ``tg``
    exits. Cancelling ``tg`` to stop the pool never cuts the source's cleanup short.

    Args:
        tg: The task group that hosts the feeder and the workers.
        drain: sends results per source item. One for a map and many for a merge.
        source: Iterable to hand to the worker pool.

    Keyword Args:
        limit: Number of concurrent workers (>= 1, or ``math.inf``). ``math.inf`` starts
            the feeder with one task per item. It reads ahead of the workers without
            bound.

        buffer: Size of the completed-results queue (>= 0, or ``math.inf``).

    Returns:
        The results ``drain`` sent, in arrival order.

    """
    validate_pool_bounds(limit, buffer)
    source_sender, stream = create_memory_object_stream[T](max_buffer_size=0)
    result_sender, results = create_memory_object_stream[S](max_buffer_size=buffer)

    if isinstance(limit, int):
        worker = _queue_item_tasks(tg, drain, source, source_sender)

        for _ in range(limit):
            tg.start_soon(worker, result_sender.clone(), stream.clone())
    else:
        source_sender.close()
        tg.start_soon(_start_item_tasks, tg, drain, source, result_sender.clone())

    result_sender.close()
    stream.close()
    return results


def _build_map_drain[T, S](
    func: Callable[[T], Awaitable[S]], budget: Semaphore | None
) -> _Drain[T, S]:
    """
    Builds a pool ``drain`` that sends one ``func(item)`` result per item.

    Returns:
        The drain, capped against ``budget`` when one is given.

    """
    capped = cap_with_budget(func, budget)

    async def drain(item: T, sender: MemoryObjectSendStream[S]) -> None:
        await sender.send(await capped(item))

    return drain


class _PoolStream[S]:
    """
    Reads a worker pool's results until the pool finishes or the stream is closed.

    Closing cancels only the pool's own task group. Any task may close the stream
    without touching the cancel scopes of the task that reads it.
    """

    def __init__(self, results: MemoryObjectReceiveStream[S], task: HostedTask) -> None:
        self._results: MemoryObjectReceiveStream[S] = results
        self._task: HostedTask = task
        self._closed: bool = False

    def __aiter__(self) -> Self:
        return self

    async def __anext__(self) -> S:
        if self._closed:
            raise StopAsyncIteration

        return await anext(self._results)

    async def aclose(self) -> None:
        """Closes the stream once its workers stop, and the source with them."""
        self._closed = True

        try:
            await self._task.stop()
        finally:
            self._results.close()


@asynccontextmanager
async def _host_pool[T, S](
    drain: _Drain[T, S], source: AnyIterable[T], *, limit: Limit, buffer: Limit
) -> AsyncGenerator[AsyncIterator[S], None]:
    """
    Hosts a worker pool in its own task for the length of an ``async with`` block.

    Reads ``source`` and closes it in its own task, outside the pool, once the pool
    stops. Stopping the workers mid-read never cuts the cleanup short.

    Args:
        drain: sends results per source item. One for a map and many for a merge.
        source: Iterable to hand to the worker pool.

    Keyword Args:
        limit: Number of concurrent workers (>= 1, or ``math.inf``).
        buffer: Size of the completed-results queue (>= 0, or ``math.inf``).

    Yields:
        A stream of each result ``drain`` sends, in arrival order.

    """
    validate_pool_bounds(limit, buffer)
    done = Event()

    async def run_pool(
        items: AnyIterable[T], *, task_status: TaskStatus[_PoolStream[S]]
    ) -> None:
        try:
            async with (
                maybe_aclosing(_build_reads(items, tg.start_soon)) as stream,
                open_task_group() as pool,
            ):
                args = (pool, drain, stream)
                results = _start_pool(*args, limit=limit, buffer=buffer)
                task = HostedTask(pool.cancel_scope, done)
                task_status.started(_PoolStream(results, task))
        finally:
            done.set()

    async with _open_source(source) as items, open_task_group() as tg:
        stream: _PoolStream[S] = await tg.start(run_pool, items)

        try:
            yield stream
        finally:
            await stream.aclose()


class HostedStream[T, S]:
    """
    Runs ``send`` over ``source`` in a lazily started task and streams its output.

    The task starts on the first read and closes ``source`` once it stops. An ``aclose``
    before the first read also closes ``source``. Any task may call ``aclose``, even
    repeatedly, without effecting the reader task's cancel scopes.

    Args:
        source: What the task reads. Nothing warns when it is dropped unread.
        start_soon: Starts the one task that reads and closes the source.
        send: Consumes ``source`` and sends the values each read returns.

    Raises:
        Exception: Whatever ``send`` raises, from the next read. Once ``aclose`` stops
            the task, whatever ``send`` raises while it stops (e.g., a failing close)
            and whatever closing ``source`` raises, from ``aclose``.

        CancelledCallError: From the next read, when something other than ``aclose``
            cancelled the task.

    """

    def __init__(
        self,
        source: AsyncIterator[T],
        start_soon: StartSoon,
        send: Callable[[AsyncIterator[T], MemoryObjectSendStream[S]], Awaitable[None]],
    ) -> None:
        self._source: aauto_close[T] = aauto_close(source)
        self._start_soon: StartSoon = start_soon
        self._send = send
        self._results: MemoryObjectReceiveStream[S] | None = None
        self._task: HostedTask = HostedTask()
        self._reading_failure: Exception | None = None
        self._closing_failure: Exception | None = None
        self._closed: bool = False

    def _on_start(self) -> None:
        """Runs once ``_results`` is created and ``_task`` is started."""

    def _on_end(self, *, stopped: bool) -> None:
        """Runs once ``_task`` ends, but before it sets ``done``."""

    async def _close_source(self) -> None:
        """Closes ``_source`` while keeping any failure for the next read or close."""
        try:
            await self._source.aclose()
        except Exception as error:  # noqa: BLE001 (raised from the close)
            self._closing_failure = error

    async def _host(self, sender: MemoryObjectSendStream[S]) -> None:
        """Sends to ``sender`` until ``_source`` ends or fails, or ``_task`` stops."""
        stopped = False

        try:
            try:
                with self._task.scope:
                    try:
                        await self._send(self._source.source, sender)
                    except Exception:
                        await self._close_source()
                        raise
            finally:
                await self._close_source()
        except Exception as failure:  # noqa: BLE001 (raised at the next read or close)
            if self._task.scope.cancel_called:
                _failure = self._closing_failure
                failures = () if _failure is None else (_failure,)
                log_failures(CLOSE_SOURCE_MSG, *failures, primary=failure)
                self._closing_failure = failure
            else:
                self._reading_failure = failure
        except get_cancelled_exc_class():
            stopped = True

            if not self._task.scope.cancel_called:
                self._reading_failure = CancelledCallError()

            raise
        finally:
            sender.close()

            try:
                self._on_end(stopped=stopped or self._task.scope.cancel_called)
            finally:
                self._task.done.set()

    def _open(self) -> MemoryObjectReceiveStream[S]:
        """
        Opens ``_results`` and starts ``_task``, unless ``_results`` is already open.

        Returns:
            ``_results``, which ``_task`` sends to.

        """
        if self._results is None:
            sender, results = create_memory_object_stream[S](max_buffer_size=0)

            try:
                self._start_soon(partial(self._host, sender))
            except BaseException:
                sender.close()
                results.close()
                raise

            self._results = results
            self._on_start()

        return self._results

    def __aiter__(self) -> Self:
        return self

    async def __anext__(self) -> S:
        if self._closed:
            raise StopAsyncIteration

        results = self._open()

        if isinstance(item := await anext(results, MISSING), MissingType):
            self._closed = True
            results.close()

            if (failure := self._reading_failure) is not None:
                self._reading_failure = None
                raise_stored(failure)

            raise StopAsyncIteration

        return item

    async def aclose(self) -> None:
        """
        Closes the stream (and the source with it) once its task stops.

        Raises:
            Exception: Whatever the source's close, or the stopping task, raises.

        """
        self._closed, self._reading_failure = True, None

        if self._results is None:
            await self._source.aclose()
        else:
            try:
                await self._task.stop()
            finally:
                self._results.close()

        if (failure := self._closing_failure) is not None:
            self._closing_failure = None
            raise_stored(failure)


async def _send_pooled[T, S](
    drain: _Drain[T, S],
    limit: Limit,
    source: AsyncIterator[T],
    sender: MemoryObjectSendStream[S],
) -> None:
    """
    Sends each pool's ``drain`` result until the pool ends.

    Raises:
        Exception: The first one ``drain`` raises, with any other exceptions noted.

    """
    with raising_first_failure("draining the pool"):
        async with open_task_group() as tg:
            results = _start_pool(tg, drain, source, limit=limit, buffer=0)

            async with results:
                await send_each(results, sender)


@asynccontextmanager
async def _host_windows[T, S](
    func: Callable[[T], Awaitable[S]],
    source: AnyIterable[T],
    *,
    limit: Limit,
    buffer: Limit,
    budget: Semaphore | None,
) -> AsyncGenerator[AsyncIterator[S], None]:
    """
    Hosts the windowed source-order map for the length of an ``async with`` block.

    A single pool worker maps one whole window at a time and hands each result straight
    to the reader, so it reads the next window only once the reader takes the last
    result of the current one. Any task may close the stream.

    Args:
        func: An async function applied to each source item.
        source: Iterable to map over.

    Keyword Args:
        limit: Maximum number of concurrent calls (>= 1, or ``math.inf``).
        buffer: Extra items per window beyond ``limit`` (>= 0, or ``math.inf``).
        budget: A shared cap on simultaneous calls, or ``None``.

    Yields:
        A stream of each ``func(item)`` result, in ``source`` order.

    Raises:
        TypeError: On entering the block if ``limit`` or ``buffer`` is a bool, or
            neither is an int nor ``math.inf``.

        ValueError: On entering the block if ``limit`` is less than 1 or ``buffer`` is
            negative.

    """
    validate_pool_bounds(limit, buffer)

    async def drain(
        results: AsyncGenerator[S, None], sender: MemoryObjectSendStream[S]
    ) -> None:
        with raising_cancelled_call():
            await send_each(results, sender)

    async with (
        _open_source(source) as _source,
        maybe_aclosing(aauto_close(as_async(_source))) as _stream,
        maybe_aclosing(gen_windows(func, _stream, limit, buffer, budget)) as windows,
        _host_pool(drain, [windows], limit=1, buffer=0) as stream,
    ):
        yield stream


def async_map_stream[T, S](
    func: Callable[[T], Awaitable[S]],
    source: AnyIterable[T],
    *,
    ordered: bool = True,
    limit: Limit = DEF_CONCURRENCY_LIMIT,
    buffer: Limit = 0,
    budget: Semaphore | None = None,
) -> AbstractAsyncContextManager[AsyncIterator[S]]:
    """
    Maps an async ``func`` over ``source`` concurrently as a bounded stream.

    Use ``async_map`` instead when you want the results in a list.

    By default, the calls run in windows of ``limit + buffer`` items. This suits large
    or unbounded sources since the next window starts once the current one finishes. The
    calls start on entering the ``async with`` block and stop when it exits.

    Leaving the block early (e.g., a bare ``break`` or an error) stops them and closes
    the iterator read from ``source``. So does closing the stream from any task. The
    close waits until the calls exit. A ``source`` that is not its own iterator, but has
    a close of its own, also closes once the block exits.

    Never close it from inside ``func``: it will wait on itself forever.

    Args:
        func: An async function applied to each source item.
        source: Iterable to map over.

    Keyword Args:
        ordered: Whether results keep ``source`` order rather than completion order
            (default: True). When ``False``, a worker pool starts the next item as soon
            as any call finishes.

        limit: Maximum number of concurrent calls (> 0, or ``math.inf``). ``math.inf``
            means no limit and starts each call once its item is read. With
            ``ordered=True``, it reads the whole source into one window. Default:
            ``DEF_CONCURRENCY_LIMIT`` (16).

        buffer: With ``ordered=False``, it is the size of the completed-results queue
            (>= 0, or ``math.inf``). ``0`` means unbuffered: each worker waits for the
            consumer to take its result before starting its next item. ``math.inf``
            queues every result without waiting, and grows memory with the unread
            results.

            With ``ordered=True``, it is the extra items per window beyond ``limit``.
            ``0`` makes each window exactly ``limit`` items. ``math.inf`` reads the
            whole source into one window before mapping it, like ``async_map``. It
            grows memory with the source.

            Default: 0.

        budget: A shared cap on simultaneous calls (semaphore), or ``None`` to cap the
            map by its own ``limit``. Never share it with an outer map whose ``func``
            starts an inner map. Once the outer calls fill every slot, the inner calls
            they await never get one and may deadlock. A call holds a slot only while
            ``func`` runs (default: None).

    Returns:
        An async context manager whose stream yields each ``func(item)`` result, in
        source order, or in completion order with ``ordered=False``.

    Raises:
        TypeError: On entering the block if ``limit`` or ``buffer`` is a bool, or
            neither is an int nor ``math.inf``.

        ValueError: On entering the block if ``limit`` is less than 1 or ``buffer`` is
            negative.

        CancelledCallError: While reading, if a call or a ``source`` read is cancelled
            by something other than the map.

    Examples:
        >>> from riko import run
        >>>
        >>> async def double(x):
        ...     return x * 2
        >>>
        >>> async def main():
        ...     async with async_map_stream(double, range(4), limit=2) as stream:
        ...         print([result async for result in stream])
        >>>
        >>> run(main)
        [0, 2, 4, 6]

    """
    hosted: AbstractAsyncContextManager[AsyncIterator[S]]

    if ordered:
        hosted = _host_windows(func, source, limit=limit, buffer=buffer, budget=budget)
    else:
        drain = _build_map_drain(func, budget)
        hosted = _host_pool(drain, source, limit=limit, buffer=buffer)

    return hosted


def _build_merge_drain[S](
    budget: Semaphore | None, unwind_scope: UnwindScope
) -> _Drain[AsyncIterable[S], S]:
    """
    Builds a pool ``drain`` that sends each result of one item's async iterable.

    A worker opens ``budget`` simultaneous iterables, closes them, and confines their
    context variables and cancel scopes to one task. A stopped worker shields the close
    from cancellation until ``unwind_scope.resolve()``. A close still running then sets
    its ``cancelled_caught``.

    Returns:
        The drain.

    """

    async def drain(items: AsyncIterable[S], sender: MemoryObjectSendStream[S]) -> None:
        primary: BaseException | None = None
        cleanup = CancelScope()

        try:
            with raising_cancelled_call(), cleanup:
                stream = aiter(items)

                try:
                    await send_each(stream, sender, budget)
                except BaseException as error:
                    primary = error
                    raise
                finally:
                    cleanup.shield, cleanup.deadline = True, unwind_scope.resolve()
                    close = aauto_close(stream).aclose
                    await aclose_noting(close, "closing an item's stream", primary)

            if cleanup.cancelled_caught and isinstance(primary, Exception):
                raise_stored(primary)
        finally:
            unwind_scope.cancelled_caught |= cleanup.cancelled_caught

    return drain


async def _send_in_windows[T, S](
    func: Callable[[T], AsyncIterable[S]],
    drain: _Drain[AsyncIterable[S], S],
    limit: Limit,
    source: AsyncIterator[T],
    sender: MemoryObjectSendStream[S],
) -> None:
    """
    Sends a node's per-item results in ``source`` order and ``limit`` items at a time.

    Reads up to ``limit`` items from ``source``, then starts one task per item that
    opens, reads, and closes that item's stream. Reads the next window only after
    sending every result from the current one.

    Raises:
        TypeError: If ``limit`` is a bool, or neither an int nor ``math.inf``.
        ValueError: If ``limit`` is less than 1.
        Exception: The first one ``drain`` raises, with any other exceptions noted.

    """
    validate_pool_bounds(limit, 0)
    ended = False

    async def send_item(item: T, item_sender: MemoryObjectSendStream[S]) -> None:
        async with item_sender:
            await drain(func(item), item_sender)

    with raising_first_failure("mapping a window"):
        while not ended:
            items: list[T] = []
            windows: list[MemoryObjectReceiveStream[S]] = []

            with raising_cancelled_call():
                while len(items) < limit and not isinstance(
                    item := await anext(source, MISSING), MissingType
                ):
                    items.append(item)

            ended = len(items) < limit

            with ExitStack() as receivers:
                async with open_task_group() as tg:
                    for item in items:
                        item_sender, results = create_memory_object_stream[S](0)
                        tg.start_soon(send_item, item, item_sender)
                        windows.append(receivers.enter_context(results))

                    for results in windows:
                        await send_each(results, sender)


def async_flat_map[T, S](
    func: Callable[[T], AsyncIterable[S]],
    source: AnyIterable[T],
    *,
    start_soon: StartSoon,
    limit: Limit = DEF_CONCURRENCY_LIMIT,
    budget: Semaphore | None = None,
    unwind_scope: UnwindScope | None = None,
) -> ClosableAsyncStream[S]:
    """
    Maps ``func`` over ``source`` concurrently and flattens each item's stream.

    Streams keep ``source`` order. Opens each window of ``limit`` streams at once. Each
    stream has its own task that reads and closes it. Sends results before the next
    window starts. The windows run in a ``start_soon`` task of their own on the first
    read. Use ``async_flat_map_unordered`` to yield results as they arrive instead.

    Closing the resulting stream, even before its first read, closes ``source`` and
    every open stream.

    Args:
        func: A function that returns an async iterable of results for each source item.
        source: Iterable to map over.

    Keyword Args:
        start_soon: Starts the one task that runs the windows and closes the source.

        limit: Maximum number of streams opened at once (> 0, or ``math.inf``).
            ``math.inf`` reads the whole source into one window before any stream opens.
            Default: ``DEF_CONCURRENCY_LIMIT`` (16).

        budget: A shared cap on simultaneous pulls (semaphore), or ``None`` to cap the
            map by its own ``limit``. Never share it with an outer map whose item
            streams read an inner map. Once the outer pulls fill every slot, the inner
            pulls they await never get one and may deadlock. A pull holds a slot only
            while it reads one result of one item's stream, never while the result waits
            to be read (default: None).

        unwind_scope: The time limit a stopped worker's shielded stream's close runs
            under (default: ``RIKO_SHUTDOWN_TIMEOUT`` seconds after the worker stops),
            and whether one hit that limit (default: False).

    Returns:
        A flat stream of each source stream's results, in source order.

    Raises:
        TypeError: On the first read if ``limit`` is a bool, or neither an int nor
            ``math.inf``.

        ValueError: On the first read if ``limit`` is less than 1.

    Examples:
        >>> from riko import alist, run
        >>> from riko.bado._backend import create_task_group
        >>>
        >>> async def gen_doubles(items):
        ...     for item in items:
        ...         yield item * 2
        >>>
        >>> async def main():
        ...     async with create_task_group() as tg:
        ...         args = (gen_doubles, [(0, 1), (2, 3)])
        ...         return await alist(async_flat_map(*args, start_soon=tg.start_soon))
        >>>
        >>> run(main)
        [0, 2, 4, 6]

    """
    default = UnwindScope(settings.shutdown_timeout)
    drain = _build_merge_drain(budget, resolve_default(unwind_scope, default))
    send = partial(_send_in_windows, func, drain, limit)
    return HostedStream(as_async(source), start_soon, send)


def async_flat_map_unordered[T, S](
    func: Callable[[T], AsyncIterable[S]],
    source: AnyIterable[T],
    *,
    start_soon: StartSoon,
    limit: Limit = DEF_CONCURRENCY_LIMIT,
    budget: Semaphore | None = None,
    unwind_scope: UnwindScope | None = None,
) -> ClosableAsyncStream[S]:
    """
    Maps ``func`` over ``source`` concurrently and flattens each item's stream.

    Results arrive interleaved across items as they are produced. A worker pool opens
    the next item's stream as soon as any stream ends. The pool runs in its own
    ``start_soon`` task on the first read. Use ``async_flat_map`` to keep ``source``
    order instead.

    Args:
        func: A function that returns an async iterable of results for each source item.
        source: Iterable to map over.

    Keyword Args:
        start_soon: Starts the task that runs the worker pool and the one task that
            reads and closes the source.

        limit: Maximum number of streams read at once (> 0, or ``math.inf``). Default:
            ``DEF_CONCURRENCY_LIMIT`` (16).

        budget: A shared cap on simultaneous pulls (semaphore), or ``None`` to cap the
            map by its own ``limit``. Never share it with an outer map whose item
            streams read an inner map. Once the outer pulls fill every slot, the inner
            pulls they await never get one and may deadlock. A pull holds a slot only
            while it reads one result of one item's stream, never while the result
            waits to be read (default: None).

        unwind_scope: The time limit a stopped worker's shielded stream's close runs
            under (default: ``RIKO_SHUTDOWN_TIMEOUT`` seconds after the worker stops),
            and whether one hit that limit (default: False).

    Returns:
        A flat stream of each source stream's results, in arrival order.

    Raises:
        TypeError: On the first read if ``limit`` is a bool, or neither an int nor
            ``math.inf``.

        ValueError: On the first read if ``limit`` is less than 1.

    Examples:
        >>> from riko import alist, run
        >>> from riko.bado._backend import create_task_group
        >>>
        >>> async def gen_doubles(items):
        ...     for item in items:
        ...         yield item * 2
        >>>
        >>> async def main():
        ...     async with create_task_group() as tg:
        ...         args = (gen_doubles, [(0, 1), (2, 3)])
        ...         start_soon = tg.start_soon
        ...         stream = async_flat_map_unordered(*args, start_soon=start_soon)
        ...         return sorted(await alist(stream))
        >>>
        >>> run(main)
        [0, 2, 4, 6]

    """
    default = UnwindScope(settings.shutdown_timeout)
    merge = _build_merge_drain(budget, resolve_default(unwind_scope, default))

    async def drain(item: T, sender: MemoryObjectSendStream[S]) -> None:
        await merge(func(item), sender)

    send = partial(_send_pooled, drain, limit)
    return HostedStream(_build_reads(source, start_soon), start_soon, send)
