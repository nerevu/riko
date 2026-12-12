# vim: sw=4:ts=4:expandtab
"""Provides public tests for a called ``Pipeline`` run as a single-use stream."""

from __future__ import annotations

import asyncio
import gc
import warnings
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext, suppress
from functools import partial, reduce
from math import inf
from operator import methodcaller
from threading import Event as ThreadEvent
from typing import TYPE_CHECKING

import pytest

from conftest import QUIET_LEAKS
from riko.bado._backend import (
    CancelScope,
    Event,
    async_sleep,
    checkpoint,
    create_task_group,
    fail_after,
    get_cancelled_exc_class,
)
from riko.base._exceptions import PipelineStateError
from riko.definitions._resource_definition import Resource
from riko.ext import processor
from riko.runtime._pipeline import Pipeline
from tests import X_ROWS, async_test, first_in_open, get_values, skipif_sync, tag_db
from tests._execution import (
    RELAY_DEFINITION,
    AsyncCloseAsyncIterator,
    ClosingAsyncIterator,
    build_async_definition,
    build_sync_definition,
    failing_owner,
    gen_closing_seed,
    registered_modules,
    tag_source,
)
from tests._lifecycle import CONTENT_ROWS, HASH, HASH_UNORDERED, ITEMS, RERUNNABLE, SRC
from tests._streams import AsyncPullLog, PullLog

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable, Generator, Iterator

    from riko.types._streams import InputLike, Item, Items

type _Read = Callable[[AsyncIterator[Item]], Awaitable[object]]

_STOP_CHECKPOINTS = 6
_SIBLING = Pipeline.from_module("sibling").with_execution(concurrency=2, ordered=False)
_CLEANUP_FAILED = pytest.raises(RuntimeError, match="cleanup failed")
_CLEANUP_NOTE = "also failed: RuntimeError('cleanup failed')"


def _swallow_read_errors() -> Generator[int]:
    """Yields a resource that swallows a run's failed read."""
    with suppress(ValueError):
        yield 7


def _fail_read(_item: Item, db: int) -> Item:
    raise ValueError(f"read failed with {db}")


SWALLOWING = (
    Pipeline()
    .map(_fail_read, resources=["db"])
    .with_resource("db", _swallow_read_errors)
)


def _gen_failing_cleanup() -> Generator[Item]:
    """Yields ``SRC``, then fails while closing."""
    try:
        yield from SRC
    finally:
        raise RuntimeError("cleanup failed")


def _fail_cleanup(_value: object) -> None:
    raise RuntimeError("cleanup failed")


async def _afail_in_open(
    pipeline: Pipeline, seed: InputLike, read: _Read = anext
) -> None:
    async with pipeline.open(seed) as stream:
        assert await read(stream)
        raise ValueError("body")


ABANDONED_ASYNC_RUNS = [
    pytest.param(HASH, id="ordered"),
    pytest.param(HASH_UNORDERED, id="unordered"),
]


class _GatedCalls:
    """Counts the calls of an unordered map, holding the one for ``item`` forever."""

    def __init__(self, item: object) -> None:
        self.started, self.running, self.held, self._item = 0, 0, Event(), item

    async def call(self, item: object) -> object:
        self.started += 1
        self.running += 1

        try:
            if item == self._item:
                self.held.set()
                await async_sleep(inf)
        finally:
            self.running -= 1

        return item


def _map_unordered(*calls: _GatedCalls) -> Pipeline[object]:
    mapped = reduce(
        lambda pipeline, gated: pipeline.map(gated.call), calls, Pipeline[object]()
    )
    return mapped.with_execution(concurrency=2, ordered=False)


HELD_FAILURE_ENDS = [
    pytest.param(anext, pytest.raises(ValueError, match="call failed"), id="next-read"),
    pytest.param(methodcaller("aclose"), nullcontext(), id="close"),
]


@pytest.fixture
def read_until_failed():
    """Registers ``sibling``: two rows for the first item, then the other call fails."""
    events: list[Event] = []

    async def call(item: Item, *args, **kwargs) -> Iterator[Item]:
        if item == X_ROWS[0]:
            return iter([item, item])

        try:
            await events[0].wait()
            raise ValueError("call failed")
        finally:
            events[1].set()

    async def read(stream: AsyncIterator[Item]) -> Item:
        events[:] = gate, failed = Event(), Event()
        row = await anext(stream)
        gate.set()
        await failed.wait()

        for _ in range(_STOP_CHECKPOINTS):
            await checkpoint()

        return row

    wrapped = processor(is_async=True, emit=True)(call)

    with registered_modules(build_async_definition(wrapped, name="sibling")):
        yield read


def _is_unclosed_run_warning(warning: warnings.WarningMessage) -> bool:
    return "unclosed pipeline run" in str(warning.message)


def _start_and_drop(pipeline: Pipeline) -> None:
    stream = pipeline(SRC)
    next(stream)


def _fail_in_open(pipeline: Pipeline, seed: Items) -> None:
    with pipeline.open(seed) as stream:
        assert next(stream)
        raise ValueError("body")


FAILING_CLEANUPS = [
    pytest.param(
        Pipeline()
        .map(tag_db, resources=["db"])
        .with_resource("db", Resource.from_factory(lambda: 7, cleanup=_fail_cleanup)),
        lambda: SRC,
        id="resource",
    ),
    pytest.param(Pipeline(), _gen_failing_cleanup, id="source"),
]

FINISHES = [
    pytest.param(list, id="finished"),
    pytest.param(methodcaller("close"), id="closed"),
]


def _build_value_factory(log: list[str]) -> Resource[str]:
    async def factory():
        return "other"

    async def cleanup(value):
        await async_sleep(0)
        log.append(f"cleaned up {value}")

    return Resource.from_factory(factory, cleanup=cleanup)


def _build_lifecycle(log: list[str]) -> Callable[[], AsyncIterator[str]]:
    async def gen_other():
        try:
            yield "other"
        finally:
            await async_sleep(0)
            log.append("cleaned up other")

    return gen_other


ACQUIRED_RESOURCES = [
    pytest.param(_build_value_factory, id="value-factory"),
    pytest.param(_build_lifecycle, id="lifecycle"),
]


def _build_swallowing_pipeline(suppress: bool) -> Pipeline[dict[str, object]]:
    """Builds a pipeline whose resource's lifecycle may swallow a ``ValueError``."""

    @contextmanager
    def lifecycle() -> Generator[str]:
        try:
            yield "conn"
        except ValueError:
            if not suppress:
                raise

    def use(item: Item, db: object = None) -> dict[str, object]:
        return {**item, "db": db}

    pipeline = Pipeline().map(use, resources=["db"])
    return pipeline.with_resource("db", Resource.from_factory(lifecycle))


class TestPipelineStream:
    """A called pipeline is a single-use stream, iterated in one mode only."""

    @pytest.mark.parametrize("suppress", [True, False], ids=["suppress", "propagate"])
    def test_a_lifecycle_decides_whether_the_open_blocks_error_escapes(self, suppress):
        pipeline = _build_swallowing_pipeline(suppress)
        raised = pytest.raises(ValueError, match="boom")

        with raised if not suppress else nullcontext(), pipeline.open(SRC) as stream:
            next(stream)
            raise ValueError("boom")

    @pytest.mark.parametrize("finish", FINISHES)
    def test_a_finished_or_closed_stream_yields_nothing_more(self, finish):
        stream = Pipeline()(SRC)
        assert next(stream) == SRC[0]
        finish(stream)
        assert list(stream) == []
        assert next(stream, None) is None

    def test_a_partly_consumed_stream_can_be_reentered(self):
        stream = Pipeline()(SRC)
        assert next(stream) == SRC[0]
        assert list(stream) == SRC[1:]

    def test_dropping_a_started_unclosed_stream_warns(self):
        with pytest.warns(ResourceWarning, match="unclosed pipeline run"):
            _start_and_drop(HASH)

    @pytest.mark.parametrize("finish", FINISHES)
    def test_dropping_a_finished_or_closed_stream_does_not_warn(self, finish):
        stream = HASH(SRC)
        assert next(stream)
        finish(stream)

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            del stream
            gc.collect()

        assert not any(map(_is_unclosed_run_warning, caught))

    @pytest.mark.parametrize(("pipeline", "seed"), FAILING_CLEANUPS)
    def test_a_failed_close_still_finishes_the_run(self, pipeline, seed):
        stream = pipeline(seed())
        assert next(stream)

        with _CLEANUP_FAILED:
            stream.close()

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            del stream
            gc.collect()

        assert not any(map(_is_unclosed_run_warning, caught))

    @pytest.mark.parametrize(("pipeline", "seed"), FAILING_CLEANUPS)
    def test_leaving_open_early_raises_a_failed_cleanup(self, pipeline, seed):
        with _CLEANUP_FAILED:
            first_in_open(pipeline, seed())

    def test_a_resource_that_swallows_a_read_error_ends_the_run(self):
        assert list(SWALLOWING(SRC)) == []

    @pytest.mark.parametrize(("pipeline", "seed"), FAILING_CLEANUPS)
    def test_a_failed_cleanup_is_noted_on_the_with_block_error(self, pipeline, seed):
        with pytest.raises(ValueError, match="body") as info:
            _fail_in_open(pipeline, seed())

        assert [note.endswith(_CLEANUP_NOTE) for note in info.value.__notes__] == [True]

    def test_with_on_a_stream_points_at_open(self):
        stream = Pipeline()(SRC)

        with pytest.raises(TypeError, match="open"), stream:  # pyright: ignore[reportGeneralTypeIssues]
            pass


class TestAsyncPipelineStream:
    @pytest.mark.parametrize("suppress", [True, False], ids=["suppress", "propagate"])
    @async_test
    async def test_a_lifecycle_decides_whether_the_open_blocks_error_escapes(
        self, suppress
    ):
        pipeline = _build_swallowing_pipeline(suppress)

        raised = pytest.raises(ValueError, match="boom")

        with raised if not suppress else nullcontext():
            async with pipeline.open(SRC) as stream:
                await anext(stream)
                raise ValueError("boom")

    @async_test
    async def test_a_consumed_async_stream_yields_nothing_more(self):
        stream = Pipeline()(SRC)
        assert [item async for item in stream] == SRC
        assert [item async for item in stream] == []
        assert await anext(stream, None) is None

    @pytest.mark.parametrize(("pipeline", "seed"), FAILING_CLEANUPS)
    @async_test
    async def test_a_failed_aclose_still_finishes_the_run(self, pipeline, seed):
        stream = pipeline(seed())
        assert await anext(stream)

        with _CLEANUP_FAILED:
            await stream.aclose()

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            del stream
            gc.collect()

        assert not any(map(_is_unclosed_run_warning, caught))

    @QUIET_LEAKS
    @pytest.mark.parametrize("pipeline", ABANDONED_ASYNC_RUNS)
    @async_test
    async def test_bare_break_leaves_the_callers_cancel_scope_intact(self, pipeline):
        source = [{"content": str(index)} for index in range(5)]

        with fail_after(1), warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")

            async for _ in source | pipeline:
                break

            gc.collect()

            for _ in range(5):
                await checkpoint()

        assert any(map(_is_unclosed_run_warning, caught))

    @QUIET_LEAKS
    @async_test
    async def test_an_abandoned_unordered_run_stops_its_calls(self):
        calls = _GatedCalls(X_ROWS[1])

        with fail_after(1):
            async for _ in X_ROWS | _map_unordered(calls):
                await calls.held.wait()
                break

            gc.collect()

            for _ in range(_STOP_CHECKPOINTS):
                await checkpoint()

        assert (calls.started, calls.running) == (len(X_ROWS), 0)

    @async_test
    async def test_closing_chained_unordered_maps_stops_every_call(self):
        calls = [_GatedCalls(ITEMS[2]), _GatedCalls(ITEMS[1])]
        tasks = len(asyncio.all_tasks())

        with fail_after(1):
            stream = _map_unordered(*calls)(ITEMS)
            assert await anext(stream) == ITEMS[0]

            await calls[0].held.wait()
            await calls[1].held.wait()
            await stream.aclose()

        assert [gated.running for gated in calls] == [0, 0]
        assert len(asyncio.all_tasks()) == tasks

    @async_test
    async def test_a_cancelled_unordered_read_stops_its_calls(self):
        calls, tasks = _GatedCalls(X_ROWS[1]), len(asyncio.all_tasks())
        stream = _map_unordered(calls)(X_ROWS)

        with fail_after(1):
            assert await anext(stream) == X_ROWS[0]
            await calls.held.wait()

            with CancelScope() as scope:
                scope.cancel()
                await anext(stream)

        assert scope.cancelled_caught
        assert (calls.started, calls.running) == (len(X_ROWS), 0)
        assert len(asyncio.all_tasks()) == tasks

    @async_test
    async def test_mixing_sync_and_async_iteration_raises(self):
        sync_stream = HASH(SRC)
        async_stream = HASH(SRC)
        assert next(sync_stream)
        assert await anext(async_stream)

        with pytest.raises(PipelineStateError, match="cannot asynchronously iterate"):
            await anext(sync_stream)

        with pytest.raises(PipelineStateError, match="cannot synchronously iterate"):
            next(async_stream)

        with pytest.raises(PipelineStateError, match="cannot synchronously close"):
            async_stream.close()

        await sync_stream.aclose()
        await async_stream.aclose()

    @pytest.mark.parametrize(("pipeline", "seed"), FAILING_CLEANUPS)
    @async_test
    async def test_leaving_async_open_early_raises_a_failed_cleanup(
        self, pipeline, seed
    ):
        with _CLEANUP_FAILED:
            async with pipeline.open(seed()) as stream:
                assert await anext(stream)

    @async_test
    async def test_a_resource_that_swallows_an_async_read_error_ends_the_run(self):
        assert [item async for item in SWALLOWING(SRC)] == []

    @pytest.mark.parametrize(("finish", "raises"), HELD_FAILURE_ENDS)
    @async_test
    async def test_a_held_unordered_failure_raises_at_the_next_read_only(
        self, read_until_failed, finish, raises
    ):
        with fail_after(1):
            stream = _SIBLING(X_ROWS)
            await read_until_failed(stream)

            with raises:
                await finish(stream)

            await stream.aclose()

    @async_test
    async def test_a_held_unordered_failure_is_not_noted_on_the_async_with_block_error(
        self, read_until_failed
    ):
        with fail_after(1), pytest.raises(ValueError, match="body") as info:
            await _afail_in_open(_SIBLING, X_ROWS, read_until_failed)

        assert not getattr(info.value, "__notes__", [])

    @pytest.mark.parametrize(("pipeline", "seed"), FAILING_CLEANUPS)
    @async_test
    async def test_a_failed_cleanup_is_noted_on_the_async_with_block_error(
        self, pipeline, seed
    ):
        with pytest.raises(ValueError, match="body") as info:
            await _afail_in_open(pipeline, seed())

        assert [note.endswith(_CLEANUP_NOTE) for note in info.value.__notes__] == [True]

    @async_test
    async def test_async_with_on_a_stream_points_at_open(self):
        stream = Pipeline()(SRC)

        with pytest.raises(TypeError, match="open"):
            async with stream:  # pyright: ignore[reportGeneralTypeIssues]
                pass


@pytest.fixture
def probe_log():
    """Registers a ``probe`` transformer that logs when its run is closed."""
    log: list[str] = []

    def probe(items, **_):
        try:
            yield from items
        finally:
            log.append("closed")

    with registered_modules(build_sync_definition(probe, name="probe")):
        yield log


# A second reader's call while the first awaits an item, or while the first read is
# still starting the run and taking the seed: a read or a close.
OVERLAPPING_CALLS = [
    pytest.param(next, False, id="read"),
    pytest.param(methodcaller("close"), False, id="close"),
    pytest.param(methodcaller("close"), True, id="close-while-starting"),
]
AOVERLAPPING_CALLS = [
    pytest.param(anext, False, id="read"),
    pytest.param(methodcaller("aclose"), False, id="close"),
    pytest.param(methodcaller("aclose"), True, id="close-while-starting"),
]


CLOSING_SEEDS = [
    pytest.param(gen_closing_seed, id="generator"),
    pytest.param(ClosingAsyncIterator, id="async-iterator"),
    pytest.param(AsyncCloseAsyncIterator, id="async-close-iterator"),
]


class TestClose:
    def test_close_before_the_first_item_never_runs_the_source(self):
        seed = iter(X_ROWS)
        stream = HASH(seed)
        stream.close()
        assert tuple(seed) == X_ROWS

    @pytest.mark.parametrize("build", RERUNNABLE)
    def test_close_is_idempotent(self, build):
        stream = build()()
        stream.close()
        stream.close()
        assert list(stream) == []

    def test_early_close_stops_a_partially_consumed_run(self):
        source = PullLog(CONTENT_ROWS)
        stream = HASH(source)
        assert next(stream)
        stream.close()
        assert len(source.pulled) < 20
        assert source.closes == 1

    def test_early_close_closes_an_upstream_node(self) -> None:
        # The relay reads the source with a plain ``for`` loop, so only the run's own
        # close can end it.
        source = PullLog(X_ROWS)

        @tag_source
        def src(_items=None, **_):
            return source

        definitions = (build_sync_definition(src, name="itersrc2"), RELAY_DEFINITION)

        with registered_modules(*definitions):
            stream = Pipeline.from_module("itersrc2").pipe("relay")()
            assert next(stream) == {"x": 1}
            stream.close()
            assert source.closes == 1

    def test_break_inside_open_closes_the_run_on_leaving_the_block(self, probe_log):
        with Pipeline.from_module("probe").open(SRC) as stream:
            for _ in stream:
                break

            assert probe_log == []

        assert probe_log == ["closed"]

    @skipif_sync
    @pytest.mark.parametrize("make_seed", CLOSING_SEEDS)
    def test_leaving_open_closes_the_seed(self, make_seed):
        closed: list[str] = []

        with HASH.open(make_seed(closed)) as stream:
            assert next(stream)
            assert closed == []

        assert closed == ["closed"]

    def test_concurrent_open_runs_are_independent(self):

        pairs: list[tuple[Item, Item]] = []

        with HASH.open(SRC) as left, HASH.open(SRC[::-1]) as right:
            pairs = [(next(left), next(right)) for _ in SRC]

        lefts, rights = zip(*pairs, strict=True)
        assert get_values(lefts, "content") == ["a", "b", "c"]
        assert get_values(rights, "content") == ["c", "b", "a"]

    @pytest.mark.parametrize(("call", "starting"), OVERLAPPING_CALLS)
    def test_a_rejected_overlapping_call_leaves_the_reader_its_items(
        self, call, starting
    ):
        started, gate, closed = ThreadEvent(), ThreadEvent(), []

        def wait():
            started.set()
            gate.wait(1)

        def gen_seed():
            wait()
            yield {"x": 1}
            yield {"x": 2}

        class Seed:
            def __iter__(self):
                if starting:
                    wait()

                return gen_seed()

            def close(self):
                closed.append("closed")

        stream = Pipeline()(Seed())

        with ThreadPoolExecutor(1) as executor:
            first = executor.submit(next, stream)
            assert started.wait(1)

            with pytest.raises(PipelineStateError, match="in state 'reading'"):
                call(stream)

            gate.set()
            assert [first.result(1), *stream] == [{"x": 1}, {"x": 2}]

        assert closed == ["closed"]


class TestAsyncClose:
    @async_test
    @pytest.mark.parametrize(("call", "starting"), AOVERLAPPING_CALLS)
    async def test_a_rejected_overlapping_call_leaves_the_reader_its_items(
        self, call, starting
    ):
        started, gate, closed = Event(), Event(), []

        async def wait():
            started.set()
            await gate.wait()

        class Seed(ClosingAsyncIterator):
            async def __anext__(self):
                await wait()
                return await super().__anext__()

        async def resolve_seed():
            if starting:
                await wait()

            return Seed(closed)

        stream = Pipeline()(resolve_seed())

        async def interrupt():
            await started.wait()

            with pytest.raises(PipelineStateError, match="in state 'reading'"):
                await call(stream)

            gate.set()

        with fail_after(1):
            async with create_task_group() as tg:
                tg.start_soon(interrupt)
                assert [item async for item in stream] == [{"x": 1}, {"x": 2}]

        assert closed == ["closed"]

    @async_test
    async def test_close_before_the_first_item_never_runs_the_source(self):
        with fail_after(1):
            source = AsyncPullLog(X_ROWS)
            stream = HASH(source)
            await stream.aclose()
            assert source.pulled == ()

    @async_test
    @pytest.mark.parametrize("build", RERUNNABLE)
    async def test_close_is_idempotent(self, build):
        with fail_after(1):
            stream = build()()
            await stream.aclose()
            await stream.aclose()
            assert [item async for item in stream] == []

    @async_test
    async def test_early_close_stops_a_partially_consumed_run(self):
        with fail_after(1):
            source = AsyncPullLog(CONTENT_ROWS)
            stream = HASH(source)
            assert await anext(stream)
            await stream.aclose()
            assert len(source.pulled) < 20
            assert source.closes == 1

    @async_test
    @pytest.mark.parametrize("make_seed", CLOSING_SEEDS)
    async def test_early_close_closes_the_seed(self, make_seed):
        with fail_after(1):
            closed: list[str] = []
            stream = HASH(make_seed(closed))
            assert await anext(stream)
            assert closed == []
            await stream.aclose()
            assert closed == ["closed"]

    @async_test
    async def test_afirst_closes_its_run_before_returning(self):
        source = AsyncPullLog(CONTENT_ROWS)

        with fail_after(1):
            hashed = Pipeline[dict[str, object]].from_module("hash")
            first = await hashed.afirst(source)
            gc.collect()
            await checkpoint()

        assert first["content"] == "0"
        assert len(source.pulled) < 20

    @async_test
    async def test_break_inside_open_closes_the_run_in_the_opening_task(self):
        closed: list[bool] = []

        async def seed():
            try:
                for index in range(50):
                    yield {"content": str(index)}
            finally:
                closed.append(True)

        with fail_after(1):
            async with HASH.open(seed()) as stream:
                async for _ in stream:
                    break

                assert closed == []

            assert closed == [True]
            gc.collect()

            for _ in range(5):
                await checkpoint()

    @async_test
    async def test_concurrent_open_runs_are_independent(self):

        pairs: list[tuple[Item, Item]] = []

        async with HASH.open(SRC) as left, HASH.open(SRC[::-1]) as right:
            pairs = [(await anext(left), await anext(right)) for _ in SRC]

        lefts, rights = zip(*pairs, strict=True)
        assert get_values(lefts, "content") == ["a", "b", "c"]
        assert get_values(rights, "content") == ["c", "b", "a"]


async def _wait_for_cancel(log: list[str]) -> None:
    try:
        await async_sleep(inf)
    finally:
        log.append("cancelled")


async def _fail_on_cancel(log: list[str]) -> None:
    try:
        await async_sleep(inf)
    finally:
        log.append("cancelled")
        raise OSError("child cleanup failed")


def _build_task_owning(child, log: list[str]) -> Pipeline:
    async def owns_child():
        async with create_task_group() as group:
            group.start_soon(child, log)
            yield {"owner": "svc"}

    def use(item, *, svc):
        return {"n": item, "owner": svc["owner"]}

    resourced = Pipeline().with_resource("svc", owns_child)
    return resourced.map(use, resources={"svc": "svc"})


# A resource's task group owns a child task that either waits to be cancelled or
# fails while it is cancelled.
EARLY_CLOSE_CHILDREN = [
    pytest.param(_wait_for_cancel, nullcontext(), id="waits"),
    pytest.param(
        _fail_on_cancel,
        pytest.raises(
            ExceptionGroup, check=lambda group: group.subgroup(OSError) is not None
        ),
        id="fails",
    ),
]


@skipif_sync
class TestWithResource:
    @pytest.mark.anyio
    async def test_a_failing_resource_stops_a_running_call_first(self, caplog):
        fire, released = Event(), Event()
        log: list[str] = []
        items: list[object] = []

        owns_child = partial(failing_owner, fire, released, log)

        async def call(item, svc):
            log.append("started")
            fire.set()

            try:
                await released.wait()
            finally:
                log.append("exited")

            return {"svc": svc}

        resourced = Pipeline().with_resource("svc", owns_child)
        pipeline = resourced.map(call, resources={"svc": "svc"})

        with fail_after(2), pytest.raises(ExceptionGroup) as info:
            async with pipeline.open([{"x": 1}]) as stream:
                items.extend([item async for item in stream])

        assert info.group_contains(RuntimeError, match="child failed")
        assert (items, log) == ([], ["started", "exited", "released"])
        assert [r.message for r in caplog.records] == []

    @pytest.mark.anyio
    async def test_a_failing_resource_closes_a_value_factory_result_that_arrives_late(
        self,
    ):
        fire, released = Event(), Event()
        log: list[str] = []

        owns_child = partial(failing_owner, fire, released, log)

        async def factory():
            fire.set()

            with suppress(get_cancelled_exc_class()):
                await released.wait()

            return "late"

        async def cleanup(value):
            await async_sleep(0)
            log.append(f"cleaned up {value}")

        def use(item, *, svc, late):
            return {"svc": svc, "late": late}

        late = Resource.from_factory(factory, cleanup=cleanup)
        resourced = Pipeline().with_resource("svc", owns_child)
        pipeline = resourced.with_resource("late", late).map(
            use, resources={"svc": "svc", "late": "late"}
        )

        with fail_after(1), pytest.raises(ExceptionGroup) as info:
            async with pipeline.open([{"x": 1}]) as stream:
                await anext(stream)

        assert info.group_contains(RuntimeError, match="child failed")
        assert log == ["cleaned up late", "released"]

    @pytest.mark.parametrize("build", ACQUIRED_RESOURCES)
    @pytest.mark.anyio
    async def test_a_failing_resource_awaits_an_acquired_resources_cleanup(self, build):
        fire, released = Event(), Event()
        log: list[str] = []
        owns_child = partial(failing_owner, fire, released, log)

        def use(item, *, svc, other):
            return {"svc": svc, "other": other}

        async def read_past_the_failure(stream):
            await anext(stream)
            fire.set()
            await released.wait()
            await anext(stream)

        acquired = Pipeline().with_resource("other", build(log))
        resourced = acquired.with_resource("svc", owns_child)
        pipeline = resourced.map(use, resources={"svc": "svc", "other": "other"})

        with fail_after(1), pytest.raises(ExceptionGroup) as info:
            async with pipeline.open([{"x": 1}]) as stream:
                await read_past_the_failure(stream)

        assert info.group_contains(RuntimeError, match="child failed")
        assert log == ["cleaned up other", "released"]

    @pytest.mark.parametrize(("child", "closing"), EARLY_CLOSE_CHILDREN)
    def test_early_close_cancels_the_resource_task(self, child, closing):
        log: list[str] = []
        pipeline = _build_task_owning(child, log)

        with closing, pipeline.open([1, 2, 3]) as stream:
            assert next(stream) == {"n": 1, "owner": "svc"}

        assert log == ["cancelled"]

    @pytest.mark.parametrize(("child", "closing"), EARLY_CLOSE_CHILDREN)
    @pytest.mark.anyio
    async def test_async_early_close_cancels_the_resource_task(self, child, closing):
        log: list[str] = []
        pipeline = _build_task_owning(child, log)

        with closing:
            async with pipeline.open([1, 2, 3]) as stream:
                assert await anext(stream) == {"n": 1, "owner": "svc"}

        assert log == ["cancelled"]
