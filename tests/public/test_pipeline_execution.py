# vim: sw=4:ts=4:expandtab
"""Provides public tests for pipeline execution settings and bounded parallel runs."""

from __future__ import annotations

import os
import signal
from concurrent.futures.process import BrokenProcessPool
from contextlib import nullcontext
from contextvars import ContextVar
from math import inf, nan
from operator import itemgetter
from pathlib import Path
from time import perf_counter, sleep
from types import SimpleNamespace

import pytest

from riko.bado._aiterutils import maybe_aclosing
from riko.bado._backend import (
    CancelScope,
    Event,
    async_sleep,
    create_task_group,
    fail_after,
)
from riko.definitions._nodes import ModuleNode, StreamEdge
from riko.definitions._resource_definition import Resource
from riko.definitions._settings import ExecutionSettings
from riko.definitions._workflow_definition import Workflow
from riko.runtime._pipeline import Pipeline
from riko.types._enums import Executor
from riko.types._workflow import Endpoint
from tests import X_ROWS, get_values, skipif_sync
from tests._execution import (
    UNION_NODE,
    RecordingSink,
    build_async_definition,
    registered_modules,
    tag_source,
)
from tests._lifecycle import CONTENT_ROWS, EXPECTED, HASH, HASHED, SRC, VALUE, tokenized
from tests._streams import AsyncPullLog

# A stopped run must end well before a blocked worker would finish on its own.
_BLOCK_SECONDS = 10
_STOP_BOUND = 8
_BOOM = pytest.raises(ValueError, match="boom")

BRANCHES = ("fanin_branch_a", "fanin_branch_b", "fanin_branch_c")

EXECUTOR_SPELLINGS = [
    pytest.param("thread", Executor.THREAD, id="thread-string"),
    pytest.param("inline", Executor.INLINE, id="inline-string"),
    pytest.param(Executor.PROCESS, Executor.PROCESS, id="process-member"),
    pytest.param(Executor.AUTO, Executor.AUTO, id="auto-member"),
]


RESETTABLE_SETTINGS = [
    pytest.param("executor", "thread", id="executor"),
    pytest.param("concurrency", 4, id="concurrency"),
    pytest.param("ordered", True, id="ordered"),
    pytest.param("event_sink", RecordingSink(), id="event-sink"),
    pytest.param("shutdown_timeout", 2.5, id="shutdown-timeout"),
    pytest.param("strict", True, id="strict"),
    pytest.param("overrides", {"branch_buffer": 8}, id="overrides"),
]


INVALID_SETTINGS = [
    pytest.param(
        {"executor": "gpu"},
        ValueError,
        "'gpu'. Expected one of auto, inline",
        id="unknown-executor",
    ),
    pytest.param({"concurrency": 0}, ValueError, None, id="zero-concurrency"),
    pytest.param({"concurrency": "4"}, TypeError, None, id="string-concurrency"),
    pytest.param({"concurrency": "max"}, TypeError, None, id="named-concurrency"),
    pytest.param(
        {"concurrency": True}, TypeError, "must be an int", id="bool-concurrency"
    ),
    pytest.param({"ordered": "yes"}, TypeError, None, id="string-ordered"),
    pytest.param({"shutdown_timeout": -1}, ValueError, None, id="negative-timeout"),
    pytest.param({"shutdown_timeout": nan}, ValueError, None, id="nan-timeout"),
    pytest.param({"strict": "yes"}, TypeError, None, id="string-strict"),
    pytest.param(
        {"overrides": {"node_threads": 2}},
        ValueError,
        r"\['node_threads'\]. Expected one of branch_buffer",
        id="unknown-override",
    ),
    pytest.param(
        {"overrides": {"bogus": None}},
        ValueError,
        r"unknown override\(s\) \['bogus'\]",
        id="unknown-override-removal",
    ),
    pytest.param(
        {"overrides": {"branch_buffer": 0}}, ValueError, None, id="zero-override"
    ),
    pytest.param(
        {"overrides": {"branch_buffer": 2.5}}, TypeError, None, id="float-override"
    ),
    pytest.param(
        {"overrides": [("branch_buffer", 2)]}, TypeError, "mapping", id="pair-overrides"
    ),
]


OVERRIDE_MERGES = [
    pytest.param({"branch_buffer": inf}, {"branch_buffer": inf}, id="replace"),
    pytest.param({"branch_buffer": None}, {}, id="remove"),
]


def _by_content(items):
    return sorted(items, key=itemgetter("content"))


class TestWithExecution:
    def test_defaults(self):
        pipeline = Pipeline.from_module("fetch")
        assert pipeline.settings == ExecutionSettings()
        assert pipeline.settings.executor is Executor.AUTO
        assert pipeline.settings.concurrency is None
        assert pipeline.settings.ordered is True
        assert pipeline.settings.event_sink is None
        assert pipeline.settings.shutdown_timeout == pytest.approx(30)
        assert pipeline.settings.strict is False
        assert dict(pipeline.settings.overrides) == {}
        assert pipeline.context is None

    def test_derives_without_changing_the_original(self):
        base = Pipeline.from_module("fetch")
        pipeline = base.with_execution(concurrency=4, ordered=True)
        assert pipeline is not base
        assert pipeline.workflow == base.workflow
        assert (pipeline.settings.concurrency, pipeline.settings.ordered) == (4, True)
        assert base.settings == ExecutionSettings()

    def test_chaining_keeps_the_settings(self):
        pipeline = Pipeline.from_module("fetch").with_execution(concurrency=4)
        chained = [
            pipeline.pipe("sort"),
            pipeline.sort(),
            pipeline | "sort",
            pipeline | Pipeline.from_module("sort"),
            pipeline.write("out.csv"),
        ]
        assert all(each.settings.concurrency == 4 for each in chained)

    @pytest.mark.parametrize(("executor", "expected"), EXECUTOR_SPELLINGS)
    def test_executor_accepts_strings_and_members(self, executor, expected):
        pipeline = Pipeline.from_module("fetch").with_execution(executor=executor)
        assert pipeline.settings.executor is expected

    def test_concurrency_accepts_auto(self):
        pipeline = Pipeline.from_module("fetch").with_execution(concurrency="auto")
        assert pipeline.settings.concurrency == "auto"

    def test_omitted_arguments_keep_the_current_settings(self):
        sink = RecordingSink()
        pipeline = Pipeline.from_module("fetch").with_execution(
            executor="thread",
            concurrency=4,
            ordered=True,
            event_sink=sink,
            shutdown_timeout=2.5,
            strict=True,
            overrides={"branch_buffer": 8},
        )
        assert pipeline.settings.event_sink is sink
        assert pipeline.settings.shutdown_timeout == pytest.approx(2.5)
        assert pipeline.settings.strict is True
        assert dict(pipeline.settings.overrides) == {"branch_buffer": 8}
        assert pipeline.with_execution().settings == pipeline.settings

    @pytest.mark.parametrize(("name", "value"), RESETTABLE_SETTINGS)
    def test_explicit_none_restores_the_default(self, name, value):
        kwargs = {"executor": "process", "concurrency": 8, name: value}
        pipeline = Pipeline.from_module("fetch").with_execution(**kwargs)
        reset = pipeline.with_execution(**{name: None})
        assert getattr(reset.settings, name) == getattr(ExecutionSettings(), name)

        if name not in {"executor", "concurrency"}:
            assert reset.settings.executor is Executor.PROCESS
            assert reset.settings.concurrency == 8

    @pytest.mark.parametrize(("overrides", "expected"), OVERRIDE_MERGES)
    def test_overrides_merge_into_the_current_overrides(self, overrides, expected):
        pipeline = HASH.with_execution(overrides={"branch_buffer": 8})
        merged = pipeline.with_execution(overrides=overrides)
        assert dict(merged.settings.overrides) == expected

    @pytest.mark.parametrize(("kwargs", "error", "match"), INVALID_SETTINGS)
    def test_invalid_settings_raise_at_call_time(self, kwargs, error, match):
        with pytest.raises(error, match=match):
            Pipeline.from_module("fetch").with_execution(**kwargs)


def _exit_worker(item):
    os._exit(1)


def _wait_or_block(item):
    marker = Path(item["dir"], "blocked.pid")

    if item["role"] in {"block", "ignore"}:
        if item["role"] == "ignore":
            signal.signal(signal.SIGTERM, signal.SIG_IGN)

        staged = marker.with_suffix(".tmp")
        staged.write_text(str(os.getpid()))
        staged.replace(marker)
        sleep(_BLOCK_SECONDS)

    while not marker.exists():
        sleep(0.01)

    if item["role"] == "fail":
        raise ValueError("boom")

    return item


PARALLEL_BUILDS = [
    pytest.param(lambda: tokenized(VALUE), None, id="module-source"),
    pytest.param(Pipeline, SRC, id="seed"),
]


ORDERED_RUNS = [
    pytest.param(
        lambda: tokenized(VALUE),
        None,
        {"concurrency": 4, "ordered": True},
        get_values(EXPECTED, "content"),
        id="ordered",
    ),
    pytest.param(Pipeline, SRC, {}, ["a", "b", "c"], id="no-settings"),
    pytest.param(
        Pipeline,
        SRC,
        {"executor": "inline", "concurrency": 4},
        ["a", "b", "c"],
        id="inline",
    ),
]


_STOPPED_RUNS = [
    pytest.param("block", "pass", None, nullcontext(), id="early-close"),
    pytest.param("block", "fail", None, _BOOM, id="failing-sibling"),
    pytest.param("ignore", "pass", 0.2, nullcontext(), id="ignores-termination"),
]


class TestExecutionSettings:
    """Run-wide settings: concurrency, ordering, and where per-item work runs."""

    @pytest.mark.parametrize(("build", "seed"), PARALLEL_BUILDS)
    def test_parallel_matches_sequential_as_multiset(self, build, seed):
        pipeline = build().hash(options={"assign": "h"})
        sequential = list(pipeline(seed))
        parallel = list(pipeline.with_execution(concurrency=4)(seed))
        assert len(parallel) == len(sequential) == 3
        assert _by_content(parallel) == _by_content(sequential)

    @pytest.mark.parametrize(("build", "seed", "settings", "expected"), ORDERED_RUNS)
    def test_preserves_source_order(self, build, seed, settings, expected):
        pipeline = build().hash(options={"assign": "h"}).with_execution(**settings)
        assert get_values(pipeline(seed), "content") == expected

    @pytest.mark.timeout(5)
    @pytest.mark.parametrize("executor", ["inline", "thread", "process"])
    def test_every_executor_produces_the_same_items(self, executor):
        pipeline = HASHED
        executed = list(pipeline.with_execution(executor=executor)(SRC))
        assert _by_content(executed) == _by_content(pipeline(SRC))

    @pytest.mark.slow
    @pytest.mark.timeout(15)
    @pytest.mark.parametrize(
        ("blocker", "role", "shutdown_timeout", "expectation"), _STOPPED_RUNS
    )
    def test_stopping_the_run_kills_a_busy_worker_process(
        self, tmp_path, blocker, role, shutdown_timeout, expectation
    ) -> None:
        mapped = Pipeline().map(_wait_or_block)
        pipeline = mapped.with_execution(
            executor="process",
            concurrency=2,
            ordered=False,
            shutdown_timeout=shutdown_timeout,
        )
        items = [
            {"dir": str(tmp_path), "role": blocker},
            {"dir": str(tmp_path), "role": role},
        ]

        start = perf_counter()

        with expectation:
            pipeline.first(items)

        assert perf_counter() - start < _STOP_BOUND
        pid = int(Path(tmp_path, "blocked.pid").read_text())

        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)

    @pytest.mark.slow
    @pytest.mark.timeout(5)
    def test_a_process_mapped_callable_ignores_unused_context_resources(self) -> None:
        unpicklable = Resource.from_external(SimpleNamespace(fn=lambda: None))
        mapped = Pipeline().map(dict).with_resource("lock", unpicklable)
        pipeline = mapped.with_execution(executor="process", concurrency=2)
        assert sorted(pipeline(X_ROWS), key=itemgetter("x")) == list(X_ROWS)

    @pytest.mark.slow
    @pytest.mark.timeout(5)
    def test_a_dead_worker_process_fails_the_run(self) -> None:
        mapped = Pipeline().map(_exit_worker)
        pipeline = mapped.with_execution(executor="process", concurrency=2)

        with pytest.raises(BrokenProcessPool):
            list(pipeline(X_ROWS))

    def test_a_none_shutdown_timeout_raises(self) -> None:
        # ``with_execution`` turns ``None`` into the default, so only direct
        # construction can pass it through.
        with pytest.raises(TypeError, match="a number"):
            ExecutionSettings(shutdown_timeout=None)  # pyright: ignore[reportArgumentType]


@pytest.mark.slow
@skipif_sync
class TestAsyncBoundedParallel:
    @pytest.mark.anyio
    async def test_parallel_matches_sequential_as_multiset(self):
        pipeline = tokenized("a,bb,ccc,dddd", hashed=True)
        sequential = [item async for item in pipeline]
        unordered = pipeline.with_execution(concurrency=4, ordered=False)
        parallel = [item async for item in unordered]
        assert len(parallel) == len(sequential) == 4
        assert _by_content(parallel) == _by_content(sequential)

    @pytest.mark.anyio
    async def test_ordered_parallel_preserves_order(self):
        pipeline = tokenized("a,bb,ccc,dddd", hashed=True)
        sequential = [item async for item in pipeline]
        ordered = pipeline.with_execution(concurrency=4, ordered=True)
        assert [item async for item in ordered] == sequential

    @pytest.mark.parametrize("ordered", [False, True])
    @pytest.mark.anyio
    async def test_bounded_source_is_not_fully_drained(self, ordered):
        source = AsyncPullLog(CONTENT_ROWS)
        pipeline = HASH.with_execution(concurrency=2, ordered=ordered)
        stream = pipeline(source)
        first = await anext(stream)
        await stream.aclose()
        assert first.get("content") in {str(index) for index in range(20)}
        assert len(source.pulled) < 20

    @pytest.mark.parametrize("ordered", [False, True])
    @pytest.mark.anyio
    async def test_early_close_is_clean(self, ordered):
        """Ensure early closure cleans up a bounded pipeline and its seed."""
        closed: list[bool] = []

        async def unbounded():
            index = 0

            try:
                while True:
                    yield {"content": str(index)}
                    index += 1
            finally:
                closed.append(True)

        with fail_after(1):
            pipeline = HASH.with_execution(concurrency=2, ordered=ordered)
            stream = pipeline(unbounded())
            first = await anext(stream)
            await stream.aclose()
            assert first.get("content")
            assert closed == [True]


def _fanned_in(names: tuple[str, ...]) -> Pipeline[dict[str, str]]:
    """Builds a pipeline whose single union node merges one branch per name."""
    branches = [
        ModuleNode(id=f"b{index}", name=name) for index, name in enumerate(names)
    ]
    ports = ["in" if index == 0 else f"in:{index}" for index in range(len(names))]
    edges = tuple(
        StreamEdge(Endpoint(branch.id, "out"), Endpoint(UNION_NODE.id, port))
        for branch, port in zip(branches, ports, strict=True)
    )
    flow = Workflow(
        nodes=[*branches, UNION_NODE],
        edges=edges,
        outputs={"default": Endpoint(UNION_NODE.id, "out")},
        input_schemas={},
    )
    return Pipeline[dict[str, str]](flow)


@pytest.fixture
def branch_log():
    """Registers slow async branch sources that log when each starts and ends."""
    log: list[tuple[str, str]] = []

    def build_branch(name: str):
        @tag_source
        async def branch(_items=None, **_):
            log.append(("start", name))
            await async_sleep(0.05)
            yield {"content": name}
            log.append(("end", name))

        return branch

    definitions = [
        build_async_definition(build_branch(name), name=name) for name in BRANCHES
    ]

    with registered_modules(*definitions):
        yield log


@pytest.mark.slow
@skipif_sync
class TestAsyncPipelineFanInParallel:
    @pytest.mark.parametrize("count", [2, 3])
    @pytest.mark.parametrize("ordered", [False, True])
    @pytest.mark.anyio
    async def test_fan_in_yields_every_branch(self, branch_log, ordered, count):
        branches = BRANCHES[:count]
        pipeline = _fanned_in(branches).with_execution(concurrency=2, ordered=ordered)
        items = [item async for item in pipeline]
        assert sorted(item["content"] for item in items) == sorted(branches)

    @pytest.mark.parametrize("ordered", [False, True])
    @pytest.mark.anyio
    async def test_branches_are_pulled_concurrently(self, branch_log, ordered):
        pipeline = _fanned_in(BRANCHES[:2]).with_execution(
            concurrency=2, ordered=ordered
        )
        assert len([item async for item in pipeline]) == 2
        assert [event for event, _ in branch_log[:2]] == ["start", "start"]

    @pytest.mark.parametrize(
        ("union", "count"), [(True, 4), (False, 1)], ids=["both", "one"]
    )
    @pytest.mark.anyio
    async def test_reads_of_one_split_source_share_its_context(self, union, count):
        var = ContextVar("var", default="unset")
        resets = []

        async def seed():
            token = var.set("set")

            try:
                yield {"n": 1, "v": var.get()}
                yield {"n": 2, "v": var.get()}
            finally:
                var.reset(token)
                resets.append(token)

        a, b = Pipeline().split()
        pipeline = (a.union(b) if union else a).with_execution(concurrency=2)

        items: list[dict[str, object]] = []

        async with pipeline.open(seed()) as stream:
            items = [dict(await anext(stream)) for _ in range(count)]

        rows = [{"n": 1, "v": "set"}, {"n": 2, "v": "set"}]
        assert items == (rows + rows)[:count]
        assert len(resets) == 1

    @pytest.mark.anyio
    async def test_more_branches_than_limit_stay_bounded(self, branch_log):
        pipeline = _fanned_in(BRANCHES).with_execution(concurrency=2)
        assert len([item async for item in pipeline]) == 3
        active, peak = 0, 0

        for event, _ in branch_log:
            active += 1 if event == "start" else -1
            peak = max(peak, active)

        assert peak == 2

    @pytest.mark.anyio
    async def test_a_join_read_ahead_yields_its_sequential_output(self):
        @tag_source
        async def keyed(_items=None, **_):
            for key in (1, 2, 3):
                await async_sleep(0)
                yield {"k": key, "a": key}

        @tag_source
        async def others(_items=None, **_):
            for key in (3, 1, 2):
                await async_sleep(0)
                yield {"k": key, "b": -key}

        sources = [ModuleNode(id="l", name="keyed"), ModuleNode(id="r", name="others")]
        join = ModuleNode(id="j", name="join", conf={"join_key": "k"})
        ports = ("in", "in:other")
        edges = tuple(
            StreamEdge(Endpoint(source.id, "out"), Endpoint(join.id, port))
            for source, port in zip(sources, ports, strict=True)
        )
        outputs = {"default": Endpoint(join.id, "out")}
        flow = Workflow(nodes=[*sources, join], edges=edges, outputs=outputs)
        pipeline = Pipeline(flow)
        definitions = (
            build_async_definition(keyed, name="keyed"),
            build_async_definition(others, name="others"),
        )

        with registered_modules(*definitions), fail_after(1):
            sequential = [item async for item in pipeline]
            parallel = pipeline.with_execution(concurrency=2)
            assert [item async for item in parallel] == sequential

        assert len(sequential) == 3

    @pytest.mark.anyio
    async def test_cancelling_a_pending_split_read_closes_its_source_cleanly(
        self, riko_warnings
    ):
        gate, reached, log = Event(), Event(), []

        @tag_source
        async def gated(_items=None, **_):
            try:
                for n in range(4):
                    if n == 1:
                        reached.set()
                        await gate.wait()

                    yield {"n": n}
            finally:
                log.append("close")

        source = ModuleNode(id="a", name="gated")
        split = ModuleNode(id="s", name="split", conf={"splits": 2})
        edges = (StreamEdge(Endpoint(source.id, "out"), Endpoint(split.id, "in")),)
        outputs = {"default": Endpoint(split.id, "out")}
        flow = Workflow(nodes=[source, split], edges=edges, outputs=outputs)
        reader = CancelScope()

        async def read(stream):
            with reader:
                await anext(stream)

        with (
            registered_modules(build_async_definition(gated, name="gated")),
            fail_after(2),
        ):
            pipeline = Pipeline(flow).with_execution(concurrency=2)

            async with maybe_aclosing(aiter(pipeline)) as stream:
                assert await anext(stream) == {"n": 0}

                async with create_task_group() as tg:
                    tg.start_soon(read, stream)
                    await reached.wait()
                    reader.cancel()

        assert log == ["close"]
        assert not riko_warnings.records

    @pytest.mark.anyio
    async def test_a_truncated_union_leaves_its_sibling_split_branch_whole(self):
        rows = ",".join(map(str, range(10)))
        first, second, third = tokenized(rows).split(3)
        truncated = Pipeline.union(first, second).truncate(conf={"count": 1})
        merged = Pipeline.union(truncated, third)
        pipeline = merged.with_execution(concurrency=2)

        with fail_after(1):
            contents = [item.get("content") async for item in pipeline]

        assert contents == ["0", *rows.split(",")]
