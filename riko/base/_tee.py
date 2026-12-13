"""
Provides the buffered tee that shares one sync iterator among several branches.

``Tee`` pulls each upstream item once and queues it for every other open branch.
``TeeBranch`` is its branch iterator. ``AsyncTee`` shares the ``TeeLimits`` and
``TeeRead`` records, the ``_TeeState`` enum, and the ``require_idle``/``is_buffered``
helpers.

Attributes:
    DEF_TEE_LIMITS: The default tee limits (no buffer bound, not strict).

"""

from __future__ import annotations

from collections import deque
from copy import deepcopy
from enum import StrEnum
from itertools import count
from math import ceil, inf
from threading import Condition, Lock, get_ident
from typing import TYPE_CHECKING, Self

import attrs

from ._config import Limit, require_limit
from ._exceptions import PipelineError, PipelineStateError
from ._iterutils import auto_close, close_owner, fan_out, log_failures, with_cause
from ._require_guards import narrow_from_require

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from ._iterutils import CloseOwner

CLOSE_SOURCE_MSG = "closing the source"
HAND_OVER_MSG = "handing the source close to its owner"
BRANCH_BUFFER_MSG = (
    "a branch fell more than {} items behind its siblings; raise RIKO_BRANCH_BUFFER "
    "or the run's branch_buffer override, or read the branches together"
)
READ_INTERRUPTED_MSG = (
    "the upstream read was cancelled or interrupted by another consumer"
)


_tee_buffer = narrow_from_require(require_limit, what="buffer")


@attrs.frozen(kw_only=True)
class TeeLimits:
    """
    How many items a tee's branch may queue, and when going past that fails.

    Attributes:
        buffer: The most items a branch may have queued, or ``math.inf`` for no bound.

        strict: What happens when a branch needs a new item while a sibling already has
            ``buffer`` items queued:

            - ``False``: the tee raises at once, even if the source has no items left.

            - ``True``: the tee reads the next item first and raises only if there is
              one and the sibling is still full. A source that ends exactly at the limit
              finishes normally. The error waits for that read.

    Raises:
        TypeError: If ``buffer`` is neither an integer nor ``math.inf``.
        ValueError: If ``buffer`` is less than 1.

    Examples:
        >>> from riko import PipelineError
        >>>
        >>> def read_ahead(source, **kwargs):
        ...     tee = Tee(source, limits=TeeLimits(buffer=2, **kwargs))
        ...     first, second = tee.branch(), tee.branch()
        ...
        ...     try:
        ...         return list(first), list(second)
        ...     except PipelineError:
        ...         return "overflow"
        >>>
        >>> read_ahead([1, 2])
        'overflow'
        >>> read_ahead([1, 2], strict=True)
        ([1, 2], [1, 2])
        >>> read_ahead([1, 2, 3], strict=True)
        'overflow'

    """

    buffer: Limit = attrs.field(default=inf, converter=_tee_buffer)
    strict: bool = False


DEF_TEE_LIMITS = TeeLimits()


@attrs.frozen(kw_only=True)
class TeeRead[T]:
    """
    What one upstream read of a tee publishes to its branches.

    Examples:
        >>> from collections import deque
        >>>
        >>> buffers = {0: deque(), 1: deque()}
        >>> read = TeeRead.from_item([1], 0, 1, isolate=True)
        >>> read.deliver(buffers)
        >>> buffers
        {0: deque([[1]]), 1: deque([[1]])}
        >>> buffers[0][0] is buffers[1][0]
        False

    """

    values: Mapping[int, T] = attrs.field(factory=dict)
    error: Exception | None = None
    discard: bool = False
    done: bool = False

    @classmethod
    def from_buffer(cls, buffer: Limit) -> Self:
        """
        Builds the read that fails every branch once one falls too far behind.

        Args:
            buffer: The most items a branch may have queued.

        Returns:
            A read that discards every buffer and carries the overflow error.

        """
        error = PipelineError(BRANCH_BUFFER_MSG.format(ceil(buffer)))
        return cls(error=error, discard=True)

    @classmethod
    def from_interrupt(cls, error: BaseException) -> Self:
        """
        Builds the read that fails the other branches after an interrupted read.

        Args:
            error: What interrupted the read.

        Returns:
            A read whose error is caused by ``error``.

        """
        return cls(error=with_cause(PipelineError(READ_INTERRUPTED_MSG), error))

    @classmethod
    def from_item(cls, item: T, key: int, *others: int, isolate: bool) -> Self:
        """
        Builds the read that queues one upstream item for the reader and its siblings.

        Args:
            item: The item read.
            key: The branch that read it.
            others: The live sibling branches.

        Keyword Args:
            isolate: Gives every sibling a deep copy of ``item``.

        Returns:
            A read that queues the item, or one that discards every buffer and carries
            the error when a copy fails.

        """
        if isolate:
            try:
                read = cls(values={key: item, **dict(fan_out(deepcopy, item, *others))})
            except PipelineError as copy_error:
                read = cls(error=copy_error, discard=True)
        else:
            read = cls(values=dict.fromkeys((key, *others), item))

        return read

    def deliver(self, buffers: Mapping[int, deque[T]]) -> None:
        """
        Delivers the read's values to the open branch buffers.

        Discarding clears every buffer first.

        Args:
            buffers: Each live branch's queued items.

        """
        if self.discard:
            for buffer in buffers.values():
                buffer.clear()

        for k, value in self.values.items():
            if (buffer := buffers.get(k)) is not None:
                buffer.append(value)


class _TeeState(StrEnum):
    """The lifecycle state of a tee."""

    IDLE = "idle"
    READING = "reading"
    DONE = "done"
    CLOSED = "closed"


def require_idle(state: _TeeState) -> None:
    """
    Requires an idle tee (has not started reading and hasn't closed).

    Args:
        state: The tee's state.

    Raises:
        PipelineStateError: If the tee is not idle.

    Examples:
        >>> require_idle(_TeeState.IDLE)

    """
    if state is not _TeeState.IDLE:
        raise PipelineStateError(state.value, "branch", subject="tee")


def is_buffered[T](buffers: Mapping[int, deque[T]], key: int, buffer: Limit) -> bool:
    """
    Checks whether any of ``key``'s siblings has ``buffer`` items queued.

    Args:
        buffers: Each live branch's queued items.
        key: The branch about to read upstream.
        buffer: The most items a branch may have queued.

    Returns:
        Whether reading another item would overflow a sibling.

    Examples:
        >>> from collections import deque
        >>>
        >>> is_buffered({0: deque(), 1: deque([1, 2])}, 0, 2)
        True

    """
    return any(len(buffers[k]) >= buffer for k in buffers if k != key)


class TeeBranch[T]:
    """
    One ``Tee`` branch: an iterator that releases its buffer when closed.

    Created by ``Tee.branch``. Exhausting or closing the branch drops its buffer. Once
    every branch has done so, the tee closes its source. Closing a branch while its
    consumer waits on another thread's read ends that wait at once.
    """

    __slots__ = ("_key", "_tee")

    def __init__(self, tee: Tee[T], key: int) -> None:
        self._tee = tee
        self._key = key

    def __iter__(self) -> Self:
        return self

    def __next__(self) -> T:
        try:
            item = self._tee._pull(self._key)  # pyright: ignore[reportPrivateUsage]
        except StopIteration:
            self._tee._drop(self._key)  # pyright: ignore[reportPrivateUsage]
            raise

        return item

    def close(self) -> None:
        """Drops the branch and its buffer (closing again does nothing)."""
        self._tee._drop(self._key)  # pyright: ignore[reportPrivateUsage]


class Tee[T]:
    """
    Shares one iterator among branches pulled in any order.

    Pulls each upstream item once, by whichever branch first asks for it. Queues
    (instead of drops) upstream items for every other open branch. A branch that falls
    more than ``limits.buffer`` items behind fails the tee. You should create every
    branch first before reading any branch. You can read branches from different tasks,
    one consumer per branch.

    Closes the source as soon as it is exhausted or fails, and drains buffered items. An
    upstream error reaches every branch once it has drained what it queued. Every later
    read raises it again.

    An overflow or a failed copy discards every buffer and fails every branch at once.
    Closing the last branch while another thread is reading upstream returns at once.
    That reader closes the source when its read returns. A close failure then goes to
    the tee's execution, which reports it. Outside an execution, the failure is only
    logged.

    Args:
        source: The items to share.

    Keyword Args:
        isolate: Gives every branch but the first reader a deep copy.

        limits: How many items a branch may queue, and what happens when it needs more
            (default: no bound, not strict). Unlike ``split``, ignores
            ``RIKO_BRANCH_BUFFER``. See ``TeeLimits``.

    Raises:
        PipelineError: If

            - A branch would queue more than ``limits.buffer`` items
            - An item cannot be copied
            - Another consumer's upstream read was cancelled or interrupted.

        PipelineStateError: If a branch is created after the first read or after
            close, or the source reads a branch that has nothing queued.

    Examples:
        >>> tee = Tee([{"n": 1}, {"n": 2}], isolate=True)
        >>> first, second = tee.branch(), tee.branch()
        >>> next(first)
        {'n': 1}
        >>> list(second)
        [{'n': 1}, {'n': 2}]
        >>> list(first)
        [{'n': 2}]

    """

    __slots__ = (
        "_advancer",
        "_buffers",
        "_error",
        "_isolate",
        "_keys",
        "_limits",
        "_lock",
        "_owner",
        "_ready",
        "_source",
        "_state",
    )

    def __init__(
        self,
        source: Iterable[T],
        *,
        isolate: bool = False,
        limits: TeeLimits = DEF_TEE_LIMITS,
    ) -> None:
        self._limits = limits
        self._source: auto_close[T] = auto_close(source)
        self._isolate = isolate
        self._buffers: dict[int, deque[T]] = {}
        self._keys = count()
        self._lock = Lock()
        self._ready = Condition(self._lock)
        self._advancer: int | None = None
        self._state = _TeeState.IDLE
        self._error: Exception | None = None
        self._owner: CloseOwner | None = close_owner.get()

    def _require_buffer(self, key: int) -> deque[T]:
        if (buffer := self._buffers.get(key)) is None:
            raise StopIteration

        if not buffer:
            if self._error is not None:
                raise self._error

            if self._state is _TeeState.DONE:
                raise StopIteration

            if self._advancer == get_ident():
                raise PipelineStateError("advancing", "read", subject="tee")

        return buffer

    def _deliver(self, read: TeeRead[T]) -> None:
        """Delivers ``read`` and keeps its error, unless the tee has already failed."""
        if self._error is None:
            read.deliver(self._buffers)
            self._error = read.error

    def _publish(self, read: TeeRead[T]) -> None:
        with self._lock:
            self._deliver(read)

            if read.done and self._state is _TeeState.READING:
                self._state = _TeeState.DONE

            self._advancer = None
            self._ready.notify_all()

    def _close_source(self, error: BaseException | None = None) -> None:
        in_place = True

        if self._owner is not None and error is None:
            try:
                self._owner(self._source.close)
            except Exception as failure:  # noqa: BLE001 (logged; closes in place)
                log_failures(HAND_OVER_MSG, failure)
            else:
                in_place = False

        if in_place:
            try:
                self._source.close()
            except BaseException as failure:
                log_failures(CLOSE_SOURCE_MSG, failure, primary=error)

                if not isinstance(failure, Exception):
                    raise

    def _read(self, key: int, *, full: bool) -> TeeRead[T]:
        """Reads the next item for branch ``key``, or fails a buffered branch."""
        buffer = self._limits.buffer

        if full and not self._limits.strict:
            read = TeeRead[T].from_buffer(buffer)
        else:
            try:
                item = next(self._source)
            except StopIteration:
                read = TeeRead[T](done=True)
            except Exception as read_error:  # noqa: BLE001 (latched, re-raised)
                read = TeeRead[T](error=read_error)
            else:
                # Only this reader queues items, so siblings can only drain meanwhile.
                if full:
                    with self._lock:
                        full = is_buffered(self._buffers, key, buffer)

                if full:
                    read = TeeRead[T].from_buffer(buffer)
                else:
                    # Reads keys atomically so closed branches get no copy.
                    others = tuple(k for k in tuple(self._buffers) if k != key)
                    read = TeeRead.from_item(item, key, *others, isolate=self._isolate)

        return read

    def _advance(self, key: int, *, full: bool) -> None:
        read = TeeRead[T]()
        interrupted: BaseException | None = None

        try:
            read = self._read(key, full=full)
        except BaseException as error:  # noqa: BLE001 (re-raised below)
            interrupted = error
            read = TeeRead[T].from_interrupt(error)
        finally:
            self._publish(read)

        if read.error is not None:
            self._close_source(read.error if interrupted is None else interrupted)

        # A close requested during the read was left to this reader
        if self._state is _TeeState.CLOSED:
            self._close_source()

        if interrupted is not None:
            raise interrupted
        elif read.error is not None:
            raise read.error

    def _pull(self, key: int) -> T:
        with self._lock:
            while not (queued := self._require_buffer(key)):
                if self._advancer is None:
                    self._advancer = get_ident()
                    self._state = _TeeState.READING
                    full = is_buffered(self._buffers, key, self._limits.buffer)
                    self._lock.release()

                    try:
                        self._advance(key, full=full)
                    finally:
                        self._lock.acquire()
                else:
                    self._ready.wait()

            item = queued.popleft()

        return item

    def _drop(self, key: int) -> None:
        with self._lock:
            dropped = self._buffers.pop(key, None) is not None
            last = dropped and not self._buffers
            self._ready.notify_all()

        if last:
            self.close()

    def branch(self) -> TeeBranch[T]:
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
        return TeeBranch(self, key)

    def fail(self, error: Exception) -> None:
        """
        Fails every branch with ``error`` and discards what they queued.

        Does nothing once the tee has an error. A read in flight still finishes, but its
        items reach no branch. The source stays open until the tee or its last branch
        closes.

        Args:
            error: The error every branch raises.

        Examples:
            >>> tee = Tee([1, 2])
            >>> first, second = tee.branch(), tee.branch()
            >>> next(first)
            1
            >>> tee.fail(ValueError("miscounted"))
            >>> next(second)
            Traceback (most recent call last):
            ...
            ValueError: miscounted

        """
        with self._lock:
            self._deliver(TeeRead[T](error=error, discard=True))

    def close(self) -> None:
        """
        Closes the source and ends every branch.

        While another thread is reading upstream, returns at once and leaves the
        close to that reader.

        Raises:
            Exception: Whatever closing the source raises.

        """
        with self._lock:
            self._buffers.clear()
            deferred = self._advancer is not None
            self._state = _TeeState.CLOSED
            self._ready.notify_all()

        if not deferred:
            self._source.close()
