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
from riko.base._sentinels import MISSING, MissingType
from riko.base._tee import (
    CLOSE_SOURCE_MSG,
    DEF_TEE_LIMITS,
    TeeLimits,
    TeeRead,
    _TeeState,  # pyright: ignore[reportPrivateUsage]
    is_buffered,
    require_idle,
)

from ._aiterutils import aauto_close, aclose_noting
from ._backend import (
    Event,
    checkpoint,
    checkpoint_if_cancelled,
    get_cancelled_exc_class,
    get_current_task,
    is_cancel_requested,
)
from ._map import raising_cancelled_call
from ._util import HostedTask

if TYPE_CHECKING:
    from collections.abc import AsyncIterable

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

    @property
    def is_hosted(self) -> bool:
        """Whether the branch's tee reads in its own task (see ``AsyncTee``)."""
        return self._tee.is_hosted


# anyio.itertools.tee (as of AnyIO 4.16) takes no buffer bound. A lagging branch queues
# without limit. Its branches have no aclose to drop a branch or close the source.
# Replace once it has both.
class AsyncTee[T]:
    """
    Shares an async iterator among branches pulled in any order (a lagging one buffers).

    The async twin of ``Tee``. Whichever branch asks first pulls each upstream item
    once, and every other open branch queues it. A branch more than ``limits.buffer``
    items behind fails the tee. You should create every branch before the first read.
    Each branch may have its own consumer task.

    Closes the source once it is exhausted or fails. An upstream error reaches each
    branch after it drains its queue, and every later read raises it again. An overflow
    or failed copy discards every buffer and fails every branch.

    Closing the last branch during another task's upstream read returns at once. It
    leaves that reader to close the source and raise any close failure. Closing a branch
    while its consumer waits on another task's read only takes effect after that read
    ends. Cancel the consumer for a prompt exit.

    With ``start_soon``, the first read starts one task that reads (and closes) the
    source only as branches ask. Readers await it. Cancelling a reader stops only its
    wait, not the read. Closing the tee cancels the task's read and returns once the
    task has closed the source.

    The host waits for the task until the source ends or fails, or the tee closes.
    Cancelling the task (e.g., by its host or a source deadline) closes the source, and
    every later read raises.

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
        "_error",
        "_failure",
        "_isolate",
        "_keys",
        "_limits",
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
        self._failure: Exception | None = None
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

    @property
    def is_hosted(self) -> bool:
        """
        Whether a tee's own task reads and closes the source.

        Any task may then read or close a branch.
        """
        return self._start_soon is not None

    async def _aclose_source(self, error: BaseException | None = None) -> None:
        """
        Closes the source.

        Notes a close failure on ``error`` when ``error`` is an exception. Otherwise,
        with ``start_soon``, holds the failure for ``aclose`` to raise. Without
        ``start_soon``, raises the failure.
        """
        close = self._source.aclose

        try:
            await aclose_noting(close, CLOSE_SOURCE_MSG, primary=error)
        except get_cancelled_exc_class():
            raise
        except Exception as failure:
            if not self.is_hosted:
                raise

            self._failure = failure
        except BaseException as failure:
            log_failures(CLOSE_SOURCE_MSG, failure, primary=error)
            raise

    async def _aread(self, key: int, *, full: bool) -> TeeRead[T]:
        """
        Reads branch ``key``'s next item, or fails a lagging branch.

        With ``start_soon``, it reads the source directly and closes it only when the
        source ends. After any other failure, the reader task closes it.

        Raises:
            CancelledCallError: if a cancellation occurs that no scope requested.

        """
        buffer = self._limits.buffer

        if full and not self._limits.strict:
            read = TeeRead[T].from_buffer(buffer)
        else:
            try:
                if self.is_hosted:
                    with raising_cancelled_call():
                        item = await anext(self._source.source, MISSING)

                    if isinstance(item, MissingType):
                        await self._source.aclose()
                else:
                    item = await anext(self._source, MISSING)
            except Exception as read_error:  # noqa: BLE001 (latched, re-raised)
                read = TeeRead[T](error=read_error)
            else:
                if isinstance(item, MissingType):
                    read = TeeRead[T](done=True)
                elif full and is_buffered(self._buffers, key, buffer):
                    # Siblings may have drained while the read awaited.
                    read = TeeRead[T].from_buffer(buffer)
                else:
                    # Reads keys after the read so branches closed by then get no copy.
                    others = tuple(k for k in self._buffers if k != key)
                    read = TeeRead.from_item(item, key, *others, isolate=self._isolate)

        return read

    async def _publish_next(self, key: int, *, full: bool, advancer: int) -> TeeRead[T]:
        """Reads and publishes branch ``key``'s next item from task ``advancer``."""
        self._advancer = advancer
        read: TeeRead[T] = TeeRead()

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
            advancer = get_current_task().id
            read = await self._publish_next(key, full=full, advancer=advancer)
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
        advancer = get_current_task().id

        try:
            with task.scope:
                try:
                    while self._state is _TeeState.READING and self._error is None:
                        if self._request is None:
                            wake = self._wake = Event()
                            await wake.wait()
                        else:
                            (key, full), self._request = self._request, None
                            await self._publish_next(key, full=full, advancer=advancer)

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
        # A hosted branch with nothing queued waits for the reader task, which yields,
        # or ends at once.
        waits = self.is_hosted and not self._buffers.get(key)
        await (checkpoint_if_cancelled() if waits else checkpoint())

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

        Returns without waiting if another task is reading the source. That task closes
        the source once the read ends. With ``start_soon``, cancels any in-flight read
        instead, and waits for the tee's task to close the source.

        Raises:
            Exception: Whatever closing the source raises. Without ``start_soon``, if
                another task is reading the source, that task's read raises it instead.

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

        if (failure := self._failure) is not None:
            self._failure = None
            raise_stored(failure)
