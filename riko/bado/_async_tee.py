# vim: sw=4:ts=4:expandtab
"""
Provides the lag-buffered tee that shares one async iterator among several branches.

``AsyncTee`` is the async twin of ``Tee``: it pulls each upstream item once and queues
it for every other open branch, with no lock, and ``AsyncTeeBranch`` is its branch
iterator. Both share ``TeeRead`` and the tee helpers with ``Tee``.
"""

from __future__ import annotations

from collections import deque
from functools import partial
from itertools import count
from typing import TYPE_CHECKING, Self

from riko.base._exceptions import PipelineStateError
from riko.base._iterutils import log_failures, raise_stored
from riko.base._tee import (
    CLOSE_SOURCE_MSG,
    DEF_TEE_LIMITS,
    HAND_OVER_MSG,
    TeeLimits,
    TeeRead,
    _TeeState,  # pyright: ignore[reportPrivateUsage]
    is_buffered,
    require_idle,
)

from ._aiterutils import aauto_close, aclose_noting, aclose_owner
from ._backend import (
    Event,
    checkpoint,
    get_cancelled_exc_class,
    get_current_task,
    is_cancel_requested,
)
from ._util import HostedTask

if TYPE_CHECKING:
    from collections.abc import AsyncIterable

    from ._aiterutils import ACloseOwner
    from ._concurrent import StartSoon


class AsyncTeeBranch[T]:
    """
    One ``AsyncTee`` branch: an async iterator that releases its buffer on close.

    Created by ``AsyncTee.branch``. Exhausting or closing the branch drops its buffer.
    Once every branch has done so, the tee closes its source. Closing a branch while
    its consumer waits on another task's read ends once that read returns. If it's the
    last open branch of a tee with ``start_soon``, it cancels that read instead.
    """

    __slots__ = ("_key", "_tee")

    def __init__(self, tee: AsyncTee[T], key: int) -> None:
        self._tee = tee
        self._key = key

    def __aiter__(self) -> Self:
        return self

    async def __anext__(self) -> T:
        try:
            item = await self._tee._apull(self._key)  # pyright: ignore[reportPrivateUsage]
        except StopAsyncIteration:
            await self._tee._adrop(self._key)  # pyright: ignore[reportPrivateUsage]
            raise

        return item

    async def aclose(self) -> None:
        """Drops the branch and its buffer (closing again does nothing)."""
        await self._tee._adrop(self._key)  # pyright: ignore[reportPrivateUsage]


# anyio.itertools.tee (as of AnyIO 4.16) takes no buffer bound. A lagging branch queues
# without limit. Its branches have no aclose to drop a branch or close the source.
# Replace once it has both.
class AsyncTee[T]:
    """
    Shares an async iterator among branches pulled in any order (a lagging one buffers).

    The async twin of ``Tee``. Pulls each upstream item once, by whichever branch first
    asks for it. Queues (instead of drops) upstream items for every other open branch. A
    branch that falls more than ``limits.buffer`` items behind fails the tee. You should
    create every branch first before reading any branch. You can read branches from
    different tasks, one consumer per branch.

    Closes the source as soon as it is exhausted or fails, and drains buffered items. An
    upstream error reaches every branch once it has drained what it queued. Every later
    read raises it again.

    An overflow or a failed copy discards every buffer and fails every branch at once.
    Closing the last branch while another task is reading upstream returns at once. That
    reader closes the source when its read returns. A close failure then goes to the
    tee's execution, which reports it. Outside an execution, the failure is only logged.
    A branch closed while its consumer waits on another task's read only closes after
    that read ends. Cancel the consumer for a prompt exit.

    With ``start_soon``, the first read starts one task that reads the source and closes
    it. Each later read wakes that task and it reads only what a branch asks for. Every
    reader awaits it. Cancelling a reader mid-read only stops its wait. The read still
    reaches every other branch. Closing the tee while that task reads will cancel the
    read and return once the task has closed the source.

    The host waits for the task until the source is exhausted or fails, or the tee
    closes. Cancelling the task (e.g., by its host or a deadline the source sets),
    closes the source, and every later read raises.

    Args:
        source: The items to share.

    Keyword Args:
        isolate: Gives every branch but the first reader a deep copy.

        limits: How many items a branch may queue, and what happens when it needs more
            (default: no bound, not strict). Unlike ``split``, ignores
            ``RIKO_BRANCH_BUFFER``. See ``TeeLimits``.

        start_soon: Starts the one task that reads and closes the source. Default: None,
            i.e., each branch reads the source itself when it needs the next item.

    Raises:
        PipelineError: If

            - A branch would queue more than ``limits.buffer`` items
            - An item cannot be copied
            - Another consumer's upstream read was cancelled or interrupted.

        PipelineStateError: If a branch is created after the first read or after
            close, or the source reads a branch that has nothing queued.

    Examples:
        >>> from riko import alist, run
        >>>
        >>> async def gen_items():
        ...     yield {"n": 1}
        ...     yield {"n": 2}
        >>>
        >>> async def read_both():
        ...     tee = AsyncTee(gen_items(), isolate=True)
        ...     first, second = tee.branch(), tee.branch()
        ...     print(await alist(first))
        ...     print(await alist(second))
        >>>
        >>> run(read_both)
        [{'n': 1}, {'n': 2}]
        [{'n': 1}, {'n': 2}]

    """

    __slots__ = (
        "_advancer",
        "_buffers",
        "_close_failure",
        "_error",
        "_isolate",
        "_keys",
        "_limits",
        "_owner",
        "_read_done",
        "_reader",
        "_request",
        "_source",
        "_start_soon",
        "_state",
        "_wake",
    )

    def __init__(
        self,
        source: AsyncIterable[T],
        *,
        isolate: bool = False,
        limits: TeeLimits = DEF_TEE_LIMITS,
        start_soon: StartSoon | None = None,
    ) -> None:
        self._limits = limits
        self._start_soon = start_soon
        self._source: aauto_close[T] = aauto_close(source)
        self._isolate = isolate
        self._buffers: dict[int, deque[T]] = {}
        self._keys = count()
        self._advancer: int | None = None
        self._read_done: Event | None = None
        self._reader: HostedTask | None = None
        self._request: tuple[int, bool] | None = None
        self._wake: Event | None = None
        self._close_failure: Exception | None = None
        self._state = _TeeState.IDLE
        self._error: Exception | None = None
        owner = aclose_owner.get() if start_soon is None else None
        self._owner: ACloseOwner | None = owner

    def _require_buffer(self, key: int) -> deque[T]:
        if (buffer := self._buffers.get(key)) is None:
            raise StopAsyncIteration

        if not buffer:
            if self._error is not None:
                raise self._error

            if self._state is _TeeState.DONE:
                raise StopAsyncIteration

            if self._advancer is not None and self._advancer == get_current_task().id:
                raise PipelineStateError("advancing", "read", subject="tee")

        return buffer

    def _deliver(self, read: TeeRead[T]) -> None:
        """Delivers ``read`` and keeps its error, unless the tee has already failed."""
        if self._error is None:
            read.deliver(self._buffers)
            self._error = read.error

    def _publish(self, read: TeeRead[T]) -> None:
        self._deliver(read)

        if read.done and self._state is _TeeState.READING:
            self._state = _TeeState.DONE

        self._advancer = None

        if (read_done := self._read_done) is not None:
            self._read_done = None
            read_done.set()

    async def _aclose_source(self, error: BaseException | None = None) -> None:
        """
        Closes the source, or hands its close to the tee's execution.

        Notes a close failure on ``error`` when ``error`` is an exception. Otherwise,
        with ``start_soon``, holds the failure for ``aclose`` to raise. Without
        ``start_soon``, logs the failure.
        """
        in_place = True

        if self._owner is not None and error is None:
            try:
                self._owner(self._source.aclose)
            except Exception as failure:  # noqa: BLE001 (logged; closes in place)
                log_failures(HAND_OVER_MSG, failure)
            else:
                in_place = False

        if in_place:
            close = self._source.aclose

            try:
                await aclose_noting(close, CLOSE_SOURCE_MSG, primary=error)
            except get_cancelled_exc_class():
                raise
            except Exception as failure:  # noqa: BLE001 (held for aclose, or logged)
                if self._start_soon is None:
                    log_failures(CLOSE_SOURCE_MSG, failure)
                else:
                    self._close_failure = failure
            except BaseException as failure:
                log_failures(CLOSE_SOURCE_MSG, failure, primary=error)
                raise

    async def _aread(self, key: int, *, full: bool) -> TeeRead[T]:
        """
        Reads the next item for branch ``key``, or fails a lagging branch.

        With ``start_soon``, it reads the source directly and closes it only when the
        source ends. After any other failure, the reader task closes it.
        """
        buffer = self._limits.buffer

        if full and not self._limits.strict:
            read = TeeRead[T].from_buffer(buffer)
        else:
            try:
                if self._start_soon is None:
                    item = await anext(self._source)
                else:
                    try:
                        item = await anext(self._source.source)
                    except StopAsyncIteration:
                        await self._source.aclose()
                        raise
            except StopAsyncIteration:
                read = TeeRead[T](done=True)
            except Exception as read_error:  # noqa: BLE001 (latched, re-raised)
                read = TeeRead[T](error=read_error)
            else:
                # Siblings may have drained while the read awaited.
                if full and is_buffered(self._buffers, key, buffer):
                    read = TeeRead[T].from_buffer(buffer)
                else:
                    # Reads keys after the read so branches closed by then get no copy.
                    others = tuple(k for k in self._buffers if k != key)
                    read = TeeRead.from_item(item, key, *others, isolate=self._isolate)

        return read

    async def _publish_next(self, key: int, *, full: bool) -> TeeRead[T]:
        """Reads the next item for branch ``key`` in this task and publishes it."""
        self._advancer = get_current_task().id
        read = TeeRead[T]()

        try:
            read = await self._aread(key, full=full)
        except BaseException as error:
            read = TeeRead[T].from_interrupt(error)
            raise
        finally:
            self._publish(read)

        return read

    async def _aadvance(self, key: int, *, full: bool) -> TeeRead[T]:
        """Publishes the next read and closes the source after a failure or close."""
        try:
            read = await self._publish_next(key, full=full)
        except BaseException as error:
            await self._aclose_source(error)
            raise

        if read.error is not None:
            await self._aclose_source(read.error)

        # A close requested during the read was left to this reader
        if self._state is _TeeState.CLOSED:
            await self._aclose_source()

        return read

    async def _serve_reads(self, task: HostedTask) -> None:
        """
        Serves each requested read and closes the source in this one task.

        Waits between reads without reading ahead. Stops once the source is exhausted or
        fails, or the tee closes. If the task is cancelled mid-read, the read counts as
        interrupted. In that case a branch waiting on the read fails. A cancellation
        from a source opened scope (e.g., the source's own deadline) ends when the
        source closes. In that case the cancellation doesn't fail this task.
        """
        error: BaseException | None = None
        interrupt: BaseException | None = None

        try:
            with task.scope:
                try:
                    while self._state is _TeeState.READING and self._error is None:
                        if self._request is None:
                            wake = self._wake = Event()
                            await wake.wait()
                        else:
                            (key, full), self._request = self._request, None
                            await self._publish_next(key, full=full)

                    error = self._error
                except BaseException as caught:  # noqa: BLE001 (re-raised below)
                    error = interrupt = caught

                    if self._error is None:
                        self._request = None
                        self._publish(TeeRead[T].from_interrupt(caught))

                if self._request is not None:
                    self._request = None
                    self._publish(TeeRead[T]())

                await self._aclose_source(error)

                orphaned = isinstance(interrupt, get_cancelled_exc_class()) and not (
                    task.scope.cancel_called or is_cancel_requested()
                )

                if interrupt is not None and not orphaned:
                    raise_stored(interrupt)
        finally:
            task.done.set()

    async def _apull(self, key: int) -> T:
        await checkpoint()

        while not (queued := self._require_buffer(key)):
            if self._advancer is not None or self._request is not None:
                if self._read_done is None:
                    self._read_done = Event()

                await self._read_done.wait()
            elif self._start_soon is None:
                self._state = _TeeState.READING
                full = is_buffered(self._buffers, key, self._limits.buffer)
                read = await self._aadvance(key, full=full)

                if read.error is not None:
                    raise read.error
            else:
                self._state = _TeeState.READING
                full = is_buffered(self._buffers, key, self._limits.buffer)
                self._request = (key, full)

                if self._reader is None:
                    self._reader = task = HostedTask()

                    try:
                        self._start_soon(partial(self._serve_reads, task))
                    except BaseException:
                        self._reader = self._request = None
                        self._publish(TeeRead[T]())
                        raise
                elif self._wake is not None:
                    self._wake.set()

        return queued.popleft()

    async def _adrop(self, key: int) -> None:
        dropped = self._buffers.pop(key, None) is not None

        if dropped and not self._buffers:
            await self.aclose()

    def branch(self) -> AsyncTeeBranch[T]:
        """
        Builds a new branch that yields every item the tee reads.

        Returns:
            The branch.

        Raises:
            PipelineStateError: If the tee has started reading or has closed.

        """
        require_idle(self._state)
        key = next(self._keys)
        self._buffers[key] = deque()
        return AsyncTeeBranch(self, key)

    def fail(self, error: Exception) -> None:
        """
        Fails every branch with ``error`` and discards what they queued.

        Does nothing once the tee has an error. A read in flight still finishes, but its
        items reach no branch. With ``start_soon``, the tee's task also closes the
        source. Otherwise, the source stays open until the tee or its last branch
        closes.

        Args:
            error: The error every branch raises.

        Examples:
            >>> from riko import run
            >>>
            >>> async def gen_items():
            ...     yield 1
            ...     yield 2
            >>>
            >>> async def read_after_fail():
            ...     tee = AsyncTee(gen_items())
            ...     first, second = tee.branch(), tee.branch()
            ...     await anext(first)
            ...     tee.fail(ValueError("miscounted"))
            ...     await anext(second)
            >>>
            >>> run(read_after_fail)
            Traceback (most recent call last):
            ...
            ValueError: miscounted

        """
        self._deliver(TeeRead[T](error=error, discard=True))

        if self._wake is not None:
            self._wake.set()

    async def aclose(self) -> None:
        """
        Closes the source and ends every branch.

        If another task is reading the source, returns without waiting, and that task
        closes the source once the read ends. The tee's execution then raises any close
        failure on exit. Outside an execution, the failure is logged.

        With ``start_soon``, cancels any in flight read, waits for the tee's task to
        close the source, and raises any close failure.

        Raises:
            Exception: Whatever closing the source raises when no read is in flight.

        """
        self._buffers.clear()
        self._state, reader = _TeeState.CLOSED, self._reader

        if reader is not None and self._advancer is None:
            if self._wake is not None:
                self._wake.set()

            await reader.done.wait()
        elif reader is not None:
            await reader.stop()
        elif self._advancer is None:
            await self._source.aclose()

        if (failure := self._close_failure) is not None:
            self._close_failure = None
            raise_stored(failure)
