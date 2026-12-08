# vim: sw=4:ts=4:expandtab
"""Provides public tests for a called ``Pipeline`` run as a single-use stream."""

from __future__ import annotations

import asyncio
import gc
import warnings
from contextlib import suppress
from functools import reduce
from math import inf
from operator import methodcaller
from typing import TYPE_CHECKING

import pytest

from conftest import QUIET_LEAKS
from riko.bado._backend import CancelScope, Event, async_sleep, checkpoint, fail_after
from riko.base._exceptions import PipelineStateError
from riko.definitions._resource_definition import Resource
from riko.ext import processor
from riko.runtime._pipeline import Pipeline
from tests import X_ROWS, async_test, first_in_open, tag_db
from tests._execution import build_async_definition, registered_modules
from tests._lifecycle import HASH, HASH_UNORDERED, ITEMS, SRC

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable, Generator, Iterator

    from riko.types._streams import InputLike, Item, Items

type _Read = Callable[[AsyncIterator[Item]], Awaitable[object]]

_CALL_NOTE = "also failed: ValueError('call failed')"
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


HELD_FAILURE_RAISERS = [
    pytest.param(anext, id="next-read"),
    pytest.param(methodcaller("aclose"), id="close"),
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


class TestPipelineStream:
    """A called pipeline is a single-use stream, iterated in one mode only."""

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

    @pytest.mark.parametrize("finish", HELD_FAILURE_RAISERS)
    @async_test
    async def test_a_held_unordered_failure_raises_at_the_next_read_or_close(
        self, read_until_failed, finish
    ):
        with fail_after(1):
            stream = _SIBLING(X_ROWS)
            await read_until_failed(stream)

            with pytest.raises(ValueError, match="call failed"):
                await finish(stream)

            await stream.aclose()

    @async_test
    async def test_a_held_unordered_failure_is_noted_on_the_async_with_block_error(
        self, read_until_failed
    ):
        with fail_after(1), pytest.raises(ValueError, match="body") as info:
            await _afail_in_open(_SIBLING, X_ROWS, read_until_failed)

        assert [note.endswith(_CALL_NOTE) for note in info.value.__notes__] == [True]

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
