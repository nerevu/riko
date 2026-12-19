# vim: sw=4:ts=4:expandtab
"""Provides internal tests for worker pools and mapping policy."""

from __future__ import annotations

import pickle  # noqa: S403
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from contextlib import nullcontext, suppress
from contextvars import ContextVar
from dataclasses import replace
from functools import partial
from itertools import groupby, islice, repeat
from math import inf
from os import getpid, kill
from pathlib import Path
from signal import SIG_IGN, SIGTERM, signal
from threading import Barrier, Event, Timer, get_ident
from time import perf_counter, sleep
from typing import TYPE_CHECKING, cast

import pytest

from riko.bado._backend import CancelScope, async_sleep, fail_after, move_on_after
from riko.bado.itertools import aislice
from riko.base._config import get_worker_cnt
from riko.base._config import settings as config
from riko.base._exceptions import InvalidPipelineError, PipelineStateError
from riko.base._iterutils import flat_map, imap, imap_unordered
from riko.definitions import _settings as settings_module
from riko.definitions._context import Context
from riko.definitions._module_definition import ModuleDefinition
from riko.definitions._nodes import ModuleNode, StreamEdge
from riko.definitions._resource_definition import Resource
from riko.definitions._settings import AsyncPolicy, ExecutionSettings, SyncPolicy
from riko.definitions._workflow_definition import Workflow
from riko.execution import _concurrency, _sync_execution
from riko.execution._async_execution import AsyncExecution
from riko.execution._concurrency import _load_call, run_pickled_item
from riko.execution._pools import WorkerPool
from riko.execution._prepared import ExecutionPlan
from riko.execution._provenance import PLACEHOLDER
from riko.execution._sync_execution import SyncExecution
from riko.modules import join, union
from riko.runtime._pipeline import Pipeline
from riko.runtime._resolver import dispatcher
from riko.types._enums import Executor
from riko.types._feed import _ItemEnvelope
from riko.types._frozendict import freeze
from riko.types._workflow import Endpoint
from tests import async_test, get_envelope_values, skipif_sync
from tests._execution import (
    ITEMS,
    TWO_ITEMS,
    TWO_WORKERS,
    ThreadGauge,
    arun_plan,
    build_async_definition,
    build_chain_plan,
    build_definition_plan,
    build_dispatcher,
    build_sync_definition,
    build_workflow,
    echo_pipe,
    get_item_key,
    mark_async_loopable,
    mark_loopable,
    run_on_worker,
    run_plan,
    tag_source,
)
from tests._streams import AsyncPullLog, PullLog

if TYPE_CHECKING:
    from collections.abc import Generator, Iterator

    from riko.types._wrappers import Func


_INLINE = {"executor": "inline"}
_PROCESS = {"executor": "process"}
_THREAD = {"executor": "thread"}
_ITEM_LIMITS = ({"concurrency": 1}, {"concurrency": 2}, _THREAD)
_LONG_ITEMS = [{"x": x} for x in range(10_000)]
_FAN_ROWS = [{"n": n} for n in range(50)]
_CURRENT: ContextVar[object] = ContextVar("current", default=None)
TWO_PROCESSES = ExecutionSettings(executor="process", concurrency=2)
TOKEN_ROWS = freeze([{"content": f"{n}a,{n}b,{n}c"} for n in range(8)])
LIMIT = config.concurrency_limit
INLINE, THREAD, PROCESS = Executor.INLINE, Executor.THREAD, Executor.PROCESS
_INLINE_POLICY = SyncPolicy(INLINE, None)
THREADS, PROCS = get_worker_cnt(threads=True), get_worker_cnt(threads=False)


def _gen_current_twice(item, **_):
    token = _CURRENT.set(item["x"])

    try:
        yield {"x": _CURRENT.get()}
        yield {"x": _CURRENT.get()}
    finally:
        _CURRENT.reset(token)


def _pair(item: str) -> Iterator[str]:
    return iter((item, item))


class TestRunPickledItem:
    def test_pickled_call_is_unpickled_once_per_worker(self) -> None:
        _load_call.cache_clear()
        func = partial(run_pickled_item, pickle.dumps(_pair), "n", None)
        chars = enumerate("ab")
        a, b = (_ItemEnvelope.from_parent(PLACEHOLDER, "s", v, i) for i, v in chars)
        assert get_envelope_values(func(a)) == ["a", "a"]
        assert get_envelope_values(func(b)) == ["b", "b"]
        assert _load_call.cache_info()[:2] == (1, 1)


@pytest.fixture
def opened(monkeypatch):
    calls: list[tuple[Executor, int]] = []

    def record(executor, pool_type):
        def build(workers):
            calls.append((executor, workers))
            return pool_type(workers)

        return build

    thread, process = ThreadPoolExecutor, ProcessPoolExecutor
    monkeypatch.setattr(_sync_execution, "ThreadPoolExecutor", record(THREAD, thread))
    monkeypatch.setattr(
        _sync_execution, "ProcessPoolExecutor", record(PROCESS, process)
    )
    return calls


class _Unpicklable:
    """A pipe callable that raises a non-pickle error when pickled."""

    def __call__(self, item, **_):
        return iter([item])

    def __reduce__(self):
        raise RuntimeError("no pickling here")


def _loop_dispatcher():
    return build_dispatcher(
        build_sync_definition(echo_pipe, name="fakeloop"),
        build_async_definition(lambda item, **_: item, name="up"),
    )


def _resource_refusal() -> tuple[ExecutionPlan, Context | None]:
    # Of two unsafe nodes, the upstream one is reported however ids hash.
    binding = {"slot": "primary"}
    nodes = [ModuleNode(id=id_, name="hash", resources=binding) for id_ in "za"]
    edge = StreamEdge(Endpoint("z", "out"), Endpoint("a", "in"))
    flow = build_workflow(nodes, edges=(edge,), resources=("primary",))
    context = Context().with_resource("primary", Resource.from_external(object()))
    return ExecutionPlan.from_workflow(flow, dispatcher), context


def _embed_refusal() -> tuple[ExecutionPlan, Context | None]:
    node = ModuleNode(id="loop", name="fakeloop", embed={"name": "up", "conf": {}})
    flow = build_workflow([node])
    return ExecutionPlan.from_workflow(flow, dispatcher=_loop_dispatcher()), None


def _build_echo() -> Func[object]:
    """Builds a fresh, unpicklable copy of ``echo_pipe`` local to its caller."""

    def echo(item, **_):
        return echo_pipe(item)

    return echo


def _local_pipe_refusal(pipe=None) -> tuple[ExecutionPlan, Context | None]:
    sync_pipe = mark_loopable(pipe or _build_echo())
    definition = build_sync_definition(sync_pipe, name="local")
    plan = build_definition_plan(definition)
    return plan, None


PROCESS_REFUSALS = [
    pytest.param(_resource_refusal, "z", None, id="resource-node"),
    pytest.param(_embed_refusal, "loop", None, id="async-only-embed"),
    pytest.param(_local_pipe_refusal, "n", Exception, id="unpicklable-pipe"),
    pytest.param(
        lambda: _local_pipe_refusal(_Unpicklable()),
        "n",
        RuntimeError,
        id="any-pickling-failure",
    ),
]


SYNC_UNORDERED_SETTINGS = [
    pytest.param(ExecutionSettings(concurrency=2, ordered=False), id="thread"),
    pytest.param(
        ExecutionSettings(executor="process", concurrency=2, ordered=False),
        id="process-whole-items",
    ),
]


SYNC_POLICIES = [
    pytest.param({"concurrency": 1}, _INLINE_POLICY, id="one"),
    pytest.param(_INLINE, _INLINE_POLICY, id="inline"),
    pytest.param(_THREAD, SyncPolicy(THREAD, 1), id="thread"),
    pytest.param(_PROCESS, SyncPolicy(PROCESS, 1), id="process"),
    pytest.param({"concurrency": "auto"}, SyncPolicy(THREAD, THREADS), id="auto"),
    pytest.param({**_INLINE, "concurrency": 4}, _INLINE_POLICY, id="inline-4"),
    pytest.param({**_THREAD, "concurrency": 3}, SyncPolicy(THREAD, 3), id="thread-3"),
    pytest.param({**_PROCESS, "concurrency": 2}, SyncPolicy(PROCESS, 2), id="proc-2"),
    pytest.param(
        {**_THREAD, "concurrency": "auto"},
        SyncPolicy(THREAD, THREADS),
        id="thread-auto",
    ),
    pytest.param(
        {**_PROCESS, "concurrency": "auto"},
        SyncPolicy(PROCESS, PROCS),
        id="process-auto",
    ),
    pytest.param({**_INLINE, "concurrency": "auto"}, _INLINE_POLICY, id="inline-auto"),
    pytest.param({"concurrency": inf}, SyncPolicy(THREAD, THREADS), id="inf"),
    pytest.param(
        {**_THREAD, "concurrency": inf}, SyncPolicy(THREAD, THREADS), id="thread-inf"
    ),
    pytest.param(
        {**_PROCESS, "concurrency": inf}, SyncPolicy(PROCESS, PROCS), id="process-inf"
    ),
    pytest.param({**_INLINE, "concurrency": inf}, _INLINE_POLICY, id="inline-inf"),
]


@pytest.fixture
def released(monkeypatch):
    calls: list[str] = []
    close, terminate = WorkerPool.close, WorkerPool.terminate

    def record_close(self, *args):
        calls.append("close")
        close(self, *args)

    def record_terminate(self, *args):
        calls.append("terminate")
        terminate(self, *args)

    monkeypatch.setattr(WorkerPool, "close", record_close)
    monkeypatch.setattr(WorkerPool, "terminate", record_terminate)
    return calls


UNREAD_POOLS = [
    pytest.param(TWO_WORKERS, "_threads", id="thread"),
    pytest.param(TWO_PROCESSES, "_processes", id="process"),
]


class TestSyncPolicy:
    @pytest.mark.parametrize(("kwargs", "expected"), SYNC_POLICIES)
    def test_sync_policy_table(self, kwargs, expected) -> None:
        assert ExecutionSettings(**kwargs).sync_policy == expected

    def test_sync_run_without_settings_opens_no_pool(self, opened) -> None:
        plan = build_chain_plan("hash")
        assert len(run_plan(plan, seed=ITEMS)) == len(ITEMS)
        assert opened == []

    @pytest.mark.slow
    def test_sync_concurrency_maps_on_a_thread_pool(self, opened, released) -> None:
        plan = build_chain_plan("hash", "hash")
        expected = run_plan(plan, seed=ITEMS)
        result = run_plan(plan, settings=ExecutionSettings(concurrency=4), seed=ITEMS)

        assert Counter(map(get_item_key, result)) == Counter(
            map(get_item_key, expected)
        )
        assert opened == [(Executor.THREAD, 4)]
        assert released == ["close"]

    def test_sync_inline_executor_never_opens_a_pool(self, opened) -> None:
        plan = build_chain_plan("hash")
        settings = ExecutionSettings(executor="inline", concurrency=4)
        assert run_plan(plan, settings=settings, seed=ITEMS) == run_plan(
            plan, seed=ITEMS
        )
        assert opened == []

    @pytest.mark.slow
    @pytest.mark.timeout(8)
    def test_sync_process_executor_maps_items(self, opened) -> None:
        plan = build_chain_plan("hash")
        settings = TWO_PROCESSES
        result = run_plan(plan, settings=settings, seed=ITEMS)

        assert Counter(map(get_item_key, result)) == Counter(
            map(get_item_key, run_plan(plan, seed=ITEMS))
        )
        assert opened == [(Executor.PROCESS, 2)]

    @pytest.mark.slow
    @pytest.mark.timeout(8)
    def test_sync_process_executor_pickles_each_call_once(self, monkeypatch) -> None:
        payloads: list[bytes] = []
        real_dumps = pickle.dumps

        def dumps(obj):
            payloads.append(real_dumps(obj))
            return payloads[-1]

        monkeypatch.setattr(_concurrency.pickle, "dumps", dumps)
        plan = build_chain_plan("hash")
        result = run_plan(plan, settings=TWO_PROCESSES, seed=ITEMS)
        assert len(result) == len(ITEMS)
        assert len(payloads) == 1

    def test_sync_non_loopable_node_is_never_mapped(self, opened) -> None:
        plan = build_chain_plan("count")
        assert run_plan(
            plan, settings=ExecutionSettings(concurrency=4), seed=ITEMS
        ) == [{"count": 20}]
        assert opened == []

    @pytest.mark.parametrize("executor", ["thread", "process"])
    def test_sync_node_with_stream_input_is_never_mapped(
        self, opened, executor
    ) -> None:
        # Such a node runs in-process, so the process executor does not refuse its
        # resources.
        def joiner(items, side=None, **_):
            yield from items

            if side is not None:
                yield from side

        @tag_source
        def source(_items=None, **_):
            yield {"t": "side"}

        dispatcher = build_dispatcher(
            build_sync_definition(source, name="side"),
            build_sync_definition(mark_loopable(joiner), name="joiner"),
        )
        side = ModuleNode(id="s", name="side")
        joined = ModuleNode(id="j", name="joiner", resources={"slot": "primary"})
        edge = StreamEdge(Endpoint("s", "out"), Endpoint("j", "in:side"))
        flow = build_workflow([side, joined], edges=(edge,), resources=("primary",))
        plan = ExecutionPlan.from_workflow(flow, dispatcher=dispatcher)
        context = Context().with_resource("primary", Resource.from_external(object()))
        settings = ExecutionSettings(executor=executor, concurrency=4)
        result: list = []

        with SyncExecution(context, settings=settings) as execution:
            result = list(execution.run(plan, seed=[{"t": "main"}]))

        assert result == [{"t": "main"}, {"t": "side"}]
        assert opened == []

    @pytest.mark.slow
    def test_sync_pool_terminates_when_the_stream_is_closed_early(
        self, released
    ) -> None:
        started, gate = Event(), Event()

        def slow(item, **_):
            if item["x"] == 1:
                started.set()
                gate.wait(timeout=2)

            return iter([item])

        plan = build_definition_plan(
            build_sync_definition(mark_loopable(slow), name="slow")
        )

        with SyncExecution(settings=TWO_WORKERS) as execution:
            stream = cast("Generator", execution.run(plan, seed=ITEMS))
            next(stream)
            assert started.wait(timeout=2)
            Timer(0.2, gate.set).start()
            stream.close()

        assert released == ["terminate"]

    @pytest.mark.slow
    def test_sync_closed_early_releases_resources_after_busy_threads(self) -> None:
        events: list[str] = []
        started, gate = Event(), Event()

        def slow(item, resources=None, **_):
            if item["x"] == 1:
                started.set()
                gate.wait(timeout=2)
                events.append("worker done")

            return iter([item])

        dispatcher = build_dispatcher(
            build_sync_definition(mark_loopable(slow), name="slow")
        )
        node = ModuleNode(id="s", name="slow", resources={"slot": "primary"})
        flow = build_workflow([node], resources=("primary",))
        plan = ExecutionPlan.from_workflow(flow, dispatcher=dispatcher)
        cleanup = lambda _: events.append("cleanup")
        resource = Resource.from_factory(object, cleanup=cleanup)
        context = Context().with_resource("primary", resource)
        settings = TWO_WORKERS

        with SyncExecution(context, settings=settings) as execution:
            stream = cast("Generator", execution.run(plan, seed=ITEMS))
            next(stream)
            assert started.wait(timeout=2)
            Timer(0.2, gate.set).start()
            stream.close()

        assert events == ["worker done", "cleanup"]

    @pytest.mark.slow
    @pytest.mark.parametrize("ordered", [False, True])
    def test_sync_chained_mapping_reads_the_source_on_demand(self, ordered) -> None:
        source = PullLog(_LONG_ITEMS)
        concurrency = 2
        plan = build_chain_plan("hash", "hash")
        settings = ExecutionSettings(concurrency=concurrency, ordered=ordered)

        def consume() -> None:
            with SyncExecution(settings=settings) as execution:
                stream = cast("Generator", execution.run(plan, seed=source))
                next(stream)
                stream.close()

        assert not run_on_worker(consume).is_alive(), (
            "chained mapped nodes deadlocked on the shared pool"
        )
        assert len(source.pulled) <= 2 * concurrency + 1

    @pytest.mark.parametrize(("settings", "workers"), UNREAD_POOLS)
    def test_sync_mapping_waits_for_the_first_pull(self, settings, workers) -> None:
        plan = build_chain_plan("hash")

        with SyncExecution(settings=settings) as execution:
            execution.run(plan, seed=ITEMS)
            pool = execution._pool
            assert pool is not None
            assert not getattr(pool.pool, workers)

    @pytest.mark.slow
    @pytest.mark.parametrize("failing", [{0}, {0, 1}], ids=["once", "twice"])
    @pytest.mark.parametrize("ordered", [False, True])
    def test_sync_pool_terminates_when_a_mapped_item_fails(
        self, released, ordered, failing
    ) -> None:
        gate = Event()

        def explode(item, **_):
            if (x := item["x"]) in failing:
                if x != min(failing):
                    gate.wait(timeout=2)

                raise ValueError(f"boom {x}")

            return iter([item])

        plan = build_definition_plan(
            build_sync_definition(mark_loopable(explode), name="explode")
        )
        settings = ExecutionSettings(concurrency=2, ordered=ordered)

        with SyncExecution(settings=settings) as execution:
            with pytest.raises(ValueError, match=r"^boom 0$") as info:
                list(execution.run(plan, seed=ITEMS))

            gate.set()
            assert getattr(info.value, "__notes__", None) is None

        assert released == ["terminate"]

    @pytest.mark.slow
    @pytest.mark.parametrize("ordered", [False, True])
    def test_sync_closing_early_closes_read_ahead_item_streams(self, ordered) -> None:
        logs = [PullLog(_FAN_ROWS) for _ in range(3)]
        gate = Event()
        barrier = Barrier(3, timeout=2)
        waits: list[bool] = []

        def fan(item, **_):
            barrier.wait()

            if item["x"] == 2:
                waits.append(gate.wait(timeout=2))

            yield from logs[item["x"]]

        plan = build_definition_plan(
            build_sync_definition(mark_loopable(fan), name="fan")
        )
        settings = ExecutionSettings(concurrency=3, ordered=ordered)

        with SyncExecution(settings=settings) as execution:
            stream = cast("Generator", execution.run(plan, seed=ITEMS[:3]))
            next(stream)
            stream.close()
            gate.set()

        assert waits == [True]
        assert [log.closed for log in logs] == [True, True, True]

    @pytest.mark.parametrize("ordered", [False, True])
    def test_sync_pool_opens_at_most_a_window_of_item_streams(self, ordered) -> None:
        gauge = ThreadGauge()

        def fan(item, **_):
            with gauge.held():
                yield from (item, item)

        plan = build_definition_plan(
            build_sync_definition(mark_loopable(fan), name="fan")
        )
        settings = ExecutionSettings(concurrency=2, ordered=ordered)
        assert len(run_plan(plan, settings=settings, seed=ITEMS)) == 2 * len(ITEMS)
        assert gauge.peak <= 2

    @pytest.mark.slow
    @pytest.mark.timeout(8)
    @pytest.mark.parametrize("settings", SYNC_UNORDERED_SETTINGS)
    def test_sync_unordered_mapping_keeps_each_items_output_together(
        self, settings
    ) -> None:
        plan = build_chain_plan("tokenizer")
        result = run_plan(plan, settings=settings, seed=TOKEN_ROWS)
        items = [key for key, _ in groupby(row["content"][0] for row in result)]
        assert sorted(items) == [row["content"][0] for row in TOKEN_ROWS]

    @pytest.mark.parametrize(("build", "node", "cause"), PROCESS_REFUSALS)
    def test_process_executor_refuses_an_unsafe_node(
        self, monkeypatch, opened, build, node, cause
    ) -> None:
        monkeypatch.setattr(_sync_execution, "start_blocking_portal", lambda: None)
        plan, context = build()
        settings = TWO_PROCESSES
        execution = SyncExecution(context, settings=settings)

        with (
            execution,
            pytest.raises(
                InvalidPipelineError, match=f"node '{node}' cannot run"
            ) as info,
        ):
            execution.run(plan, seed=ITEMS)

        assert cause is None or isinstance(info.value.__cause__, cause)
        assert opened == []

    def test_sync_sequential_run_has_no_worker_pool(self) -> None:
        with SyncExecution() as execution, pytest.raises(PipelineStateError):
            execution._build_pool()

    def test_sync_mapped_node_output_streams_before_the_item_completes(self) -> None:
        outputs = PullLog(_FAN_ROWS)

        def fan(item, **_):
            yield from outputs

        plan = build_definition_plan(
            build_sync_definition(mark_loopable(fan), name="fan")
        )

        with SyncExecution(settings=TWO_WORKERS) as execution:
            stream = cast("Generator", execution.run(plan, seed=[{"x": 0}]))
            next(stream)
            assert len(outputs.pulled) < 50
            stream.close()

    @pytest.mark.parametrize("ordered", [True, False], ids=["ordered", "unordered"])
    def test_sync_mapped_node_keeps_one_context_across_an_item_s_results(
        self, ordered
    ) -> None:
        plan = build_definition_plan(
            build_sync_definition(mark_loopable(_gen_current_twice), name="fan")
        )
        settings = ExecutionSettings(executor="thread", concurrency=2, ordered=ordered)

        with SyncExecution(settings=settings) as execution:
            result = list(execution.run(plan, seed=TWO_ITEMS))
            assert sorted(item["x"] for item in result) == [0, 0, 1, 1]

    @skipif_sync
    @pytest.mark.parametrize("stop", [2, 1], ids=["drained", "closed-early"])
    def test_sync_seed_keeps_one_context_across_an_async_only_node_s_reads(
        self, stop
    ) -> None:
        resets: list[bool] = []

        def seed():
            token = _CURRENT.set("S")

            try:
                yield {"x": _CURRENT.get()}
                yield {"x": _CURRENT.get()}
            finally:
                resets.append(_CURRENT.reset(token) is None)

        async def whole(items, **_):
            async for item in items:
                yield item

        plan = build_definition_plan(build_async_definition(whole, name="whole"))

        with SyncExecution(settings=TWO_WORKERS) as execution:
            stream = cast("Generator", execution.run(plan, seed=seed()))
            result = list(islice(stream, stop))
            stream.close()
            assert [item["x"] for item in result] == ["S", "S"][:stop]

        assert resets == [True]

    @pytest.mark.parametrize("ordered", [True, False], ids=["ordered", "unordered"])
    def test_sync_mapped_node_sees_the_caller_s_context_in_isolation(
        self, ordered
    ) -> None:
        def fan(item, **_):
            seen = _CURRENT.get()
            _CURRENT.set(item["x"])
            yield {"x": seen}

        plan = build_definition_plan(
            build_sync_definition(mark_loopable(fan), name="fan")
        )
        settings = ExecutionSettings(executor="thread", concurrency=2, ordered=ordered)
        token = _CURRENT.set("caller")

        try:
            with SyncExecution(settings=settings) as execution:
                result = list(execution.run(plan, seed=TWO_ITEMS))
                assert [item["x"] for item in result] == ["caller", "caller"]
                assert _CURRENT.get() == "caller"
        finally:
            _CURRENT.reset(token)


def _mark_and_block(directory: str) -> None:
    staged = Path(directory, f"{getpid()}.tmp")
    staged.write_text("")
    staged.replace(staged.with_suffix(".pid"))
    sleep(5)


def _fail_on_second_read() -> Iterator[int]:
    yield 0
    raise ValueError("boom")


POOL_MAPPERS = [
    pytest.param(imap, id="ordered"),
    pytest.param(imap_unordered, id="unordered"),
]


class TestPoolMapping:
    """Mapping on a worker pool closes the results no consumer will read."""

    @pytest.mark.parametrize("mapper", POOL_MAPPERS)
    def test_closing_a_mapper_closes_its_read_ahead_results(self, mapper) -> None:
        logs = [PullLog(_FAN_ROWS) for _ in range(3)]
        barrier = Barrier(3, timeout=2)

        def open_item(index: int) -> PullLog[dict[str, int]]:
            barrier.wait()
            return logs[index]

        with ThreadPoolExecutor(3) as pool:
            mapped = mapper(pool, open_item, range(3), 3)
            next(mapped)
            mapped.close()

        assert sum(log.closed for log in logs) == 2

    def test_a_failing_read_ahead_close_is_logged(self, caplog) -> None:
        barrier = Barrier(2, timeout=2)

        class _FailingClose(PullLog[dict[str, int]]):
            def close(self) -> None:
                raise OSError("close failed")

        def open_item(index: int) -> PullLog[dict[str, int]]:
            barrier.wait()
            return _FailingClose(_FAN_ROWS)

        with caplog.at_level("WARNING", logger="riko"), ThreadPoolExecutor(2) as pool:
            mapped = cast("Generator", imap(pool, open_item, range(2), 2))
            next(mapped)
            mapped.close()

        assert any("read-ahead" in record.getMessage() for record in caplog.records)

    def test_a_failed_read_closes_the_read_ahead_results(self) -> None:
        logs = [PullLog(_FAN_ROWS) for _ in range(3)]
        barrier = Barrier(3, timeout=2)

        def open_item(index: int) -> Iterator[object]:
            barrier.wait()
            return _fail_on_second_read() if index == 0 else logs[index]

        with (
            ThreadPoolExecutor(3) as pool,
            pytest.raises(ValueError, match="boom") as info,
        ):
            list(flat_map(open_item, range(3), pool=pool, buffer=3))

        assert info.traceback
        assert [log.closed for log in logs[1:]] == [True, True]


POOL_RELEASES = [
    pytest.param(lambda pool: pool.submit(abs, -1).result(), "close", id="settled"),
    pytest.param(
        lambda pool: pool.submit(int, "x").exception(), "terminate", id="failed"
    ),
    pytest.param(lambda pool: pool.submit(sleep, 0.1), "terminate", id="pending"),
]


class TestPoolLifetime:
    """``WorkerPool`` decides how its pool is released."""

    @pytest.mark.parametrize("wait", [True, False])
    @pytest.mark.parametrize(("use", "release"), POOL_RELEASES)
    def test_shutdown_waits_only_when_every_call_settled(
        self, released, use, release, wait
    ) -> None:
        pool = WorkerPool(ThreadPoolExecutor(1))
        use(pool)
        pool.shutdown(wait)
        pool.shutdown(wait)
        assert released == [release]

    @pytest.mark.timeout(1)
    def test_shutdown_without_wait_leaves_running_work(self, released) -> None:
        gate = Event()
        pool = WorkerPool(ThreadPoolExecutor(1))
        future = pool.submit(gate.wait)

        try:
            pool.shutdown(wait=False)
            assert (released, future.done()) == (["terminate"], False)
        finally:
            gate.set()

        assert future.result() is True

    @pytest.mark.slow
    @pytest.mark.timeout(2)
    def test_terminate_without_wait_leaves_a_stuck_worker_running(self) -> None:
        pool = ProcessPoolExecutor(1, initializer=signal, initargs=(SIGTERM, SIG_IGN))
        lifetime = WorkerPool(pool, timeout=0)
        lifetime.submit(int).result(timeout=1)
        (worker,) = pool._processes.values()
        pool.submit(sleep, 5)

        try:
            lifetime.terminate(wait=False)
            assert worker.is_alive()
        finally:
            worker.kill()
            worker.join()

    def test_submit_after_shutdown_raises(self, released) -> None:
        pool = WorkerPool(ThreadPoolExecutor(1))
        pool.shutdown()

        with pytest.raises(RuntimeError, match="after shutdown"):
            pool.submit(abs, -1)

        assert released == ["close"]

    @pytest.mark.slow
    @pytest.mark.timeout(8)
    def test_terminate_with_no_timeout_waits_for_the_worker_to_exit(self) -> None:
        pool = ProcessPoolExecutor(1)
        lifetime = WorkerPool(pool, timeout=inf)
        lifetime.submit(int).result(timeout=1)
        (worker,) = pool._processes.values()
        pool.submit(sleep, 5)
        sleep(0.2)
        assert not run_on_worker(lifetime.terminate).is_alive()
        assert (worker.is_alive(), worker.exitcode) == (False, -SIGTERM)

    @pytest.mark.slow
    @pytest.mark.timeout(10)
    def test_terminate_kills_every_stuck_worker_within_one_timeout(
        self, tmp_path: Path
    ) -> None:
        workers, timeout = 3, 0.5
        pool = ProcessPoolExecutor(
            workers, initializer=signal, initargs=(SIGTERM, SIG_IGN)
        )
        lifetime = WorkerPool(pool, timeout=timeout)

        for _ in range(workers):
            lifetime.submit(_mark_and_block, str(tmp_path))

        deadline = perf_counter() + 4

        while len(list(tmp_path.glob("*.pid"))) < workers:
            assert perf_counter() < deadline
            sleep(0.01)

        start = perf_counter()
        lifetime.terminate()
        assert perf_counter() - start < timeout + 1

        for marker in tmp_path.glob("*.pid"):
            with pytest.raises(ProcessLookupError):
                kill(int(marker.stem), 0)


ASYNC_POLICIES = [
    pytest.param({}, AsyncPolicy(1, False), id="default"),
    pytest.param(_INLINE, AsyncPolicy(1, True), id="inline"),
    pytest.param(_THREAD, AsyncPolicy(1, False), id="thread"),
    pytest.param({"concurrency": "auto"}, AsyncPolicy(LIMIT, False), id="auto"),
    pytest.param({**_INLINE, "concurrency": 3}, AsyncPolicy(3, True), id="inline-3"),
    pytest.param({**_THREAD, "concurrency": 3}, AsyncPolicy(3, False), id="thread-3"),
    pytest.param(
        {**_INLINE, "concurrency": "auto"}, AsyncPolicy(LIMIT, True), id="inline-auto"
    ),
    pytest.param({"concurrency": inf}, AsyncPolicy(inf, False), id="inf"),
    pytest.param(
        {**_INLINE, "concurrency": inf}, AsyncPolicy(inf, True), id="inline-inf"
    ),
]


def _thread_probe():
    threads: list[int] = []

    def probe(item, **_):
        threads.append(get_ident())
        return iter([item])

    definition = build_sync_definition(mark_loopable(probe), name="probe")
    return threads, build_definition_plan(definition)


def _map_probe(barrier: Barrier | None = None):
    threads: list[int] = []

    def probe(item):
        threads.append(get_ident())

        if barrier is not None:
            barrier.wait()

        return item

    return threads, Pipeline().map(probe).workflow


# A mappable node, one that reads its whole input in one call, and no nodes.
PROCESS_REFUSED_PLANS = [
    pytest.param(_thread_probe, id="mappable"),
    pytest.param(lambda: ([], build_chain_plan("reverse")), id="whole-input"),
    pytest.param(lambda: ([], build_chain_plan()), id="empty"),
]

EARLY_CLOSE_READS = [
    pytest.param(False, None, ([{"x": 0}],), id="unordered"),
    pytest.param(True, 0.2, ([], [{"x": 0}]), id="ordered"),
]


# Each row: a fan-in module, its named input port, its conf, and what it yields when
# the sources on ``in``, that named port, and ``in:1`` count from 0, 10, and 20.
MIXED_PORT_FAN_INS = [
    pytest.param(
        union,
        "in:extra",
        {},
        [{"n": 0, "k": 0}, {"n": 1, "k": 1}, {"n": 20, "k": 0}, {"n": 21, "k": 1}],
        id="union",
    ),
    pytest.param(
        join,
        "in:other",
        {"join_key": "k"},
        [{"n": 10, "k": 0}, {"n": 11, "k": 1}],
        id="join",
    ),
]


def _build_gauged_fan(gauge: ThreadGauge) -> ModuleDefinition:
    def fan(item, **_):
        with gauge.held():
            yield from (item, item)

    return build_sync_definition(mark_loopable(fan), name="fan")


def _build_async_gauged_fan(gauge: ThreadGauge) -> ModuleDefinition:
    async def fan(item, **_):
        with gauge.held():
            yield item
            yield item

    return build_async_definition(mark_async_loopable(fan), name="fan")


GAUGED_FANS = [
    pytest.param(_build_gauged_fan, id="sync-only"),
    pytest.param(_build_async_gauged_fan, id="async"),
]
PAUSED_CLOSE_LIMITS = [
    pytest.param({"concurrency": 1, "ordered": False}, id="unordered-1"),
    pytest.param({"concurrency": 2, "ordered": False}, id="unordered-2"),
    pytest.param({"concurrency": 2}, id="ordered-2"),
]


class TestAsyncPolicy:
    @pytest.mark.parametrize(("kwargs", "expected"), ASYNC_POLICIES)
    def test_async_policy_table(self, kwargs, expected) -> None:
        assert ExecutionSettings(**kwargs).async_policy == expected

    @async_test
    async def test_async_concurrency_collects_async_iterable_results(self) -> None:
        async def twice(item, **_):
            yield item
            yield item

        definition = build_async_definition(mark_async_loopable(twice), name="twice")
        plan = build_definition_plan(definition)
        result = await arun_plan(plan, settings=TWO_WORKERS, seed=ITEMS)

        assert Counter(map(get_item_key, result)) == Counter(
            map(get_item_key, ITEMS * 2)
        )

    @async_test
    async def test_infinite_concurrency_limit_maps_without_a_cap(
        self, monkeypatch
    ) -> None:
        monkeypatch.setattr(
            settings_module, "config", replace(config, concurrency_limit=inf)
        )

        async def echo(item, **_):
            return iter([item])

        definition = build_async_definition(mark_async_loopable(echo), name="echo")
        plan = build_definition_plan(definition)
        settings = ExecutionSettings(concurrency="auto")
        result = await arun_plan(plan, settings=settings, seed=ITEMS)

        assert settings.async_policy.limit == inf
        assert Counter(map(get_item_key, result)) == Counter(map(get_item_key, ITEMS))

    @async_test
    async def test_async_concurrency_is_one_ceiling_across_nodes(self) -> None:
        active = peak = 0

        async def slow(item, **_):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await async_sleep(0.01)
            active -= 1
            return iter([item])

        definition = build_async_definition(mark_async_loopable(slow), name="slow")
        nodes = [ModuleNode(id="a", name="slow"), ModuleNode(id="b", name="slow")]
        plan = ExecutionPlan.from_workflow(
            Workflow().with_nodes(*nodes), dispatcher=build_dispatcher(definition)
        )
        result = await arun_plan(
            plan, settings=ExecutionSettings(concurrency=3), seed=ITEMS
        )

        assert Counter(map(get_item_key, result)) == Counter(map(get_item_key, ITEMS))
        assert 1 < peak <= 3

    @async_test
    async def test_async_concurrency_runs_sync_pipes_on_worker_threads(self) -> None:
        threads, plan = _thread_probe()
        result = await arun_plan(plan, settings=TWO_WORKERS, seed=ITEMS)

        assert Counter(map(get_item_key, result)) == Counter(map(get_item_key, ITEMS))
        assert len(threads) == len(ITEMS)
        assert get_ident() not in threads

    @async_test
    async def test_async_inline_executor_runs_sync_pipes_on_the_loop_thread(
        self,
    ) -> None:
        threads, plan = _thread_probe()
        settings = ExecutionSettings(executor="inline", concurrency=2)
        result = await arun_plan(plan, settings=settings, seed=ITEMS)

        assert Counter(map(get_item_key, result)) == Counter(map(get_item_key, ITEMS))
        assert set(threads) == {get_ident()}

    @async_test
    async def test_async_concurrency_runs_sync_map_calls_on_worker_threads(
        self,
    ) -> None:
        threads, flow = _map_probe(Barrier(3, timeout=2))
        settings = ExecutionSettings(concurrency=3)
        result = await arun_plan(flow, settings=settings, seed=ITEMS[:6])

        assert Counter(map(get_item_key, result)) == Counter(
            map(get_item_key, ITEMS[:6])
        )
        assert get_ident() not in threads

    @async_test
    async def test_async_inline_executor_runs_sync_map_calls_on_the_loop_thread(
        self,
    ) -> None:
        threads, flow = _map_probe()
        settings = ExecutionSettings(executor="inline", concurrency=2)
        result = await arun_plan(flow, settings=settings, seed=ITEMS)

        assert Counter(map(get_item_key, result)) == Counter(map(get_item_key, ITEMS))
        assert set(threads) == {get_ident()}

    @pytest.mark.parametrize("build", PROCESS_REFUSED_PLANS)
    @async_test
    async def test_async_run_refuses_the_process_executor(self, build) -> None:
        threads, plan = build()
        settings = TWO_PROCESSES

        async with AsyncExecution(settings=settings) as execution:
            with pytest.raises(InvalidPipelineError, match="synchronous execution"):
                await execution.arun(plan, seed=ITEMS)

        assert threads == []

    @pytest.mark.timeout(2)
    @pytest.mark.parametrize(("ordered", "timeout", "allowed"), EARLY_CLOSE_READS)
    @async_test
    async def test_async_closing_a_mapped_stream_early_cancels_its_calls(
        self, ordered, timeout, allowed
    ) -> None:
        started: list[int] = []
        stopped: list[int] = []
        read: list[object] = []

        async def stall(item, **_):
            if item["x"] == 0:
                return iter([item])

            started.append(item["x"])

            try:
                await async_sleep(inf)
            finally:
                stopped.append(item["x"])

        definition = build_async_definition(mark_async_loopable(stall), name="stall")
        plan = build_definition_plan(definition)
        settings = ExecutionSettings(concurrency=3, ordered=ordered)

        with fail_after(1):
            async with AsyncExecution(settings=settings) as execution:
                stream = await execution.arun(plan, seed=ITEMS[:5])

                scope = nullcontext() if timeout is None else fail_after(timeout)

                with suppress(TimeoutError), scope:
                    read.append(await anext(stream))

                await stream.aclose()  # pyright: ignore[reportAttributeAccessIssue]
                assert read in allowed
                assert started
                assert sorted(stopped) == sorted(started)

    @pytest.mark.parametrize(("module", "port", "conf", "expected"), MIXED_PORT_FAN_INS)
    @async_test
    async def test_async_concurrent_fan_in_keeps_each_input_on_its_port(
        self, module, port, conf, expected
    ) -> None:
        starts = (0, 10, 20)

        def build_source(start: int) -> ModuleDefinition:
            @tag_source
            def src(_items=None, **_):
                yield from ({"n": start + n, "k": n} for n in range(2))

            return build_sync_definition(src, name=f"s{start}")

        dispatcher = build_dispatcher(
            *map(build_source, starts),
            ModuleDefinition(
                name="fan_in", sync_pipe=module.pipe, async_pipe=module.async_pipe
            ),
        )
        sources = [ModuleNode(id=f"s{start}", name=f"s{start}") for start in starts]
        edges = tuple(
            StreamEdge(Endpoint(source.id, "out"), Endpoint("f", target))
            for source, target in zip(sources, ("in", port, "in:1"), strict=True)
        )
        fan_in = ModuleNode(id="f", name="fan_in", conf=conf)
        flow = build_workflow([*sources, fan_in], edges=edges)
        plan = ExecutionPlan.from_workflow(flow, dispatcher=dispatcher)

        with fail_after(2):
            result = await arun_plan(plan, settings=ExecutionSettings(concurrency=4))

        assert result == expected

    @pytest.mark.parametrize("is_async", [True, False], ids=["async", "sync"])
    @pytest.mark.parametrize("ordered", [True, False], ids=["ordered", "unordered"])
    @pytest.mark.parametrize("kwargs", _ITEM_LIMITS)
    @async_test
    async def test_async_mapped_node_keeps_one_context_across_an_item_s_results(
        self, kwargs, ordered, is_async
    ) -> None:
        async def fan(item, **_):
            token = _CURRENT.set(item["x"])

            try:
                with CancelScope():
                    yield {"x": _CURRENT.get()}
                    await async_sleep(0)
                    yield {"x": _CURRENT.get()}
            finally:
                _CURRENT.reset(token)

        if is_async:
            definition = build_async_definition(mark_async_loopable(fan), name="fan")
        else:
            definition = build_sync_definition(mark_loopable(_gen_current_twice))

        plan = build_definition_plan(definition)
        settings = ExecutionSettings(**kwargs, ordered=ordered)

        with fail_after(2):
            result = await arun_plan(plan, seed=TWO_ITEMS, settings=settings)

        assert sorted(item["x"] for item in result) == [0, 0, 1, 1]

    @pytest.mark.parametrize("stop", [3, 1], ids=["drained", "closed-early"])
    @async_test
    async def test_async_sync_only_stream_node_keeps_one_context_across_its_reads(
        self, stop
    ) -> None:
        resets: list[bool] = []

        def whole(_items=None, **_):
            token = _CURRENT.set("W")

            try:
                for _ in range(3):
                    yield {"x": _CURRENT.get()}
            finally:
                resets.append(_CURRENT.reset(token) is None)

        plan = build_definition_plan(
            build_sync_definition(tag_source(whole), name="whole")
        )

        with fail_after(2):
            async with AsyncExecution(settings=TWO_WORKERS) as execution:
                stream = await execution.arun(plan)
                result = [item async for item in aislice(stream, stop)]
                await stream.aclose()  # pyright: ignore[reportAttributeAccessIssue]
                assert [item["x"] for item in result] == ["W", "W", "W"][:stop]

        assert resets == [True]

    @pytest.mark.parametrize("is_async", [True, False], ids=["async", "sync"])
    @pytest.mark.parametrize("kwargs", PAUSED_CLOSE_LIMITS)
    @async_test
    async def test_async_mapped_node_closes_an_item_in_its_task_after_a_pause(
        self, kwargs, is_async
    ) -> None:
        resets: list[bool] = []

        def record_reset(token) -> None:
            try:
                _CURRENT.reset(token)
            except ValueError:
                resets.append(False)
            else:
                resets.append(True)

        async def fan(item, **_):
            token = _CURRENT.set(item["x"])

            try:
                for _ in range(3):
                    yield {"x": _CURRENT.get()}
                    await async_sleep(0.01)
            finally:
                record_reset(token)

        def sync_fan(item, **_):
            token = _CURRENT.set(item["x"])

            try:
                for _ in range(3):
                    yield {"x": _CURRENT.get()}
                    sleep(0.01)
            finally:
                record_reset(token)

        if is_async:
            definition = build_async_definition(mark_async_loopable(fan), name="fan")
        else:
            definition = build_sync_definition(mark_loopable(sync_fan), name="fan")

        plan = build_definition_plan(definition)

        with fail_after(2):
            async with AsyncExecution(
                settings=ExecutionSettings(**kwargs)
            ) as execution:
                stream = await execution.arun(plan, seed=[{"x": x} for x in range(3)])
                await anext(stream)
                await anext(stream)
                await async_sleep(0.05)
                await stream.aclose()  # pyright: ignore[reportAttributeAccessIssue]

        assert resets
        assert all(resets)

    @pytest.mark.parametrize("kwargs", _ITEM_LIMITS)
    @async_test
    async def test_async_mapped_node_output_streams_before_the_item_completes(
        self, kwargs
    ) -> None:
        outputs = AsyncPullLog(_FAN_ROWS)

        async def fan(item, **_):
            async for output in outputs:
                yield output

        plan = build_definition_plan(
            build_async_definition(mark_async_loopable(fan), name="fan")
        )
        settings = ExecutionSettings(**kwargs)
        pulled_before_first: int | None = None

        async with AsyncExecution(settings=settings) as execution:
            stream = await execution.arun(plan, seed=[{"x": 0}])
            await anext(stream)
            pulled_before_first = len(outputs.pulled)
            await stream.aclose()  # pyright: ignore[reportAttributeAccessIssue]

        assert pulled_before_first is not None
        assert pulled_before_first < 50

    @pytest.mark.parametrize("kwargs", _ITEM_LIMITS)
    @async_test
    async def test_async_mapped_sync_node_reads_endless_items_on_demand(
        self, kwargs
    ) -> None:
        def endless(item, **_):
            yield from repeat(item)

        plan = build_definition_plan(
            build_sync_definition(mark_loopable(endless), name="endless")
        )

        settings = ExecutionSettings(**kwargs)

        with fail_after(1):
            async with AsyncExecution(settings=settings) as execution:
                stream = await execution.arun(plan, seed=ITEMS[:2])
                assert await anext(stream) in ITEMS[:2]
                await stream.aclose()  # pyright: ignore[reportAttributeAccessIssue]

    @pytest.mark.parametrize("ordered", [False, True])
    @pytest.mark.parametrize("build", GAUGED_FANS)
    @async_test
    async def test_async_mapping_opens_at_most_a_limit_of_item_streams(
        self, build, ordered
    ) -> None:
        gauge = ThreadGauge()
        plan = build_definition_plan(build(gauge))
        settings = ExecutionSettings(concurrency=2, ordered=ordered)
        assert len(await arun_plan(plan, settings=settings, seed=ITEMS)) == 40
        assert gauge.peak <= 2

    @pytest.mark.slow
    @pytest.mark.parametrize("ordered", [False, True])
    @async_test
    async def test_async_closing_during_a_worker_trip_closes_its_item_stream(
        self, ordered
    ) -> None:
        gate = Event()
        logs: list[PullLog[dict[str, int]]] = []

        def open_log(item, **_):
            gate.wait(timeout=2)
            log = PullLog(_FAN_ROWS)
            logs.append(log)
            return log

        plan = build_definition_plan(
            build_sync_definition(mark_loopable(open_log), name="open")
        )
        settings = ExecutionSettings(concurrency=2, ordered=ordered)

        async with AsyncExecution(settings=settings) as execution:
            stream = await execution.arun(plan, seed=ITEMS[:2])

            with move_on_after(1):
                await anext(stream)

            Timer(0.2, gate.set).start()
            await stream.aclose()  # pyright: ignore[reportAttributeAccessIssue]

        assert logs
        assert [log.closed for log in logs] == [True] * len(logs)

    @pytest.mark.parametrize("ordered", [False, True])
    @async_test
    async def test_async_closing_after_a_read_closes_read_ahead_item_streams(
        self, ordered
    ) -> None:
        logs = [PullLog(_FAN_ROWS) for _ in range(2)]

        def fan(item, **_):
            yield from logs[item["x"]]

        plan = build_definition_plan(
            build_sync_definition(mark_loopable(fan), name="fan")
        )
        settings = ExecutionSettings(concurrency=2, ordered=ordered)

        async with AsyncExecution(settings=settings) as execution:
            stream = await execution.arun(plan, seed=ITEMS[:2])
            await anext(stream)
            await stream.aclose()  # pyright: ignore[reportAttributeAccessIssue]

        opened = [log for log in logs if log.pulled]
        assert opened
        assert [log.closed for log in opened] == [True] * len(opened)

    @pytest.mark.parametrize("ordered", [False, True])
    @async_test
    async def test_async_second_item_failure_keeps_the_first_error(
        self, ordered
    ) -> None:
        gate = Event()

        def explode(item, **_):
            if item["x"] == 0:
                Timer(0.2, gate.set).start()
            else:
                gate.wait(timeout=2)

            raise ValueError(f"boom {item['x']}")

        plan = build_definition_plan(
            build_sync_definition(mark_loopable(explode), name="explode")
        )
        settings = ExecutionSettings(concurrency=2, ordered=ordered)

        with pytest.raises(ValueError, match=r"^boom 0") as info:
            await arun_plan(plan, settings=settings, seed=ITEMS[:2])

        assert info.value.args == ("boom 0",)
        [note] = info.value.__notes__
        assert note.endswith("also failed: ValueError('boom 1')")


def _fan_twice(item, **_):
    yield from (item, item)


def _fail_on_call(item, **_):
    if item["x"] == 3:
        raise ValueError("boom 3")

    return iter((item, item))


def _fail_mid_item(item, **_):
    yield item

    if item["x"] == 3:
        raise ValueError("boom 3")

    yield item


def _get_outcome(result: list | ValueError, *, ordered: bool) -> object:
    """Gets a run's items, sorted unless ``ordered``, or its error type and message."""
    if isinstance(result, ValueError):
        outcome = (type(result), str(result))
    else:
        keys = list(map(get_item_key, result))
        outcome = keys if ordered else sorted(keys)

    return outcome


MAPPED_PARITY_PIPES = [
    pytest.param(_fan_twice, id="succeeds"),
    pytest.param(_fail_on_call, id="fails-on-call"),
    pytest.param(_fail_mid_item, id="fails-mid-item"),
]


class TestMappingParity:
    @pytest.mark.parametrize("ordered", [False, True])
    @pytest.mark.parametrize("pipe", MAPPED_PARITY_PIPES)
    @async_test
    async def test_sync_and_async_mapping_agree(self, pipe, ordered) -> None:
        plan = build_definition_plan(
            build_sync_definition(mark_loopable(pipe), name="fan")
        )
        settings = ExecutionSettings(concurrency=2, ordered=ordered)
        results: list[list | ValueError] = []

        try:
            results.append(run_plan(plan, settings=settings, seed=ITEMS))
        except ValueError as error:
            results.append(error)

        try:
            results.append(await arun_plan(plan, settings=settings, seed=ITEMS))
        except ValueError as error:
            results.append(error)

        expected, outcome = (_get_outcome(r, ordered=ordered) for r in results)
        assert outcome == expected
