# vim: sw=4:ts=4:expandtab
"""
Provides the lag-buffered tee that shares one async iterator among several branches.

``AsyncTee`` is the async twin of ``Tee``: it pulls each upstream item once and queues
it for every other open branch, with no lock, and ``AsyncTeeBranch`` is its branch
iterator. Both share ``TeeRead`` and the tee helpers with ``Tee``.
"""

from __future__ import annotations

from collections import deque
from contextvars import copy_context
from functools import partial
from itertools import count
from typing import TYPE_CHECKING, Self

from riko.base._exceptions import PipelineStateError
from riko.base._iterutils import log_failures
from riko.base._tee import (
    DEF_TEE_LIMITS,
    TeeLimits,
    TeeRead,
    _TeeState,  # pyright: ignore[reportPrivateUsage]
    is_buffered,
    require_idle,
)

from ._aiterutils import aauto_close
from ._backend import CancelScope, Event, checkpoint, get_current_task, start_root_task
from ._util import HostedTask

if TYPE_CHECKING:
    from collections.abc import AsyncIterable

    from ._concurrent import StartSoon

_PENDING_READ = -1


class AsyncTeeBranch[T]:
    """
    One ``AsyncTee`` branch: an async iterator that releases its buffer on close.

    Created by ``AsyncTee.branch``. Exhausting or closing the branch drops its buffer.
    Once every branch has done so, the tee closes its source. Closing a branch while
    its consumer waits on another task's read ends once that read returns.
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


class AsyncTee[T]:
    """
    Shares one async iterator among branches pulled in any order; a lagging one buffers.

    The async twin of ``Tee``. Pulls each upstream item once, by whichever branch first
    asks for it. It is queued for every other open branch. Nothing is ever dropped. A
    branch that falls more than ``limits.buffer`` items behind fails the tee instead.
    Create every branch before reading any. Branches may be read from different tasks,
    one consumer per branch.

    Closes the source as soon as it is exhausted or fails, and drains buffered items. An
    upstream error reaches every branch once it has drained what it queued. Every later
    read raises it again.

    An overflow or a failed copy discards every buffer and fails every branch at once.
    Closing the last branch while another task is reading upstream returns at once. That
    reader closes the source when its read returns. Closing a branch while its consumer
    waits on another task's read ends after that read. Cancel the consumer for a prompt
    exit.

    With ``start_soon``, reads the source in a task that every reader awaits. Cancelling
    a reader mid-read only stops its wait. The read still reaches every other branch.
    Closing a branch while its consumer waits on another task's read instead cancels the
    read and returns once its task has closed the source.

    Args:
        source: The items to share.

    Keyword Args:
        isolate: Gives every branch but the first reader a deep copy.

        limits: How many items a branch may queue, and what happens when it needs more
            (default: no bound, not strict). Unlike ``split``, ignores
            ``RIKO_BRANCH_BUFFER``. See ``TeeLimits``.

        start_soon: Reads the source in its own task, e.g., a task group's
            ``start_soon``. Default: None, i.e., the reader that needs the item reads
            it.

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
        "_error",
        "_hosted_read",
        "_isolate",
        "_keys",
        "_limits",
        "_read_context",
        "_read_done",
        "_source",
        "_start_soon",
        "_state",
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
        self._read_context = copy_context()
        self._source: aauto_close[T] = aauto_close(source)
        self._isolate = isolate
        self._buffers: dict[int, deque[T]] = {}
        self._keys = count()
        self._advancer: int | None = None
        self._read_done: Event | None = None
        self._hosted_read: HostedTask | None = None
        self._state = _TeeState.IDLE
        self._error: Exception | None = None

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

    def _publish(self, read: TeeRead[T]) -> None:
        read.deliver(self._buffers)

        if read.error is not None:
            self._error = read.error

        if read.done and self._state is _TeeState.READING:
            self._state = _TeeState.DONE

        self._advancer = None

        if (read_done := self._read_done) is not None:
            self._read_done = None
            read_done.set()

    async def _aclose_source(self, error: BaseException | None = None) -> None:
        try:
            with CancelScope(shield=True):
                await self._source.aclose()
        except BaseException as failure:
            log_failures("closing the source", failure, primary=error)

            if not isinstance(failure, Exception):
                raise

    async def _aread(self, key: int, *, full: bool) -> TeeRead[T]:
        """Reads the next item for branch ``key``, or fails a lagging branch."""
        buffer = self._limits.buffer

        if full and not self._limits.strict:
            read = TeeRead[T].from_buffer(buffer)
        else:
            try:
                item = await anext(self._source)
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

    async def _aadvance(self, key: int, *, full: bool) -> TeeRead[T]:
        """Publishes the next read and closes the source after a failure or close."""
        read = TeeRead[T]()
        interrupted: BaseException | None = None

        try:
            read = await self._aread(key, full=full)
        except BaseException as error:  # noqa: BLE001 (re-raised below)
            interrupted = error
            read = TeeRead[T].from_interrupt(error)
        finally:
            self._publish(read)

        if read.error is not None:
            primary = read.error if interrupted is None else interrupted
            await self._aclose_source(primary)

        # A close requested during the read was left to this reader
        if self._state is _TeeState.CLOSED:
            await self._aclose_source()

        if interrupted is not None:
            raise interrupted

        return read

    async def _run_hosted_read(self, key: int, task: HostedTask, full: bool) -> None:
        """Runs the hosted read by publishing its result for every waiting reader."""
        try:
            with task.scope:
                self._advancer = get_current_task().id

                if self._state is _TeeState.CLOSED:
                    self._publish(TeeRead[T]())
                    await self._aclose_source()
                else:
                    await self._aadvance(key, full=full)
        finally:
            if self._hosted_read is task:
                self._hosted_read = None

            task.done.set()

    async def _run_hosted_read_in_context(
        self, key: int, task: HostedTask, full: bool
    ) -> None:
        """
        Runs the hosted read in this tee's context.

        A source that sets a context variable in one read sees it in the next. A read
        cancelled before it could start runs here instead, so it still publishes.
        """
        run = partial(self._run_hosted_read, key, task, full)

        try:
            await start_root_task(run(), context=self._read_context)
        finally:
            if not task.done.is_set():
                await run()

    async def _apull(self, key: int) -> T:
        await checkpoint()

        while not (queued := self._require_buffer(key)):
            if self._advancer is not None:
                if self._read_done is None:
                    self._read_done = Event()

                await self._read_done.wait()
            elif self._start_soon is None:
                self._advancer = get_current_task().id
                self._state = _TeeState.READING
                full = is_buffered(self._buffers, key, self._limits.buffer)
                read = await self._aadvance(key, full=full)

                if read.error is not None:
                    raise read.error
            else:
                self._state = _TeeState.READING
                full = is_buffered(self._buffers, key, self._limits.buffer)
                task = HostedTask()
                self._advancer = _PENDING_READ
                self._hosted_read = task
                start_read = partial(self._run_hosted_read_in_context, key, task, full)

                try:
                    self._start_soon(start_read)
                except BaseException:
                    self._hosted_read = None
                    self._publish(TeeRead[T]())
                    raise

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

    async def aclose(self) -> None:
        """
        Closes the source and ends every branch.

        While another task is reading upstream, returns at once and leaves the close
        to that reader. With ``start_soon``, cancels that read instead and returns once
        its task has closed the source. With no read in flight, closes the source in its
        read context. Either way, it logs (instead of raising) a failure to close the
        source after a read.

        Raises:
            Exception: Whatever closing the source raises when no read is in flight.

        """
        self._buffers.clear()
        self._state = _TeeState.CLOSED

        if self._hosted_read is not None:
            await self._hosted_read.stop()
        elif self._advancer is None:
            with CancelScope(shield=True):
                if self._start_soon is None:
                    await self._source.aclose()
                else:
                    close = self._source.aclose()
                    await start_root_task(close, context=self._read_context)
