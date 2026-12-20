# vim: sw=4:ts=4:expandtab
"""Provides public tests that a run raises every failure it hits, none replaced."""

from __future__ import annotations

import asyncio
import os
import re
from concurrent.futures.process import BrokenProcessPool
from itertools import product
from math import inf
from typing import TYPE_CHECKING

import pytest

from riko.bado._backend import CancelScope, async_sleep, get_cancelled_exc_class
from riko.bado.itertools import alist
from riko.base._exceptions import CancelledCallError
from riko.base._paths import get_path
from riko.definitions._resource_definition import Resource
from riko.runtime._pipeline import Pipeline
from tests import async_test

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Generator, Iterator
    from pathlib import Path

    from riko.types._streams import Item


type Record = dict[str, int]


class InjectedError(Exception):
    """A failure the test injects, named for the step that raises it."""


_FEED = str(get_path("feed.xml"))
_FIRED: list[str] = []
_RAISED = (InjectedError, ExceptionGroup)
_INJECTED_NOTE = re.compile(r"InjectedError\('([\w-]+)'\)")
_SRC: list[Record] = [{"x": 0}, {"x": 1}, {"x": 2}]
_EXECUTIONS = {
    "inline": {"executor": "inline"},
    "thread": {"executor": "thread", "concurrency": 2},
    "thread-unordered": {"executor": "thread", "concurrency": 2, "ordered": False},
    "process": {"executor": "process", "concurrency": 2},
}
_DEFAULT_EXECUTIONS = {
    "default": {},
    "one": {"concurrency": 1},
    "thread-default": {"executor": "thread"},
}
_ALL_EXECUTIONS = _EXECUTIONS | _DEFAULT_EXECUTIONS


def _gen_seed(
    *, fail_read: bool = False, fail_close: bool = False, cancel_read: bool = False
) -> Generator[Record]:
    try:
        for item in _SRC:
            if fail_read and item["x"] == 1:
                raise InjectedError("seed")

            if cancel_read and item["x"] == 1:
                raise get_cancelled_exc_class()

            yield item
    except GeneratorExit:
        if fail_close:
            _FIRED.append("seed-close")
            raise InjectedError("seed-close") from None

        raise


def _keep(item: Item, **_: object) -> Item:
    return item


def _fail_once(item: Record, **_: object) -> Record:
    if item["x"] == 1:
        raise InjectedError("map")

    return item


def _fail_twice(item: Record, **_: object) -> Record:
    if item["x"]:
        raise InjectedError("map")

    return item


async def _cancel_once(item: Record, **_: object) -> Record:
    if item["x"] == 1:
        raise get_cancelled_exc_class()

    return item


async def _stall(item: Record, **_: object) -> Record:
    await async_sleep(inf)
    return item


async def _read_under_timeout(stream: AsyncIterator[Record]) -> None:
    async with asyncio.timeout(0.05):
        await alist(stream)


async def _read_until_cancelled(stream: AsyncIterator[Record]) -> None:
    task = asyncio.create_task(alist(stream))
    await async_sleep(0.05)
    task.cancel()
    await task


def _die(item: Record, **_: object) -> Record:
    if item["x"] == 1:
        os._exit(1)

    return item


def _fail_open() -> int:
    raise InjectedError("open")


def _open() -> int:
    return 7


def _fail_cleanup(_value: int) -> None:
    _FIRED.append("cleanup")
    raise InjectedError("cleanup")


def _fail_second_cleanup(_value: int) -> None:
    _FIRED.append("second-cleanup")
    raise InjectedError("second-cleanup")


def _build_pipeline(
    execution: str, fn=_keep, *, factory=None, cleanup=None, branches=None
) -> Pipeline:
    if branches is not None:
        teed = zip(Pipeline().split(len(branches)), branches, strict=True)
        mapped = Pipeline.union(*(branch.map(func) for branch, func in teed))
    elif factory is None:
        mapped = Pipeline().map(fn)
    else:
        cleanups = cleanup if isinstance(cleanup, tuple) else (cleanup or False,)
        names = [f"db{index}" for index in range(len(cleanups))]
        mapped = Pipeline().map(fn, resources=names)

        for name, each in zip(names, cleanups, strict=True):
            resource = Resource.from_factory(factory, cleanup=each)
            mapped = mapped.with_resource(name, resource)

    return mapped.with_execution(**_ALL_EXECUTIONS[execution])


def _build_union(
    execution: str, missing: Path, *, failing_first: bool, cleanup: bool
) -> Pipeline:
    """Builds a union of a fetch of ``missing`` and a fetch of a real feed."""
    urls = [missing.as_uri(), _FEED] if failing_first else [_FEED, missing.as_uri()]
    fetches = (Pipeline.from_module("fetch", conf={"url": url}) for url in urls)
    merged = Pipeline.union(*fetches)

    if cleanup:
        resource = Resource.from_factory(_open, cleanup=_fail_cleanup)
        merged = merged.map(_keep, resources=["db"]).with_resource("db", resource)

    return merged.with_execution(**_EXECUTIONS[execution])


def _gen_reachable_names(error: BaseException) -> Iterator[str]:
    """Names each injected failure ``error`` raises, notes, groups, or chains."""
    seen: set[int] = set()
    pending: list[BaseException | None] = [error]

    while pending:
        current = pending.pop()

        if current is not None and id(current) not in seen:
            seen.add(id(current))

            if isinstance(current, InjectedError):
                yield current.args[0]

            for note in getattr(current, "__notes__", ()):
                yield from _INJECTED_NOTE.findall(note)

            if isinstance(current, BaseExceptionGroup):
                pending.extend(current.exceptions)

            pending.extend((current.__cause__, current.__context__))


def _gen_raised(error: BaseException) -> Iterator[BaseException]:
    if isinstance(error, BaseExceptionGroup):
        for member in error.exceptions:
            yield from _gen_raised(member)
    else:
        yield error


def _is_held_by_context(error: BaseException) -> bool:
    """Whether ``error``'s context is a group that holds ``error`` itself."""
    context = error.__context__
    return isinstance(context, BaseExceptionGroup) and error in context.exceptions


def _check_raised(
    error: BaseException,
    *required: str,
    kinds: tuple[type[BaseException], ...] = (InjectedError,),
) -> None:
    """
    Checks ``error`` raises only ``kinds`` and loses no failure that fired.

    A raised failure never has the group that held it as its context.
    """
    raised = list(_gen_raised(error))
    assert all(isinstance(each, kinds) for each in raised), error
    assert not any(_is_held_by_context(each) for each in raised), error
    assert {*required, *_FIRED} <= set(_gen_reachable_names(error)), error


def _check_closed_early(error: BaseException | None, *required: str) -> None:
    """Checks a run closed early raised its failures, or had none fire."""
    if error is None:
        assert not required
        assert not _FIRED
    else:
        _check_raised(error, *required)


# A failing run's steps (its seed, mapped call, tee branch, resource open, or resource
# cleanup), alone and with a second failing step or resource cleanup, read to the end.
# Only the first failure in output order is required: concurrent runs discard work they
# did ahead.
_DRAINED = {
    "seed": ({}, {"fail_read": True}, ("seed",)),
    "map": ({"fn": _fail_once}, {}, ("map",)),
    "map-twice": ({"fn": _fail_twice}, {}, ("map",)),
    "map-seed-close": ({"fn": _fail_once}, {"fail_close": True}, ("map",)),
    "branch": ({"branches": (_fail_once, _keep)}, {}, ("map",)),
    "branch-seed": ({"branches": (_keep, _keep)}, {"fail_read": True}, ("seed",)),
    "branch-twice": ({"branches": (_fail_once, _fail_once)}, {}, ("map",)),
    "branch-seed-close": (
        {"branches": (_fail_once, _keep)},
        {"fail_close": True},
        ("map",),
    ),
    "open": ({"factory": _fail_open}, {}, ("open",)),
    "cleanup": ({"factory": _open, "cleanup": _fail_cleanup}, {}, ("cleanup",)),
    "map-cleanup": (
        {"fn": _fail_once, "factory": _open, "cleanup": _fail_cleanup},
        {},
        ("map", "cleanup"),
    ),
    "two-cleanups": (
        {"factory": _open, "cleanup": (_fail_cleanup, _fail_second_cleanup)},
        {},
        ("cleanup", "second-cleanup"),
    ),
    "map-two-cleanups": (
        {
            "fn": _fail_once,
            "factory": _open,
            "cleanup": (_fail_cleanup, _fail_second_cleanup),
        },
        {},
        ("map", "cleanup", "second-cleanup"),
    ),
    "seed-cleanup": (
        {"factory": _open, "cleanup": _fail_cleanup},
        {"fail_read": True},
        ("seed", "cleanup"),
    ),
}

# A run closed after its first item whose seed close, resource cleanup, or both fail.
_CLOSED_EARLY = {
    "seed-close": ({}, {"fail_close": True}, ()),
    "branch-seed-close": ({"branches": (_keep, _keep)}, {"fail_close": True}, ()),
    "cleanup": ({"factory": _open, "cleanup": _fail_cleanup}, {}, ("cleanup",)),
    "cleanup-seed-close": (
        {"factory": _open, "cleanup": _fail_cleanup},
        {"fail_close": True},
        ("cleanup",),
    ),
}


def _gen_params(cases: dict, *, sync: bool) -> Iterator[object]:
    for (case_id, (build, seed, required)), execution in product(
        cases.items(), _EXECUTIONS
    ):
        process = execution == "process"

        if not process or (sync and "factory" not in build):
            marks = [pytest.mark.slow] if process else []
            case = (execution, build, seed, required)
            yield pytest.param(*case, id=f"{case_id}-{execution}", marks=marks)


# A run whose worker process dies, alone and with a seed whose close fails.
DEAD_WORKERS = [
    pytest.param({}, id="alone"),
    pytest.param({"fail_close": True}, id="seed-close"),
]

# A run whose mapped call cancels itself, alone and with a seed whose close fails, and
# a run whose seed cancels itself while one item at a time is read.
CANCELLED_CALLS = [
    *(
        pytest.param(execution, _cancel_once, seed, id=f"{case_id}-{execution}")
        for case_id, seed in (("alone", {}), ("seed-close", {"fail_close": True}))
        for execution in _ALL_EXECUTIONS
        if execution != "process"
    ),
    *(
        pytest.param(execution, _keep, {"cancel_read": True}, id=f"seed-{execution}")
        for execution in ("inline", "one")
    ),
]

# A run whose async seed cancels itself, read inline, by its own task, or split.
SELF_CANCELLED_SEEDS = [
    pytest.param("one", None, id="one"),
    pytest.param("thread", None, id="two-ordered"),
    pytest.param("thread-unordered", None, id="two-unordered"),
    pytest.param("thread", (_keep, _keep), id="two-split"),
]

# A run its caller cancels whose resource cleanup or seed close fails.
CANCELLED_RUNS = [
    pytest.param(execution, build, seed, id=f"{case_id}-{execution}")
    for case_id, build, seed in (
        ("cleanup", {"factory": _open, "cleanup": _fail_cleanup}, {}),
        ("seed-close", {}, {"fail_close": True}),
    )
    for execution in _EXECUTIONS
    if execution != "process"
]

# A run its caller ends with an asyncio timeout or task cancel while its call waits.
NATIVELY_CANCELLED_RUNS = [
    pytest.param(execution, read, kind, id=f"{case_id}-{execution}")
    for case_id, read, kind in (
        ("timeout", _read_under_timeout, TimeoutError),
        ("cancel", _read_until_cancelled, asyncio.CancelledError),
    )
    for execution in ("default", "one", "inline", "thread")
]

# A union of independent sources whose first or last source fails to open, alone and
# with a failing resource cleanup.
UNION_FAILURES = [
    pytest.param(execution, first, cleanup, id=f"{order}{suffix}-{execution}")
    for execution in _EXECUTIONS
    for first, order in ((True, "first"), (False, "last"))
    for cleanup, suffix in ((False, ""), (True, "-cleanup"))
    if not (cleanup and execution == "process")
]
ASYNC_UNION_FAILURES = [
    param for param in UNION_FAILURES if param.values[0] != "process"
]

DRAINED_FAILURES = list(_gen_params(_DRAINED, sync=True))
CLOSED_EARLY_FAILURES = list(_gen_params(_CLOSED_EARLY, sync=True))
ASYNC_DRAINED_FAILURES = list(_gen_params(_DRAINED, sync=False))
ASYNC_CLOSED_EARLY_FAILURES = list(_gen_params(_CLOSED_EARLY, sync=False))


@pytest.fixture(autouse=True)
def fired():
    _FIRED.clear()
    yield _FIRED
    _FIRED.clear()


class TestFailurePropagation:
    """A failing run raises each failure that fired, none replaced or lost."""

    @pytest.mark.parametrize(
        ("execution", "build", "seed", "required"), CLOSED_EARLY_FAILURES
    )
    def test_a_run_closed_early_raises_every_failure(
        self, execution, build, seed, required
    ):
        pipeline = _build_pipeline(execution, **build)
        error: BaseException | None = None

        try:
            with pipeline.open(_gen_seed(**seed)) as stream:
                next(stream)
        except BaseException as caught:  # noqa: BLE001 (checked below)
            error = caught

        _check_closed_early(error, *required)

    @pytest.mark.parametrize(
        ("execution", "build", "seed", "required"), DRAINED_FAILURES
    )
    def test_a_drained_run_raises_every_failure(self, execution, build, seed, required):
        pipeline = _build_pipeline(execution, **build)

        with pytest.raises(_RAISED) as caught:
            list(pipeline(_gen_seed(**seed)))

        _check_raised(caught.value, *required)

    @pytest.mark.slow
    @pytest.mark.timeout(5)
    @pytest.mark.parametrize("seed", DEAD_WORKERS)
    def test_a_dead_worker_process_fails_the_run(self, seed):
        pipeline = _build_pipeline("process", _die)

        with pytest.raises(BrokenProcessPool) as caught:
            list(pipeline(_gen_seed(**seed)))

        _check_raised(caught.value, kinds=(BrokenProcessPool,))

    @pytest.mark.parametrize(("execution", "failing_first", "cleanup"), UNION_FAILURES)
    def test_a_union_raises_its_failing_source(
        self, tmp_path, execution, failing_first, cleanup
    ):
        kwargs = {"failing_first": failing_first, "cleanup": cleanup}
        pipeline = _build_union(execution, tmp_path / "missing.xml", **kwargs)

        with pytest.raises(OSError, match="No such file") as caught:
            list(pipeline)

        _check_raised(caught.value, kinds=(OSError,))


class TestAsyncFailurePropagation:
    """An async run raises each failure that fired, none replaced or lost."""

    @pytest.mark.parametrize(
        ("execution", "build", "seed", "required"), ASYNC_CLOSED_EARLY_FAILURES
    )
    @async_test
    async def test_a_run_closed_early_raises_every_failure(
        self, execution, build, seed, required
    ):
        pipeline = _build_pipeline(execution, **build)
        error: BaseException | None = None

        try:
            async with pipeline.open(_gen_seed(**seed)) as stream:
                await anext(stream)
        except BaseException as caught:  # noqa: BLE001 (checked below)
            error = caught

        _check_closed_early(error, *required)

    @pytest.mark.parametrize(("execution", "build", "seed"), CANCELLED_RUNS)
    @async_test
    async def test_a_cancelled_run_ends_as_its_cancellation(
        self, caplog, execution, build, seed
    ):
        """A resource cleanup failure is logged, as cancellation stays the outcome."""
        pipeline = _build_pipeline(execution, **build)
        error: BaseException | None = None

        try:
            with CancelScope() as scope:
                async with pipeline.open(_gen_seed(**seed)) as stream:
                    await anext(stream)
                    scope.cancel()
                    await async_sleep(inf)
        except BaseException as caught:  # noqa: BLE001 (checked below)
            error = caught

        logged = {name for name in _FIRED if name == "cleanup"}
        raised = set(_FIRED) - logged
        reachable = set() if error is None else set(_gen_reachable_names(error))
        assert raised == reachable, error
        assert all(f"InjectedError('{name}')" in caplog.text for name in logged)

    @pytest.mark.parametrize(("execution", "read", "kind"), NATIVELY_CANCELLED_RUNS)
    @async_test
    async def test_a_native_cancellation_reaches_the_caller(
        self, execution, read, kind
    ):
        pipeline = _build_pipeline(execution, _stall)

        with pytest.raises(kind):
            await read(pipeline(_gen_seed()))

    @async_test
    async def test_an_unordered_run_raises_an_item_error_from_a_scoped_seed(self):
        async def gen_scoped_seed() -> AsyncIterator[Item]:
            with CancelScope():
                for x in range(4):
                    yield {"x": x}

        async def fail(item: Item) -> Item:
            await async_sleep(0)

            if item == {"x": 1}:
                raise KeyError("boom")

            return item

        pipeline = Pipeline().map(fail).with_execution(concurrency=2, ordered=False)

        with pytest.raises(KeyError) as caught:
            await alist(pipeline(gen_scoped_seed()))

        assert getattr(caught.value, "__notes__", []) == []

    @pytest.mark.parametrize(
        ("execution", "build", "seed", "required"), ASYNC_DRAINED_FAILURES
    )
    @async_test
    async def test_a_drained_run_raises_every_failure(
        self, execution, build, seed, required
    ):
        pipeline = _build_pipeline(execution, **build)

        with pytest.raises(_RAISED) as caught:
            await alist(pipeline(_gen_seed(**seed)))

        _check_raised(caught.value, *required)

    @pytest.mark.parametrize(("execution", "fn", "seed"), CANCELLED_CALLS)
    @async_test
    async def test_a_call_cancelled_from_within_fails_the_run(
        self, execution, fn, seed
    ):
        pipeline = _build_pipeline(execution, fn)

        with pytest.raises(CancelledCallError) as caught:
            await alist(pipeline(_gen_seed(**seed)))

        _check_raised(caught.value, kinds=(CancelledCallError,))

    @pytest.mark.parametrize(("execution", "branches"), SELF_CANCELLED_SEEDS)
    @async_test
    async def test_a_seed_cancelled_from_within_fails_the_run(
        self, execution, branches
    ):
        async def gen_cancelling_seed() -> AsyncIterator[Record]:
            for item in _SRC:
                if item["x"] == 1:  # reuse-ok: _cancel_once
                    raise get_cancelled_exc_class()

                yield item

        pipeline = _build_pipeline(execution, branches=branches)

        with pytest.raises(CancelledCallError) as caught:
            await alist(pipeline(gen_cancelling_seed()))

        _check_raised(caught.value, kinds=(CancelledCallError,))

    @pytest.mark.parametrize(
        ("execution", "failing_first", "cleanup"), ASYNC_UNION_FAILURES
    )
    @async_test
    async def test_a_union_raises_its_failing_source(
        self, tmp_path, execution, failing_first, cleanup
    ):
        kwargs = {"failing_first": failing_first, "cleanup": cleanup}
        pipeline = _build_union(execution, tmp_path / "missing.xml", **kwargs)

        with pytest.raises(OSError, match="No such file") as caught:
            await alist(pipeline)

        _check_raised(caught.value, kinds=(OSError,))
