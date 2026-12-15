# vim: sw=4:ts=4:expandtab
"""Provides internal tests for merging several streams into one fan-in."""

from __future__ import annotations

import gc
import warnings
from contextlib import nullcontext
from operator import methodcaller
from typing import Self

import pytest

from riko.bado._async_tee import AsyncTee
from riko.bado._backend import (
    CancelScope,
    Event,
    async_sleep,
    create_task_group,
    fail_after,
    get_cancelled_exc_class,
)
from riko.bado._fan_in import FanInBranch, build_fan_in
from riko.bado.itertools import alist
from riko.base._exceptions import CancelledCallError
from tests import async_test
from tests._streams import AwaitingCleanupIterator, aclose_each, refuse_start


class _FanInSource:
    """A source that yields one item, then ends or waits forever, and records use."""

    def __init__(
        self,
        *,
        ends: bool = False,
        error: Exception | None = None,
        close_error: Exception | None = None,
    ) -> None:
        self.ends, self.error, self.close_error = ends, error, close_error
        self.started = self.closed = self._sent = False

    def __aiter__(self) -> Self:
        return self

    async def __anext__(self) -> int:
        self.started = True

        if self.error is not None:
            raise self.error

        if self._sent and self.ends:
            raise StopAsyncIteration

        if self._sent:
            await Event().wait()

        self._sent = True
        return 0

    async def aclose(self) -> None:
        self.closed = True

        if self.close_error is not None:
            raise self.close_error


class _GatedSource:
    """Yields ``items``, holding each read after the first until ``gate`` is set."""

    def __init__(self, items: list[int]) -> None:
        self.items, self.log = iter(items), list[str]()
        self.reached, self.gate = Event(), Event()

    def __aiter__(self) -> Self:
        return self

    async def __anext__(self) -> int:
        if self.log:
            self.reached.set()

            try:
                await self.gate.wait()
            except get_cancelled_exc_class():
                self.log.append("cancelled")
                raise

        self.log.append("read")

        if (item := next(self.items, None)) is None:
            raise StopAsyncIteration

        return item

    async def aclose(self) -> None:
        self.log.append("close")


async def _no_read(_: list[FanInBranch[int]]) -> None:
    pass


async def _drain_then_close(branch: FanInBranch[int]) -> None:
    assert await alist(branch) == [0]
    await branch.aclose()


# Each first read: the fan-in's limit, whether its sources end, the read, and the
# branches it leaves open.
FAN_IN_READS = [
    pytest.param(2, False, _no_read, set(), id="closed-before-any-read"),
    pytest.param(2, False, lambda b: anext(b[0]), {0, 1}, id="up-to-the-limit"),
    pytest.param(1, False, lambda b: anext(b[2]), {0, 2}, id="out-of-order"),
    pytest.param(1, True, lambda b: alist(b[0]), {0, 1}, id="finished-admits"),
]
# Each end of an open, speculatively read branch: its source and what the end raises.
FAN_IN_FAILURES = [
    pytest.param(
        {"error": ValueError("read failed")},
        anext,
        pytest.raises(ValueError, match="read failed"),
        id="read-failure-on-read",
    ),
    pytest.param(
        {"error": ValueError("read failed")},
        methodcaller("aclose"),
        nullcontext(),
        id="read-failure-on-close",
    ),
    pytest.param(
        {"close_error": OSError("close failed")},
        methodcaller("aclose"),
        pytest.raises(OSError, match="close failed"),
        id="close-failure-on-close",
    ),
    pytest.param(
        {"ends": True, "close_error": OSError("close failed")},
        _drain_then_close,
        pytest.raises(OSError, match="close failed"),
        id="close-failure-after-the-last-read",
    ),
]


class TestFanIn:
    """Test ``build_fan_in`` branches reading their sources ahead."""

    @pytest.mark.parametrize(("limit", "ends", "read", "opened"), FAN_IN_READS)
    @async_test
    async def test_a_first_read_opens_branches_in_port_order(
        self, limit, ends, read, opened
    ):
        sources = [_FanInSource(ends=ends) for _ in range(3)]

        async with create_task_group() as tg:
            branches = build_fan_in(*sources, start_soon=tg.start_soon, limit=limit)

            with fail_after(1):
                await read(branches)
                await aclose_each(*branches)
                assert [await alist(branch) for branch in branches] == [[], [], []]

        assert {port for port, source in enumerate(sources) if source.started} == opened
        assert all(source.closed for source in sources)

    @pytest.mark.parametrize(("kwargs", "end", "raises"), FAN_IN_FAILURES)
    @async_test
    async def test_a_held_failure_raises_only_where_it_belongs(
        self, kwargs, end, raises
    ):
        sources = [_FanInSource(), _FanInSource(**kwargs)]

        async with create_task_group() as tg:
            first, second = build_fan_in(*sources, start_soon=tg.start_soon, limit=2)

            with fail_after(1):
                assert await anext(first) == 0

                if "error" in kwargs:
                    await second._task.done.wait()

                with raises:
                    await end(second)

                await first.aclose()

    @async_test
    async def test_a_cancelled_host_fails_the_next_read_and_opens_no_other_branch(self):
        sources, host = [_FanInSource(), _FanInSource()], create_task_group()
        first, _ = build_fan_in(*sources, start_soon=host.start_soon, limit=1)

        with fail_after(1):
            async with host:
                assert await anext(first) == 0
                host.cancel_scope.cancel()

            with pytest.raises(CancelledCallError):
                await anext(first)

        assert (sources[0].closed, sources[1].started) == (True, False)

    @async_test
    async def test_closing_an_opened_branch_lets_its_source_finish_its_cleanup(self):
        released: list[bool] = []

        with fail_after(1):
            async with create_task_group() as tg:
                source = AwaitingCleanupIterator(released)
                (branch,) = build_fan_in(source, start_soon=tg.start_soon, limit=1)
                await anext(branch)
                await branch.aclose()

        assert released == [True]

    @async_test
    async def test_two_tasks_closing_an_unread_branch_close_its_source_once(self):
        log: list[str] = []

        class _LoggedClose(AwaitingCleanupIterator):
            async def aclose(self) -> None:
                log.append("enter")
                await async_sleep(0.01)
                log.append("exit")

        with fail_after(1):
            async with create_task_group() as tg:
                (branch,) = build_fan_in(_LoggedClose([]), start_soon=tg.start_soon)

                async with create_task_group() as closers:
                    closers.start_soon(branch.aclose)
                    closers.start_soon(branch.aclose)

        assert log == ["enter", "exit"]

    @async_test
    async def test_a_cancelled_close_of_an_unopened_branch_is_not_retried(self):
        log: list[str] = []

        class _LoggedClose(AwaitingCleanupIterator):
            async def aclose(self) -> None:
                log.append("enter")
                await super().aclose()

        sources = [_FanInSource(), _LoggedClose([])]

        with fail_after(1):
            async with create_task_group() as tg:
                first, second = build_fan_in(
                    *sources, start_soon=tg.start_soon, limit=1
                )

                with CancelScope() as scope:
                    scope.cancel()
                    await second.aclose()

                await second.aclose()
                await first.aclose()

        assert (log, sources[1].released) == (["enter"], [])

    @async_test
    async def test_an_unread_fan_in_dropped_unclosed_warns_nothing(self):
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")

            async with create_task_group() as tg:
                start_soon = tg.start_soon
                branches = build_fan_in(_FanInSource(), start_soon=start_soon, limit=1)

                del branches
                gc.collect()

        assert not [w for w in caught if issubclass(w.category, ResourceWarning)]

    @async_test
    async def test_a_failing_host_leaves_nothing_open(self):
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            source = _FanInSource()
            (branch,) = build_fan_in(source, start_soon=refuse_start, limit=1)

            with pytest.raises(RuntimeError, match="the host has ended"):
                await anext(branch)

            del branch
            gc.collect()

        assert not [w for w in caught if issubclass(w.category, ResourceWarning)]

    @async_test
    async def test_closing_a_branch_mid_read_leaves_a_sibling_split_branch_whole(self):
        source = _GatedSource([0, 1, 2])

        with fail_after(1):
            async with create_task_group() as tg:
                tee = AsyncTee(source, start_soon=tg.start_soon)
                first, sibling = tee.branch(), tee.branch()
                (branch,) = build_fan_in(first, start_soon=tg.start_soon, limit=1)
                assert await anext(branch) == 0
                await source.reached.wait()
                assert source.log == ["read"]
                await branch.aclose()
                assert source.log.count("read") == 1
                source.gate.set()
                assert await alist(sibling) == [0, 1, 2]
