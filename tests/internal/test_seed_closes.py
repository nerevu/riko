"""Provides internal tests for closing a run's seed however the run ends."""

from __future__ import annotations

from contextlib import aclosing, nullcontext, suppress
from functools import partial
from inspect import CORO_CLOSED, getcoroutinestate
from itertools import islice
from threading import Event as ThreadEvent
from time import perf_counter
from typing import TYPE_CHECKING, cast

import pytest

from riko.bado._backend import CancelScope, async_sleep, fail_after
from riko.base._exceptions import (
    InvalidPipelineError,
    PipelineStateError,
    UnsupportedModuleError,
)
from riko.definitions._settings import ExecutionSettings
from riko.execution._async_execution import AsyncExecution
from riko.execution._sync_execution import SyncExecution
from riko.runtime._pipeline import Pipeline
from tests import async_test, skipif_sync
from tests._execution import (
    AsyncCloseAsyncIterator,
    ClosingAsyncIterator,
    agen_source,
    build_async_definition,
    build_doubler_plan,
    build_sync_definition,
    gen_closing_seed,
    registered_modules,
    tag_source,
)

if TYPE_CHECKING:
    from riko.types._streams import (
        AsyncItemGenerator,
        AsyncStream,
        InputLike,
        Item,
        Stream,
    )
from tests._streams import ClosingIterator, TwoItems


async def _make_items(started: list[str]) -> list[dict[str, int]]:
    started.append("body")
    return [{"x": 1}]


async def _agen_closing_seed(closed: list[str]) -> AsyncItemGenerator:
    try:
        yield {"x": 1}
        yield {"x": 2}
    finally:
        closed.append("closed")


async def _gen_scoped_seed(closed: list[str]) -> AsyncItemGenerator:
    try:
        with CancelScope():
            for x in range(6):
                yield {"x": x}
    finally:
        closed.append("closed")


async def _gen_awaiting_seed(closed: list[str]) -> AsyncItemGenerator:
    try:
        for x in range(1, 51):
            yield {"x": x}
    finally:
        await async_sleep(0.01)
        closed.append("closed")


async def _echo(item: Item) -> Item:
    await async_sleep(0)
    return item


class _CursorHandle:
    """A sync iterable, without a close of its own, over a fresh closable cursor."""

    def __init__(self, closed: list[str]) -> None:
        self.closed = closed

    def __iter__(self) -> Stream:
        return ClosingIterator(self.closed)


class _ClosingCursorHandle(_CursorHandle):
    """A closable sync iterable over a fresh closable cursor."""

    def close(self) -> None:
        self.closed.append("handle")


class _AsyncCursorHandle:
    """An async iterable, without a close of its own, over a fresh closable cursor."""

    def __init__(self, closed: list[str]) -> None:
        self.closed = closed

    def __aiter__(self) -> AsyncStream:
        return ClosingAsyncIterator(self.closed)


class _ClosingAsyncCursorHandle(_AsyncCursorHandle):
    """An ``aclose``-able async iterable over a fresh closable async cursor."""

    async def aclose(self) -> None:
        self.closed.append("handle")


class _UniterableHandle(_ClosingCursorHandle):
    """A closable sync iterable that fails to hand out its cursor."""

    def __iter__(self) -> Stream:
        raise OSError("no cursor")


class _AsyncUniterableHandle(_ClosingAsyncCursorHandle):
    """An ``aclose``-able async iterable that fails to hand out its cursor."""

    def __aiter__(self) -> AsyncStream:
        raise OSError("no cursor")


async def _resolve_seed[T](seed: T) -> T:
    return seed


# A sync root reads the seed on a worker thread, and the caller may close the output
# stream, or drain it, before the execution exits.
SEED_READERS = [
    pytest.param(False, False, id="sync-root"),
    pytest.param(True, False, id="sync-root-closed-early"),
    pytest.param(False, True, id="sync-root-drained"),
]


class ClosingAsyncHandle:
    """An ``aclose``-able handle that hands out a fresh two-item async iterator."""

    def __init__(self, closed: list[str]) -> None:
        self.closed = closed

    def __aiter__(self) -> AsyncStream:
        return agen_source()

    async def aclose(self) -> None:
        self.closed.append("closed")


_SKIP = skipif_sync
_BOTH = ["closed", "handle"]
_CLOSED = ["closed"]
CLOSING_SEEDS = [
    pytest.param(gen_closing_seed, _CLOSED, id="generator"),
    pytest.param(_CursorHandle, _CLOSED, id="cursor-handle"),
    pytest.param(_ClosingCursorHandle, _BOTH, id="closing-cursor-handle"),
    pytest.param(_agen_closing_seed, _CLOSED, id="async-generator", marks=_SKIP),
    pytest.param(ClosingAsyncIterator, _CLOSED, id="async-iterator", marks=_SKIP),
    pytest.param(_AsyncCursorHandle, _CLOSED, id="async-cursor-handle", marks=_SKIP),
    pytest.param(ClosingAsyncHandle, _CLOSED, id="async-handle", marks=_SKIP),
    pytest.param(
        _ClosingAsyncCursorHandle, _BOTH, id="closing-async-cursor-handle", marks=_SKIP
    ),
    pytest.param(AsyncCloseAsyncIterator, _CLOSED, id="async-close-iter", marks=_SKIP),
]
# A generator closes itself when drained, and the asyncio runner finalizes an async
# generator a sync run abandons, so those rows cannot show that riko closed the seed.
_SELF_CLOSING_SEEDS = frozenset({"generator", "async-generator"})
RUN_CLOSING_SEEDS = [seed for seed in CLOSING_SEEDS if seed.id != "async-generator"]
ARUN_SEED_CASES = [
    pytest.param(*read.values, *src.values, id=f"{read.id}-{src.id}", marks=src.marks)
    for read in SEED_READERS
    for src in CLOSING_SEEDS
    if not (read.values[1] and src.id in _SELF_CLOSING_SEEDS)
]


class _AbortError(Exception):
    """Raised inside a run's block to leave it by an exception."""


def _closing_source(closed: list[str]):
    @tag_source
    def closesrc(_items=None, **_):
        return ClosingIterator(closed)

    return build_sync_definition(closesrc, name="closesrc")


# A pipeline run's seed (or source) and what is closed when the run ends unread and
# read: the seed's own close, then the iterator the run took from it.
_SEED_KINDS = [
    pytest.param(ClosingIterator, _CLOSED, _CLOSED, id="cursor"),
    pytest.param(_ClosingCursorHandle, ["handle"], _BOTH, id="closing-cursor-handle"),
    pytest.param(_CursorHandle, [], _CLOSED, id="cursor-handle"),
    pytest.param(TwoItems, [], [], id="plain"),
    pytest.param(None, [], _CLOSED, id="source"),
]
_ASYNC_ONLY_SEED_KINDS = [
    pytest.param(ClosingAsyncIterator, _CLOSED, _CLOSED, id="aio-cursor", marks=_SKIP),
    pytest.param(
        _ClosingAsyncCursorHandle,
        ["handle"],
        _BOTH,
        id="closing-async-cursor-handle",
        marks=_SKIP,
    ),
    pytest.param(_AsyncCursorHandle, [], _CLOSED, id="aio-cursor-handle", marks=_SKIP),
    pytest.param(
        AsyncCloseAsyncIterator, _CLOSED, _CLOSED, id="async-close-cursor", marks=_SKIP
    ),
]
_ASYNC_SEED_KINDS = [*_SEED_KINDS, *_ASYNC_ONLY_SEED_KINDS]
# The seeds a run that cannot be planned still closes: those with a close of their own
_CLOSING_SEED_KINDS = [param for param in _SEED_KINDS if param.values[1]]
_ASYNC_CLOSING_SEED_KINDS = [param for param in _ASYNC_SEED_KINDS if param.values[1]]
_ASYNC_ONLY_SEEDS = {param.values[0] for param in _ASYNC_ONLY_SEED_KINDS}
# Pipelines that read a seed failing to hand out its cursor: one reads it directly.
_SEED_READERS = [
    pytest.param(Pipeline, id="identity"),
    pytest.param(lambda: Pipeline().map(lambda item: item), id="map"),
]
# How that seed is handed to the run: as is, or as an awaitable that resolves to it.
_SEED_SHAPES = [
    pytest.param(lambda handle: handle, id="direct"),
    pytest.param(_resolve_seed, id="awaitable", marks=_SKIP),
]
# How the run is started: a context manager, a direct call, a composed pipeline, or a
# bare iteration (unseeded only). Every started stream is closed when the block ends.
# Entering ``open`` starts the run, so its execution takes the seed before any read.
_RUN_ENTRIES = ["open", "call", "composed", "iter"]
_RUN_COUNTS = {"composed": 2}
# Pipelines that fail before their run opens the seed: one cannot be planned, and the
# other is planned but is missing a required workflow input.
_UNSTARTABLE = [
    pytest.param(
        partial(Pipeline.from_module, "nosuchmodule_xyz"),
        UnsupportedModuleError,
        "nosuchmodule_xyz",
        id="unplannable",
    ),
    pytest.param(
        lambda: Pipeline.from_module("count").with_input_schemas(q={"type": "string"}),
        InvalidPipelineError,
        "'q'",
        id="missing-input",
    ),
]
# An async run also fails to start when it asks for the process executor.
_ASYNC_UNSTARTABLE = [
    *_UNSTARTABLE,
    pytest.param(
        lambda: Pipeline.from_module("count").with_execution(executor="process"),
        InvalidPipelineError,
        "synchronous execution",
        id="process-executor",
    ),
]
_PULLS = [
    pytest.param(0, id="unread"),
    pytest.param(1, id="read-once"),
    pytest.param(None, id="drained"),
]


def _require_entry(entry: str, make: object, pulls: int | None = None) -> None:
    if (entry == "iter" and make is not None) or (entry == "composed" and make is None):
        pytest.skip("a bare iteration is unseeded and a composed run is seeded")

    if pulls == 0 and entry != "open" and make in _ASYNC_ONLY_SEEDS:
        pytest.skip("closing an unread async-only seed from a sync run is a tripwire")


def _is_started(entry: str, pulls: int | None) -> bool:
    return pulls != 0 or entry == "open"


async def _apull(stream: AsyncStream, pulls: int | None) -> list[Item]:
    if pulls is None:
        items = [item async for item in stream]
    else:
        items = [await anext(stream) for _ in range(pulls)]

    return items


def _start_run(entry: str, pipeline: Pipeline[Item], seed: InputLike | None):
    match entry:
        case "call":
            stream = pipeline(seed)
        case "composed":
            stream = seed | pipeline | Pipeline()
        case _:
            stream = pipeline()

    return stream


class TestSeedClose:
    @pytest.mark.parametrize(("make_seed", "expected"), RUN_CLOSING_SEEDS)
    def test_run_closes_a_seed_once_on_exit(self, make_seed, expected) -> None:
        closed: list[str] = []
        plan = build_doubler_plan("double")

        with SyncExecution() as execution:
            stream = execution.run(plan, seed=make_seed(closed))
            assert next(stream) == {"x": 2}
            assert closed == []

        assert closed == expected

    @pytest.mark.parametrize("entry", _RUN_ENTRIES)
    @pytest.mark.parametrize("pulls", _PULLS)
    @pytest.mark.parametrize("fails", [False, True], ids=["exit", "raise"])
    @pytest.mark.parametrize(("make", "unread", "read"), _ASYNC_SEED_KINDS)
    def test_pipeline_run_closes_its_seed_once_however_it_ends(
        self, monkeypatch, make, unread, read, pulls, fails, entry
    ) -> None:
        _require_entry(entry, make, pulls)
        closed: list[str] = []
        unwind = SyncExecution._unwind
        exits: list[bool] = []

        def count(self, *args):
            exits.append(True)
            return unwind(self, *args)

        monkeypatch.setattr(SyncExecution, "_unwind", count)
        seed = None if make is None else make(closed)
        items: list[Item] = []

        with registered_modules(_closing_source(closed)), suppress(_AbortError):
            pipeline = Pipeline.from_module("closesrc") if make is None else Pipeline()

            if entry == "open":
                with pipeline.open(seed) as stream:
                    items += list(stream) if pulls is None else islice(stream, pulls)

                    if fails:
                        raise _AbortError
            else:
                stream = _start_run(entry, pipeline, seed)

                try:
                    items += list(stream) if pulls is None else islice(stream, pulls)

                    if fails:
                        raise _AbortError
                finally:
                    stream.close()

        assert len(items) == (2 if pulls is None else pulls)
        assert getattr(seed, "index", len(items)) == len(items)
        started = _is_started(entry, pulls)
        assert closed == (read if started else unread)
        assert len(exits) == (_RUN_COUNTS.get(entry, 1) if started else 0)

    @pytest.mark.parametrize("entry", ["open", "call"])
    @pytest.mark.parametrize(("make", "unread", "read"), _CLOSING_SEED_KINDS)
    @pytest.mark.parametrize(("build", "error", "match"), _UNSTARTABLE)
    def test_a_run_that_cannot_be_planned_closes_its_seed_unread(
        self, make, unread, read, entry, build, error, match
    ) -> None:
        closed: list[str] = []
        seed = make(closed)
        pipeline = build()

        if entry == "open":
            start = pipeline.open(seed).__enter__
        else:
            start = partial(next, pipeline(seed))

        with pytest.raises(error, match=match):
            start()

        assert closed == unread
        assert getattr(seed, "index", 0) == 0

    @pytest.mark.parametrize("shape", _SEED_SHAPES)
    @pytest.mark.parametrize("build", _SEED_READERS)
    def test_a_seed_that_fails_to_iterate_closes_once(self, build, shape) -> None:
        closed: list[str] = []

        with (
            pytest.raises(OSError, match="no cursor"),
            build().open(shape(_UniterableHandle(closed))) as stream,
        ):
            list(stream)

        assert closed == ["handle"]

    def test_closing_an_unread_run_closes_its_coroutine_seed(self) -> None:
        started: list[str] = []
        seed = _make_items(started)
        Pipeline()(seed).close()
        assert (getcoroutinestate(seed), started) == (CORO_CLOSED, [])

    @pytest.mark.parametrize("entry", ["open", "call"])
    @pytest.mark.parametrize(("build", "error", "match"), _UNSTARTABLE)
    def test_a_run_that_cannot_be_planned_closes_its_coroutine_seed(
        self, entry, build, error, match
    ) -> None:
        started: list[str] = []
        seed = _make_items(started)
        pipeline = build()

        if entry == "open":
            start = pipeline.open(seed).__enter__
        else:
            start = partial(next, pipeline(seed))

        with pytest.raises(error, match=match):
            start()

        assert (getcoroutinestate(seed), started) == (CORO_CLOSED, [])

    def test_a_closed_execution_closes_its_coroutine_seed(self) -> None:
        started: list[str] = []
        seed = _make_items(started)

        with SyncExecution() as execution:
            pass

        with pytest.raises(PipelineStateError, match="closing"):
            execution.run(build_doubler_plan("double"), seed=seed)

        assert (getcoroutinestate(seed), started) == (CORO_CLOSED, [])

    @pytest.mark.xfail(
        strict=True,
        raises=InvalidPipelineError,
        reason=(
            "closing an unread async-only seed from a sync run is not yet implemented"
        ),
    )
    def test_closing_an_unread_run_closes_its_async_only_seed(self) -> None:
        closed: list[str] = []
        Pipeline()(AsyncCloseAsyncIterator(closed)).close()
        assert closed == _CLOSED


class _AwaitingCloseSeed:
    """Yields two items, and awaits ``wait`` in its ``aclose`` before releasing."""

    def __init__(self, log: list[str], wait: float = 0.05) -> None:
        self.log, self.wait, self.index = log, wait, 0

    def __aiter__(self) -> _AwaitingCloseSeed:
        return self

    async def __anext__(self) -> dict[str, int]:
        self.index += 1

        if self.index > 2:
            raise StopAsyncIteration

        return {"x": self.index}

    async def aclose(self) -> None:
        self.log.append("aclose-start")
        await async_sleep(self.wait)
        self.log.append("released")


# A run closed early whose async seed holds a cancel scope across its reads, with each
# read in its own cancel scope when ``scoped`` is set.
_UNHOSTED_SEED = pytest.mark.xfail(
    strict=True,
    raises=RuntimeError,
    reason=(
        "closing a seed that holds its own cancel scope at a concurrency of 1 is not "
        "yet implemented"
    ),
)
_SCOPED_SEED_CLOSES = [
    pytest.param({"concurrency": 1}, False, id="one", marks=_UNHOSTED_SEED),
    pytest.param({"concurrency": 2}, False, id="two-ordered"),
    pytest.param({"concurrency": 2, "ordered": False}, False, id="two-unordered"),
    pytest.param({"concurrency": 1}, True, id="one-scoped-reads", marks=_UNHOSTED_SEED),
]
# Runs whose async seed a task of their own reads, and whose seed cleanup awaits.
_HOSTED_SEED_SETTINGS = [
    pytest.param(ExecutionSettings(concurrency=2), id="two-ordered"),
    pytest.param(ExecutionSettings(concurrency=2, ordered=False), id="two-unordered"),
]


class TestAsyncSeedClose:
    @async_test
    async def test_a_cancelled_execution_closes_an_unclosed_run_without_a_failure(
        self, riko_warnings
    ) -> None:
        closed: list[str] = []
        plan = build_doubler_plan("double")

        with fail_after(1), CancelScope() as scope:
            async with AsyncExecution() as execution:
                run = await execution.arun(plan, seed=_agen_closing_seed(closed))
                assert await anext(cast("AsyncItemGenerator", run)) == {"x": 2}
                scope.cancel()
                await async_sleep(0)

        assert closed == _CLOSED
        assert riko_warnings.records == []

    @async_test
    async def test_a_cancelled_open_block_does_not_cancel_the_seed_close(self) -> None:
        log: list[str] = []

        with fail_after(1), CancelScope() as scope:
            async with Pipeline().open(_AwaitingCloseSeed(log)) as stream:
                await anext(stream)
                scope.cancel()
                await async_sleep(0)

        assert log == ["aclose-start", "released"]

    @async_test
    async def test_a_stuck_seed_close_is_cut_off_at_the_shutdown_timeout(self) -> None:
        log: list[str] = []
        pipeline = Pipeline().with_execution(shutdown_timeout=0.05)
        seed = _AwaitingCloseSeed(log, wait=60)

        with fail_after(1), pytest.raises(TimeoutError):
            async with pipeline.open(seed) as stream:
                await anext(stream)

        assert log == ["aclose-start"]

    @pytest.mark.parametrize(("settings", "scoped"), _SCOPED_SEED_CLOSES)
    @async_test
    async def test_closing_a_run_early_closes_a_seed_that_holds_a_cancel_scope(
        self, settings, scoped
    ) -> None:
        closed: list[str] = []
        pipeline = Pipeline().map(_echo).with_execution(**settings)
        stream = pipeline(_gen_scoped_seed(closed))

        with fail_after(1):
            for _ in range(2):
                with CancelScope() if scoped else nullcontext():
                    await anext(stream)

            await stream.aclose()

        assert closed == _CLOSED

    @async_test
    async def test_closing_a_run_early_closes_a_scoped_stream_node_before_a_pool(
        self,
    ) -> None:
        closed: list[str] = []

        async def scopedrelay(source, **_) -> AsyncItemGenerator:
            try:
                with CancelScope():
                    async for item in source:
                        yield item
            finally:
                closed.append("closed")

        definition = build_async_definition(scopedrelay, name="scopedrelay")
        settings = {"concurrency": 2, "ordered": False}
        seed = [{"x": x} for x in range(6)]

        with registered_modules(definition), fail_after(1):
            relay = Pipeline().pipe("scopedrelay").map(_echo)
            stream = relay.with_execution(**settings)(seed)

            for _ in range(2):
                await anext(stream)

            await stream.aclose()

        assert closed == _CLOSED

    @async_test
    async def test_closing_an_unread_run_closes_its_coroutine_seed(self) -> None:
        started: list[str] = []
        seed = _make_items(started)
        await Pipeline()(seed).aclose()
        assert (getcoroutinestate(seed), started) == (CORO_CLOSED, [])

    @pytest.mark.parametrize("entry", ["open", "call"])
    @pytest.mark.parametrize(("build", "error", "match"), _ASYNC_UNSTARTABLE)
    @async_test
    async def test_a_run_that_cannot_start_closes_its_coroutine_seed(
        self, entry, build, error, match
    ) -> None:
        started: list[str] = []
        seed = _make_items(started)
        pipeline = build()

        if entry == "open":
            start = pipeline.open(seed).__aenter__
        else:
            start = partial(anext, aiter(pipeline(seed)))

        with pytest.raises(error, match=match):
            await start()

        assert (getcoroutinestate(seed), started) == (CORO_CLOSED, [])

    @async_test
    async def test_a_closed_execution_closes_its_coroutine_seed(self) -> None:
        started: list[str] = []
        seed = _make_items(started)

        async with AsyncExecution() as execution:
            pass

        with pytest.raises(PipelineStateError, match="closing"):
            await execution.arun(build_doubler_plan("adouble"), seed=seed)

        assert (getcoroutinestate(seed), started) == (CORO_CLOSED, [])

    @pytest.mark.parametrize(
        ("early", "drain", "make_seed", "expected"), ARUN_SEED_CASES
    )
    @async_test
    async def test_arun_closes_a_seed_once_on_exit(
        self, make_seed, expected, early, drain
    ) -> None:
        closed: list[str] = []
        plan = build_doubler_plan("double")

        async with AsyncExecution() as execution:
            run = await execution.arun(plan, seed=make_seed(closed))
            stream = cast("AsyncItemGenerator", run)
            assert await anext(stream) == {"x": 2}
            assert closed == []

            if early:
                await stream.aclose()
            elif drain:
                assert [item async for item in stream]

        assert closed == expected

    @pytest.mark.parametrize("fails", [False, True], ids=["exit", "raise"])
    @pytest.mark.parametrize("settings", _HOSTED_SEED_SETTINGS)
    @async_test
    async def test_arun_finishes_an_awaiting_seed_cleanup_on_exit(
        self, settings, fails
    ) -> None:
        closed: list[str] = []
        plan = build_doubler_plan("double")

        with suppress(_AbortError):
            async with AsyncExecution(settings=settings) as execution:
                run = await execution.arun(plan, seed=_gen_awaiting_seed(closed))
                stream = cast("AsyncItemGenerator", run)
                assert await anext(stream) == {"x": 2}

                if fails:
                    raise _AbortError

        assert closed == _CLOSED

    @pytest.mark.parametrize("entry", _RUN_ENTRIES)
    @pytest.mark.parametrize("pulls", _PULLS)
    @pytest.mark.parametrize("fails", [False, True], ids=["exit", "raise"])
    @pytest.mark.parametrize(("make", "unread", "read"), _ASYNC_SEED_KINDS)
    @async_test
    async def test_pipeline_run_closes_its_seed_once_however_it_ends(
        self, monkeypatch, make, unread, read, pulls, fails, entry
    ) -> None:
        _require_entry(entry, make)
        closed: list[str] = []
        unwind = AsyncExecution._aunwind
        exits: list[bool] = []

        async def count(self, *args):
            exits.append(True)
            return await unwind(self, *args)

        monkeypatch.setattr(AsyncExecution, "_aunwind", count)
        seed = None if make is None else make(closed)
        items: list[Item] = []

        with registered_modules(_closing_source(closed)), suppress(_AbortError):
            pipeline = Pipeline.from_module("closesrc") if make is None else Pipeline()

            if entry == "open":
                async with pipeline.open(seed) as stream:
                    items += await _apull(stream, pulls)

                    if fails:
                        raise _AbortError
            else:
                stream = _start_run(entry, pipeline, seed)

                try:
                    items += await _apull(stream, pulls)

                    if fails:
                        raise _AbortError
                finally:
                    await stream.aclose()

        assert len(items) == (2 if pulls is None else pulls)
        assert getattr(seed, "index", len(items)) == len(items)
        started = _is_started(entry, pulls)
        assert closed == (read if started else unread)
        assert len(exits) == (_RUN_COUNTS.get(entry, 1) if started else 0)

    @pytest.mark.parametrize("entry", ["open", "call"])
    @pytest.mark.parametrize(("make", "unread", "read"), _ASYNC_CLOSING_SEED_KINDS)
    @pytest.mark.parametrize(("build", "error", "match"), _UNSTARTABLE)
    @async_test
    async def test_a_run_that_cannot_be_planned_closes_its_seed_unread(
        self, make, unread, read, entry, build, error, match
    ) -> None:
        closed: list[str] = []
        seed = make(closed)
        pipeline = build()

        if entry == "open":
            start = pipeline.open(seed).__aenter__
        else:
            start = partial(anext, aiter(pipeline(seed)))

        with pytest.raises(error, match=match):
            await start()

        assert closed == unread
        assert getattr(seed, "index", 0) == 0

    @pytest.mark.parametrize("shape", _SEED_SHAPES)
    @pytest.mark.parametrize("build", _SEED_READERS)
    @async_test
    async def test_a_seed_that_fails_to_iterate_closes_once(self, build, shape) -> None:
        closed: list[str] = []

        with pytest.raises(OSError, match="no cursor"):
            async with build().open(shape(_AsyncUniterableHandle(closed))) as stream:
                [item async for item in stream]

        assert closed == ["handle"]

    @pytest.mark.timeout(3)
    @pytest.mark.xfail(
        strict=True,
        raises=AssertionError,
        reason="a shutdown bound on a blocking sync seed close is not yet implemented",
    )
    @async_test
    async def test_arun_bounds_a_blocking_sync_seed_close(self) -> None:
        release = ThreadEvent()

        class BlockingSeed:
            def __iter__(self) -> Stream:
                return iter([{"x": 1}])

            def close(self) -> None:
                release.wait(0.5)

        settings = ExecutionSettings(shutdown_timeout=0.05)
        start = perf_counter()

        with suppress(TimeoutError):
            async with AsyncExecution(settings=settings) as execution:
                run = await execution.arun(
                    build_doubler_plan("double"), seed=BlockingSeed()
                )

                async with aclosing(cast("AsyncItemGenerator", run)) as items:
                    assert await anext(items) == {"x": 2}

        assert perf_counter() - start < 0.25
