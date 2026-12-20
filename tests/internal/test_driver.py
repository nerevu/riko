# vim: sw=4:ts=4:expandtab
"""Tests the task that enters an async execution's resources and hosts its tasks."""

from __future__ import annotations

import math
from contextlib import asynccontextmanager, nullcontext, suppress
from contextvars import ContextVar, copy_context
from itertools import repeat
from time import sleep
from typing import TYPE_CHECKING

import pytest

from riko.bado._async_tee import AsyncTee
from riko.bado._backend import (
    CancelScope,
    Event,
    async_sleep,
    checkpoint,
    create_task_group,
    current_time,
    fail_after,
    get_cancelled_exc_class,
)
from riko.bado._util import UnwindScope
from riko.base._exceptions import PipelineError, PipelineStateError
from riko.definitions._settings import ExecutionSettings
from riko.execution import _driver as driver_module
from riko.execution._async_execution import AsyncExecution
from riko.execution._driver import Driver, _Entry, _LeafHost
from riko.execution._execution import Acquired, FailedAcquisition
from tests import async_test
from tests._execution import (
    build_definition_plan,
    build_sync_definition,
    failing_owner,
    tag_source,
)

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

_SCOPE = ContextVar("_SCOPE", default="unset")


class _Tracked:
    """Logs its entry and exit, and the exception it exits with."""

    def __init__(
        self,
        log: list[object],
        name: str,
        *,
        suppress: bool = False,
        error: Exception | None = None,
    ):
        self.log, self.name, self.suppress, self.error = log, name, suppress, error

    async def __aenter__(self) -> str:
        self.log.append(("enter", self.name, _SCOPE.get()))
        return self.name

    async def __aexit__(self, kind, error, traceback) -> bool:
        self.log.append(("exit", self.name, error))

        if self.error is not None:
            raise self.error

        return self.suppress


@asynccontextmanager
async def _deadline() -> AsyncGenerator[str, None]:
    with CancelScope() as scope:
        scope.cancel()
        yield "deadline"


@asynccontextmanager
async def _blocked(started: Event, log: list[object]) -> AsyncGenerator[str, None]:
    started.set()
    await Event().wait()
    log.append("entered")
    yield "blocked"


@asynccontextmanager
async def _interrupted() -> AsyncGenerator[str, None]:
    raise KeyboardInterrupt
    yield "never"


class _Halt(BaseException):
    """A leaf failure that is not an ``Exception``."""


class _Late:
    """Reads nothing until cancelled, then returns ``late`` or raises it."""

    def __init__(self, started: Event, late: str | type[Exception]):
        self.started, self.late = started, late

    def __aiter__(self) -> _Late:
        return self

    async def __anext__(self) -> str:
        with suppress(get_cancelled_exc_class()):
            self.started.set()
            await Event().wait()

        if isinstance(self.late, type):
            raise self.late("late")

        return self.late


def _build_driver(timeout: float = 1) -> Driver:
    return Driver(timeout, copy_context())


async def _wait_stopped(driver: Driver) -> None:
    assert driver._done is not None
    await driver._done.wait()


async def _fail_resource(driver: Driver, trigger: Event) -> None:
    trigger.set()


async def _close(driver: Driver, trigger: Event) -> None:
    await driver.__aexit__(None, None, None)


# Each resource that ends the driver's task: what its own entry raises, and the
# failure every later call raises.
DRIVER_ENDINGS = [
    pytest.param(_deadline, nullcontext(), PipelineError, "scope ended", id="deadline"),
    pytest.param(
        _interrupted,
        pytest.raises(KeyboardInterrupt),
        KeyboardInterrupt,
        None,
        id="interrupt",
    ),
]


# The resource a read runs beside, how the driver stops while the read is in flight,
# what the cancelled stream does late, what the read raises instead, and the notes
# that error carries.
_FAILED, _CLOSED = (failing_owner, _fail_resource), (nullcontext, _close)
_LATE_NOTE = "the cancelled call also failed: KeyError('late')"
LATE_READS = [
    pytest.param(*_FAILED, "late", ExceptionGroup, [], id="failed-value"),
    pytest.param(*_CLOSED, "late", PipelineStateError, [], id="closed-value"),
    pytest.param(*_FAILED, KeyError, ExceptionGroup, [], id="failed-error"),
    pytest.param(
        *_CLOSED, KeyError, PipelineStateError, [_LATE_NOTE], id="closed-error"
    ),
    pytest.param(
        *_CLOSED, StopAsyncIteration, PipelineStateError, [], id="closed-stop"
    ),
]


class TestDriver:
    @async_test
    async def test_an_unstarted_stop_unwinds_without_a_task(self):
        driver, log = _build_driver(), []

        async def close():
            log.append("closed")

        driver.push_async_callback(close)

        with fail_after(1):
            assert await driver.__aexit__(None, None, None) is False

        assert (log, driver.is_started) == (["closed"], False)

        with pytest.raises(PipelineStateError):
            await driver.enter_async_context(_Tracked(log, "late"))

        with pytest.raises(PipelineStateError):
            driver.guard()

    @async_test
    async def test_an_unstarted_stop_failure_raises_from_every_later_call(self):
        driver, error = _build_driver(), OSError("close failed")

        async def close():
            raise error

        driver.push_async_callback(close)

        with fail_after(1):
            with pytest.raises(OSError, match="close failed"):
                await driver.__aexit__(None, None, None)

            with pytest.raises(OSError, match="close failed") as raised:
                await driver.enter_async_context(_Tracked([], "late"))

        assert (raised.value, driver.is_started) == (error, False)

    @async_test
    async def test_entries_exit_in_reverse_with_the_stop_exception(self):
        driver, log, recorded = _build_driver(), [], []
        error = KeyError("stop")

        with fail_after(1):
            first = await driver.enter_async_context(
                _Tracked(log, "a"), record=recorded.append
            )
            second = await driver.enter_async_context(_Tracked(log, "b", suppress=True))
            suppressed = await driver.__aexit__(KeyError, error, None)

        assert (first, second, suppressed) == ("a", "b", True)
        assert recorded == [Acquired("a")]
        assert log[2:] == [("exit", "b", error), ("exit", "a", None)]

    @async_test
    async def test_a_failed_record_reaches_the_caller_and_the_resource_still_exits(
        self,
    ):
        driver, log = _build_driver(), []

        def record(outcome):
            raise KeyError("record")

        with fail_after(1):
            async with driver:
                with pytest.raises(KeyError, match="record"):
                    await driver.enter_async_context(_Tracked(log, "a"), record=record)

        assert [entry[:2] for entry in log] == [("enter", "a"), ("exit", "a")]

    @async_test
    async def test_entry_and_exit_failures_reach_their_callers(self):
        driver, log, recorded = _build_driver(), [], []

        @asynccontextmanager
        async def failing() -> AsyncGenerator[str, None]:
            raise ValueError("enter")
            yield "never"

        with fail_after(1):
            with pytest.raises(ValueError, match="enter"):
                await driver.enter_async_context(failing(), record=recorded.append)

            assert (
                await driver.enter_async_context(
                    _Tracked(log, "a", error=KeyError("a"))
                )
                == "a"
            )

            with pytest.raises(KeyError):
                await driver.__aexit__(None, None, None)

        assert [type(outcome) for outcome in recorded] == [FailedAcquisition]
        assert log[-1] == ("exit", "a", None)

    @async_test
    async def test_a_cancelled_entry_cancels_only_itself(self):
        driver, log, recorded = _build_driver(), [], []
        started = Event()

        async def enter_blocked(scope: CancelScope):
            with scope:
                await driver.enter_async_context(
                    _blocked(started, log), record=recorded.append
                )

        with fail_after(1):
            async with driver:
                async with create_task_group() as tg:
                    scope = CancelScope()
                    tg.start_soon(enter_blocked, scope)
                    await started.wait()
                    scope.cancel()

                assert await driver.enter_async_context(_Tracked(log, "a")) == "a"

        assert recorded == []
        assert "entered" not in log
        assert log[-1] == ("exit", "a", None)

    @async_test
    async def test_a_caller_cancelled_while_queued_never_enters(self):
        driver, started, left, log = _build_driver(), Event(), Event(), []
        blocker, queued = CancelScope(), CancelScope()

        async def enter_in(scope: CancelScope, cm):
            with scope:
                await driver.enter_async_context(cm)

        async def enter_queued():
            await enter_in(queued, _Tracked(log, "queued"))
            left.set()

        with fail_after(1):
            async with driver:
                async with create_task_group() as tg:
                    tg.start_soon(enter_in, blocker, _blocked(started, log))
                    await started.wait()
                    tg.start_soon(enter_queued)
                    await checkpoint()
                    queued.cancel()
                    await left.wait()
                    blocker.cancel()

                assert await driver.enter_async_context(_Tracked(log, "a")) == "a"

        assert log == [("enter", "a", "unset"), ("exit", "a", None)]

    @async_test
    async def test_a_stop_releases_in_flight_and_queued_callers(self):
        driver, started, log, errors = _build_driver(), Event(), [], []

        async def enter(cm):
            with pytest.raises(PipelineError) as info:
                await driver.enter_async_context(cm)

            errors.append(type(info.value))

        with fail_after(1):
            async with create_task_group() as tg:
                tg.start_soon(enter, _blocked(started, log))
                await started.wait()
                tg.start_soon(enter, _Tracked(log, "queued"))
                await checkpoint()
                assert await driver.__aexit__(None, None, None) is False

        assert sorted(error.__name__ for error in errors) == [
            "PipelineError",
            "PipelineStateError",
        ]
        assert log == []

    @async_test
    async def test_a_caller_cancelled_after_its_entry_is_recorded_once(self):
        driver, log, recorded = _build_driver(), [], []
        scope = CancelScope()

        def record(outcome):
            recorded.append(outcome)
            scope.cancel()

        with fail_after(1):
            async with driver:
                with scope:
                    await driver.enter_async_context(_Tracked(log, "a"), record=record)

        assert recorded == [Acquired("a")]
        assert log == [("enter", "a", "unset"), ("exit", "a", None)]

    @async_test
    async def test_resources_run_in_its_context_and_tasks_in_their_callers(self):
        token = _SCOPE.set("driver")
        driver, log = _build_driver(), []
        _SCOPE.reset(token)
        token = _SCOPE.set("caller")
        seen = Event()

        async def leaf():
            log.append(("leaf", _SCOPE.get()))
            seen.set()

        with fail_after(1):
            async with driver:
                await driver.enter_async_context(_Tracked(log, "a"))
                driver.start_soon(leaf)
                await seen.wait()

        _SCOPE.reset(token)
        assert log[:2] == [("enter", "a", "driver"), ("leaf", "caller")]

    @async_test
    async def test_a_stop_is_bounded_by_a_leaf_stuck_behind_a_shield(self):
        driver, release, started = _build_driver(0.05), Event(), Event()

        async def stuck():
            with CancelScope(shield=True):
                started.set()
                await release.wait()

        with fail_after(1):
            driver.start_soon(stuck)
            await started.wait()
            began = current_time()
            assert await driver.__aexit__(None, None, None) is False
            elapsed = current_time() - began
            release.set()
            await _wait_stopped(driver)

        assert driver.cancelled_caught
        assert elapsed < 0.5

    @pytest.mark.parametrize("running", [False, True], ids=["pending", "running"])
    @async_test
    async def test_an_uncancelled_leaf_ends_once_the_work_closes(self, running):
        driver, wake, done, log = _build_driver(), Event(), Event(), []

        async def reader():
            try:
                await wake.wait()
                await async_sleep(0.01)
                log.append("closed")
            finally:
                done.set()

        async def close():
            wake.set()
            await done.wait()

        with fail_after(1):
            async with driver:
                if running:
                    await driver.enter_async_context(_Tracked(log, "a"))

                driver.start_soon(reader, cancel=False)
                driver.push_work_callback(close)

        assert "closed" in log

    @async_test
    async def test_the_driver_cancels_an_exit_past_its_timeout(self):
        driver, exits = _build_driver(0.05), []

        @asynccontextmanager
        async def slow_exit() -> AsyncGenerator[str, None]:
            try:
                yield "slow"
            finally:
                try:
                    await Event().wait()
                except get_cancelled_exc_class() as cancelled:
                    exits.append(cancelled)
                    raise

        with fail_after(1):
            await driver.enter_async_context(slow_exit())
            assert await driver.__aexit__(None, None, None) is False
            await _wait_stopped(driver)

        assert driver.cancelled_caught
        assert len(exits) == 1

    @async_test
    async def test_a_cancellation_the_driver_did_not_issue_ends_its_task(self):
        driver, exiting, release = _build_driver(), Event(), Event()

        @asynccontextmanager
        async def held() -> AsyncGenerator[str, None]:
            try:
                yield "held"
            finally:
                exiting.set()
                await release.wait()

        with fail_after(1):
            await driver.enter_async_context(held())
            task = driver._task
            assert task is not None

            async with create_task_group() as tg:
                tg.start_soon(driver.__aexit__, None, None, None)
                await exiting.wait()
                task.cancel()

            assert task.cancelled()

    @async_test
    async def test_a_raising_leaf_ends_only_the_leaves(self):
        driver, log = _build_driver(), []

        async def leaf():
            raise ValueError("leaf")

        with fail_after(1):
            driver.start_soon(leaf)
            await driver.enter_async_context(_Tracked(log, "a"))
            assert driver._host is not None
            await driver._host.task.done.wait()

            with pytest.raises(ExceptionGroup):
                driver.start_soon(leaf)

            assert await driver.enter_async_context(_Tracked(log, "b")) == "b"
            assert await driver.__aexit__(None, None, None) is False

        assert log[-2:] == [("exit", "b", None), ("exit", "a", None)]

    @async_test
    async def test_a_failed_start_stops_without_waiting(self):
        driver, log = _build_driver(timeout=5), []

        def fail(coro, **_):
            coro.close()
            raise RuntimeError("no loop")

        with pytest.MonkeyPatch.context() as patch, fail_after(1):
            patch.setattr(driver_module, "create_task", fail)

            with pytest.raises(RuntimeError, match="no loop"):
                await driver.enter_async_context(_Tracked(log, "a"))

            assert await driver.__aexit__(None, None, None) is False

        assert not driver.cancelled_caught

    @async_test
    async def test_a_failing_resource_child_ends_the_driver(self):
        driver, trigger, started, log = _build_driver(), Event(), Event(), []
        pending = []

        async def leaf():
            await Event().wait()

        async def enter_pending(cm):
            with pytest.raises(PipelineStateError):
                await driver.enter_async_context(cm)

            pending.append(cm)

        with fail_after(1):
            await driver.enter_async_context(_Tracked(log, "a"))
            await driver.enter_async_context(failing_owner(trigger))

            async with create_task_group() as tg:
                tg.start_soon(enter_pending, _blocked(started, log))
                await started.wait()
                tg.start_soon(enter_pending, _Tracked(log, "queued"))
                trigger.set()

            await _wait_stopped(driver)

            with pytest.raises(ExceptionGroup) as info:
                await driver.enter_async_context(_Tracked(log, "late"))

            with pytest.raises(ExceptionGroup):
                driver.start_soon(leaf)

            with pytest.raises(ExceptionGroup):
                await driver.__aexit__(None, None, None)

        assert info.group_contains(RuntimeError, match="child failed")
        assert (len(pending), log[-1][:2]) == (2, ("exit", "a"))

    @async_test
    async def test_a_resource_ending_the_driver_joins_a_cancelled_read(self):
        driver, trigger, started = _build_driver(), Event(), Event()
        log, errors = [], []

        async def gen():
            try:
                started.set()
                await Event().wait()
                yield "never"
            except get_cancelled_exc_class():
                with CancelScope(shield=True):
                    await async_sleep(0.05)

                log.append("cleaned up")
                raise

        async def read(stream):
            try:
                async with driver.guard():
                    await anext(stream)
            except Exception as error:  # noqa: BLE001 (asserted below)
                errors.append(error)

        with fail_after(1):
            await driver.enter_async_context(failing_owner(trigger))
            await driver.enter_async_context(_Tracked(log, "b"))
            stream = gen()
            driver.push_work_callback(stream.aclose)

            async with create_task_group() as tg:
                tg.start_soon(read, stream)
                await started.wait()
                trigger.set()

            await _wait_stopped(driver)

        assert [e[:2] if isinstance(e, tuple) else e for e in log] == [
            ("enter", "b"),
            "cleaned up",
            ("exit", "b"),
        ]
        assert errors == [driver._failure]
        assert isinstance(errors[0], ExceptionGroup)
        assert errors[0].split(RuntimeError)[1] is None

    @async_test
    async def test_a_resource_ending_an_idle_driver_does_not_cancel_an_awaiting_close(
        self,
    ):
        driver, log, scopes = _build_driver(), [], []

        @asynccontextmanager
        async def scoped() -> AsyncGenerator[str, None]:
            with CancelScope() as scope:
                scopes.append(scope)
                yield "svc"

        async def close():
            await checkpoint()
            log.append("released")

        with fail_after(1):
            await driver.enter_async_context(scoped())
            driver.push_work_callback(close)
            scopes[0].cancel()
            await _wait_stopped(driver)

        assert log == ["released"]
        assert isinstance(driver._failure, PipelineError)

    @pytest.mark.parametrize(
        ("resource", "end", "late", "failure", "notes"), LATE_READS
    )
    @async_test
    async def test_a_cancelled_read_delivers_no_late_outcome(
        self, resource, end, late, failure, notes
    ):
        driver, trigger, started, outcomes = _build_driver(), Event(), Event(), []

        async def read():
            try:
                async with driver.guard():
                    item = await anext(_Late(started, late))

                outcomes.append(item)
            except Exception as error:  # noqa: BLE001 (asserted below)
                outcomes.append(error)

        with fail_after(1):
            await driver.enter_async_context(resource(trigger))

            async with create_task_group() as tg:
                tg.start_soon(read)
                await started.wait()
                await end(driver, trigger)

            await _wait_stopped(driver)

        assert isinstance(outcomes[0], failure)
        assert getattr(outcomes[0], "__notes__", []) == notes
        assert outcomes[0].__cause__ is None
        assert driver._failure in {None, outcomes[0]}

    @async_test
    async def test_a_read_ignoring_its_cancel_times_out_the_stop(self):
        driver, trigger, started, log = _build_driver(0.05), Event(), Event(), []

        async def gen():
            try:
                started.set()
                await Event().wait()
            except get_cancelled_exc_class():
                with CancelScope(shield=True):
                    await async_sleep(0.2)

            yield "late"

        async def read():
            with suppress(Exception):
                async with driver.guard():
                    await anext(gen())

        with fail_after(1):
            await driver.enter_async_context(failing_owner(trigger))
            await driver.enter_async_context(_Tracked(log, "b"))

            async with create_task_group() as tg:
                tg.start_soon(read)
                await started.wait()
                trigger.set()

            await _wait_stopped(driver)

        assert driver.cancelled_caught
        assert log[-1][:2] == ("exit", "b")

    @pytest.mark.parametrize(("build", "entry", "failure", "match"), DRIVER_ENDINGS)
    @async_test
    async def test_a_resource_ending_the_driver_fails_every_later_call(
        self, build, entry, failure, match
    ):
        driver, log = _build_driver(), []

        with fail_after(1):
            await driver.enter_async_context(_Tracked(log, "a"))

            with entry:
                await driver.enter_async_context(build())

            await _wait_stopped(driver)

            with pytest.raises(failure, match=match):
                await driver.enter_async_context(_Tracked(log, "late"))

            with pytest.raises(failure, match=match):
                driver.guard()

            with pytest.raises(failure, match=match):
                await driver.__aexit__(None, None, None)

        assert [entry[:2] for entry in log] == [("enter", "a"), ("exit", "a")]

    @async_test
    async def test_a_leaf_raising_a_base_exception_ends_the_driver(self):
        driver, log = _build_driver(), []

        async def leaf():
            raise _Halt

        with fail_after(1):
            await driver.enter_async_context(_Tracked(log, "a"))
            driver.start_soon(leaf)
            await _wait_stopped(driver)

            with pytest.raises(BaseExceptionGroup) as info:
                await driver.__aexit__(None, None, None)

        assert info.group_contains(_Halt)
        assert log[-1][:2] == ("exit", "a")

    @async_test
    async def test_a_close_stops_a_hosted_read_before_closing_its_source(self):
        """A source a hosted read is inside closes once, with no cleanup failure."""
        log, reader, stopped, reached = [], CancelScope(), Event(), Event()

        async def gen_items() -> AsyncGenerator[int]:
            try:
                yield 0
                reached.set()
                await Event().wait()
                yield 1
            finally:
                log.append("closed")

        async def read_next() -> None:
            with reader:
                await anext(branch)

            stopped.set()

        with fail_after(1):
            execution = AsyncExecution(settings=ExecutionSettings(concurrency=2))
            source = gen_items()
            execution._push_work_callback(source.aclose)
            tee = AsyncTee(source, start_soon=execution._tee_start_soon)
            branch = tee.branch()
            assert await anext(branch) == 0

            async with create_task_group() as tg:
                tg.start_soon(read_next)
                await reached.wait()
                reader.cancel()
                await stopped.wait()

            await execution.aclose()

        assert reader.cancelled_caught
        assert log == ["closed"]

    @async_test
    async def test_a_work_interrupt_still_reaches_the_resources(self):
        driver, log, started = _build_driver(), [], Event()

        async def leaf():
            try:
                started.set()
                await Event().wait()
            finally:
                log.append("leaves")

        async def interrupt():
            log.append("work")
            raise KeyboardInterrupt

        with fail_after(1):
            await driver.enter_async_context(_Tracked(log, "a"))
            driver.start_soon(leaf)
            await started.wait()
            driver.push_work_callback(interrupt)

            with pytest.raises(KeyboardInterrupt):
                await driver.__aexit__(None, None, None)

        assert log[1:3] == ["leaves", "work"]
        assert log[3][:2] == ("exit", "a")
        assert isinstance(log[3][2], KeyboardInterrupt)


class TestStartCloser:
    @async_test
    async def test_an_unstarted_driver_starts_and_its_stop_waits_for_the_close(self):
        driver, log = _build_driver(), []

        async def close():
            await checkpoint()
            log.append("closed")

        with fail_after(1):
            driver.start_closer(close)
            assert driver.is_started
            assert await driver.__aexit__(None, None, None) is False

        assert log == ["closed"]

    @pytest.mark.parametrize("register", ["push_work_callback", "push_async_callback"])
    @async_test
    async def test_a_close_started_while_stopping_runs(self, register):
        driver, log = _build_driver(), []

        async def close():
            await checkpoint()
            log.append("closed")

        async def owe():
            driver.start_closer(close)

        with fail_after(1):
            await driver.enter_async_context(_Tracked(log, "a"))
            getattr(driver, register)(owe)
            assert await driver.__aexit__(None, None, None) is False

        assert log.count("closed") == 1

    @pytest.mark.parametrize("started", [True, False], ids=["started", "unstarted"])
    @async_test
    async def test_a_stopped_driver_refuses_a_close(self, started):
        driver, log = _build_driver(), []

        async def close():
            log.append("closed")

        with fail_after(1):
            async with driver:
                if started:
                    await driver.enter_async_context(_Tracked(log, "a"))

        with pytest.raises(PipelineStateError):
            driver.start_closer(close)

        assert "closed" not in log

    @async_test
    async def test_a_close_past_its_timeout_is_cut_off_before_any_stop(self):
        driver, cut = _build_driver(0.05), Event()

        async def close():
            try:
                await Event().wait()
            except get_cancelled_exc_class():
                cut.set()
                raise

        with fail_after(1):
            driver.start_closer(close)
            await cut.wait()
            assert driver.cancelled_caught
            assert await driver.__aexit__(None, None, None) is False

    @pytest.mark.parametrize("started", [True, False], ids=["started", "unstarted"])
    @pytest.mark.parametrize(
        ("wait", "cancelled_caught"),
        [(0.01, False), (60, True)],
        ids=["finishes", "overruns"],
    )
    @async_test
    async def test_a_shielded_close_after_the_stop_gets_its_own_timeout(
        self, started, wait, cancelled_caught
    ):
        driver, log = _build_driver(0.05), []

        async def close():
            await async_sleep(wait)
            log.append("closed")

        with fail_after(1):
            if started:
                await driver.enter_async_context(_Tracked(log, "a"))

            await driver.__aexit__(None, None, None)
            await async_sleep(0.1)
            await driver.run_shielded(close)

        assert (driver.cancelled_caught, "closed" in log) == (
            cancelled_caught,
            not cancelled_caught,
        )

    @pytest.mark.parametrize("during_unwind", [False, True], ids=["before", "during"])
    @async_test
    async def test_a_started_closer_finishes_before_the_resources_exit(
        self, during_unwind
    ):
        driver, log = _build_driver(), []

        async def close():
            await async_sleep(0.05)
            log.append("closed")

        async def start_close():
            driver.start_closer(close)

        with fail_after(1):
            await driver.enter_async_context(_Tracked(log, "a"))

            if during_unwind:
                driver.push_work_callback(start_close)
            else:
                driver.start_closer(close)

            await driver.__aexit__(None, None, None)

        assert log[1:] == ["closed", ("exit", "a", None)]

    @async_test
    async def test_a_deferred_close_precedes_the_resources_exit(self) -> None:
        log: list[str] = []

        @asynccontextmanager
        async def resource() -> AsyncGenerator[str, None]:
            try:
                yield "handle"
            finally:
                log.append("resource exited")

        @tag_source
        def endless(_items=None, **_):
            try:
                yield from repeat({"n": 0})
            finally:
                sleep(0.1)
                log.append("closed")

        plan = build_definition_plan(build_sync_definition(endless))

        with fail_after(2):
            async with AsyncExecution() as execution:
                await execution.enter_async_context(resource())
                stream = await execution.arun(plan)

                with CancelScope() as scope:
                    async for _ in stream:
                        scope.cancel()

        assert log == ["closed", "resource exited"]

    @async_test
    async def test_a_cancellation_the_driver_did_not_issue_does_not_cancel_a_close(
        self,
    ):
        driver, log = _build_driver(), []
        started, release, unwinding = Event(), Event(), Event()

        async def close():
            started.set()
            await release.wait()
            await checkpoint()
            log.append("closed")

        async def mark_unwinding():
            unwinding.set()

        with fail_after(1):
            await driver.enter_async_context(_Tracked(log, "a"))
            driver.push_work_callback(mark_unwinding)
            driver.start_closer(close)
            await started.wait()
            task = driver._task
            assert task is not None

            async with create_task_group() as tg:
                tg.start_soon(driver.__aexit__, None, None, None)
                await unwinding.wait()
                task.cancel()
                await checkpoint()
                release.set()
                await _wait_stopped(driver)

        assert "closed" in log

    @async_test
    async def test_a_resource_ending_the_driver_does_not_cancel_an_owed_close(self):
        driver, log, scopes = _build_driver(), [], []
        started, release = Event(), Event()

        @asynccontextmanager
        async def scoped() -> AsyncGenerator[str, None]:
            with CancelScope() as scope:
                scopes.append(scope)
                yield "svc"

        async def close():
            started.set()
            await release.wait()
            await checkpoint()
            log.append("closed")

        with fail_after(1):
            await driver.enter_async_context(scoped())
            driver.start_closer(close)
            await started.wait()
            scopes[0].cancel()

            while driver._exc_info is None:
                await checkpoint()

            release.set()
            await _wait_stopped(driver)

        assert log == ["closed"]
        assert not driver.cancelled_caught
        assert isinstance(driver._failure, PipelineError)


class _Scoped(_Tracked):
    """Holds its own cancel scope, and awaits a cleanup before it exits."""

    shield = False

    async def __aenter__(self) -> str:
        self.scope = CancelScope(shield=self.shield)
        self.scope.__enter__()
        return await super().__aenter__()

    async def __aexit__(self, kind, error, traceback) -> bool:
        await async_sleep(0)
        suppressed = await super().__aexit__(kind, error, traceback)
        self.scope.__exit__(kind, error, traceback)
        return suppressed


class _Shielded(_Scoped):
    """Holds a scope that shields it from the cancellation of its entry."""

    shield = True


class TestEntry:
    @pytest.mark.parametrize(
        ("base", "error"),
        [(_Tracked, None), (_Scoped, None), (_Shielded, PipelineError)],
        ids=["plain", "scoped", "shielded"],
    )
    @pytest.mark.parametrize("suppress", [False, True], ids=["raises", "suppresses"])
    @async_test
    async def test_an_entry_cancelled_as_it_completes_exits_its_resource(
        self, suppress, base, error
    ):
        expected = get_cancelled_exc_class() if error is None else error
        log = []

        class Racing(base):
            async def __aenter__(self) -> str:
                entry.cancel()
                return await super().__aenter__()

        entry = _Entry(
            Racing(log, "a", suppress=suppress), unwind_scope=UnwindScope(math.inf)
        )

        with fail_after(1), pytest.raises(PipelineError, match="cancelled"):
            async with entry:
                log.append("published")

        assert isinstance(entry.outcome, FailedAcquisition)
        assert [row[:2] for row in log] == [("enter", "a"), ("exit", "a")]
        assert isinstance(log[-1][2], expected)

    @async_test
    async def test_a_cancelled_entry_past_its_cleanup_deadline_exits_its_scope(self):
        class Slow(_Shielded):
            async def __aenter__(self) -> str:
                entry.cancel()
                return await super().__aenter__()

            async def __aexit__(self, kind, error, *_) -> bool:
                self.scope.__exit__(None, None, None)
                await async_sleep(1)
                return False

        entry = _Entry(Slow([], "a"), unwind_scope=UnwindScope(0.01))

        with (
            fail_after(1),
            CancelScope(),
            pytest.raises(PipelineError, match="cancelled"),
        ):
            async with entry:
                pass

        assert isinstance(entry.outcome, FailedAcquisition)


class TestLeafHost:
    @async_test
    async def test_a_stopped_host_refuses_a_new_leaf(self):
        host, ran = _LeafHost(), []

        async def leaf():
            ran.append(True)

        with fail_after(1):
            async with create_task_group() as tg:
                await tg.start(host.run)
                await host.stop()

        with pytest.raises(PipelineStateError):
            host.start_soon(leaf, copy_context())

        assert ran == []
