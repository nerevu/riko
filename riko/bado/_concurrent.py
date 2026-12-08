# vim: sw=4:ts=4:expandtab
"""
Provides concurrent mapping and merging helpers over a bounded worker pool.

Choosing a mapper: ``async_map`` awaits an async ``func`` over every item at once and
returns the list. ``async_map_stream`` instead returns a bounded stream. Use it for
large or unbounded sources.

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

from collections.abc import AsyncIterable
from contextlib import AsyncExitStack, aclosing, asynccontextmanager, contextmanager
from functools import wraps
from math import inf, isinf
from typing import TYPE_CHECKING, Literal, Self, overload

from riko.base._config import DEF_CONCURRENCY_LIMIT, Limit, require_limit
from riko.base._exceptions import CancelledCallError
from riko.base._funcutils import call_if_distinct
from riko.base._iterutils import maybe_closing, raise_failures
from riko.types._io import resolve_closer

from ._aiterutils import as_async, async_flatten, maybe_aclosing
from ._backend import (
    BrokenResourceError,
    CancelScope,
    CapacityLimiter,
    Event,
    MemoryObjectSendStream,
    Semaphore,
    checkpoint,
    create_memory_object_stream,
    current_effective_deadline,
    get_cancelled_exc_class,
    start_root_task,
)
from ._util import maybe_async, open_task_group

if TYPE_CHECKING:
    from asyncio import Task
    from collections.abc import (
        AsyncGenerator,
        AsyncIterator,
        Awaitable,
        Callable,
        Coroutine,
        Generator,
        Iterable,
        Iterator,
    )
    from contextlib import AbstractAsyncContextManager

    from anyio.abc import TaskGroup, TaskStatus

    from riko.types._streams import AnyIterable

    from ._backend import MemoryObjectReceiveStream

type _Drain[T, S] = Callable[[T, MemoryObjectSendStream[S]], Awaitable[None]]


def _validate_pool_bounds(limit: object, buffer: object) -> None:
    """
    Validates that a worker-pool ``limit`` >= 1 and ``buffer`` >= 0.

    Raises:
        TypeError: If ``limit`` or ``buffer`` is a bool, or neither is an int nor
            ``math.inf``.

        ValueError: If ``limit`` is less than 1 or ``buffer`` is negative.

    """
    require_limit(limit, "limit")
    require_limit(buffer, "buffer", minimum=0)


@contextmanager
def _raising_own_cancellation() -> Generator[None]:
    """
    Raises ``CancelledCallError`` for a cancellation no enclosing scope requested.

    A call or source read that awaited a cancelled future would otherwise end its task
    group as if it had been cancelled. That would silently drop the rest of the stream.
    A cancellation from an enclosing scope still propagates.

    """
    try:
        yield
    except get_cancelled_exc_class() as cancelled:
        if current_effective_deadline() == -inf:
            raise

        raise CancelledCallError from cancelled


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
        if (owner := call_if_distinct(maybe_aclosing, source, iterator)) is not None:
            stack.push_async_exit(owner)

        yield iterator


def _cap[T, S](
    func: Callable[[T], Awaitable[S]], budget: Semaphore | None
) -> Callable[[T], Awaitable[S]]:
    """
    Caps ``func``'s concurrency against a shared ``budget``.

    Returns:
        ``func`` wrapped to acquire ``budget`` per call (when given) and to raise
        ``CancelledCallError`` for its own cancellation.

    """

    @wraps(func)
    async def wrapped(item: T) -> S:
        with _raising_own_cancellation():
            if budget is None:
                result = await func(item)
            else:
                async with budget:
                    result = await func(item)

        return result

    return wrapped


async def async_map[T, S](
    func: Callable[[T], Awaitable[S]],
    source: Iterable[T],
    *,
    limit: Limit = DEF_CONCURRENCY_LIMIT,
    budget: Semaphore | None = None,
    **kwargs: object,
) -> list[S]:
    """
    Maps an async ``func`` over ``source`` concurrently and collects every result.

    Use ``async_map_stream`` instead for a large or unbounded ``source``. This one reads
    the whole source upfront. Use ``amap`` for a sync ``func`` that needs no
    concurrency.

    Args:
        func: An async function applied to each source item.
        source: Iterable to map over.

    Keyword Args:
        limit: Maximum number of concurrent calls (greater than 0, or ``math.inf``).
            ``math.inf`` runs every call at once. Default: ``DEF_CONCURRENCY_LIMIT``
            (16).

        budget: A shared cap on simultaneous calls (semaphore), or ``None`` to cap each
            map by its own ``limit``. Never share it with an outer map whose ``func``
            starts an inner map. Once the outer calls fill every slot, the inner calls
            they await never get one and may deadlock. A call holds a slot only while
            ``func`` runs (default: None).

        kwargs: Extra keyword arguments forwarded to ``func``.

    Returns:
        The results, in source order.

    Raises:
        TypeError: If ``limit`` is a bool, or neither an integer nor ``math.inf``.
        ValueError: If ``limit`` is less than 1.
        CancelledCallError: If a call is cancelled by something other than the map.

    Examples:
        >>> from riko import run
        >>>
        >>> async def scale(x, factor=1):
        ...     return x * factor
        >>>
        >>> async def main():
        ...     print(await async_map(scale, range(4), limit=2, factor=2))
        >>>
        >>> run(main)
        [0, 2, 4, 6]

    """
    limit = require_limit(limit)

    async def call(item: T) -> S:
        return await func(item, **kwargs)

    _func = _cap(call if kwargs else func, budget)
    items = list(source)
    results: dict[int, S] = {}
    limiter = None if isinf(limit) else CapacityLimiter(limit)

    async def work(pos: int, item: T) -> None:
        if limiter is None:
            results[pos] = await _func(item)
        else:
            async with limiter:
                results[pos] = await _func(item)

    async with open_task_group() as tg:
        for pos, item in enumerate(items):
            tg.start_soon(work, pos, item)

    return [results[pos] for pos in range(len(items))]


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

    with _raising_own_cancellation():
        async with maybe_aclosing(as_async(source)) as stream, sender:
            async for item in stream:
                tg.start_soon(drain_one, item, sender.clone())
                await checkpoint()


def _queue_item_tasks[T, S](
    tg: TaskGroup,
    drain: _Drain[T, S],
    source: AnyIterable[T],
    sender: MemoryObjectSendStream[T],
) -> Callable[
    [MemoryObjectSendStream[S], MemoryObjectReceiveStream[T]],
    Coroutine[object, object, None],
]:
    async def feed() -> None:
        with _raising_own_cancellation():
            async with maybe_aclosing(as_async(source)) as _stream, sender:
                async for item in _stream:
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
    _validate_pool_bounds(limit, buffer)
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
    capped = _cap(func, budget)

    async def drain(item: T, sender: MemoryObjectSendStream[S]) -> None:
        await sender.send(await capped(item))

    return drain


class _HostedFlatMap[T, S]:
    """
    Reads the flattened batches of a worker pool until it finishes or is closed.

    The pool starts on the first read. Closing stops only the pool. Any task may close
    the stream, even repeatedly, without touching the reader task cancel scopes. A
    failed call raises at the next read, or from the close if never read.
    """

    def __init__(
        self,
        func: Callable[[T], Awaitable[Iterable[S]]],
        source: AnyIterable[T],
        *,
        limit: Limit,
        budget: Semaphore | None,
    ) -> None:
        self._drain: _Drain[T, Iterable[S]] = _build_map_drain(func, budget)
        self._source: AnyIterable[T] = source
        self._limit: Limit = limit
        sender, results = create_memory_object_stream[S](max_buffer_size=0)
        self._sender: MemoryObjectSendStream[S] = sender
        self._results: MemoryObjectReceiveStream[S] = results
        self._scope: CancelScope = CancelScope()
        self._done: Event = Event()
        self._failure: Exception | None = None
        self._task: Task[None] | None = None
        self._closed: bool = False

    async def _run(self) -> None:
        """Sends each finished batch's results until the pool ends or is cancelled."""
        args = (self._drain, self._source)

        try:
            with self._scope:
                async with open_task_group() as tg:
                    batches = _start_pool(tg, *args, limit=self._limit, buffer=0)

                    async with batches:
                        async for batch in batches:
                            with maybe_closing(batch):
                                for item in batch:
                                    await self._sender.send(item)
        except Exception as failure:  # noqa: BLE001 (raised at the next read or close)
            self._failure = failure
        finally:
            self._sender.close()
            self._done.set()

    def __aiter__(self) -> Self:
        return self

    def _raise_failure(self) -> None:
        """Raises the held call failure once."""
        failure, self._failure = self._failure, None

        if failure is not None:
            raise failure

    async def __anext__(self) -> S:
        if self._closed:
            raise StopAsyncIteration

        if self._task is None:
            self._task = start_root_task(self._run())

        try:
            item = await anext(self._results)
        except StopAsyncIteration:
            self._closed = True
            self._results.close()
            self._raise_failure()
            raise

        return item

    async def aclose(self) -> None:
        """
        Closes the stream once its calls stop, and the source with them.

        Raises:
            Exception: The failed call no read has raised yet.

        """
        self._closed = True

        try:
            if self._task is None:
                self._sender.close()
            else:
                self._scope.cancel()
                await self._done.wait()
        finally:
            self._results.close()

        self._raise_failure()


class _PoolStream[S]:
    """
    Reads a worker pool's results until the pool finishes or the stream is closed.

    Closing cancels only the pool's own task group. Any task may close the stream
    without touching the cancel scopes of the task that reads it.
    """

    def __init__(
        self, results: MemoryObjectReceiveStream[S], scope: CancelScope, done: Event
    ) -> None:
        self._results: MemoryObjectReceiveStream[S] = results
        self._scope: CancelScope = scope
        self._done: Event = done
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
        self._scope.cancel()

        try:
            await self._done.wait()
        finally:
            self._results.close()


@asynccontextmanager
async def _host_pool[T, S](
    drain: _Drain[T, S], source: AnyIterable[T], *, limit: Limit, buffer: Limit
) -> AsyncGenerator[AsyncIterator[S], None]:
    """
    Hosts a worker pool in its own task for the length of an ``async with`` block.

    Args:
        drain: sends results per source item. One for a map and many for a merge.
        source: Iterable to hand to the worker pool.

    Keyword Args:
        limit: Number of concurrent workers (>= 1, or ``math.inf``).
        buffer: Size of the completed-results queue (>= 0, or ``math.inf``).

    Yields:
        A stream of each result ``drain`` sends, in arrival order.

    """
    _validate_pool_bounds(limit, buffer)
    done = Event()

    async def run_pool(
        items: AnyIterable[T], *, task_status: TaskStatus[_PoolStream[S]]
    ) -> None:
        try:
            async with open_task_group() as pool:
                results = _start_pool(pool, drain, items, limit=limit, buffer=buffer)
                task_status.started(_PoolStream(results, pool.cancel_scope, done))
        finally:
            done.set()

    async with _open_source(source) as items, open_task_group() as tg:
        stream: _PoolStream[S] = await tg.start(run_pool, items)

        try:
            yield stream
        finally:
            await stream.aclose()


class _CloseOnce[T]:
    """
    Iterates ``source`` and closes it until one close completes.

    A cancelled close leaves the next close to retry. Two callers may each close
    ``source`` and it still closes once. A close that fails counts as done.
    """

    __slots__ = ("_closed", "source")

    def __init__(self, source: AsyncIterator[T]) -> None:
        self.source, self._closed = source, False

    def __aiter__(self) -> Self:
        return self

    async def __anext__(self) -> T:
        with _raising_own_cancellation():
            item = await anext(self.source)

        return item

    async def aclose(self) -> None:
        """Closes ``source`` unless an earlier close completed."""
        closer = None if self._closed else resolve_closer(self.source, is_async=True)

        if closer is not None:
            try:
                await maybe_async(closer)
            except Exception:
                self._closed = True
                raise

        self._closed = True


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
    _validate_pool_bounds(limit, buffer)

    async def drain(
        results: AsyncGenerator[S, None], sender: MemoryObjectSendStream[S]
    ) -> None:
        async with aclosing(results) as stream:
            async for result in stream:
                await sender.send(result)

    async with (
        _open_source(source) as _source,
        maybe_aclosing(_CloseOnce(as_async(_source))) as _stream,
        aclosing(
            _gen_windows(func, _stream, limit=limit, buffer=buffer, budget=budget)
        ) as windows,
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

        limit: Maximum number of concurrent calls (greater than 0, or ``math.inf``).
            ``math.inf`` means no limit and starts each call once its item is read. With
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

        budget: A shared cap on simultaneous calls (semaphore), or ``None`` to cap each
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


async def _gen_batches[T](
    source: AnyIterable[T], window: Limit
) -> AsyncGenerator[list[T], None]:
    """
    Reads ``source`` in batches of ``window`` items, and closes it when done.

    Yields:
        Each full batch, then any shorter remainder.

    """
    batch: list[T] = []

    async with maybe_aclosing(as_async(source)) as stream:
        async for item in stream:
            batch.append(item)

            if len(batch) >= window:
                yield batch
                batch = []

        if batch:
            yield batch


async def _map_window[T, S](
    func: Callable[[T], Awaitable[S]],
    batch: list[T],
    *,
    limit: Limit,
    budget: Semaphore | None,
) -> list[S]:
    """
    Maps ``func`` over one window.

    The first failing call cancels its siblings.

    Returns:
        The window's results, in ``batch`` order.

    Raises:
        Exception: The first exception a call raises, with any other exceptions noted.

    """
    try:
        results = await async_map(func, batch, limit=limit, budget=budget)
    except ExceptionGroup as group:
        first, *rest = group.exceptions
        raise_failures("mapping a window", *rest, primary=first)
        raise first from None

    return results


async def _gen_windows[T, S](
    func: Callable[[T], Awaitable[S]],
    source: AnyIterable[T],
    *,
    limit: Limit,
    buffer: Limit,
    budget: Semaphore | None,
) -> AsyncGenerator[S, None]:
    """
    Streams ``func`` over ``source`` concurrently in windows of ``limit + buffer``.

    Each window maps through ``async_map`` in the iterating task, so no task group
    stays open across a ``yield``.

    Args:
        func: An async function applied to each source item.
        source: Iterable to map over.

    Keyword Args:
        limit: Maximum number of concurrent calls (>= 1, or ``math.inf``).
        buffer: Extra items per window beyond ``limit`` (>= 0, or ``math.inf``).
        budget: A shared cap on simultaneous calls, or ``None``.

    Yields:
        Each ``func(item)`` result, in ``source`` order.

    Raises:
        TypeError: On the first read if ``limit`` or ``buffer`` is a bool, or neither is
            an int nor ``math.inf``.

        ValueError: On the first read if ``limit`` is less than 1 or ``buffer`` is
            negative.

    """
    _validate_pool_bounds(limit, buffer)
    batches = _gen_batches(source, max(limit + buffer, 1))

    async with aclosing(batches) as stream:
        async for batch in stream:
            for result in await _map_window(func, batch, limit=limit, budget=budget):
                yield result


@overload
def async_flat_map[T, S](
    func: Callable[[T], Awaitable[Iterable[S]]],
    source: AnyIterable[T],
    *,
    ordered: Literal[True] = True,
    limit: Limit = DEF_CONCURRENCY_LIMIT,
    budget: Semaphore | None = None,
) -> AsyncGenerator[S, None]: ...
@overload
def async_flat_map[T, S](
    func: Callable[[T], Awaitable[Iterable[S]]],
    source: AnyIterable[T],
    *,
    ordered: Literal[False],
    limit: Limit = DEF_CONCURRENCY_LIMIT,
    budget: Semaphore | None = None,
) -> _HostedFlatMap[T, S]: ...
def async_flat_map[T, S](
    func: Callable[[T], Awaitable[Iterable[S]]],
    source: AnyIterable[T],
    *,
    ordered: bool = True,
    limit: Limit = DEF_CONCURRENCY_LIMIT,
    budget: Semaphore | None = None,
) -> AsyncGenerator[S, None] | _HostedFlatMap[T, S]:
    """
    Maps an async ``func`` over ``source`` concurrently and flattens each result.

    Args:
        func: An async function that returns a batch of results for each source item.
        source: Iterable to map over.

    Keyword Args:
        ordered: Whether batches keep ``source`` order rather than completion order
            (default: True). ``False`` yields batches in completion order with no
            result queue: a finished call waits to hand over its batch before its
            worker starts another.

        limit: Maximum number of concurrent calls (greater than 0, or ``math.inf``).
            ``math.inf`` starts each call once its item is read, or with
            ``ordered=True``, once the whole source is read into one window. Default:
            ``DEF_CONCURRENCY_LIMIT`` (16).

        budget: A shared cap on simultaneous calls (semaphore), or ``None`` to cap each
            map by its own ``limit``. Never share it with an outer map whose ``func``
            starts an inner map. Once the outer calls fill every slot, the inner calls
            they await never get one and may deadlock. A call holds a slot only while
            ``func`` runs (default: None).

    Returns:
        A flat stream of every batch's results.

    Raises:
        TypeError: On the first read if ``limit`` is a bool, or neither an int nor
            ``math.inf``.

        ValueError: On the first read if ``limit`` is less than 1.

    Examples:
        >>> from riko import alist, run
        >>>
        >>> async def double_each(items):
        ...     return [item * 2 for item in items]
        >>>
        >>> batches = [(0, 1), (2, 3)]
        >>> run(alist, async_flat_map(double_each, batches))
        [0, 2, 4, 6]

    """
    stream: AsyncGenerator[S, None] | _HostedFlatMap[T, S]

    if ordered:
        batches = _gen_windows(func, source, limit=limit, buffer=0, budget=budget)
        stream = async_flatten(batches)
    else:
        stream = _HostedFlatMap(func, source, limit=limit, budget=budget)

    return stream


def async_merge[S](
    source: AnyIterable[AsyncIterable[S]],
    *,
    limit: Limit = DEF_CONCURRENCY_LIMIT,
    buffer: Limit = 0,
) -> AbstractAsyncContextManager[AsyncIterator[S]]:
    """
    Merges many async iterables of items into one interleaved stream.

    Use ``async_flatten`` instead when each batch is a sync iterable to yield in order.

    Like :func:`async_map_stream`, but each input item is itself an async iterable.
    Interleave items from iterables as they are produced, rather than one iterable at
    a time. ``limit`` and ``buffer`` bound in-flight memory. The workers run inside the
    ``async with`` block and stop when it exits or the stream is closed, from any task.

    A ``source`` that is not its own iterator, but has a close of its own, closes once
    the block exits. A close waits until the workers exit, so never close the stream
    from inside one of the merged iterables: that close waits on itself forever.

    Args:
        source: Iterable of async iterables to merge.

    Keyword Args:
        limit: Maximum number of source iterables drained concurrently (greater than 0,
            or ``math.inf``). ``math.inf`` drains every iterable as soon as it is read.
            Default: ``DEF_CONCURRENCY_LIMIT`` (16).

        buffer: Size of the merged-items queue (>= 0, or ``math.inf``). ``0`` means
            unbuffered: each iterable waits for the consumer to take its item before
            producing the next. ``math.inf`` queues every item without waiting, and
            grows memory with the unread items. Default: 0.

    Returns:
        An async context manager whose stream yields each source item, in arrival order.

    Raises:
        TypeError: On entering the block if ``limit`` or ``buffer`` is a bool, or
            neither is an int nor ``math.inf``.

        ValueError: On entering the block if ``limit`` is less than 1 or ``buffer`` is
            negative.

        CancelledCallError: While reading, if a ``source`` read is cancelled by
            something other than the merge.

    Examples:
        >>> from riko import run
        >>>
        >>> async def gen_doubles(*items):
        ...     for item in items:
        ...         yield item * 2
        >>>
        >>> source = [gen_doubles(0, 1), gen_doubles(2, 3)]
        >>>
        >>> async def main():
        ...     async with async_merge(source, limit=2) as merged:
        ...         print(sorted([item async for item in merged]))
        >>>
        >>> run(main)
        [0, 2, 4, 6]

    """

    async def drain(items: AsyncIterable[S], sender: MemoryObjectSendStream[S]) -> None:
        with _raising_own_cancellation():
            async with maybe_aclosing(aiter(items)) as stream:
                async for item in stream:
                    await sender.send(item)

    return _host_pool(drain, source, limit=limit, buffer=buffer)
