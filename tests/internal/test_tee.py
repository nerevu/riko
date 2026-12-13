# vim: sw=4:ts=4:expandtab
"""Provides internal tests for teeing one stream into several branches."""

from __future__ import annotations

import threading
from contextlib import nullcontext
from functools import partial
from math import inf
from typing import TYPE_CHECKING

import pytest

from riko.bado._aiterutils import aclose_owner
from riko.bado._async_tee import AsyncTee, AsyncTeeBranch
from riko.bado._backend import (
    CancelScope,
    Event,
    checkpoint,
    create_task_group,
    fail_after,
    get_current_task,
)
from riko.bado.itertools import alist
from riko.base._exceptions import PipelineError, PipelineStateError
from riko.base._iterutils import close_owner
from riko.base._tee import Tee, TeeLimits, _TeeState
from tests import async_test
from tests._streams import (
    AsyncPullLog,
    PullLog,
    aclose_each,
    gen_capped_count,
    gen_items,
    refuse_start,
)

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable, Iterator


_PULL_CLOSE = ["pull", "close"]
_READ_ERROR = OSError("read failed")
_STRICT = TeeLimits(buffer=1, strict=True)


class _Uncopyable:
    """Deep-copies once, then raises ``failure`` from every later ``deepcopy``."""

    def __init__(self, failure: BaseException) -> None:
        self.failure, self.copies = failure, 0

    def __deepcopy__(self, memo: dict[int, object]) -> _Uncopyable:
        self.copies += 1

        if self.copies > 1:
            raise self.failure

        return _Uncopyable(self.failure)


class _Source:
    """Yields ``items``, raising any exception among them, and logs pulls and closes."""

    def __init__(
        self,
        items: list[object],
        log: list[str],
        *,
        gate: threading.Event | None = None,
        close_error: BaseException | None = None,
    ):
        self.items, self.log, self.gate = iter(items), log, gate
        self.close_error = close_error
        self.reached = threading.Event()

    def __iter__(self) -> _Source:
        return self

    def __next__(self) -> object:
        self.log.append("pull")

        if self.gate is not None:
            self.reached.set()
            self.gate.wait(timeout=5)

        item = next(self.items)

        if isinstance(item, BaseException):
            raise item

        return item

    def close(self) -> None:
        self.log.append("close")

        if self.close_error is not None:
            raise self.close_error


class _WatchedCondition(threading.Condition):
    """Sets ``waiting`` whenever a thread starts waiting on the condition."""

    def __init__(self, lock: threading.Lock, waiting: threading.Event):
        super().__init__(lock)
        self.waiting = waiting

    def wait(self, timeout: float | None = None) -> bool:
        self.waiting.set()
        return super().wait(timeout)


def _start(func: Callable[[], object], results: list[object]) -> threading.Thread:
    def target() -> None:
        try:
            results.append(func())
        except BaseException as error:  # noqa: BLE001 (the test inspects it)
            results.append(error)

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    return thread


_BAD_BUFFERS = [
    pytest.param(0, ValueError, "buffer must be at least 1", id="zero"),
    pytest.param(2.5, TypeError, "buffer", id="fraction"),
]


_STRICT_FULL_READS = [
    pytest.param([0], StopIteration, [0], id="end"),
    pytest.param([0, 1], PipelineError, [], id="item"),
    pytest.param([0, _READ_ERROR], OSError, [0], id="read-error"),
]


_ASTRICT_FULL_READS = [
    pytest.param([0], StopAsyncIteration, [0], id="end"),
    pytest.param([0, 1], PipelineError, [], id="item"),
    pytest.param([0, _READ_ERROR], OSError, [0], id="read-error"),
]


_LATE_BRANCHES = [
    pytest.param("reading", lambda _, first: next(first), id="after-read"),
    pytest.param("closed", lambda tee, _: tee.close(), id="after-close"),
    pytest.param("done", lambda _, first: list(first), id="after-exhaustion"),
]


_REENTRANT_READS = [
    pytest.param(True, id="buffered"),
    pytest.param(False, id="advancing"),
]


_HOSTED_READS = [pytest.param(False, id="in-task"), pytest.param(True, id="hosted")]


_DEFERRED_CLOSES = [
    pytest.param(lambda tee, _: tee.close(), id="tee"),
    pytest.param(lambda _, branches: [b.close() for b in branches], id="last"),
]


_ALATE_BRANCHES = [
    pytest.param("reading", lambda _, first: anext(first), id="after-read"),
    pytest.param("closed", lambda tee, _: tee.aclose(), id="after-close"),
    pytest.param("done", lambda _, first: alist(first), id="after-exhaustion"),
]


_ADEFERRED_CLOSES = [
    pytest.param(lambda tee, _: tee.aclose(), id="tee"),
    pytest.param(lambda _, branches: aclose_each(*branches), id="last"),
]


_CLOSE_FAILED = ("closing the source failed", "OSError('close failed')")
_HAND_OVER_FAILED = (
    "handing the source close to its owner failed",
    "RuntimeError('the host has ended')",
)


# Builds the close owner from the list it records owed closes in, and what gets logged.
_CLOSE_OWNERS = [
    pytest.param(lambda owed: owed.append, [], id="owner"),
    pytest.param(lambda _: None, [_CLOSE_FAILED], id="no-owner"),
    pytest.param(
        lambda _: refuse_start, [_HAND_OVER_FAILED, _CLOSE_FAILED], id="refusing-owner"
    ),
]


# What closing the source raises when a hosted read is cancelled.
_MID_READ_CLOSES = [
    pytest.param(None, id="closes"),
    pytest.param(OSError("close failed"), id="close-fails"),
]


# How many items to read before closing a hosted tee.
_HOSTED_CLOSES = [
    pytest.param(0, id="before-any-read"),
    pytest.param(1, id="idle-reader"),
]


async def _read_hosted_source_in_one_task() -> None:
    tasks = []

    async def seed():
        try:
            for n in range(3):
                tasks.append(get_current_task().id)
                yield n
        finally:
            tasks.append(get_current_task().id)

    with fail_after(2):
        async with create_task_group() as tg:
            tee = AsyncTee(seed(), start_soon=tg.start_soon)
            assert [item async for item in tee.branch()] == [0, 1, 2]
            await tee.aclose()

    assert len(set(tasks)) == 1


async def _read_hosted_source_past_its_deadline() -> None:
    async def seed():
        with CancelScope() as scope:
            yield 0
            scope.deadline = -inf
            await Event().wait()
            yield 1

    with fail_after(1):
        async with create_task_group() as tg:
            tee = AsyncTee(seed(), start_soon=tg.start_soon)
            assert [item async for item in tee.branch()] == [0]
            await tee.aclose()


_HOSTED_SOURCE_READS = [
    pytest.param(_read_hosted_source_in_one_task, id="one-task"),
    pytest.param(_read_hosted_source_past_its_deadline, id="deadline"),
]


class TestTee:
    def test_branches_in_any_order_see_every_item_once_pulled(self):
        """Every branch sees each item in order however reads interleave."""
        source = PullLog(range(4))
        tee = Tee(source)
        first, second, third = tee.branch(), tee.branch(), tee.branch()
        assert list(second) == [0, 1, 2, 3]
        assert [next(third), next(first), next(first), next(third)] == [0, 0, 1, 1]
        assert (list(first), list(third)) == ([2, 3], [2, 3])
        assert len(source.pulled) == 4
        assert source.closes == 1

    def test_isolate_copies_for_every_branch_but_the_puller(self):
        """The puller gets the original; siblings get a deep copy."""
        items = [{"n": [1]}]
        tee = Tee(items, isolate=True)
        first, second = tee.branch(), tee.branch()
        original, duplicate = next(first), next(second)
        duplicate["n"].append(2)
        assert original is items[0]
        assert duplicate is not original
        assert original == {"n": [1]}
        tee.close()

    def test_buffer_overflow_discards_every_buffer_and_keeps_raising(self):
        """An overflow empties every queue, closes the source, and fails each read."""
        log: list[str] = []
        tee = Tee(_Source(list(range(5)), log), limits=TeeLimits(buffer=2))
        first, second = tee.branch(), tee.branch()
        assert [next(first), next(first)] == [0, 1]

        with pytest.raises(
            PipelineError, match=r"2 items.*RIKO_BRANCH_BUFFER"
        ) as raised:
            next(first)

        assert not any(tee._buffers.values())
        assert log == ["pull", "pull", "close"]

        for branch in (second, first):
            with pytest.raises(PipelineError) as again:
                next(branch)

            assert again.value is raised.value

    def test_fail_discards_every_buffer_and_keeps_raising(self):
        """A failed tee empties every queue and fails each read with its first error."""
        log: list[str] = []
        error = PipelineError("miscounted")
        tee = Tee(_Source(list(range(5)), log))
        first, second = tee.branch(), tee.branch()
        assert [next(first), next(first)] == [0, 1]
        tee.fail(error)
        tee.fail(PipelineError("later"))
        assert not any(tee._buffers.values())

        for branch in (second, first, second):
            with pytest.raises(PipelineError) as raised:
                next(branch)

            assert raised.value is error

        assert log == ["pull", "pull"]
        tee.close()
        assert log == ["pull", "pull", "close"]

    def test_fail_keeps_an_earlier_upstream_error(self):
        """Failing a tee that already holds an upstream error changes nothing."""
        tee = Tee(_Source([0, ValueError("upstream")], []))
        first, second = tee.branch(), tee.branch()
        assert next(first) == 0

        with pytest.raises(ValueError, match="upstream"):
            next(first)

        tee.fail(PipelineError("miscounted"))
        assert next(second) == 0

        with pytest.raises(ValueError, match="upstream"):
            next(second)

    def test_fail_during_a_read_delivers_none_of_it(self):
        """A read in flight at the failure reaches no branch and raises the error."""
        gate, log, results = threading.Event(), [], []
        error = PipelineError("miscounted")
        source = _Source([0, 1], log, gate=gate)
        tee = Tee(source)
        first, second = tee.branch(), tee.branch()
        thread = _start(partial(next, first), results)

        try:
            assert source.reached.wait(timeout=1)
            tee.fail(error)
        finally:
            gate.set()

        thread.join(timeout=1)
        assert not thread.is_alive()
        assert results == [error]

        with pytest.raises(PipelineError) as raised:
            next(second)

        assert raised.value is error
        tee.close()
        assert log == ["pull", "close"]

    @pytest.mark.parametrize(("items", "raises", "drained"), _STRICT_FULL_READS)
    def test_strict_full_branch_reads_upstream_before_overflowing(
        self, items, raises, drained
    ):
        """A strict tee overflows only when the read past a full buffer has an item."""
        log: list[str] = []
        tee = Tee(_Source(items, log), limits=_STRICT)
        first, second = tee.branch(), tee.branch()
        assert next(first) == 0

        with pytest.raises(raises):
            next(first)

        assert log == ["pull", "pull", "close"]
        assert [next(second) for _ in drained] == drained

        with pytest.raises(raises):
            next(second)

    def test_strict_full_branch_drained_during_the_read_does_not_overflow(self):
        """A sibling that drains while the strict reader waits sees the item."""
        reached, gate, results = threading.Event(), threading.Event(), []

        def gen_gated() -> Iterator[object]:
            yield 0
            reached.set()
            gate.wait(timeout=5)
            yield 1

        tee = Tee(gen_gated(), limits=_STRICT)
        first, second = tee.branch(), tee.branch()
        assert next(first) == 0
        thread = _start(lambda: next(first), results)
        assert reached.wait(timeout=5)
        assert next(second) == 0
        gate.set()
        thread.join(timeout=5)
        assert results == [1]
        assert next(second) == 1
        tee.close()

    def test_closing_branches_frees_buffers_then_closes_source_once(self):
        """A closed branch drops its queue; the last close closes the source once."""
        source = PullLog(range(3))
        tee = Tee(source)
        first, second, third = tee.branch(), tee.branch(), tee.branch()
        next(first)
        second.close()
        assert len(tee._buffers) == 2
        assert list(first) == [1, 2]
        third.close()
        tee.close()
        assert len(source.pulled) == 3
        assert source.closes == 1

    def test_upstream_error_reaches_every_branch(self):
        """The puller raises first; a sibling drains its queue, then re-raises."""
        error, log = ValueError("boom"), []
        tee = Tee(_Source([1, error], log))
        first, second = tee.branch(), tee.branch()
        assert next(first) == 1

        with pytest.raises(ValueError, match="boom") as pulled:
            next(first)

        assert log == ["pull", "pull", "close"]
        assert next(second) == 1

        for branch in (second, first):
            with pytest.raises(ValueError, match="boom") as again:
                next(branch)

            assert again.value is pulled.value is error

    def test_copy_failure_on_the_second_branch_commits_nothing(self):
        """A failed copy queues the item for no branch and fails every branch."""
        log: list[str] = []
        failure = TypeError("uncopyable")
        source = _Source([_Uncopyable(failure), 2], log)
        tee = Tee(source, isolate=True)
        first, second, third = tee.branch(), tee.branch(), tee.branch()

        with pytest.raises(PipelineError, match="could not deepcopy") as raised:
            next(first)

        assert raised.value.__cause__ is failure
        assert not any(tee._buffers.values())
        assert log == _PULL_CLOSE

        for branch in (second, third):
            with pytest.raises(PipelineError) as again:
                next(branch)

            assert again.value is raised.value

    def test_buffered_read_does_not_wait_for_a_blocked_upstream(self):
        """A branch with queued items reads them while another thread is blocked."""
        gate, log, results, buffered = threading.Event(), [], [], []
        source = _Source([0, 1], log, gate=gate)
        tee = Tee(source)
        first, second = tee.branch(), tee.branch()
        gate.set()
        assert next(first) == 0
        gate.clear()
        source.reached.clear()
        thread = _start(partial(next, first), results)

        try:
            assert source.reached.wait(timeout=1)
            waiter = _start(partial(next, second), buffered)
            waiter.join(timeout=1)
            assert not waiter.is_alive()
            assert buffered == [0]
        finally:
            gate.set()

        thread.join(timeout=1)
        tee.close()
        assert not thread.is_alive()
        assert results == [1]

    @pytest.mark.parametrize("queued", _REENTRANT_READS)
    def test_reentrant_advance_raises_and_reentrant_buffered_read_is_allowed(
        self, queued
    ):
        """Reading a branch from inside the source works only when it has a queue."""
        seen: list[int] = []

        def gen_items():
            yield 0
            seen.append(next(second))
            yield 1

        tee = Tee(gen_items())
        first, second = tee.branch(), tee.branch()

        if queued:
            assert [next(first), next(first)] == [0, 1]
            assert seen == [0]
        else:
            next(second)
            assert next(first) == 0
            results: list[object] = []
            thread = _start(partial(next, first), results)
            thread.join(timeout=1)
            assert not thread.is_alive()
            [error] = results
            assert isinstance(error, PipelineStateError)
            assert "advancing" in str(error)

        tee.close()

    @pytest.mark.parametrize("close", _DEFERRED_CLOSES)
    def test_closing_the_last_branch_mid_read_defers_the_source_close(self, close):
        """The close returns at once; the blocked reader closes the source after."""
        gate, log, results = threading.Event(), [], []
        source = _Source([0, 1], log, gate=gate)
        tee = Tee(source)
        first, second = tee.branch(), tee.branch()
        thread = _start(partial(list, first), results)

        try:
            assert source.reached.wait(timeout=1)
            close(tee, (second, first))
            assert log == ["pull"]
        finally:
            gate.set()

        thread.join(timeout=1)
        assert not thread.is_alive()
        assert (results, log) == ([[]], _PULL_CLOSE)

    @pytest.mark.parametrize(("build_owner", "logged"), _CLOSE_OWNERS)
    def test_a_failing_deferred_close_reaches_the_close_owner(
        self, build_owner, logged, riko_warnings
    ):
        """The blocked reader hands a failing source close to its owner, or logs it."""
        gate, log, results, owed = threading.Event(), [], [], []
        failure = OSError("close failed")
        source = _Source([0, 1], log, gate=gate, close_error=failure)
        token = close_owner.set(build_owner(owed))

        try:
            tee = Tee(source)
        finally:
            close_owner.reset(token)

        first, _ = tee.branch(), tee.branch()

        thread = _start(partial(list, first), results)

        try:
            assert source.reached.wait(timeout=1)
            tee.close()
        finally:
            gate.set()

        thread.join(timeout=1)

        assert not thread.is_alive()
        assert [
            (r.getMessage(), repr(r.exc_info[1])) for r in riko_warnings.records
        ] == logged
        assert len(owed) == int(not logged)

        for close in owed:
            with pytest.raises(OSError, match="close failed") as raised:
                close()

            assert raised.value is failure

        assert (results, log) == ([[]], _PULL_CLOSE)

    def test_closing_a_waiting_branch_ends_it_promptly(self):
        """A branch waiting on another thread's read ends as soon as it is closed."""
        log, results = [], []
        gate, waiting = threading.Event(), threading.Event()
        source = _Source([0, 1], log, gate=gate)
        tee = Tee(source)
        tee._ready = _WatchedCondition(tee._lock, waiting)
        first, second = tee.branch(), tee.branch()
        reader = _start(partial(list, first), results)

        try:
            assert source.reached.wait(timeout=1)
            waiter = _start(partial(list, second), results)
            assert waiting.wait(timeout=1)
            second.close()
            waiter.join(timeout=1)
            assert not waiter.is_alive()
            assert results == [[]]
        finally:
            gate.set()

        reader.join(timeout=1)
        assert not reader.is_alive()
        assert results == [[], [0, 1]]

    def test_every_waiter_on_one_read_wakes_with_the_item(self, monkeypatch):
        """Every thread waiting on another thread's read wakes and gets the item."""
        gate, log, results = threading.Event(), [], []
        source = _Source([0], log, gate=gate)
        tee = Tee(source)
        branches = [tee.branch() for _ in range(4)]
        waits, wait = threading.Semaphore(0), tee._ready.wait

        def counted(timeout: float | None = None) -> bool:
            waits.release()
            return wait(timeout)

        monkeypatch.setattr(tee._ready, "wait", counted)
        threads = [_start(partial(next, branches[0]), results)]

        try:
            assert source.reached.wait(timeout=1)
            threads.extend(_start(partial(next, b), results) for b in branches[1:])
            assert all(waits.acquire(timeout=1) for _ in branches[1:])
        finally:
            gate.set()

        for thread in threads:
            thread.join(timeout=1)

        assert not any(thread.is_alive() for thread in threads)
        assert results == [0] * 4
        tee.close()
        assert log == _PULL_CLOSE

    def test_branches_closed_during_the_read_get_no_copy(self):
        """Branches closed while another thread reads upstream get no copy of it."""
        gate, log, results = threading.Event(), [], []
        item = _Uncopyable(TypeError("uncopyable"))
        source = _Source([item, 1], log, gate=gate)
        tee = Tee(source, isolate=True)
        first, second, third = tee.branch(), tee.branch(), tee.branch()
        thread = _start(partial(next, first), results)

        try:
            assert source.reached.wait(timeout=1)
            second.close()
            third.close()
        finally:
            gate.set()

        thread.join(timeout=1)
        assert not thread.is_alive()
        assert (results, item.copies) == ([item], 0)
        tee.close()

    def test_cleanup_failure_at_eof_is_raised_after_the_drain(self):
        """A source that fails to close fails each branch once it has drained."""
        failure = OSError("close failed")
        tee = Tee(_Source([1], [], close_error=failure))
        first, second = tee.branch(), tee.branch()
        assert next(first) == 1

        with pytest.raises(OSError, match="close failed") as raised:
            next(first)

        assert raised.value is failure
        assert next(second) == 1

        for branch in (second, second, first):
            with pytest.raises(OSError, match="close failed"):
                next(branch)

    def test_cleanup_failure_beside_a_read_error_keeps_the_primary(self, riko_warnings):
        """The read error stays primary and notes and logs the close failure."""
        error, failure = ValueError("boom"), OSError("close failed")
        tee = Tee(_Source([error], [], close_error=failure))
        first = tee.branch()

        with pytest.raises(ValueError, match="boom") as raised:
            next(first)

        assert raised.value.__notes__ == [
            f"closing the stream also failed: {failure!r}"
        ]
        assert [record.exc_info[1] for record in riko_warnings.records] == [failure]

    def test_cleanup_failure_beside_an_overflow_keeps_the_overflow(self, riko_warnings):
        """The overflow stays primary and notes and logs the close failure."""
        failure = OSError("close failed")
        tee = Tee(_Source([0, 1], [], close_error=failure), limits=TeeLimits(buffer=1))
        first, _ = tee.branch(), tee.branch()
        assert next(first) == 0

        with pytest.raises(PipelineError, match="1 items") as raised:
            next(first)

        assert raised.value.__notes__ == [
            f"closing the source also failed: {failure!r}"
        ]
        assert [record.exc_info[1] for record in riko_warnings.records] == [failure]

    def test_interrupted_cleanup_beside_an_overflow_keeps_the_overflow(
        self, riko_warnings
    ):
        """The overflow stays primary and discards when its cleanup is interrupted."""
        interrupt = KeyboardInterrupt()
        tee = Tee(
            _Source([0, 1], [], close_error=interrupt), limits=TeeLimits(buffer=1)
        )
        first, second = tee.branch(), tee.branch()
        assert next(first) == 0

        with pytest.raises(KeyboardInterrupt) as raised:
            next(first)

        assert raised.value is interrupt
        assert not any(tee._buffers.values())

        with pytest.raises(PipelineError, match="1 items") as again:
            next(second)

        assert again.value.__notes__ == [
            f"closing the source also failed: {interrupt!r}"
        ]
        assert [record.exc_info[1] for record in riko_warnings.records] == [interrupt]

    def test_infinite_stream_reads_incrementally(self):
        """Branches over an endless source pull only what is asked for."""
        source = PullLog(gen_capped_count())
        tee = Tee(source)
        first, second = tee.branch(), tee.branch()
        assert [next(first), next(first), next(second)] == [0, 1, 0]
        assert len(source.pulled) == 2
        assert not source.closed
        tee.close()

    def test_interrupted_read_reraises_and_fails_siblings_after_the_drain(self):
        """The reader gets the interrupt; siblings drain, then get a chained error."""
        interrupt, log = KeyboardInterrupt(), []
        tee = Tee(_Source([0, interrupt], log))
        first, second = tee.branch(), tee.branch()
        assert next(first) == 0

        with pytest.raises(KeyboardInterrupt) as raised:
            next(first)

        assert raised.value is interrupt
        assert log == ["pull", "pull", "close"]
        assert next(second) == 0

        with pytest.raises(PipelineError, match="interrupted") as chained:
            next(second)

        assert chained.value.__cause__ is interrupt

    def test_interrupted_copy_reraises_and_fails_siblings_after_the_drain(self):
        """The copier gets the interrupt; siblings drain, then get a chained error."""
        interrupt, log = KeyboardInterrupt(), []
        tee = Tee(_Source([0, _Uncopyable(interrupt), 2], log), isolate=True)
        first, second, third = tee.branch(), tee.branch(), tee.branch()
        assert next(first) == 0

        with pytest.raises(KeyboardInterrupt) as raised:
            next(first)

        assert raised.value is interrupt
        assert log == ["pull", "pull", "close"]

        for branch in (second, third):
            assert next(branch) == 0

            with pytest.raises(PipelineError, match="interrupted") as chained:
                next(branch)

            assert chained.value.__cause__ is interrupt

    def test_interrupted_copy_notes_a_failed_close_on_the_interrupt(
        self, riko_warnings
    ):
        """The interrupt carries the close failure; siblings reach it via the cause."""
        interrupt, failure = KeyboardInterrupt(), OSError("close failed")
        source = _Source([_Uncopyable(interrupt)], [], close_error=failure)
        tee = Tee(source, isolate=True)
        first, second, third = tee.branch(), tee.branch(), tee.branch()

        with pytest.raises(KeyboardInterrupt) as raised:
            next(first)

        assert raised.value is interrupt

        for branch in (second, third):
            with pytest.raises(PipelineError, match="interrupted") as chained:
                next(branch)

            assert chained.value.__cause__ is interrupt
            assert not hasattr(chained.value, "__notes__")

        assert interrupt.__notes__ == [f"closing the source also failed: {failure!r}"]
        assert [record.exc_info[1] for record in riko_warnings.records] == [failure]

    def test_second_interrupt_while_handling_the_first_releases_the_read(
        self, monkeypatch
    ):
        """A second interrupt during interrupt handling still frees waiting siblings."""

        def interrupt_again(*_):
            raise KeyboardInterrupt

        tee = Tee(_Source([0, KeyboardInterrupt()], []))
        first, _ = tee.branch(), tee.branch()
        assert next(first) == 0
        monkeypatch.setattr("riko.base._tee.PipelineError", interrupt_again)

        with pytest.raises(KeyboardInterrupt):
            next(first)

        assert tee._advancer is None

    @pytest.mark.parametrize(("buffer", "error", "match"), _BAD_BUFFERS)
    def test_rejects_an_invalid_buffer(self, buffer, error, match):
        with pytest.raises(error, match=match):
            TeeLimits(buffer=buffer)

    @pytest.mark.parametrize(("state", "act"), _LATE_BRANCHES)
    def test_branch_after_first_read_or_close_raises(self, state, act):
        """A late branch would miss items, so the tee refuses it."""
        tee = Tee(range(3))
        first, _ = tee.branch(), tee.branch()
        act(tee, first)

        with pytest.raises(PipelineStateError, match=state):
            tee.branch()

        tee.close()


class _ASource:
    """Yields ``items`` asynchronously, raising any exception among them, with a log."""

    def __init__(
        self,
        items: list[object],
        log: list[str],
        *,
        gate: Event | None = None,
        close_gate: Event | None = None,
        close_error: BaseException | None = None,
    ):
        self.items, self.log, self.gate = iter(items), log, gate
        self.close_gate, self.close_error = close_gate, close_error
        self.reached, self.closing = Event(), Event()

    def __aiter__(self) -> _ASource:
        return self

    async def __anext__(self) -> object:
        self.log.append("pull")

        if self.gate is not None:
            self.reached.set()
            await self.gate.wait()

        try:
            item = next(self.items)
        except StopIteration:
            raise StopAsyncIteration from None

        if isinstance(item, BaseException):
            raise item

        return item

    async def aclose(self) -> None:
        self.closing.set()

        if self.close_gate is not None:
            await self.close_gate.wait()

        self.log.append("close")

        if self.close_error is not None:
            raise self.close_error


async def _until_waiting(tee: AsyncTee[object]) -> None:
    while tee._read_done is None:
        await checkpoint()


async def _until_closed(tee: AsyncTee[object]) -> None:
    while tee._state is not _TeeState.CLOSED:
        await checkpoint()


async def _collect(
    read: Callable[[AsyncTeeBranch[object]], Awaitable[object]],
    branch: AsyncTeeBranch[object],
    results: list[object],
) -> None:
    results.append(await read(branch))


class TestAsyncTee:
    @async_test
    async def test_branches_in_any_order_see_every_item_once_pulled(self):
        """Every branch sees each item in order however reads interleave."""
        source = AsyncPullLog(range(4))
        tee = AsyncTee(source)
        first, second, third = tee.branch(), tee.branch(), tee.branch()
        assert await alist(second) == [0, 1, 2, 3]
        pulled = [await anext(b) for b in (third, first, first, third)]
        assert pulled == [0, 0, 1, 1]
        assert (await alist(first), await alist(third)) == ([2, 3], [2, 3])
        assert len(source.pulled) == 4
        assert source.closes == 1

    @async_test
    async def test_isolate_copies_for_every_branch_but_the_puller(self):
        """The puller gets the original; siblings get a deep copy."""
        items = [{"n": [1]}]
        tee = AsyncTee(gen_items(items), isolate=True)
        first, second = tee.branch(), tee.branch()
        original, duplicate = await anext(first), await anext(second)
        duplicate["n"].append(2)
        assert original is items[0]
        assert duplicate is not original
        assert original == {"n": [1]}
        await tee.aclose()

    @async_test
    async def test_buffer_overflow_discards_every_buffer_and_keeps_raising(self):
        """An overflow empties every queue, closes the source, and fails each read."""
        log: list[str] = []
        tee = AsyncTee(_ASource(list(range(5)), log), limits=TeeLimits(buffer=2))
        first, second = tee.branch(), tee.branch()
        assert [await anext(first), await anext(first)] == [0, 1]

        with pytest.raises(
            PipelineError, match=r"2 items.*RIKO_BRANCH_BUFFER"
        ) as raised:
            await anext(first)

        assert not any(tee._buffers.values())
        assert log == ["pull", "pull", "close"]

        for branch in (second, first):
            with pytest.raises(PipelineError) as again:
                await anext(branch)

            assert again.value is raised.value

    @pytest.mark.parametrize("hosted", [False, True], ids=["inline", "hosted"])
    @async_test
    async def test_fail_discards_every_buffer_and_keeps_raising(self, hosted):
        """A failed tee empties every queue and fails each read with its first error."""
        log: list[str] = []
        error = PipelineError("miscounted")

        async with create_task_group() as tg:
            start_soon = tg.start_soon if hosted else None
            tee = AsyncTee(_ASource(list(range(5)), log), start_soon=start_soon)
            first, second = tee.branch(), tee.branch()
            assert [await anext(first), await anext(first)] == [0, 1]
            tee.fail(error)
            tee.fail(PipelineError("later"))
            assert not any(tee._buffers.values())

            for branch in (second, first, second):
                with pytest.raises(PipelineError) as raised:
                    await anext(branch)

                assert raised.value is error

            if (reader := tee._reader) is not None:
                with fail_after(1):
                    await reader.done.wait()

            assert log == ["pull", "pull", *(["close"] if hosted else [])]
            await tee.aclose()

        assert log == ["pull", "pull", "close"]

    @async_test
    async def test_fail_keeps_an_earlier_upstream_error(self):
        """Failing a tee that already holds an upstream error changes nothing."""
        tee = AsyncTee(_ASource([0, ValueError("upstream")], []))
        first, second = tee.branch(), tee.branch()
        assert await anext(first) == 0

        with pytest.raises(ValueError, match="upstream"):
            await anext(first)

        tee.fail(PipelineError("miscounted"))
        assert await anext(second) == 0

        with pytest.raises(ValueError, match="upstream"):
            await anext(second)

    @async_test
    async def test_fail_during_a_read_delivers_none_of_it(self):
        """A read in flight at the failure reaches no branch and raises the error."""
        gate, log, results = Event(), [], []
        error = PipelineError("miscounted")
        source = _ASource([0, 1], log, gate=gate)
        tee = AsyncTee(source)
        first, second = tee.branch(), tee.branch()

        async def read() -> None:
            with pytest.raises(PipelineError) as raised:
                await anext(first)

            results.append(raised.value)

        with fail_after(1):
            async with create_task_group() as tg:
                tg.start_soon(read)
                await source.reached.wait()
                tee.fail(error)
                gate.set()

        assert results == [error]

        with pytest.raises(PipelineError) as raised:
            await anext(second)

        assert raised.value is error
        await tee.aclose()
        assert log == ["pull", "close"]

    @pytest.mark.parametrize(("items", "raises", "drained"), _ASTRICT_FULL_READS)
    @async_test
    async def test_strict_full_branch_reads_upstream_before_overflowing(
        self, items, raises, drained
    ):
        """A strict tee overflows only when the read past a full buffer has an item."""
        log: list[str] = []
        tee = AsyncTee(_ASource(items, log), limits=_STRICT)
        first, second = tee.branch(), tee.branch()
        assert await anext(first) == 0

        with pytest.raises(raises):
            await anext(first)

        assert log == ["pull", "pull", "close"]
        assert [await anext(second) for _ in drained] == drained

        with pytest.raises(raises):
            await anext(second)

    @async_test
    async def test_strict_full_branch_drained_during_the_read_does_not_overflow(self):
        """A sibling that drains while the strict reader waits sees the item."""
        reached, gate, results = Event(), Event(), []

        async def gen_gated() -> AsyncIterator[object]:
            yield 0
            reached.set()
            await gate.wait()
            yield 1

        tee = AsyncTee(gen_gated(), limits=_STRICT)
        first, second = tee.branch(), tee.branch()
        assert await anext(first) == 0

        with fail_after(1):
            async with create_task_group() as tg:
                tg.start_soon(_collect, anext, first, results)
                await reached.wait()
                assert await anext(second) == 0
                gate.set()

        assert results == [1]
        assert await anext(second) == 1
        await tee.aclose()

    @async_test
    async def test_closing_branches_frees_buffers_then_closes_source_once(self):
        """A closed branch drops its queue; the last close closes the source once."""
        source = AsyncPullLog(range(3))
        tee = AsyncTee(source)
        first, second, third = tee.branch(), tee.branch(), tee.branch()
        await anext(first)
        await second.aclose()
        assert len(tee._buffers) == 2
        assert await alist(first) == [1, 2]
        await third.aclose()
        await tee.aclose()
        assert len(source.pulled) == 3
        assert source.closes == 1

    @async_test
    async def test_upstream_error_reaches_every_branch(self):
        """The puller raises first; a sibling drains its queue, then re-raises."""
        error, log = ValueError("boom"), []
        tee = AsyncTee(_ASource([1, error], log))
        first, second = tee.branch(), tee.branch()
        assert await anext(first) == 1

        with pytest.raises(ValueError, match="boom") as pulled:
            await anext(first)

        assert log == ["pull", "pull", "close"]
        assert await anext(second) == 1

        for branch in (second, first):
            with pytest.raises(ValueError, match="boom") as again:
                await anext(branch)

            assert again.value is pulled.value is error

    @async_test
    async def test_copy_failure_on_the_second_branch_commits_nothing(self):
        """A failed copy queues the item for no branch and fails every branch."""
        log: list[str] = []
        failure = TypeError("uncopyable")
        source = _ASource([_Uncopyable(failure), 2], log)
        tee = AsyncTee(source, isolate=True)
        first, second, third = tee.branch(), tee.branch(), tee.branch()

        with pytest.raises(PipelineError, match="could not deepcopy") as raised:
            await anext(first)

        assert raised.value.__cause__ is failure
        assert not any(tee._buffers.values())
        assert log == _PULL_CLOSE

        for branch in (second, third):
            with pytest.raises(PipelineError) as again:
                await anext(branch)

            assert again.value is raised.value

    @async_test
    async def test_buffered_read_does_not_wait_for_a_blocked_upstream(self):
        """A branch with queued items reads them while another task is blocked."""
        log, results = [], []
        source = _ASource([0, 1], log)
        tee = AsyncTee(source)
        first, second = tee.branch(), tee.branch()
        assert await anext(first) == 0
        source.gate = gate = Event()

        with fail_after(1):
            async with create_task_group() as tg:
                tg.start_soon(_collect, anext, first, results)
                await source.reached.wait()
                assert await anext(second) == 0
                gate.set()

        assert results == [1]
        await tee.aclose()

    @pytest.mark.parametrize("hosted", _HOSTED_READS)
    @pytest.mark.parametrize("queued", _REENTRANT_READS)
    @async_test
    async def test_reentrant_advance_raises_and_reentrant_buffered_read_is_allowed(
        self, queued, hosted
    ):
        """Reading a branch from inside the source works only when it has a queue."""
        seen: list[int] = []

        async def gen_items():
            yield 0
            seen.append(await anext(second))
            yield 1

        async with create_task_group() as tg:
            tee = AsyncTee(gen_items(), start_soon=tg.start_soon if hosted else None)
            first, second = tee.branch(), tee.branch()

            if queued:
                assert [await anext(first), await anext(first)] == [0, 1]
                assert seen == [0]
            else:
                await anext(second)
                assert await anext(first) == 0

                with (
                    fail_after(1),
                    pytest.raises(PipelineStateError, match="advancing"),
                ):
                    await anext(first)

            await tee.aclose()

    @pytest.mark.parametrize("close", _ADEFERRED_CLOSES)
    @async_test
    async def test_closing_the_last_branch_mid_read_defers_the_source_close(
        self, close
    ):
        """The close returns at once; the blocked reader closes the source after."""
        gate, log, results = Event(), [], []
        source = _ASource([0, 1], log, gate=gate)
        tee = AsyncTee(source)
        first, second = tee.branch(), tee.branch()

        with fail_after(1):
            async with create_task_group() as tg:
                tg.start_soon(_collect, alist, first, results)
                await source.reached.wait()
                await close(tee, (second, first))
                assert log == ["pull"]
                gate.set()

        assert (results, log) == ([[]], _PULL_CLOSE)

    @async_test
    async def test_branches_closed_during_the_read_get_no_copy(self):
        """Branches closed while another task reads upstream get no copy of it."""
        gate, log, results = Event(), [], []
        item = _Uncopyable(TypeError("uncopyable"))
        source = _ASource([item, 1], log, gate=gate)
        tee = AsyncTee(source, isolate=True)
        first, second, third = tee.branch(), tee.branch(), tee.branch()

        with fail_after(1):
            async with create_task_group() as tg:
                tg.start_soon(_collect, anext, first, results)
                await source.reached.wait()
                await second.aclose()
                await third.aclose()
                gate.set()

        assert (results, item.copies) == ([item], 0)
        await tee.aclose()

    @pytest.mark.parametrize(("build_owner", "logged"), _CLOSE_OWNERS)
    @async_test
    async def test_a_failing_deferred_close_reaches_the_close_owner(
        self, build_owner, logged, riko_warnings
    ):
        """The blocked reader hands a failing source close to its owner, or logs it."""
        gate, log, results, owed = Event(), [], [], []
        failure = OSError("close failed")
        source = _ASource([0, 1], log, gate=gate, close_error=failure)
        token = aclose_owner.set(build_owner(owed))

        try:
            tee = AsyncTee(source)
        finally:
            aclose_owner.reset(token)

        first, _ = tee.branch(), tee.branch()

        with fail_after(1):
            async with create_task_group() as tg:
                tg.start_soon(_collect, alist, first, results)
                await source.reached.wait()
                await tee.aclose()
                gate.set()

        assert [
            (r.getMessage(), repr(r.exc_info[1])) for r in riko_warnings.records
        ] == logged
        assert len(owed) == int(not logged)

        for close in owed:
            with pytest.raises(OSError, match="close failed") as raised:
                await close()

            assert raised.value is failure

        assert (results, log) == ([[]], _PULL_CLOSE)

    @async_test
    async def test_cancelling_a_waiting_consumer_leaves_siblings_reading(self):
        """A consumer cancelled while waiting on a sibling's read leaves no trace."""
        gate, log, results = Event(), [], []
        source = _ASource([0, 1], log, gate=gate)
        tee = AsyncTee(source)
        first, second = tee.branch(), tee.branch()
        waiter = CancelScope()

        async def read_second() -> None:
            with waiter:
                results.append(await anext(second))

        with fail_after(1):
            async with create_task_group() as tg:
                tg.start_soon(_collect, anext, first, results)
                await source.reached.wait()
                tg.start_soon(read_second)
                await _until_waiting(tee)
                waiter.cancel()
                gate.set()

            assert results == [0]
            assert (await alist(second), await alist(first)) == ([0, 1], [1])

    @async_test
    async def test_a_closed_waiting_branch_ends_after_the_read(self):
        """A branch closed while waiting on another task's read ends after that read."""
        gate, log, results = Event(), [], []
        source = _ASource([0, 1], log, gate=gate)
        tee = AsyncTee(source)
        first, second = tee.branch(), tee.branch()

        with fail_after(1):
            async with create_task_group() as tg:
                tg.start_soon(_collect, anext, first, results)
                await source.reached.wait()
                tg.start_soon(_collect, alist, second, results)
                await _until_waiting(tee)
                await second.aclose()

                for _ in range(5):
                    await checkpoint()

                assert results == []
                gate.set()

        assert sorted(results, key=repr) == [0, []]
        await tee.aclose()

    @async_test
    async def test_every_waiter_on_one_read_wakes_with_the_item(self):
        """Waiters share one event for the read, and every one gets the item."""
        gate, log, results = Event(), [], []
        source = _ASource([0], log, gate=gate)
        tee = AsyncTee(source)
        branches = [tee.branch() for _ in range(4)]

        with fail_after(1):
            async with create_task_group() as tg:
                tg.start_soon(_collect, anext, branches[0], results)
                await source.reached.wait()

                for branch in branches[1:]:
                    tg.start_soon(_collect, anext, branch, results)

                while (done := tee._read_done) is None or (
                    done.statistics().tasks_waiting < 3
                ):
                    await checkpoint()

                gate.set()

        assert (results, tee._read_done, tee._advancer) == ([0] * 4, None, None)
        await aclose_each(*branches)
        assert log == _PULL_CLOSE

    @async_test
    async def test_cancelling_a_waiter_leaves_the_owed_close_to_the_reader(self):
        """The reader still closes the source once after a waiting sibling cancels."""
        gate, log, results = Event(), [], []
        source = _ASource([0, 1], log, gate=gate)
        tee = AsyncTee(source)
        first, second = tee.branch(), tee.branch()
        waiter = CancelScope()

        async def read_second() -> None:
            with waiter:
                await anext(second)

        with fail_after(1):
            async with create_task_group() as tg:
                tg.start_soon(_collect, alist, first, results)
                await source.reached.wait()
                tg.start_soon(read_second)
                await _until_waiting(tee)
                await aclose_each(first, second)
                waiter.cancel()
                await checkpoint()
                assert log == ["pull"]
                gate.set()

        assert results == [[]]
        assert waiter.cancelled_caught
        assert log == _PULL_CLOSE

    @async_test
    async def test_cancelling_a_deferred_close_logs_no_close_failure(
        self, riko_warnings
    ):
        """A reader cancelled while closing the source just stops; nothing is logged."""
        gate, close_gate, log, results = Event(), Event(), [], []
        source = _ASource([0, 1], log, gate=gate, close_gate=close_gate)
        tee = AsyncTee(source)
        first, _ = tee.branch(), tee.branch()
        reader = CancelScope()

        async def read_first() -> None:
            with reader:
                results.append(await alist(first))

        with fail_after(1):
            async with create_task_group() as tg:
                tg.start_soon(read_first)
                await source.reached.wait()
                await tee.aclose()
                gate.set()
                await source.closing.wait()
                reader.cancel()

        assert reader.cancelled_caught
        assert (results, log) == ([], ["pull"])
        assert not riko_warnings.records

    @async_test
    async def test_cancelling_the_advancer_latches_for_survivors(self, riko_warnings):
        """The cancelled reader's close is cut short; survivors then see its error."""
        log, caught, close_gate = [], [], Event()
        source = _ASource([0, 1], log, close_gate=close_gate)
        tee = AsyncTee(source)
        first, second = tee.branch(), tee.branch()
        assert await anext(first) == 0
        source.gate = Event()
        reader = CancelScope()

        async def read_first() -> None:
            with reader:
                try:
                    await anext(first)
                except BaseException as error:
                    caught.append(error)
                    raise

        with fail_after(1):
            async with create_task_group() as tg:
                tg.start_soon(read_first)
                await source.reached.wait()
                reader.cancel()
                await source.closing.wait()
                close_gate.set()

        assert log == ["pull", "pull"]
        assert not riko_warnings.records
        assert await anext(second) == 0

        with pytest.raises(PipelineError, match="interrupted") as chained:
            await anext(second)

        assert chained.value.__cause__ is caught[0]

    @async_test
    async def test_cancelling_a_hosted_reader_leaves_the_read_to_survivors(self):
        """With a host, a read outlives its cancelled reader and reaches each branch."""
        log, reader, stopped = [], CancelScope(), Event()
        source = _ASource([0, 1, 2], log)

        async def read_first() -> None:
            with reader:
                await anext(first)

            stopped.set()

        with fail_after(1):
            async with create_task_group() as tg:
                tee = AsyncTee(source, start_soon=tg.start_soon)
                first, second = tee.branch(), tee.branch()
                assert await anext(first) == 0
                source.gate = Event()
                tg.start_soon(read_first)
                await source.reached.wait()
                reader.cancel()
                await stopped.wait()
                assert log == ["pull", "pull"]
                source.gate.set()
                assert await alist(second) == [0, 1, 2]
                assert await alist(first) == [1, 2]

        assert reader.cancelled_caught
        assert log == ["pull", "pull", "pull", "pull", "close"]

    @pytest.mark.parametrize("failure", _MID_READ_CLOSES)
    @async_test
    async def test_closing_a_hosted_tee_mid_read_cancels_the_read(
        self, failure: OSError | None, riko_warnings
    ):
        """The close cancels the hosted read, then raises any failure to close."""
        log, results = [], []
        source = _ASource([0, 1], log, gate=Event(), close_error=failure)
        closing = (
            nullcontext() if failure is None else pytest.raises(OSError, match="close")
        )

        with fail_after(1):
            async with create_task_group() as tg:
                tee = AsyncTee(source, start_soon=tg.start_soon)
                first, _ = tee.branch(), tee.branch()
                tg.start_soon(_collect, alist, first, results)
                await source.reached.wait()

                with closing as raised:
                    await tee.aclose()

                assert log == _PULL_CLOSE
                assert getattr(raised, "value", None) is failure
                await tee.aclose()

        assert results == [[]]
        assert not riko_warnings.records

    @async_test
    async def test_a_hosted_reader_cancelled_before_it_starts_still_publishes(self):
        """The reader serves the read that started it, then closes the source."""
        pending, results, scope = [], [], CancelScope()
        source = AsyncPullLog(range(2))
        tee = AsyncTee[object](source, start_soon=pending.append)
        first, second = tee.branch(), tee.branch()

        with fail_after(1):
            async with create_task_group() as tg:
                tg.start_soon(_collect, anext, first, results)

                while not pending:
                    await checkpoint()

                with scope:
                    scope.cancel()
                    await pending.pop()()

        assert (scope.cancelled_caught, results, source.closes) == (True, [0], 1)
        assert await anext(second) == 0

        with pytest.raises(PipelineError, match="interrupted"):
            await anext(second)

        await tee.aclose()

    @async_test
    async def test_a_hosted_read_started_after_close_pulls_nothing(self):
        """A close before the hosted read starts waits for it to close the source."""
        pending, results = [], []
        source = AsyncPullLog(range(2))
        tee = AsyncTee[object](source, start_soon=pending.append)
        first, _ = tee.branch(), tee.branch()

        closed = Event()

        async def close() -> None:
            await tee.aclose()
            closed.set()

        with fail_after(1):
            async with create_task_group() as tg:
                tg.start_soon(_collect, alist, first, results)
                await _until_waiting(tee)
                tg.start_soon(close)
                await _until_closed(tee)
                await checkpoint()
                assert (source.closes, closed.is_set()) == (0, False)
                await pending[0]()

        assert closed.is_set()
        assert results == [[]]
        assert (source.pulled, source.closes) == ((), 1)

    @async_test
    async def test_a_host_that_cannot_start_a_read_releases_it(self):
        """The host's error reaches the reader, and a later close is not deferred."""
        source = AsyncPullLog(range(2))
        tee = AsyncTee(source, start_soon=refuse_start)
        first = tee.branch()

        with pytest.raises(RuntimeError, match="the host has ended"):
            await anext(first)

        await tee.aclose()
        assert (source.pulled, source.closes) == ((), 1)

    @pytest.mark.parametrize("reads", _HOSTED_CLOSES)
    @async_test
    async def test_closing_a_hosted_tee_raises_its_close_failure_once(
        self, reads: int, riko_warnings
    ):
        """Without a read in flight, the close raises the source's close failure."""
        log, failure = [], OSError("close failed")
        source = _ASource([0, 1], log, close_error=failure)

        with fail_after(1):
            async with create_task_group() as tg:
                tee = AsyncTee(source, start_soon=tg.start_soon)
                first, _ = tee.branch(), tee.branch()
                assert [await anext(first) for _ in range(reads)] == [0] * reads

                with pytest.raises(OSError, match="close failed") as raised:
                    await tee.aclose()

                assert raised.value is failure
                await tee.aclose()

        assert log == ["pull"] * reads + ["close"]
        assert not riko_warnings.records

    @async_test
    async def test_a_source_deadline_passing_while_the_reader_idles_ends_it(self):
        """The reader closes the source, and its host runs on; later reads raise."""
        closed = []

        async def seed():
            try:
                with CancelScope(deadline=-inf):
                    yield 0
                    yield 1
            finally:
                closed.append(True)

        with fail_after(1):
            async with create_task_group() as tg:
                tee = AsyncTee(seed(), start_soon=tg.start_soon)
                first, second = tee.branch(), tee.branch()
                assert await anext(first) == 0

                while not closed:
                    await checkpoint()

                assert await anext(second) == 0

                for branch in (first, second):
                    with pytest.raises(PipelineError, match="interrupted"):
                        await anext(branch)

                await tee.aclose()
                closed.append(tg.cancel_scope.cancel_called)

        assert closed == [True, False]

    @async_test
    async def test_interrupted_copy_reraises_and_fails_siblings_after_the_drain(self):
        """The copier gets the interrupt; siblings drain, then get a chained error."""
        interrupt, log = KeyboardInterrupt(), []
        tee = AsyncTee(_ASource([0, _Uncopyable(interrupt), 2], log), isolate=True)
        first, second, third = tee.branch(), tee.branch(), tee.branch()
        assert await anext(first) == 0

        with pytest.raises(KeyboardInterrupt) as raised:
            await anext(first)

        assert raised.value is interrupt
        assert log == ["pull", "pull", "close"]

        for branch in (second, third):
            assert await anext(branch) == 0

            with pytest.raises(PipelineError, match="interrupted") as chained:
                await anext(branch)

            assert chained.value.__cause__ is interrupt

    @async_test
    async def test_interrupted_copy_notes_a_failed_close_on_the_interrupt(
        self, riko_warnings
    ):
        """The interrupt carries the close failure; siblings reach it via the cause."""
        interrupt, failure = KeyboardInterrupt(), OSError("close failed")
        source = _ASource([_Uncopyable(interrupt)], [], close_error=failure)
        tee = AsyncTee(source, isolate=True)
        first, second, third = tee.branch(), tee.branch(), tee.branch()

        with pytest.raises(KeyboardInterrupt) as raised:
            await anext(first)

        assert raised.value is interrupt

        for branch in (second, third):
            with pytest.raises(PipelineError, match="interrupted") as chained:
                await anext(branch)

            assert chained.value.__cause__ is interrupt
            assert not hasattr(chained.value, "__notes__")

        assert interrupt.__notes__ == [f"closing the source also failed: {failure!r}"]
        assert [record.exc_info[1] for record in riko_warnings.records] == [failure]

    @async_test
    async def test_second_interrupt_while_handling_the_first_releases_the_read(
        self, monkeypatch
    ):
        """A second interrupt during interrupt handling still frees waiting siblings."""

        def interrupt_again(*_):
            raise KeyboardInterrupt

        tee = AsyncTee(_ASource([0, KeyboardInterrupt()], []))
        first, _ = tee.branch(), tee.branch()
        assert await anext(first) == 0
        monkeypatch.setattr("riko.base._tee.PipelineError", interrupt_again)

        with pytest.raises(KeyboardInterrupt):
            await anext(first)

        assert tee._advancer is None

    @async_test
    async def test_cleanup_failure_at_eof_is_raised_after_the_drain(self):
        """A source that fails to close fails each branch once it has drained."""
        failure = OSError("close failed")
        tee = AsyncTee(_ASource([1], [], close_error=failure))
        first, second = tee.branch(), tee.branch()
        assert await anext(first) == 1

        with pytest.raises(OSError, match="close failed") as raised:
            await anext(first)

        assert raised.value is failure
        assert await anext(second) == 1

        for branch in (second, second, first):
            with pytest.raises(OSError, match="close failed"):
                await anext(branch)

    @async_test
    async def test_cleanup_failure_beside_a_read_error_keeps_the_primary(
        self, riko_warnings
    ):
        """The read error stays primary and notes and logs the close failure."""
        error, failure = ValueError("boom"), OSError("close failed")
        tee = AsyncTee(_ASource([error], [], close_error=failure))
        first = tee.branch()

        with pytest.raises(ValueError, match="boom") as raised:
            await anext(first)

        assert raised.value.__notes__ == [
            f"closing the stream also failed: {failure!r}"
        ]
        assert [record.exc_info[1] for record in riko_warnings.records] == [failure]

    @async_test
    async def test_cleanup_failure_beside_an_overflow_keeps_the_overflow(
        self, riko_warnings
    ):
        """The overflow stays primary and notes and logs the close failure."""
        failure = OSError("close failed")
        tee = AsyncTee(
            _ASource([0, 1], [], close_error=failure), limits=TeeLimits(buffer=1)
        )
        first, _ = tee.branch(), tee.branch()
        assert await anext(first) == 0

        with pytest.raises(PipelineError, match="1 items") as raised:
            await anext(first)

        assert raised.value.__notes__ == [
            f"closing the source also failed: {failure!r}"
        ]
        assert [record.exc_info[1] for record in riko_warnings.records] == [failure]

    @async_test
    async def test_interrupted_cleanup_beside_an_overflow_keeps_the_overflow(
        self, riko_warnings
    ):
        """The overflow stays primary and discards when its cleanup is interrupted."""
        interrupt = KeyboardInterrupt()
        tee = AsyncTee(
            _ASource([0, 1], [], close_error=interrupt), limits=TeeLimits(buffer=1)
        )
        first, second = tee.branch(), tee.branch()
        assert await anext(first) == 0

        with pytest.raises(KeyboardInterrupt) as raised:
            await anext(first)

        assert raised.value is interrupt
        assert not any(tee._buffers.values())

        with pytest.raises(PipelineError, match="1 items") as again:
            await anext(second)

        assert again.value.__notes__ == [
            f"closing the source also failed: {interrupt!r}"
        ]
        assert [record.exc_info[1] for record in riko_warnings.records] == [interrupt]

    @pytest.mark.parametrize("hosted", _HOSTED_READS)
    @async_test
    async def test_infinite_stream_reads_incrementally(self, hosted):
        """Branches over an endless source pull only what is asked for."""
        source = AsyncPullLog(gen_capped_count())

        async with create_task_group() as tg:
            tee = AsyncTee(source, start_soon=tg.start_soon if hosted else None)
            first, second = tee.branch(), tee.branch()
            reads = [await anext(first), await anext(first), await anext(second)]
            assert reads == [0, 1, 0]
            assert len(source.pulled) == 2
            assert not source.closed
            await tee.aclose()

    @pytest.mark.parametrize(("state", "act"), _ALATE_BRANCHES)
    @async_test
    async def test_branch_after_first_read_or_close_raises(self, state, act):
        """A late branch would miss items, so the tee refuses it."""
        tee = AsyncTee(gen_items(range(3)))
        first, _ = tee.branch(), tee.branch()
        await act(tee, first)

        with pytest.raises(PipelineStateError, match=state):
            tee.branch()

        await tee.aclose()

    @pytest.mark.parametrize("read", _HOSTED_SOURCE_READS)
    @async_test
    async def test_a_hosted_split_source_reads_and_closes_in_one_task(
        self, read: Callable[[], Awaitable[None]]
    ):
        """A hosted tee reads and closes its source from one task."""
        await read()
