# vim: sw=4:ts=4:expandtab
"""Provides internal tests for worker pools, mapping policy, and thread budgets."""

from __future__ import annotations

import pickle  # noqa: S403
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from contextlib import contextmanager, nullcontext, suppress
from dataclasses import dataclass, field, replace
from functools import partial
from itertools import chain, groupby, pairwise, repeat
from math import inf
from os import getpid, kill
from pathlib import Path
from signal import SIG_IGN, SIGTERM, signal
from threading import Barrier, Event, Lock, Thread, Timer, get_ident
from time import perf_counter, sleep
from typing import TYPE_CHECKING, cast

import pytest

from riko.bado._backend import Event as AsyncEvent
from riko.bado._backend import (
    async_sleep,
    create_task_group,
    fail_after,
    lowlevel,
    move_on_after,
)
from riko.base._config import get_worker_cnt
from riko.base._config import settings as config
from riko.base._exceptions import InvalidPipelineError, PipelineStateError
from riko.base._iterutils import flat_map, imap, imap_unordered, sort_stably
from riko.definitions import _settings as settings_module
from riko.definitions._context import Context
from riko.definitions._module_definition import ModuleDefinition
from riko.definitions._nodes import ModuleNode, StreamEdge
from riko.definitions._resource_definition import Resource
from riko.definitions._settings import AsyncPolicy, ExecutionSettings, SyncPolicy
from riko.definitions._workflow_definition import Workflow
from riko.execution import _concurrency, _execution, _sync_execution
from riko.execution._async_execution import AsyncExecution
from riko.execution._concurrency import _load_call, run_pickled_item
from riko.execution._pools import WorkerPool
from riko.execution._prepared import ExecutionPlan
from riko.execution._provenance import PLACEHOLDER
from riko.execution._sync_execution import SyncExecution
from riko.modules import join, union
from riko.runtime._resolver import dispatcher
from riko.runtime._workflow_pipes import build_workflow_pipes
from riko.types._enums import Executor
from riko.types._feed import _ItemEnvelope
from riko.types._frozendict import freeze
from riko.types._workflow import Endpoint
from tests import async_test, get_envelope_values, skipif_sync
from tests._execution import (
    ECHO_DEFINITION,
    arelay_pipe,
    arun_plan,
    build_async_definition,
    build_chain_plan,
    build_definition_plan,
    build_dispatcher,
    build_sync_definition,
    build_workflow,
    echo_pipe,
    mark_async_loopable,
    mark_loopable,
    run_plan,
    tag_source,
)
from tests._streams import AsyncPullLog, PullLog

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterator

    from riko.types._wrappers import Func


_INLINE = {"executor": "inline"}
_PROCESS = {"executor": "process"}
_THREAD = {"executor": "thread"}
_ITEM_LIMITS = ({"concurrency": 1}, {"concurrency": 2}, _THREAD)
_LONG_ITEMS = [{"x": x} for x in range(10_000)]
_FAN_ROWS = [{"n": n} for n in range(50)]
ITEMS = [{"x": x} for x in range(20)]
TWO_ITEMS = freeze(ITEMS[:2])
TWO_WORKERS = ExecutionSettings(concurrency=2)
TWO_PROCESSES = ExecutionSettings(executor="process", concurrency=2)
TOKEN_ROWS = freeze([{"content": f"{n}a,{n}b,{n}c"} for n in range(8)])
LIMIT = config.concurrency_limit
INLINE, THREAD, PROCESS = Executor.INLINE, Executor.THREAD, Executor.PROCESS
_INLINE_POLICY = SyncPolicy(INLINE, None)
THREADS, PROCS = get_worker_cnt(threads=True), get_worker_cnt(threads=False)


def _key(item):
    return sort_stably(item.items())


def _pair(item: str) -> Iterator[str]:
    return iter((item, item))


def _run_on_worker(func: Callable[[], None]) -> Thread:
    """Runs ``func`` on a daemon thread and waits up to five seconds for it to end."""
    worker = Thread(target=func, daemon=True)
    worker.start()
    worker.join(timeout=5)
    return worker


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


@dataclass
class _ThreadGauge:
    """Counts the blocks of code running at once, and their peak."""

    active: int = 0
    peak: int = 0
    lock: Lock = field(default_factory=Lock)

    @contextmanager
    def held(self) -> Generator[None]:
        with self.lock:
            self.active += 1
            self.peak = max(self.peak, self.active)

        try:
            yield
        finally:
            with self.lock:
                self.active -= 1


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

        assert Counter(map(_key, result)) == Counter(map(_key, expected))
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

        assert Counter(map(_key, result)) == Counter(
            map(_key, run_plan(plan, seed=ITEMS))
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

        assert not _run_on_worker(consume).is_alive(), (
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
        gauge = _ThreadGauge()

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
        assert not _run_on_worker(lifetime.terminate).is_alive()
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
    pytest.param({}, AsyncPolicy(None, False), id="default"),
    pytest.param(_INLINE, AsyncPolicy(1, True), id="inline"),
    pytest.param(_THREAD, AsyncPolicy(1, False), id="thread"),
    pytest.param({"concurrency": "auto"}, AsyncPolicy(LIMIT, False), id="auto"),
    pytest.param({**_INLINE, "concurrency": 3}, AsyncPolicy(3, True), id="inline-3"),
    pytest.param({**_THREAD, "concurrency": 3}, AsyncPolicy(3, False), id="thread-3"),
    pytest.param(
        {**_INLINE, "concurrency": "auto"}, AsyncPolicy(LIMIT, True), id="inline-auto"
    ),
]


def _thread_probe():
    threads: list[int] = []

    def probe(item, **_):
        threads.append(get_ident())
        return iter([item])

    definition = build_sync_definition(mark_loopable(probe), name="probe")
    return threads, build_definition_plan(definition)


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


def _build_gauged_fan(gauge: _ThreadGauge) -> ModuleDefinition:
    def fan(item, **_):
        with gauge.held():
            yield from (item, item)

    return build_sync_definition(mark_loopable(fan), name="fan")


def _build_async_gauged_fan(gauge: _ThreadGauge) -> ModuleDefinition:
    async def fan(item, **_):
        with gauge.held():
            yield item
            yield item

    return build_async_definition(mark_async_loopable(fan), name="fan")


GAUGED_FANS = [
    pytest.param(_build_gauged_fan, id="sync-only"),
    pytest.param(_build_async_gauged_fan, id="async"),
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

        assert Counter(map(_key, result)) == Counter(map(_key, ITEMS * 2))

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
        assert Counter(map(_key, result)) == Counter(map(_key, ITEMS))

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

        assert Counter(map(_key, result)) == Counter(map(_key, ITEMS))
        assert 1 < peak <= 3

    @async_test
    async def test_async_concurrency_runs_sync_pipes_on_worker_threads(self) -> None:
        threads, plan = _thread_probe()
        result = await arun_plan(plan, settings=TWO_WORKERS, seed=ITEMS)

        assert Counter(map(_key, result)) == Counter(map(_key, ITEMS))
        assert len(threads) == len(ITEMS)
        assert get_ident() not in threads

    @async_test
    async def test_async_inline_executor_runs_sync_pipes_on_the_loop_thread(
        self,
    ) -> None:
        threads, plan = _thread_probe()
        settings = ExecutionSettings(executor="inline", concurrency=2)
        result = await arun_plan(plan, settings=settings, seed=ITEMS)

        assert Counter(map(_key, result)) == Counter(map(_key, ITEMS))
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
        gauge = _ThreadGauge()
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
        keys = list(map(_key, result))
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


def _passthru(stream, **_):
    yield from stream


_passthru.type = "operator"  # pyright: ignore[reportFunctionMemberAccess]
_PASSTHRU = build_sync_definition(_passthru, name="passthru")


def _gauged_plan(gauge: _ThreadGauge, depth: int) -> ExecutionPlan:
    def gauged(stream, **_):
        iterator = iter(stream)

        while True:
            with gauge.held():
                item = next(iterator, None)
                sleep(0.001)

            if item is None:
                break

            yield item

    gauged.type = "operator"  # pyright: ignore[reportFunctionMemberAccess]
    definition = build_sync_definition(gauged, name="gauged")
    nodes = [ModuleNode(id=f"n{i}", name="gauged") for i in range(depth)]
    return ExecutionPlan.from_workflow(
        Workflow().with_nodes(*nodes), dispatcher=build_dispatcher(definition)
    )


def _passthru_plan(depth: int) -> ExecutionPlan:
    nodes = [ModuleNode(id=f"n{i}", name="passthru") for i in range(depth)]
    return ExecutionPlan.from_workflow(
        Workflow().with_nodes(*nodes), dispatcher=build_dispatcher(_PASSTHRU)
    )


def _nested_plan(*, behind_union: bool = False) -> ExecutionPlan:
    """
    Plans a stored workflow of one sync-only node, read by a sync-only node.

    With ``behind_union``, a ``union`` reads the stored workflow's output twice, and
    the sync-only node reads the union.
    """
    inner = Workflow().with_nodes(ModuleNode(id="i", name="passthru"))
    pipes = build_workflow_pipes(inner, build_dispatcher(_PASSTHRU))
    stored = ModuleDefinition(
        name="stored", sync_pipe=pipes.sync_pipe, async_pipe=pipes.async_pipe
    )
    fan_in = ModuleDefinition(
        name="union", sync_pipe=union.pipe, async_pipe=union.async_pipe
    )
    stored_node, reader = (
        ModuleNode(id="s", name="stored"),
        ModuleNode(id="p", name="passthru"),
    )
    nodes = (stored_node, reader)

    if behind_union:
        edges = (
            StreamEdge(Endpoint("s", "out"), Endpoint("u", "in")),
            StreamEdge(Endpoint("s", "out"), Endpoint("u", "in:1")),
            StreamEdge(Endpoint("u", "out"), Endpoint("p", "in")),
        )
        fan_in_node = ModuleNode(id="u", name="union")
        flow = build_workflow([stored_node, fan_in_node, reader], edges=edges)
    else:
        flow = Workflow().with_nodes(*nodes)

    dispatcher = build_dispatcher(_PASSTHRU, stored, fan_in)
    return ExecutionPlan.from_workflow(flow, dispatcher=dispatcher)


def _alternating_plan(pairs: int) -> ExecutionPlan:
    """Plans ``pairs`` sync-only passthroughs, each read by an async-only relay."""
    relay = build_async_definition(arelay_pipe, name="relay")
    names = ("passthru", "relay") * pairs
    nodes = [ModuleNode(id=f"n{i}", name=name) for i, name in enumerate(names)]
    return ExecutionPlan.from_workflow(
        Workflow().with_nodes(*nodes), dispatcher=build_dispatcher(_PASSTHRU, relay)
    )


@pytest.fixture
def node_threads(monkeypatch):
    def set_budget(total: int) -> None:
        budgets = lowlevel.RunVar("node_threads")
        monkeypatch.setattr(_execution, "_budgets", budgets)
        patched = replace(config, node_threads=total)
        monkeypatch.setattr(_execution, "config", patched)

    return set_budget


THREAD_BUDGET_OVERFLOWS = [
    pytest.param(
        config.node_threads,
        partial(_alternating_plan, config.node_threads + 1),
        id="default-budget",
    ),
    pytest.param(4, partial(_alternating_plan, 5), id="small-budget"),
]
ASYNC_THREAD_BUDGET_OVERFLOWS = [
    *THREAD_BUDGET_OVERFLOWS,
    pytest.param(1, _nested_plan, id="nested-stored-workflow"),
]
NESTED_AT_BUDGET = [
    pytest.param(_nested_plan, True, 1, id="ordered"),
    pytest.param(_nested_plan, False, 1, id="unordered"),
    pytest.param(partial(_nested_plan, behind_union=True), True, 2, id="behind-union"),
]


SEQUENTIAL_FAN_INS = [
    pytest.param(union, "in:1", 6, id="union"),
    pytest.param(join, "in:other", 9, id="join"),
]


class TestThreadBudget:
    @async_test
    async def test_async_long_alternating_chain_completes(self, node_threads) -> None:
        # Under AsyncExecution each sync-only node holds a node thread, so a chain
        # within the node-thread budget must still get a thread each.
        node_threads(45)
        plan = _alternating_plan(45)
        assert plan.get_thread_demand("default", is_async=True) == 45
        result: list = []

        with fail_after(5):
            async with AsyncExecution() as execution:
                stream = await execution.arun(plan, seed=TWO_ITEMS)
                result = [item async for item in stream]

        assert result == ITEMS[:2]

    @async_test
    async def test_async_mapped_sync_chain_holds_no_node_threads(
        self, node_threads
    ) -> None:
        node_threads(1)
        nodes = [ModuleNode(id=f"n{i}", name="echo") for i in range(3)]
        plan = ExecutionPlan.from_workflow(
            Workflow().with_nodes(*nodes), dispatcher=build_dispatcher(ECHO_DEFINITION)
        )

        with fail_after(1):
            result = await arun_plan(plan, settings=TWO_WORKERS, seed=TWO_ITEMS)

        assert Counter(map(_key, result)) == Counter(map(_key, ITEMS[:2]))

    @async_test
    async def test_async_runs_share_the_node_thread_budget(self, node_threads) -> None:
        node_threads(6)
        gauge = _ThreadGauge()
        plan = _gauged_plan(gauge, 3)
        results: list[list] = []

        async def consume() -> None:
            results.append(
                await arun_plan(plan, settings=ExecutionSettings(), seed=ITEMS[:5])
            )

        with fail_after(2):
            async with create_task_group() as tg:
                for _ in range(4):
                    tg.start_soon(consume)

        assert results == [ITEMS[:5]] * 4
        assert 0 < gauge.peak <= 6

    @pytest.mark.parametrize("reads", [1, 0], ids=["after-read", "before-read"])
    @async_test
    async def test_async_closed_stream_returns_its_node_threads(
        self, node_threads, reads
    ) -> None:
        node_threads(3)
        plan = _passthru_plan(3)
        result: list = []

        with fail_after(1):
            async with AsyncExecution() as execution:
                stream = await execution.arun(plan, seed=TWO_ITEMS)

                for _ in range(reads):
                    await anext(stream)

                await stream.aclose()  # pyright: ignore[reportAttributeAccessIssue]
                rerun = await execution.arun(plan, seed=TWO_ITEMS)
                result = [item async for item in rerun]

        assert result == ITEMS[:2]

    @async_test
    async def test_async_closing_while_waiting_for_threads_keeps_the_budget(
        self, node_threads
    ) -> None:
        node_threads(1)
        plan = _passthru_plan(1)
        errors: list[type[BaseException]] = []
        waiter = AsyncExecution()

        async def wait_for_threads() -> None:
            try:
                await waiter.arun(plan, seed=TWO_ITEMS)
            except PipelineStateError as error:
                errors.append(type(error))

        with fail_after(1):
            async with AsyncExecution() as borrower, create_task_group() as tg:
                held = await borrower.arun(plan, seed=TWO_ITEMS)
                await anext(held)
                tg.start_soon(wait_for_threads)
                await async_sleep(0.05)
                await waiter.aclose()
                await held.aclose()  # pyright: ignore[reportAttributeAccessIssue]

        assert errors == [PipelineStateError]
        assert _execution._resolve_thread_budget().available_tokens == 1

    @async_test
    async def test_async_interleaved_fan_in_fits_its_thread_budget(
        self, node_threads
    ) -> None:
        # Each pull runs on its own, so a node interleaving its input streams still
        # reads them one at a time: the deepest input chain sets the demand, not their
        # sum.
        node_threads(3)

        @tag_source
        def src(_items=None, **_):
            yield from ITEMS[:3]

        def zipped(items, others=None, **_):
            yield from chain.from_iterable(zip(items, *(others or ()), strict=False))

        dispatcher = build_dispatcher(
            build_sync_definition(src),
            _PASSTHRU,
            build_sync_definition(zipped, name="zip"),
        )
        names = {"a": "src", "a1": "passthru", "b": "src", "b1": "passthru", "z": "zip"}
        nodes = [ModuleNode(id=id_, name=name) for id_, name in names.items()]
        edges = (
            StreamEdge(Endpoint("a", "out"), Endpoint("a1", "in")),
            StreamEdge(Endpoint("b", "out"), Endpoint("b1", "in")),
            StreamEdge(Endpoint("a1", "out"), Endpoint("z", "in")),
            StreamEdge(Endpoint("b1", "out"), Endpoint("z", "in:1")),
        )
        flow = build_workflow(nodes, edges=edges)
        plan = ExecutionPlan.from_workflow(flow, dispatcher=dispatcher)

        with fail_after(1):
            result = await arun_plan(plan, settings=ExecutionSettings())

        assert result == list(
            chain.from_iterable(zip(ITEMS[:3], ITEMS[:3], strict=True))
        )

    @pytest.mark.parametrize(("module", "port", "count"), SEQUENTIAL_FAN_INS)
    @async_test
    async def test_async_sequential_fan_in_needs_only_its_deepest_input(
        self, node_threads, module, port, count
    ) -> None:
        # Two 25-node sync chains would need 50 threads if read together, but the
        # module finishes one input before it starts the other, so 25 fit in 40.
        node_threads(40)

        @tag_source
        def src(_items=None, **_):
            yield from ITEMS[:3]

        dispatcher = build_dispatcher(
            build_sync_definition(src),
            _PASSTHRU,
            ModuleDefinition(
                name="fan_in", sync_pipe=module.pipe, async_pipe=module.async_pipe
            ),
        )
        chains = [
            [
                ModuleNode(id=f"{side}{i}", name="passthru" if i else "src")
                for i in range(25)
            ]
            for side in "ab"
        ]
        fan_in = ModuleNode(id="f", name="fan_in")
        edges = [
            StreamEdge(Endpoint(x.id, "out"), Endpoint(y.id, "in"))
            for x, y in chain.from_iterable(map(pairwise, chains))
        ]
        edges += [
            StreamEdge(Endpoint(chains[0][-1].id, "out"), Endpoint("f", "in")),
            StreamEdge(Endpoint(chains[1][-1].id, "out"), Endpoint("f", port)),
        ]
        flow = build_workflow([*chains[0], *chains[1], fan_in], edges=tuple(edges))
        plan = ExecutionPlan.from_workflow(flow, dispatcher=dispatcher)

        with fail_after(2):
            result = await arun_plan(plan, settings=ExecutionSettings())

        assert plan.get_thread_demand("default", is_async=True) == 25
        assert len(result) == count

    @pytest.mark.parametrize(("budget", "build"), ASYNC_THREAD_BUDGET_OVERFLOWS)
    @async_test
    async def test_async_chain_over_thread_budget_raises_before_reading(
        self, node_threads, budget, build
    ) -> None:
        node_threads(budget)
        read: list = []

        def source():
            read.append(True)
            yield from ITEMS[:2]

        with fail_after(1):
            async with AsyncExecution() as execution:
                with pytest.raises(InvalidPipelineError, match="RIKO_NODE_THREADS"):
                    await execution.arun(build(), seed=source())

        assert read == []

    @async_test
    async def test_async_run_beside_own_open_stream_over_budget_raises(
        self, node_threads
    ) -> None:
        node_threads(3)
        plan = _passthru_plan(2)
        rest: list = []

        with fail_after(1):
            async with AsyncExecution() as execution:
                stream = await execution.arun(plan, seed=TWO_ITEMS)
                await anext(stream)

                with pytest.raises(InvalidPipelineError, match="open output streams"):
                    await execution.arun(plan, seed=TWO_ITEMS)

                rest = [item async for item in stream]

        assert rest == ITEMS[1:2]

    @skipif_sync
    @pytest.mark.timeout(8)
    def test_sync_long_alternating_chain_completes(self, node_threads) -> None:
        # Each async-only relay pulls its sync input on a node thread, so a chain within
        # the node-thread budget must still get a thread each.
        node_threads(45)
        plan = _alternating_plan(45)
        result: list = []

        def consume() -> None:
            with SyncExecution() as execution:
                result.extend(execution.run(plan, seed=TWO_ITEMS))

        assert not _run_on_worker(consume).is_alive()
        assert plan.get_thread_demand("default", is_async=False) == 45
        assert result == ITEMS[:2]

    @skipif_sync
    @pytest.mark.timeout(1)
    @pytest.mark.parametrize(("budget", "build"), THREAD_BUDGET_OVERFLOWS)
    def test_sync_chain_over_thread_budget_raises_before_reading(
        self, node_threads, budget, build
    ) -> None:
        node_threads(budget)
        read: list = []
        match = "without a synchronous implementation.*RIKO_NODE_THREADS"

        def source():
            read.append(True)
            yield from ITEMS[:2]

        with (
            SyncExecution() as execution,
            pytest.raises(InvalidPipelineError, match=match),
        ):
            execution.run(build(), seed=source())

        assert read == []

    @skipif_sync
    @pytest.mark.timeout(8)
    @pytest.mark.parametrize("reads", [1, 0], ids=["after-read", "before-read"])
    def test_sync_closed_stream_returns_its_node_threads(
        self, node_threads, reads
    ) -> None:
        node_threads(3)
        plan = _alternating_plan(3)
        result: list = []

        def consume() -> None:
            with SyncExecution() as execution:
                stream = execution.run(plan, seed=TWO_ITEMS)

                for _ in range(reads):
                    next(stream)

                stream.close()  # pyright: ignore[reportAttributeAccessIssue]
                result.extend(execution.run(plan, seed=TWO_ITEMS))

        assert not _run_on_worker(consume).is_alive()
        assert result == ITEMS[:2]

    @skipif_sync
    @pytest.mark.timeout(8)
    def test_sync_failed_stream_returns_its_node_threads(self, node_threads) -> None:
        node_threads(3)
        plan = _alternating_plan(3)
        result: list = []

        def source():
            yield ITEMS[0]
            raise ValueError("source failed")

        def consume() -> None:
            with SyncExecution() as execution:
                envelopes = execution.build_envelope_stream(plan, seed=source())

                with pytest.raises(ValueError, match="source failed"):
                    list(envelopes)

                result.extend(execution.run(plan, seed=TWO_ITEMS))

        assert not _run_on_worker(consume).is_alive()
        assert result == ITEMS[:2]

    @skipif_sync
    @pytest.mark.timeout(8)
    def test_sync_run_beside_own_open_stream_over_budget_raises(
        self, node_threads
    ) -> None:
        node_threads(3)
        plan = _alternating_plan(2)
        rest: list = []

        def consume() -> None:
            with SyncExecution() as execution:
                stream = execution.run(plan, seed=TWO_ITEMS)
                next(stream)

                with pytest.raises(InvalidPipelineError, match="open output streams"):
                    execution.run(plan, seed=TWO_ITEMS)

                rest.extend(stream)

        assert not _run_on_worker(consume).is_alive()
        assert rest == ITEMS[1:2]

    @pytest.mark.parametrize(("build", "ordered", "copies"), NESTED_AT_BUDGET)
    @async_test
    async def test_async_mapped_stored_workflow_fits_its_exact_budget(
        self, node_threads, build, ordered, copies
    ) -> None:
        node_threads(3)
        plan = build()
        settings = ExecutionSettings(concurrency=2, ordered=ordered)
        expected = ITEMS[:2] * copies
        result: list = []

        with fail_after(2):
            async with AsyncExecution(settings=settings) as execution:
                stream = await execution.arun(plan, seed=TWO_ITEMS)
                result = [item async for item in stream]

        budget = _execution._resolve_thread_budget()
        assert plan.get_thread_demand("default", is_async=True, limit=2) == 3
        assert Counter(map(_key, result)) == Counter(map(_key, expected))
        assert (budget.available_tokens, budget.borrowed_tokens) == (3, Counter())

    @async_test
    async def test_async_run_without_node_threads_holds_none(self) -> None:
        plan = build_chain_plan("hash")
        budget = _execution._resolve_thread_budget()
        result: list = []

        async with AsyncExecution() as execution:
            stream = await execution.arun(plan, seed=TWO_ITEMS)
            assert dict(budget.borrowed_tokens) == {}
            result = [item async for item in stream]

        assert plan.get_thread_demand("default", is_async=True) == 0
        assert len(result) == len(TWO_ITEMS)
        assert dict(budget.borrowed_tokens) == {}

    @pytest.mark.timeout(2)
    @pytest.mark.parametrize(("build", "ordered", "copies"), NESTED_AT_BUDGET)
    def test_sync_mapped_stored_workflow_holds_no_node_threads(
        self, build, ordered, copies
    ) -> None:
        # A synchronous stored workflow runs its own event loop, so it takes nothing
        # from its parent's.
        plan = build()
        settings = ExecutionSettings(concurrency=2, ordered=ordered)
        expected = ITEMS[:2] * copies
        result: list = []

        with SyncExecution(settings=settings) as execution:
            result = list(execution.run(plan, seed=TWO_ITEMS))

        assert plan.get_thread_demand("default", is_async=False, limit=2) == 0
        assert Counter(map(_key, result)) == Counter(map(_key, expected))

    @async_test
    async def test_async_nested_run_beyond_what_its_parent_lends_raises(
        self, node_threads
    ) -> None:
        # The parent's demand can't see a run its module opens, so it lends one
        # thread to a nested run that needs two.
        node_threads(2)

        async def nest(stream, **_):
            async with AsyncExecution() as execution:
                nested = await execution.arun(_passthru_plan(2), seed=stream)

                async for item in nested:
                    yield item

        nest.type = "operator"  # pyright: ignore[reportFunctionMemberAccess]
        dispatcher = build_dispatcher(
            _PASSTHRU, build_async_definition(nest, name="nest")
        )
        nodes = (ModuleNode(id="n", name="nest"), ModuleNode(id="p", name="passthru"))
        flow = Workflow().with_nodes(*nodes)
        plan = ExecutionPlan.from_workflow(flow, dispatcher=dispatcher)
        assert plan.get_thread_demand("default", is_async=True) == 1

        with fail_after(1):
            async with AsyncExecution() as execution:
                stream = await execution.arun(plan, seed=TWO_ITEMS)

                with pytest.raises(InvalidPipelineError, match="inside another run"):
                    _ = [item async for item in stream]

    @async_test
    async def test_async_parent_lends_nothing_to_a_run_on_another_loop(
        self, node_threads
    ) -> None:
        # A synchronous run inside a sync-only module runs its own event loop, so it
        # takes its threads from that loop's budget, never from the parent's.
        node_threads(2)
        inner = _alternating_plan(1)
        lent: list[tuple[int, Counter[object]]] = []
        counted: list[tuple[int, Counter[object]]] = []

        def nest(stream, **_):
            parent = _execution._enclosing.get()
            assert parent is not None
            lendable = parent.lendable

            for item in stream:
                with SyncExecution() as execution:
                    nested = execution.run(inner, seed=[item])
                    lent.append(
                        (lendable.available_tokens, Counter(lendable.borrowed_tokens))
                    )
                    counted.append(
                        (budget.available_tokens, Counter(budget.borrowed_tokens))
                    )
                    yield from nested

        nest.type = "operator"  # pyright: ignore[reportFunctionMemberAccess]
        dispatcher = build_dispatcher(build_sync_definition(nest, name="nest"))
        flow = Workflow().with_nodes(ModuleNode(id="n", name="nest"))
        plan = ExecutionPlan.from_workflow(flow, dispatcher=dispatcher)
        assert inner.get_thread_demand("default", is_async=False) == 1
        budget = _execution._resolve_thread_budget()
        result: list = []
        opened: list[tuple[int, Counter[object]]] = []

        with fail_after(2):
            async with AsyncExecution() as execution:
                stream = await execution.arun(plan, seed=TWO_ITEMS)
                opened.append(
                    (budget.available_tokens, Counter(budget.borrowed_tokens))
                )
                result = [item async for item in stream]

        assert result == ITEMS[:2]
        assert lent == [(1, Counter())] * 2
        assert counted == opened * 2
        assert (budget.available_tokens, budget.borrowed_tokens) == (2, Counter())

    def test_thread_budget_without_anyio_raises(self, monkeypatch) -> None:
        monkeypatch.setattr(_execution, "_budgets", None)

        with pytest.raises(RuntimeError, match="anyio is required"):
            _execution._resolve_thread_budget()

    @async_test
    async def test_async_run_beside_own_open_stream_of_another_execution_raises(
        self, node_threads
    ) -> None:
        node_threads(1)
        plan = _passthru_plan(1)

        with fail_after(1):
            async with AsyncExecution() as outer, AsyncExecution() as inner:
                stream = await outer.arun(plan, seed=TWO_ITEMS)
                await anext(stream)

                with pytest.raises(InvalidPipelineError, match="RIKO_NODE_THREADS"):
                    await inner.arun(plan, seed=TWO_ITEMS)

    @pytest.mark.xfail(
        strict=True,
        raises=TimeoutError,
        reason="failing fast when two tasks each wait for threads the other's open "
        "stream holds is not yet implemented",
    )
    @async_test
    async def test_async_tasks_waiting_on_each_others_threads_raise(
        self, node_threads
    ) -> None:
        node_threads(2)
        plan = _passthru_plan(1)
        holding: list[bool] = []
        both_hold = AsyncEvent()
        refused: list[bool] = []

        async def hold_then_rerun() -> None:
            async with AsyncExecution() as outer, AsyncExecution() as inner:
                stream = await outer.arun(plan, seed=TWO_ITEMS)
                await anext(stream)
                holding.append(True)

                if len(holding) == 2:
                    both_hold.set()

                await both_hold.wait()

                try:
                    await inner.arun(plan, seed=TWO_ITEMS)
                except InvalidPipelineError:
                    refused.append(True)

        with fail_after(1):
            async with create_task_group() as tg:
                tg.start_soon(hold_then_rerun)
                tg.start_soon(hold_then_rerun)

        assert refused

    def test_nested_stored_workflow_threads_enter_the_parent_demand(self) -> None:
        assert _nested_plan().get_thread_demand("default", is_async=True) == 2
