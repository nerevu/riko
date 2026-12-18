# vim: sw=4:ts=4:expandtab
"""Provides internal tests for the node-thread budget of an execution."""

from __future__ import annotations

from collections import Counter
from dataclasses import replace
from functools import partial
from itertools import chain, pairwise
from time import sleep
from typing import TYPE_CHECKING

import pytest

from riko.bado._backend import Event as AsyncEvent
from riko.bado._backend import async_sleep, create_task_group, fail_after, lowlevel
from riko.base._config import settings as config
from riko.base._exceptions import InvalidPipelineError, PipelineStateError
from riko.definitions._module_definition import ModuleDefinition
from riko.definitions._nodes import ModuleNode, StreamEdge
from riko.definitions._settings import ExecutionSettings
from riko.definitions._workflow_definition import Workflow
from riko.execution import _execution
from riko.execution._async_execution import AsyncExecution
from riko.execution._prepared import ExecutionPlan
from riko.execution._sync_execution import SyncExecution
from riko.modules import join, union
from riko.runtime._workflow_pipes import build_workflow_pipes
from riko.types._workflow import Endpoint
from tests import async_test, skipif_sync
from tests._execution import (
    ECHO_DEFINITION,
    ITEMS,
    TWO_ITEMS,
    TWO_WORKERS,
    ThreadGauge,
    arelay_pipe,
    arun_plan,
    build_async_definition,
    build_chain_plan,
    build_dispatcher,
    build_sync_definition,
    build_workflow,
    get_item_key,
    run_on_worker,
    tag_source,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator


def _gen_gauged(gauge: ThreadGauge, stream: Iterable[object]) -> Iterator[object]:
    """Yields each ``stream`` item, counting each pull in ``gauge``."""
    iterator = iter(stream)

    while True:
        with gauge.held():
            item = next(iterator, None)
            sleep(0.03)

        if item is None:
            break

        yield item


def _passthru(stream, **_):
    yield from stream


_passthru.type = "operator"  # pyright: ignore[reportFunctionMemberAccess]
_PASSTHRU = build_sync_definition(_passthru, name="passthru")


def _gauged_plan(gauge: ThreadGauge, depth: int) -> ExecutionPlan:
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


def _chain_beside_nested_plan() -> ExecutionPlan:
    """
    Plans a union that reads three sync-only nodes in a row, then a stored workflow.

    An async-only relay feeds both union inputs. The stored workflow runs two sync-only
    nodes in a row.
    """
    pipes = build_workflow_pipes(
        _passthru_plan(2).workflow, build_dispatcher(_PASSTHRU)
    )
    stored = ModuleDefinition(
        name="stored", sync_pipe=pipes.sync_pipe, async_pipe=pipes.async_pipe
    )
    fan_in = ModuleDefinition(
        name="union", sync_pipe=union.pipe, async_pipe=union.async_pipe
    )
    relay = build_async_definition(arelay_pipe, name="relay")
    names = {"r": "relay", "a0": "passthru", "a1": "passthru", "a2": "passthru"}
    names |= {"s": "stored", "u": "union"}
    nodes = [ModuleNode(id=node_id, name=name) for node_id, name in names.items()]
    pairs = [("r", "a0", "in"), ("a0", "a1", "in"), ("a1", "a2", "in")]
    pairs += [("a2", "u", "in"), ("r", "s", "in"), ("s", "u", "in:1")]
    edges = [
        StreamEdge(Endpoint(source, "out"), Endpoint(target, port))
        for source, target, port in pairs
    ]
    dispatcher = build_dispatcher(_PASSTHRU, stored, fan_in, relay)
    flow = build_workflow(nodes, edges=edges)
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

        assert Counter(map(get_item_key, result)) == Counter(
            map(get_item_key, ITEMS[:2])
        )

    @async_test
    async def test_async_runs_share_the_node_thread_budget(self, node_threads) -> None:
        node_threads(6)
        gauge = ThreadGauge()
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
        assert _execution._resolve_thread_budget().available_threads == 1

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

        assert not run_on_worker(consume).is_alive()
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

        assert not run_on_worker(consume).is_alive()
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

        assert not run_on_worker(consume).is_alive()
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

        assert not run_on_worker(consume).is_alive()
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
        assert Counter(map(get_item_key, result)) == Counter(
            map(get_item_key, expected)
        )
        assert (budget.available_threads, budget.reserved_threads) == (3, Counter())

    @async_test
    async def test_async_run_without_node_threads_holds_none(self) -> None:
        plan = build_chain_plan("hash")
        budget = _execution._resolve_thread_budget()
        result: list = []

        async with AsyncExecution() as execution:
            stream = await execution.arun(plan, seed=TWO_ITEMS)
            assert dict(budget.reserved_threads) == {}
            result = [item async for item in stream]

        assert plan.get_thread_demand("default", is_async=True) == 0
        assert len(result) == len(TWO_ITEMS)
        assert dict(budget.reserved_threads) == {}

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
        assert Counter(map(get_item_key, result)) == Counter(
            map(get_item_key, expected)
        )

    @async_test
    async def test_async_nested_run_beyond_what_its_parent_lends_raises(
        self, node_threads
    ) -> None:
        # The parent's demand can't see a run its module opens. Its one thread runs
        # its own sync-only node, so it has none free for a nested run that needs two.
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

    @pytest.mark.parametrize("total", [1, 2])
    @async_test
    async def test_async_nested_run_cannot_borrow_the_thread_its_parent_holds(
        self, node_threads, total
    ) -> None:
        node_threads(total)
        gauge = ThreadGauge()
        inner = _gauged_plan(gauge, 1)

        async def nest(stream, **_):
            async with AsyncExecution() as execution:
                nested = await execution.arun(inner, seed=stream)

                async for item in nested:
                    yield item

        nest.type = "operator"  # pyright: ignore[reportFunctionMemberAccess]
        dispatcher = build_dispatcher(
            _PASSTHRU, build_async_definition(nest, name="nest")
        )
        nodes = (ModuleNode(id="n", name="nest"), ModuleNode(id="p", name="passthru"))
        plan = ExecutionPlan.from_workflow(
            Workflow().with_nodes(*nodes), dispatcher=dispatcher
        )
        assert plan.get_thread_demand("default", is_async=True) == 1

        with fail_after(2):
            async with AsyncExecution() as execution:
                stream = await execution.arun(plan, seed=TWO_ITEMS)

                with pytest.raises(InvalidPipelineError, match="inside another run"):
                    _ = [item async for item in stream]

        assert gauge.peak <= 1

    @pytest.mark.parametrize(
        "nested_first", [True, False], ids=["nested-first", "branch-first"]
    )
    @async_test
    async def test_async_nested_run_under_a_parent_node_s_thread_raises(
        self, node_threads, nested_first
    ) -> None:
        node_threads(2)
        gauge, borrowed = ThreadGauge(), AsyncEvent()

        def gauged(stream, **_):
            return _gen_gauged(gauge, stream)

        gauged.type = "operator"  # pyright: ignore[reportFunctionMemberAccess]
        held = build_sync_definition(gauged, name="gauged")
        flow = Workflow().with_nodes(ModuleNode(id="i", name="gauged"))
        inner = ExecutionPlan.from_workflow(flow, dispatcher=build_dispatcher(held))

        async def nest(stream, **_):
            async with AsyncExecution() as execution:
                nested = await execution.arun(inner, seed=stream)
                borrowed.set()

                async for item in nested:
                    yield item

        nest.type = "operator"  # pyright: ignore[reportFunctionMemberAccess]

        def build_source(name, *, waits):
            @tag_source
            async def source(_items=None, **_):
                if waits and nested_first:
                    await borrowed.wait()

                for n in range(6):
                    yield {"n": n, "src": name}

            return build_async_definition(source, name=name)

        fan_in = ModuleDefinition(
            name="fan_in", sync_pipe=union.pipe, async_pipe=union.async_pipe
        )
        sources = (build_source("sa", waits=False), build_source("sb", waits=True))
        nested = build_async_definition(nest, name="nest")
        dispatcher = build_dispatcher(*sources, held, nested, fan_in)
        names = {"sa": "sa", "n": "nest", "sb": "sb", "g0": "gauged", "g1": "gauged"}
        nodes = [ModuleNode(id=node_id, name=name) for node_id, name in names.items()]
        nodes.append(ModuleNode(id="f", name="fan_in"))
        pairs = [("sa", "n", "in"), ("n", "g0", "in"), ("g0", "f", "in")]
        pairs += [("sb", "g1", "in"), ("g1", "f", "in:1")]
        edges = [
            StreamEdge(Endpoint(source, "out"), Endpoint(target, port))
            for source, target, port in pairs
        ]
        flow = build_workflow(nodes, edges=edges)
        plan = ExecutionPlan.from_workflow(flow, dispatcher=dispatcher)
        settings = ExecutionSettings(concurrency=2)
        assert plan.get_thread_demand("default", is_async=True, limit=2) == 2

        with fail_after(5):
            async with AsyncExecution(settings=settings) as execution:
                stream = await execution.arun(plan)

                with pytest.raises(InvalidPipelineError, match="inside another run"):
                    _ = [item async for item in stream]

        assert gauge.peak <= 2

    @async_test
    async def test_async_nested_run_borrows_what_a_finished_branch_frees(
        self, node_threads
    ) -> None:
        node_threads(3)
        plan = _chain_beside_nested_plan()
        settings = ExecutionSettings(concurrency=1)
        result: list = []

        with fail_after(2):
            async with AsyncExecution(settings=settings) as execution:
                stream = await execution.arun(plan, seed=TWO_ITEMS)
                result = [item async for item in stream]

        assert plan.get_thread_demand("default", is_async=True) == 3
        assert Counter(map(get_item_key, result)) == Counter(
            map(get_item_key, ITEMS[:2] * 2)
        )

    @async_test
    async def test_async_parent_lends_nothing_to_a_run_on_another_loop(
        self, node_threads
    ) -> None:
        # A synchronous run inside a sync-only module runs its own event loop, so it
        # takes its threads from that loop's budget, never from the parent's.
        node_threads(2)
        inner = _alternating_plan(1)
        lent: list[tuple[float, int]] = []
        counted: list[tuple[int, Counter[_execution._Borrower]]] = []

        def nest(stream, **_):
            parent = _execution._enclosing.get()
            assert parent is not None
            limiter = parent.limiter

            for item in stream:
                with SyncExecution() as execution:
                    nested = execution.run(inner, seed=[item])
                    lent.append((limiter.available_tokens, limiter.borrowed_tokens))
                    counted.append(
                        (budget.available_threads, Counter(budget.reserved_threads))
                    )
                    yield from nested

        nest.type = "operator"  # pyright: ignore[reportFunctionMemberAccess]
        dispatcher = build_dispatcher(build_sync_definition(nest, name="nest"))
        flow = Workflow().with_nodes(ModuleNode(id="n", name="nest"))
        plan = ExecutionPlan.from_workflow(flow, dispatcher=dispatcher)
        assert inner.get_thread_demand("default", is_async=False) == 1
        budget = _execution._resolve_thread_budget()
        result: list = []
        opened: list[tuple[int, Counter[_execution._Borrower]]] = []

        with fail_after(2):
            async with AsyncExecution() as execution:
                stream = await execution.arun(plan, seed=TWO_ITEMS)
                opened.append(
                    (budget.available_threads, Counter(budget.reserved_threads))
                )
                result = [item async for item in stream]

        assert result == ITEMS[:2]
        assert lent == [(0, 1)] * 2
        assert counted == opened * 2
        assert (budget.available_threads, budget.reserved_threads) == (2, Counter())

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
