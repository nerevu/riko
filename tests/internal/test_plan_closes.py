"""Provides internal tests for closing seeds, sources, and streams at a run's end."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import aclosing, suppress
from functools import partial
from itertools import islice
from threading import Event as ThreadEvent
from time import perf_counter
from typing import TYPE_CHECKING, Self, cast

import pytest

from riko.bado._backend import CancelScope, async_sleep, fail_after
from riko.bado._util import maybe_async, syncify
from riko.bado.itertools import aauto_close, as_async
from riko.base._exceptions import InvalidPipelineError, UnsupportedModuleError
from riko.definitions._nodes import ModuleNode, StreamEdge
from riko.definitions._settings import ExecutionSettings
from riko.definitions._workflow_definition import Workflow
from riko.definitions._wrapping import stamp_wrapper_meta
from riko.execution import _sync_execution as sync_execution_module
from riko.execution._async_execution import AsyncExecution
from riko.execution._prepared import ExecutionPlan
from riko.execution._sync_execution import SyncExecution
from riko.modules._decorators import splitter
from riko.modules.split import async_pipe as async_split
from riko.runtime._pipeline import Pipeline
from riko.types._workflow import Endpoint
from tests import X_ROWS, async_test, skipif_sync
from tests._execution import (
    ASRC_NODE,
    BSRC_NODE,
    M_ARELAY_DEFINITION,
    M_NODE,
    PASS_DEFINITION,
    PASS_NODE,
    PROBE_NODE,
    PROCESSOR_PROBE,
    RELAY_DEFINITION,
    SPLIT_NODE,
    SRC_ECHO_DEFINITION,
    SRC_NODE,
    AsyncCloseAsyncIterator,
    ClosingAsyncIterator,
    RecordingBranch,
    agen_source,
    arelay_pipe,
    arun_items,
    build_async_definition,
    build_definition_plan,
    build_dispatcher,
    build_doubler_plan,
    build_sync_definition,
    build_workflow,
    gen_closing_seed,
    mark_async_loopable,
    mark_loopable,
    registered_modules,
    run_items,
    tag_source,
)
from tests._streams import AcloseOnlyClosable, BrokenClosable, Closable

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from riko.definitions._module_definition import ModuleDefinition
    from riko.types._streams import (
        AsyncCascade,
        AsyncItemGenerator,
        AsyncStream,
        Cascade,
        InputLike,
        Item,
        Stream,
    )
    from riko.types._wrappers import Func, SyncModuleWrapper


def _unbound_relay_workflow() -> Workflow:
    """Chains a source into a relay that binds a resource no context provides."""
    b = ModuleNode(id="b", name="relay", resources={"slot": "primary"})
    edge = StreamEdge(Endpoint("a", "out"), Endpoint("b", "in"))
    return build_workflow([SRC_NODE, b], edges=(edge,), resources=("primary",))


async def _agen_closing_seed(closed: list[str]) -> AsyncItemGenerator:
    try:
        yield {"x": 1}
        yield {"x": 2}
    finally:
        closed.append("closed")


async def _agen_endless(closed: list[str]):
    try:
        while True:
            yield {"t": "a"}
    finally:
        closed.append("closed")


async def _agen_endless_slow_close(closed: list[str]):
    try:
        while True:
            yield {"t": "a"}
    finally:
        await async_sleep(0.5)
        closed.append("closed")


class _TwoItems:
    """A two-item iterator."""

    def __init__(self, closed: list[str]) -> None:
        self.closed, self.index = closed, 0

    def __iter__(self) -> Self:
        return self

    def __next__(self) -> Item:
        if self.index == 2:
            raise StopIteration

        self.index += 1
        return {"x": self.index}


class ClosingIterator(_TwoItems):
    """A two-item iterator with ``close`` that is not a generator."""

    def close(self) -> None:
        self.closed.append("closed")


class _FailingCascade:
    """A sync cascade whose second branch fails and whose ``close`` records itself."""

    def __init__(self, closed: list[str]) -> None:
        self.closed, self.taken = closed, 0

    def __iter__(self) -> Self:
        return self

    def __next__(self) -> Stream:
        self.taken += 1

        if self.taken == 2:
            msg = "take failed"
            raise RuntimeError(msg)

        return iter([])

    def close(self) -> None:
        self.closed.append("closed")


def _bare_split_plan(
    closed: list[str],
    make: Callable[[list[str]], Cascade] = _FailingCascade,
    node: ModuleNode = SPLIT_NODE,
) -> ExecutionPlan:
    """Plans a source into a bare sync-only splitter that hands back its cascade."""

    def split(_items: object = None, **_: object) -> Cascade:
        return make(closed)

    stamp_wrapper_meta(
        split,
        name="split",
        module_type="splitter",
        subtype="splitter",
        subtypes={"splitter"},
        pollable=False,
        loopable=False,
        is_async=False,
    )
    src = tag_source(lambda _items=None, **_: iter([]))
    dispatcher = build_dispatcher(
        build_sync_definition(src), build_sync_definition(split, name="split")
    )
    nodes = [SRC_NODE, node]
    edge = StreamEdge(Endpoint("a", "out"), Endpoint("s", "in"))
    flow = build_workflow(nodes, edges=(edge,))
    return ExecutionPlan.from_workflow(flow, dispatcher)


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


class _SlowAcloseIterator(_TwoItems):
    """A two-item iterator whose only close, ``aclose``, outlasts shutdown."""

    async def aclose(self) -> None:
        await async_sleep(0.3)
        self.closed.append("closed")


class _FailingAsyncIterator:
    """An ``aclose``-able async iterator that fails on its first read."""

    def __init__(self, closed: list[str]) -> None:
        self.closed = closed

    def __aiter__(self) -> Self:
        return self

    async def __anext__(self) -> Item:
        raise RuntimeError("read failed")

    async def aclose(self) -> None:
        self.closed.append("closed")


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


_BOTH = ["closed", "handle"]
_CLOSED = ["closed"]
_SKIP = skipif_sync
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


def _gen_counting(closed: list[bool]) -> Stream:
    index = 0

    try:
        while True:
            yield {"x": index}
            index += 1
    finally:
        closed.append(True)


class _CountingIterator:
    """An endless closable item iterator that is not a generator."""

    def __init__(self, closed: list[bool]) -> None:
        self.closed, self.index = closed, -1

    def __iter__(self) -> Self:
        return self

    def __next__(self) -> Item:
        self.index += 1
        return {"x": self.index}

    def close(self) -> None:
        self.closed.append(True)


class AsyncCloseIterator(_TwoItems):
    """A two-item iterator whose only close is an ``async def close``."""

    async def close(self) -> None:
        self.closed.append("closed")


class AcloseOnlyIterator(_TwoItems):
    """A two-item iterator whose only close is ``aclose``."""

    async def aclose(self) -> None:
        self.closed.append("closed")


async def _record_close(closed: list[str]) -> None:
    closed.append("closed")


class AwaitableCloseIterator(_TwoItems):
    """A two-item iterator whose sync ``close`` returns an awaitable."""

    def close(self) -> Awaitable[None]:
        return _record_close(self.closed)


class FailingCloseIterator(_TwoItems):
    """A two-item iterator whose ``close`` records itself then fails."""

    def close(self) -> None:
        self.closed.append("closed")
        raise RuntimeError("close failed")


class FailingAcloseIterator(_TwoItems):
    """A two-item iterator whose only close, ``aclose``, records itself then fails."""

    async def aclose(self) -> None:
        self.closed.append("closed")
        raise RuntimeError("close failed")


class FailingAsyncCloseIterator(ClosingAsyncIterator):
    """A two-item async iterator whose ``aclose`` records itself then fails."""

    async def aclose(self) -> None:
        await super().aclose()
        raise RuntimeError("close failed")


COUNTING_SOURCES = [
    pytest.param(_gen_counting, id="generator"),
    pytest.param(_CountingIterator, id="closable-iterator"),
]


def _seeded(make, closed: list[str]):
    return build_doubler_plan("double"), make(closed)


def _returned(make, closed: list[str]):
    returned = tag_source(lambda _=None, **__: make(closed))
    return build_definition_plan(build_sync_definition(returned)), None


def _streamed(make, closed: list[str]):
    src = tag_source(lambda _=None, **__: make(closed))
    dispatcher = build_dispatcher(build_sync_definition(src), PASS_DEFINITION)
    nodes = (SRC_NODE, PASS_NODE)
    return ExecutionPlan.from_workflow(Workflow().with_nodes(*nodes), dispatcher), None


# Each value's only close is async: a seed, a sync pipe's returned iterator, and a
# non-output node's stream.
ASYNC_ONLY_CLOSES = [
    pytest.param(_seeded, AsyncCloseIterator, id="seed-async-close"),
    pytest.param(_seeded, AcloseOnlyIterator, id="seed-aclose"),
    pytest.param(_returned, AsyncCloseIterator, id="return-async-close"),
    pytest.param(_returned, AcloseOnlyIterator, id="return-aclose"),
    pytest.param(_streamed, AsyncCloseIterator, id="node-stream-async-close"),
    pytest.param(_streamed, AcloseOnlyIterator, id="node-stream-aclose"),
]


# Values the run's own close reaches (a seed closes with the execution instead).
RUN_CLOSED_VALUES = [
    pytest.param(_returned, id="return"),
    pytest.param(_streamed, id="node-stream"),
]


# A run whose output stream the caller never closes, unread or read once.
ABANDONED_RUNS = [
    pytest.param(_returned, 0, id="return-unread"),
    pytest.param(_returned, 1, id="return-read-once"),
    pytest.param(_streamed, 0, id="node-stream-unread"),
    pytest.param(_streamed, 1, id="node-stream-read-once"),
]


def _endless_input(closed: list[str]):
    # The source stays referenced and never ends, so only the node finishing can
    # close it before the run itself is closed.
    sources = []

    async def gen():
        try:
            while True:
                yield {"x": 1}
        finally:
            closed.append("closed")

    @tag_source
    def src(_items=None, **_):
        sources.append(gen())
        return sources[-1]

    def take_two(items, **_):
        for index, item in enumerate(items):
            if index == 2:
                break

            yield item

    dispatcher = build_dispatcher(
        build_async_definition(src), build_sync_definition(take_two, name="take")
    )
    nodes = (SRC_NODE, ModuleNode(id="b", name="take"))
    plan = ExecutionPlan.from_workflow(Workflow().with_nodes(*nodes), dispatcher)
    return plan, [{"x": 1}, {"x": 1}]


def _closing_return(closed: list[str]):
    returned = tag_source(lambda _=None, **__: ClosingIterator(closed))
    plan = build_definition_plan(build_sync_definition(returned))
    return plan, [{"x": 1}, {"x": 2}]


# A sync worker node's input, and a sync endpoint's returned iterator.
EARLY_CLOSED_VALUES = [
    pytest.param(_endless_input, id="input"),
    pytest.param(_closing_return, id="raw-return"),
]


def _aclosing_relay(items, **_):
    return aauto_close(arelay_pipe(items), items)


# A native node's async input, closed by the run alone or by the node and the run.
NATIVE_CLOSED_INPUTS = [
    pytest.param(_agen_endless, arelay_pipe, id="generator"),
    pytest.param(ClosingAsyncIterator, _aclosing_relay, id="aclosing-iterator"),
]


class _ClosingAsyncCascade:
    """An async cascade of two one-item branches whose ``aclose`` records itself."""

    def __init__(self, closed: list[str]) -> None:
        self.closed = closed
        self.branches = iter([as_async([{"x": 1}]), as_async([{"x": 2}])])

    def __aiter__(self) -> Self:
        return self

    async def __anext__(self) -> AsyncStream:
        try:
            branch = next(self.branches)
        except StopIteration:
            raise StopAsyncIteration from None

        return branch

    async def aclose(self) -> None:
        self.closed.append("closed")


class _ClosingAsyncStream:
    """Reads an async stream and records each ``aclose`` before passing it on."""

    def __init__(self, stream: AsyncStream, closed: list[str]) -> None:
        self.stream, self.closed = stream, closed

    def __aiter__(self) -> Self:
        return self

    async def __anext__(self) -> Item:
        return await anext(self.stream)

    async def aclose(self) -> None:
        self.closed.append("closed")

        if isinstance(self.stream, AsyncGenerator):
            await self.stream.aclose()


def _async_cascade_plan(
    closed: list[str],
    _: pytest.MonkeyPatch | None = None,
    make: Callable[[list[str]], AsyncCascade] = _ClosingAsyncCascade,
) -> ExecutionPlan:
    """Plans a source into an async-only splitter that returns a closing cascade."""

    @splitter(objectify=False)
    async def asplit(_stream, _: object, __: object, **___: object):
        return make(closed)

    dispatcher = build_dispatcher(
        SRC_ECHO_DEFINITION, build_async_definition(asplit, name="split")
    )
    nodes = [SRC_NODE, SPLIT_NODE]
    edge = StreamEdge(Endpoint("a", "out"), Endpoint("s", "in"))
    flow = build_workflow(
        nodes, edges=(edge,), outputs={"default": Endpoint("s", "out")}
    )
    return ExecutionPlan.from_workflow(flow, dispatcher)


class _ClosingCascade:
    """A sync cascade of two one-item branches whose ``close`` records itself."""

    def __init__(self, closed: list[str]) -> None:
        self.closed = closed
        self.branches = iter([iter([{"x": 1}]), iter([{"x": 2}])])

    def __iter__(self) -> Self:
        return self

    def __next__(self) -> Stream:
        return next(self.branches)

    def close(self) -> None:
        self.closed.append("closed")


def _sync_cascade_plan(closed: list[str], _: pytest.MonkeyPatch) -> ExecutionPlan:
    """Plans a source into a bare sync-only splitter that returns a closing cascade."""
    return _bare_split_plan(closed, _ClosingCascade)


# A splitter's cascade, from a sync-only or an async-only splitter, with the run's
# seed and its output.
CLOSING_CASCADES = [
    pytest.param(_sync_cascade_plan, None, [], id="sync-only-cascade"),
    pytest.param(
        _async_cascade_plan,
        [{"x": 0}],
        [{"x": 1}],
        id="async-only-cascade",
        marks=_SKIP,
    ),
]


def _record_async_inputs(closed: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    """Records each close of an async input the sync execution builds."""
    to_async = sync_execution_module.to_async

    def recording_to_async(func, stream, **kwargs):
        return _ClosingAsyncStream(to_async(func, stream, **kwargs), closed)

    monkeypatch.setattr(sync_execution_module, "to_async", recording_to_async)


def _async_relay_input_plan(
    closed: list[str], monkeypatch: pytest.MonkeyPatch
) -> ExecutionPlan:
    """Plans a sync source read by an async-only relay, recording its input's close."""
    _record_async_inputs(closed, monkeypatch)
    dispatcher = build_dispatcher(SRC_ECHO_DEFINITION, M_ARELAY_DEFINITION)
    nodes = (SRC_NODE, M_NODE)
    return ExecutionPlan.from_workflow(Workflow().with_nodes(*nodes), dispatcher)


def _async_split_input_plan(
    closed: list[str], monkeypatch: pytest.MonkeyPatch
) -> ExecutionPlan:
    """Plans a sync source into a lazy async-only split, recording its input's close."""
    _record_async_inputs(closed, monkeypatch)
    dispatcher = build_dispatcher(
        SRC_ECHO_DEFINITION, build_async_definition(async_split, name="split")
    )
    nodes = [SRC_NODE, SPLIT_NODE]
    edge = StreamEdge(Endpoint("a", "out"), Endpoint("s", "in"))
    outputs = {"default": Endpoint("s", "out")}
    flow = build_workflow(nodes, edges=(edge,), outputs=outputs)
    return ExecutionPlan.from_workflow(flow, dispatcher)


class _ScriptedCascade:
    """A sync and async cascade that hands out each branch, raising any error one."""

    def __init__(self, branches: list[object]) -> None:
        self.branches = iter(branches)

    def __iter__(self) -> Self:
        return self

    def __next__(self) -> object:
        if isinstance(branch := next(self.branches), Exception):
            raise branch

        return branch

    def __aiter__(self) -> Self:
        return self

    async def __anext__(self) -> object:
        try:
            branch = next(self)
        except StopIteration:
            raise StopAsyncIteration from None

        return branch


class _AcloseScriptedCascade(_ScriptedCascade):
    """A scripted cascade whose only close is ``aclose``, which records itself."""

    def __init__(self, branches: list[object], closes: list[str]) -> None:
        super().__init__(branches)
        self.closes = closes

    async def aclose(self) -> None:
        self.closes.append("cascade")


def _sync_scripted_plan(
    branches: list[object],
    splits: int = 2,
    cascade: Callable[[list[object]], _ScriptedCascade] = _ScriptedCascade,
) -> ExecutionPlan:
    """Plans a source into a sync-only splitter that hands out ``branches``."""
    node = ModuleNode(id="s", name="split", conf={"splits": splits})
    make = lambda _: cast("Cascade", cascade(branches))
    return _bare_split_plan([], make, node)


def _async_scripted_plan(branches: list[object]) -> ExecutionPlan:
    """Plans a source into an async-only splitter that hands out ``branches``."""
    cascade = cast("AsyncCascade", _ScriptedCascade(branches))
    return _async_cascade_plan([], make=lambda _: cascade)


def _failed_take(closes: list[str]) -> list[object]:
    return [Closable("first", closes), RuntimeError("take failed")]


def _list_branch(closes: list[str]) -> list[object]:
    return [Closable("first", closes), []]


def _extra_branch(closes: list[str]) -> list[object]:
    names = ("second", "third")
    return [BrokenClosable("first", closes), *(Closable(n, closes) for n in names)]


def _async_close_second_branch(closes: list[str]) -> list[object]:
    branches = (AcloseOnlyClosable("second", closes), Closable("third", closes))
    return [Closable("first", closes), *branches]


def _broken_unread_branch(closes: list[str]) -> list[object]:
    return [Closable("kept", closes), BrokenClosable("unread", closes)]


def _broken_unread_branches(closes: list[str]) -> list[object]:
    names = ("unread", "unread too")
    return [Closable("kept", closes), *(BrokenClosable(n, closes) for n in names)]


# A splitter, sync-only or async-only, with its run's seed.
SCRIPTED_SPLITTERS = [
    pytest.param(_sync_scripted_plan, None, id="sync-only"),
    pytest.param(_async_scripted_plan, X_ROWS, id="async-only", marks=_SKIP),
]
# The branches a splitter hands out, the error the run raises, and the closes.
FAILED_SPLITS = [
    pytest.param(_failed_take, RuntimeError, "take failed", ["first"], id="take"),
    pytest.param(_list_branch, TypeError, "returned a list", ["first"], id="list"),
    pytest.param(
        _extra_branch,
        InvalidPipelineError,
        "yielded more than 2",
        ["first", "second", "third"],
        id="count",
    ),
]


class _CloseFailingCascade(_AcloseScriptedCascade):
    """A scripted cascade whose close, sync or async, records itself and then fails."""

    def close(self) -> None:
        self.closes.append("cascade")
        raise OSError("cascade close failed")

    async def aclose(self) -> None:
        self.close()


def _cascade_branches(closes: list[str]) -> list[object]:
    return [Closable(name, closes) for name in ("first", "second", "third")]


def _sync_close_failing_plan(closes: list[str]) -> ExecutionPlan:
    branches = _cascade_branches(closes)
    cascade = partial(_CloseFailingCascade, closes=closes)
    return _sync_scripted_plan(branches, cascade=cascade)


def _async_close_failing_plan(closes: list[str]) -> ExecutionPlan:
    branches = _cascade_branches(closes)
    cascade = cast("AsyncCascade", _CloseFailingCascade(branches, closes))
    return _async_cascade_plan([], make=lambda _: cascade)


# A splitter, sync-only or async-only, whose cascade fails to close once every branch is
# taken, with its run's seed.
CASCADE_CLOSE_FAILURES = [
    pytest.param(_sync_close_failing_plan, None, id="sync-only"),
    pytest.param(_async_close_failing_plan, X_ROWS, id="async-only", marks=_SKIP),
]

# The branches a sync-only splitter hands out, the error a run raises, and the closes.
UNREAD_BRANCH_CLOSES = [
    pytest.param(
        _broken_unread_branch,
        OSError,
        "unread close failed",
        ["unread", "kept"],
        id="unread-port-close",
    ),
    pytest.param(
        _broken_unread_branches,
        ExceptionGroup,
        "multiple errors closing the stream",
        ["unread", "unread too", "kept"],
        id="unread-port-closes",
    ),
]
SYNC_RUN_SPLIT_CLOSES = [
    pytest.param(
        _async_close_second_branch,
        InvalidPipelineError,
        "only close is async",
        ["first"],
        id="async-only-close",
    ),
    *UNREAD_BRANCH_CLOSES,
]


# Plans whose run closes an async value it reads through the portal.
RUN_OWNED_ASYNC_VALUES = [
    pytest.param(_async_relay_input_plan, id="async-only-relay-input"),
    pytest.param(_async_split_input_plan, id="async-only-split-input"),
]


def _tag_loopable_source(fn: Func[object]) -> SyncModuleWrapper:
    return tag_source(mark_loopable(fn))


# Tags a source that runs over its whole input, or once per input item.
SOURCE_TAGS = [
    pytest.param(tag_source, id="whole-stream"),
    pytest.param(_tag_loopable_source, id="per-item"),
]


def _gen_rows(rows, **_):
    yield from rows


_GEN_PROBE = build_sync_definition(_gen_rows, name="probe")


_ASYNC_PROBE = build_async_definition(arelay_pipe, name="probe")


# A node that reads a source over its whole input, once per item, or async-only.
SOURCE_READERS = [
    pytest.param(_GEN_PROBE, id="whole-stream"),
    pytest.param(PROCESSOR_PROBE, id="per-item"),
    pytest.param(_ASYNC_PROBE, id="async-only", marks=skipif_sync),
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
    pytest.param(_TwoItems, [], [], id="plain"),
    pytest.param(None, [], _CLOSED, id="source"),
]
_ASYNC_ONLY_SEED_KINDS = [
    pytest.param(ClosingAsyncIterator, _CLOSED, _CLOSED, id="aio-cursor", marks=_SKIP),
    pytest.param(
        _ClosingAsyncCursorHandle,
        ["handle"],
        _BOTH,
        id="closing-async-cursor-handle",
        marks=skipif_sync,
    ),
    pytest.param(_AsyncCursorHandle, [], _CLOSED, id="aio-cursor-handle", marks=_SKIP),
    pytest.param(
        AsyncCloseAsyncIterator,
        _CLOSED,
        _CLOSED,
        id="async-close-cursor",
        marks=skipif_sync,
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
    pytest.param(_resolve_seed, id="awaitable", marks=skipif_sync),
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


class TestPlanClose:
    @pytest.mark.parametrize(("make_seed", "expected"), RUN_CLOSING_SEEDS)
    def test_run_closes_a_seed_once_on_exit(self, make_seed, expected) -> None:
        closed: list[str] = []
        plan = build_doubler_plan("double")

        with SyncExecution() as execution:
            stream = execution.run(plan, seed=make_seed(closed))
            assert next(stream) == {"x": 2}
            assert closed == []

        assert closed == expected

    @pytest.mark.parametrize("tag", SOURCE_TAGS)
    @pytest.mark.parametrize("build", COUNTING_SOURCES)
    def test_run_closes_a_sync_source_once_on_early_exit(self, build, tag) -> None:
        closed: list[bool] = []
        src = tag(lambda _items=None, **_: build(closed))
        dispatcher = build_dispatcher(build_sync_definition(src), PASS_DEFINITION)
        flow = Workflow().with_nodes(SRC_NODE, PASS_NODE)
        plan = ExecutionPlan.from_workflow(flow, dispatcher)

        with SyncExecution() as execution:
            stream = execution.run(plan)
            assert next(stream) == {"x": 0}
            assert closed == []

        assert closed == [True]

    @skipif_sync
    def test_run_closes_an_async_native_source_on_exit(self) -> None:
        # Not an async generator, so only an explicit aclose can end it.
        closed: list[str] = []

        @tag_source
        def src(_items=None, **_):
            return ClosingAsyncIterator(closed)

        plan = build_definition_plan(build_async_definition(src, name="asrc"))

        with SyncExecution() as execution:
            stream = execution.run(plan)
            assert next(stream) == {"x": 1}
            assert closed == []

        assert closed == ["closed"]

    @skipif_sync
    def test_run_closes_an_async_only_source_once_through_an_async_only_relay(
        self,
    ) -> None:
        closed: list[str] = []

        @tag_source
        def src(_items=None, **_):
            return ClosingAsyncIterator(closed)

        dispatcher = build_dispatcher(
            build_async_definition(src, name="asrc"), M_ARELAY_DEFINITION
        )
        nodes = (ASRC_NODE, M_NODE)
        plan = ExecutionPlan.from_workflow(Workflow().with_nodes(*nodes), dispatcher)

        with SyncExecution() as execution:
            assert list(execution.run(plan)) == [{"x": 1}, {"x": 2}]

        assert closed == ["closed"]

    @skipif_sync
    def test_run_closes_an_unfinished_async_only_item_on_the_portal(self) -> None:
        closed: list[str] = []
        src = mark_async_loopable(lambda _items=None, **_: _agen_endless(closed))
        pipe = tag_source(src)
        plan = build_definition_plan(build_async_definition(pipe))

        with SyncExecution() as execution:
            stream = run_items(execution, plan)
            assert next(stream) == {"t": "a"}
            stream.close()
            assert closed == ["closed"]

    @skipif_sync
    def test_run_closes_an_unfinished_async_only_stream_on_the_portal(self) -> None:
        closed: list[str] = []
        src = tag_source(lambda _items=None, **_: _agen_endless(closed))
        plan = build_definition_plan(build_async_definition(src))

        with SyncExecution() as execution:
            stream = run_items(execution, plan)
            assert next(stream) == {"t": "a"}
            stream.close()
            assert closed == ["closed"]

    @skipif_sync
    def test_run_closes_an_async_only_value_whose_first_read_fails(self) -> None:
        closed: list[str] = []
        src = tag_source(lambda _items=None, **_: _FailingAsyncIterator(closed))
        plan = build_definition_plan(build_async_definition(src))

        with SyncExecution() as execution:
            with pytest.raises(RuntimeError, match="read failed"):
                list(execution.run(plan))

            assert closed == ["closed"]

    @skipif_sync
    def test_build_envelope_stream_closes_an_abandoned_async_only_stream_on_exit(
        self,
    ) -> None:
        closed: list[str] = []
        src = tag_source(lambda _items=None, **_: ClosingAsyncIterator(closed))
        plan = build_definition_plan(build_async_definition(src))

        with SyncExecution() as execution:
            assert next(execution.build_envelope_stream(plan)).value == {"x": 1}

        assert closed == ["closed"]

    @skipif_sync
    def test_run_closes_a_drained_async_only_item_result_on_the_portal(self) -> None:
        # Not an async generator, so only an explicit aclose can end it.
        closed: list[str] = []
        pipe = mark_async_loopable(lambda _item, **_: ClosingAsyncIterator(closed))
        plan = build_definition_plan(build_async_definition(pipe, name="m"))

        with SyncExecution() as execution:
            assert list(execution.run(plan, seed={"x": 0})) == [{"x": 1}, {"x": 2}]
            assert closed == ["closed"]

    def test_run_closes_built_streams_when_a_later_node_fails(self) -> None:
        closed: list[str] = []
        src = tag_source(lambda _items=None, **_: ClosingIterator(closed))
        dispatcher = build_dispatcher(build_sync_definition(src), RELAY_DEFINITION)
        plan = ExecutionPlan.from_workflow(_unbound_relay_workflow(), dispatcher)

        with (
            pytest.raises(InvalidPipelineError, match="doesn't provide"),
            SyncExecution() as execution,
        ):
            execution.run(plan)

        assert closed == ["closed"]

    def test_run_reports_a_failed_close_beside_the_build_error(self) -> None:
        closed: list[str] = []
        src = tag_source(lambda _items=None, **_: FailingCloseIterator(closed))
        dispatcher = build_dispatcher(build_sync_definition(src), RELAY_DEFINITION)
        plan = ExecutionPlan.from_workflow(_unbound_relay_workflow(), dispatcher)

        with (
            pytest.raises(InvalidPipelineError, match="doesn't provide") as info,
            SyncExecution() as execution,
        ):
            execution.run(plan)

        assert "RuntimeError" in info.value.__notes__[0]
        assert closed == ["closed"]

    def test_run_closes_a_sync_source_as_soon_as_its_output_closes(self) -> None:
        closed: list[bool] = []
        src = tag_source(lambda _items=None, **_: _gen_counting(closed))
        dispatcher = build_dispatcher(build_sync_definition(src), PASS_DEFINITION)
        flow = Workflow().with_nodes(SRC_NODE, PASS_NODE)
        plan = ExecutionPlan.from_workflow(flow, dispatcher)

        with SyncExecution() as execution:
            stream = execution.run(plan)
            assert next(stream) == {"x": 0}
            stream.close()  # pyright: ignore[reportAttributeAccessIssue]
            assert closed == [True]

    @skipif_sync
    @pytest.mark.parametrize("build", RUN_OWNED_ASYNC_VALUES)
    def test_run_closes_a_run_owned_async_value_once_with_its_run(
        self, build, monkeypatch
    ) -> None:
        closed: list[str] = []
        plan = build(closed, monkeypatch)

        with SyncExecution() as execution:
            stream = execution.run(plan, seed=X_ROWS)
            assert next(stream) == {"x": 1}
            stream.close()  # pyright: ignore[reportAttributeAccessIssue]
            assert closed == ["closed"]

        assert closed == ["closed"]

    @pytest.mark.parametrize(("script", "error", "match", "expected"), FAILED_SPLITS)
    @pytest.mark.parametrize(("build", "seed"), SCRIPTED_SPLITTERS)
    def test_run_closes_each_taken_branch_when_a_split_fails(
        self, build, seed, script, error, match, expected
    ) -> None:
        closes: list[str] = []
        plan = build(script(closes))

        with SyncExecution() as execution, pytest.raises(error, match=match):
            execution.run(plan, seed=seed)

        assert closes == expected

    @pytest.mark.parametrize(("build", "seed"), CASCADE_CLOSE_FAILURES)
    def test_run_closes_each_taken_branch_when_the_cascade_close_fails(
        self, build, seed
    ) -> None:
        closes: list[str] = []
        plan = build(closes)

        with SyncExecution() as execution, pytest.raises(OSError, match="cascade"):
            execution.run(plan, seed=seed)

        assert closes == ["cascade", "first", "second", "third"]

    @pytest.mark.parametrize(
        ("script", "error", "match", "expected"), SYNC_RUN_SPLIT_CLOSES
    )
    def test_run_closes_every_other_branch_when_a_branch_close_fails(
        self, script, error, match, expected
    ) -> None:
        closes: list[str] = []
        branches = script(closes)
        plan = _sync_scripted_plan(branches, len(branches))

        with SyncExecution() as execution, pytest.raises(error, match=match):
            execution.run(plan)

        assert closes == expected

    @pytest.mark.parametrize(("build", "seed", "expected"), CLOSING_CASCADES)
    def test_run_closes_a_cascade_once_its_streams_are_taken(
        self, build, seed, expected, monkeypatch
    ) -> None:
        closed: list[str] = []
        plan = build(closed, monkeypatch)

        with SyncExecution() as execution:
            stream = execution.run(plan, seed=seed)
            assert closed == ["closed"]
            assert list(stream) == expected

        assert closed == ["closed"]

    @skipif_sync
    def test_run_closes_an_async_cascade_once_at_take_when_its_output_closes_early(
        self, monkeypatch
    ) -> None:
        closed: list[str] = []
        plan = _async_cascade_plan(closed, monkeypatch)

        with SyncExecution() as execution:
            stream = execution.run(plan, seed=X_ROWS)
            assert closed == ["closed"]
            assert next(stream) == {"x": 1}
            stream.close()  # pyright: ignore[reportAttributeAccessIssue]

        assert closed == ["closed"]

    @pytest.mark.parametrize("probe", SOURCE_READERS)
    def test_run_closing_its_output_before_a_read_closes_the_source(
        self, probe: ModuleDefinition
    ) -> None:
        events: list[str] = []

        @tag_source
        def src(_items=None, **_):
            return RecordingBranch([{"x": 0}], events, "src")

        dispatcher = build_dispatcher(build_sync_definition(src), probe)
        flow = Workflow().with_nodes(SRC_NODE, PROBE_NODE)
        plan = ExecutionPlan.from_workflow(flow, dispatcher)

        with SyncExecution() as execution:
            run = execution.build_envelope_stream(plan)
            run.output.close()  # pyright: ignore[reportAttributeAccessIssue]
            assert events == ["src-close"]

        assert events == ["src-close"]

    def test_run_rejects_an_item_result_whose_close_must_be_awaited(self) -> None:
        closed: list[str] = []
        make = partial(AwaitableCloseIterator, closed)
        src = _tag_loopable_source(lambda _items=None, **_: make())
        plan = build_definition_plan(build_sync_definition(src))

        with (
            SyncExecution() as execution,
            pytest.raises(InvalidPipelineError, match="async resource cleanup"),
        ):
            list(execution.run(plan))

        assert closed == []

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

    @pytest.mark.parametrize(("build", "make"), ASYNC_ONLY_CLOSES)
    def test_run_rejects_a_value_whose_only_close_is_async(self, build, make) -> None:
        plan, seed = build(make, [])

        with (
            SyncExecution() as execution,
            pytest.raises(InvalidPipelineError, match="only close is async"),
        ):
            execution.run(plan, seed=seed)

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


class TestAsyncPlanClose:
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

    @pytest.mark.parametrize(("build", "make"), ASYNC_ONLY_CLOSES)
    @async_test
    async def test_arun_closes_a_value_whose_only_close_is_async(self, build, make):
        closed: list[str] = []
        plan, seed = build(make, closed)

        async with AsyncExecution() as execution:
            stream = await arun_items(execution, plan, seed=seed)
            assert await anext(stream)
            await stream.aclose()

        assert closed == ["closed"]

    @pytest.mark.parametrize("build", RUN_CLOSED_VALUES)
    @async_test
    async def test_arun_does_not_retry_a_failed_close(self, build):
        """A close that fails raises once, to its caller, and exit leaves it alone."""
        closed: list[str] = []
        plan, seed = build(FailingAcloseIterator, closed)

        async with AsyncExecution() as execution:
            stream = await arun_items(execution, plan, seed=seed)
            assert await anext(stream)

            with pytest.raises(RuntimeError, match="close failed"):
                await stream.aclose()

        assert closed == ["closed"]

    @pytest.mark.timeout(1)
    @async_test
    async def test_arun_closes_a_sync_only_value_when_cancelled_mid_start(self):
        closed: list[str] = []
        scope = CancelScope()

        def src(_items=None, **_):
            syncify(maybe_async, scope.cancel)
            return ClosingIterator(closed)

        plan = build_definition_plan(build_sync_definition(tag_source(src)))

        async with AsyncExecution() as execution:
            with scope:
                await execution.arun(plan)

        assert scope.cancelled_caught
        assert closed == ["closed"]

    @pytest.mark.timeout(1)
    @async_test
    async def test_arun_bounds_a_failed_run_close_by_the_shutdown_timeout(self):
        closed: list[str] = []
        src = tag_source(lambda _items=None, **_: _SlowAcloseIterator(closed))
        dispatcher = build_dispatcher(build_sync_definition(src), RELAY_DEFINITION)
        plan = ExecutionPlan.from_workflow(_unbound_relay_workflow(), dispatcher)
        settings = ExecutionSettings(shutdown_timeout=0.05)

        async def run_failing() -> None:
            async with AsyncExecution(settings=settings) as execution:
                with pytest.raises(InvalidPipelineError, match="doesn't provide"):
                    await execution.arun(plan)

        with pytest.raises(TimeoutError):
            await run_failing()

        assert closed == []

    @async_test
    async def test_arun_closes_a_sync_only_cascade_whose_take_fails(self):
        closed: list[str] = []
        plan = _bare_split_plan(closed)

        async with AsyncExecution() as execution:
            with pytest.raises(RuntimeError, match="take failed"):
                await execution.arun(plan)

        assert closed == ["closed"]

    @pytest.mark.parametrize("build", RUN_CLOSED_VALUES)
    @async_test
    async def test_arun_closing_the_output_before_a_read_closes_the_source(self, build):
        closed: list[str] = []
        plan, seed = build(ClosingIterator, closed)

        async with AsyncExecution() as execution:
            stream = await arun_items(execution, plan, seed=seed)
            await stream.aclose()
            assert closed == ["closed"]

        assert closed == ["closed"]

    @pytest.mark.parametrize(("script", "error", "match", "expected"), FAILED_SPLITS)
    @pytest.mark.parametrize(("build", "seed"), SCRIPTED_SPLITTERS)
    @async_test
    async def test_arun_closes_each_taken_branch_when_a_split_fails(
        self, build, seed, script, error, match, expected
    ) -> None:
        closes: list[str] = []
        plan = build(script(closes))

        async with AsyncExecution() as execution:
            with pytest.raises(error, match=match):
                await execution.arun(plan, seed=seed)

        assert closes == expected

    @pytest.mark.parametrize(("build", "seed"), CASCADE_CLOSE_FAILURES)
    @async_test
    async def test_arun_closes_each_taken_branch_when_the_cascade_close_fails(
        self, build, seed
    ) -> None:
        closes: list[str] = []
        plan = build(closes)

        async with AsyncExecution() as execution:
            with pytest.raises(OSError, match="cascade"):
                await execution.arun(plan, seed=seed)

        assert closes == ["cascade", "first", "second", "third"]

    @async_test
    async def test_arun_awaits_a_sync_splitter_branch_whose_only_close_is_async(
        self,
    ) -> None:
        closes: list[str] = []
        branches = [AcloseOnlyClosable("first", closes), Closable("second", closes)]
        plan = _sync_scripted_plan(branches)

        async with AsyncExecution() as execution:
            stream = await execution.arun(plan)
            assert [item async for item in stream] == []

        assert closes == ["second", "first"]

    @async_test
    async def test_arun_awaits_a_sync_splitter_cascade_whose_only_close_is_async(
        self,
    ) -> None:
        closes: list[str] = []
        branches: list[object] = [Closable("first", closes), Closable("second", closes)]
        cascade = partial(_AcloseScriptedCascade, closes=closes)
        plan = _sync_scripted_plan(branches, cascade=cascade)

        async with AsyncExecution() as execution:
            stream = await execution.arun(plan)
            assert closes == ["cascade", "second"]
            assert [item async for item in stream] == []

        assert closes == ["cascade", "second", "first"]

    @pytest.mark.parametrize(("script", "error", "match", "expected"), FAILED_SPLITS)
    @async_test
    async def test_arun_awaits_an_async_only_cascade_close_when_a_split_fails(
        self, script, error, match, expected
    ) -> None:
        closes: list[str] = []
        cascade = partial(_AcloseScriptedCascade, closes=closes)
        plan = _sync_scripted_plan(script(closes), cascade=cascade)

        async with AsyncExecution() as execution:
            with pytest.raises(error, match=match):
                await execution.arun(plan)

        assert closes == ["cascade", *expected]

    @pytest.mark.parametrize(
        ("script", "error", "match", "expected"), UNREAD_BRANCH_CLOSES
    )
    @async_test
    async def test_arun_closes_every_other_branch_when_a_branch_close_fails(
        self, script, error, match, expected
    ) -> None:
        closes: list[str] = []
        branches = script(closes)
        plan = _sync_scripted_plan(branches, len(branches))

        async with AsyncExecution() as execution:
            with pytest.raises(error, match=match):
                await execution.arun(plan)

        assert closes == expected

    @pytest.mark.parametrize(("build", "seed", "expected"), CLOSING_CASCADES)
    @async_test
    async def test_arun_closes_a_cascade_once_its_streams_are_taken(
        self, build, seed, expected, monkeypatch
    ):
        closed: list[str] = []
        plan = build(closed, monkeypatch)

        async with AsyncExecution() as execution:
            stream = await execution.arun(plan, seed=seed)
            assert closed == ["closed"]
            assert [item async for item in stream] == expected

        assert closed == ["closed"]

    @pytest.mark.parametrize(("build", "pulls"), ABANDONED_RUNS)
    @async_test
    async def test_arun_closes_an_unclosed_run_at_exit(self, build, pulls: int):
        """The execution closes what a run built when its output is never closed."""
        closed: list[str] = []
        plan, seed = build(AsyncCloseIterator, closed)

        async with AsyncExecution() as execution:
            stream = await execution.arun(plan, seed=seed)

            for _ in range(pulls):
                assert await anext(stream)

        assert closed == ["closed"]

    @pytest.mark.parametrize("tag", SOURCE_TAGS)
    @pytest.mark.parametrize("build", COUNTING_SOURCES)
    @async_test
    async def test_arun_closes_a_lone_sync_source_when_its_output_closes_mid_stream(
        self, build, tag
    ):
        closed = []
        src = tag(lambda _items=None, **_: build(closed))
        plan = build_definition_plan(build_sync_definition(src))
        seen = []

        with fail_after(1):
            async with AsyncExecution() as execution:
                stream = await arun_items(execution, plan)

                async for item in stream:
                    seen.append(item)

                    if len(seen) == 3:
                        break

                await stream.aclose()

        assert seen == [{"x": 0}, {"x": 1}, {"x": 2}]
        assert closed == [True]

    @async_test
    async def test_arun_closes_built_streams_when_a_later_node_fails(self) -> None:
        closed: list[str] = []
        src = tag_source(lambda _items=None, **_: ClosingAsyncIterator(closed))
        dispatcher = build_dispatcher(build_async_definition(src), RELAY_DEFINITION)
        plan = ExecutionPlan.from_workflow(_unbound_relay_workflow(), dispatcher)

        with pytest.raises(InvalidPipelineError, match="doesn't provide"):
            async with AsyncExecution() as execution:
                await execution.arun(plan)

        assert closed == ["closed"]

    @async_test
    async def test_arun_reports_a_failed_close_beside_the_build_error(self) -> None:
        closed: list[str] = []
        src = tag_source(lambda _items=None, **_: FailingAsyncCloseIterator(closed))
        dispatcher = build_dispatcher(build_async_definition(src), RELAY_DEFINITION)
        plan = ExecutionPlan.from_workflow(_unbound_relay_workflow(), dispatcher)

        with pytest.raises(InvalidPipelineError, match="doesn't provide") as info:
            async with AsyncExecution() as execution:
                await execution.arun(plan)

        assert "RuntimeError" in info.value.__notes__[0]
        assert closed == ["closed"]

    @pytest.mark.parametrize("tag", SOURCE_TAGS)
    @pytest.mark.parametrize("build", COUNTING_SOURCES)
    @async_test
    async def test_arun_closes_a_sync_source_once_on_early_exit(
        self, build, tag
    ) -> None:
        closed: list[bool] = []
        src = tag(lambda _items=None, **_: build(closed))
        dispatcher = build_dispatcher(build_sync_definition(src), PASS_DEFINITION)
        flow = Workflow().with_nodes(SRC_NODE, PASS_NODE)
        plan = ExecutionPlan.from_workflow(flow, dispatcher)

        with fail_after(1):
            async with AsyncExecution() as execution:
                stream = await arun_items(execution, plan)
                assert await anext(stream) == {"x": 0}
                assert closed == []

        assert closed == [True]

    @async_test
    async def test_arun_closes_a_sync_worker_nodes_async_input_once(self):
        closed: list[str] = []
        src = tag_source(lambda _items=None, **_: ClosingAsyncIterator(closed))
        dispatcher = build_dispatcher(build_async_definition(src), RELAY_DEFINITION)
        nodes = (SRC_NODE, ModuleNode(id="b", name="relay"))
        plan = ExecutionPlan.from_workflow(Workflow().with_nodes(*nodes), dispatcher)

        with fail_after(1):
            async with AsyncExecution() as execution:
                stream = await arun_items(execution, plan)
                assert await anext(stream) == {"x": 1}
                await stream.aclose()

        assert closed == ["closed"]

    @pytest.mark.parametrize("build", EARLY_CLOSED_VALUES)
    @async_test
    async def test_arun_sync_worker_node_closes_its_input_once_it_finishes(
        self, build
    ) -> None:
        closed: list[str] = []
        plan, expected = build(closed)

        with fail_after(1):
            async with AsyncExecution() as execution:
                stream = await execution.arun(plan)
                assert [item async for item in stream] == expected
                assert closed == ["closed"]

    @async_test
    async def test_arun_sync_worker_node_closes_its_async_inputs_on_early_exit(
        self,
    ) -> None:
        # The sources stay referenced, so only the stream's own close can end them.
        closed, sources = [], []

        def tagged(tag):
            async def gen():
                try:
                    while True:
                        yield {"t": tag}
                finally:
                    closed.append(tag)

            @tag_source
            def src(_items=None, **_):
                sources.append(gen())
                return sources[-1]

            return src

        def interleave(items, others=None, **_):
            for row in zip(items, *(others or ()), strict=False):
                yield from row

        dispatcher = build_dispatcher(
            build_async_definition(tagged("a"), name="asrc"),
            build_async_definition(tagged("b"), name="bsrc"),
            build_sync_definition(interleave, name="interleave"),
        )
        nodes = [ASRC_NODE, BSRC_NODE, ModuleNode(id="m", name="interleave")]
        edges = (
            StreamEdge(Endpoint("a", "out"), Endpoint("m", "in")),
            StreamEdge(Endpoint("b", "out"), Endpoint("m", "in:1")),
        )
        flow = build_workflow(nodes, edges=edges)
        plan = ExecutionPlan.from_workflow(flow, dispatcher=dispatcher)
        upstream_closed = []

        with fail_after(1):
            async with AsyncExecution() as execution:
                stream = await arun_items(execution, plan)
                await anext(stream)
                await stream.aclose()
                upstream_closed = sorted(closed)

        assert upstream_closed == ["a", "b"]

    @pytest.mark.parametrize(("build", "downstream"), NATIVE_CLOSED_INPUTS)
    @async_test
    async def test_arun_native_async_node_closes_its_input_stream_on_early_exit(
        self, build, downstream
    ) -> None:
        # The source stays referenced, so only a close can end it.
        closed, sources = [], []

        @tag_source
        def src(_items=None, **_):
            sources.append(build(closed))
            return sources[-1]

        dispatcher = build_dispatcher(
            build_async_definition(src, name="asrc"),
            build_async_definition(downstream, name="apass"),
        )
        nodes = [ASRC_NODE, ModuleNode(id="p", name="apass")]
        edges = (StreamEdge(Endpoint("a", "out"), Endpoint("p", "in")),)
        flow = build_workflow(nodes, edges=edges)
        plan = ExecutionPlan.from_workflow(flow, dispatcher=dispatcher)
        upstream_closed = []

        with fail_after(1):
            async with AsyncExecution() as execution:
                stream = await arun_items(execution, plan)
                await anext(stream)
                await stream.aclose()
                upstream_closed = list(closed)

        assert upstream_closed == ["closed"]

    @async_test
    async def test_arun_closes_a_native_async_nodes_abandoned_input(self) -> None:
        """A native async node may stop reading its input without closing it."""
        closed: list[str] = []
        src = tag_source(lambda _items=None, **_: _agen_endless(closed))

        async def take_one(items, **_):
            it = aiter(items)
            yield await anext(it)

        dispatcher = build_dispatcher(
            build_async_definition(src, name="asrc"),
            build_async_definition(take_one, name="take"),
        )
        nodes = [ASRC_NODE, ModuleNode(id="t", name="take")]
        edges = (StreamEdge(Endpoint("a", "out"), Endpoint("t", "in")),)
        plan = ExecutionPlan.from_workflow(
            build_workflow(nodes, edges=edges), dispatcher
        )

        with fail_after(1):
            async with AsyncExecution() as execution:
                stream = await execution.arun(plan)
                assert [item async for item in stream] == [{"t": "a"}]

        assert closed == ["closed"]

    @async_test
    async def test_arun_unconsumed_sync_only_source_does_not_block_exit(self) -> None:
        pulled: list[int] = []

        @tag_source
        def src(_items=None, **_):
            for index in range(10_000):
                if len(pulled) >= 100:
                    raise RuntimeError("exit drained the unconsumed source")

                pulled.append(index)
                yield {"x": index}

        plan = build_definition_plan(build_sync_definition(src))

        with fail_after(1):
            async with AsyncExecution() as execution:
                await execution.arun(plan)

        assert pulled == []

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
        reason=(
            "bounding a split source close by the shutdown timeout is not yet "
            "implemented"
        ),
    )
    @async_test
    async def test_arun_bounds_a_split_source_close_by_the_shutdown_timeout(self):
        closed: list[str] = []
        src = tag_source(lambda _items=None, **_: _agen_endless_slow_close(closed))
        split = build_async_definition(async_split, name="split")
        dispatcher = build_dispatcher(build_async_definition(src), split)
        edge = StreamEdge(Endpoint("a", "out"), Endpoint("s", "in"))
        outputs = {"default": Endpoint("s", "out")}
        flow = build_workflow([SRC_NODE, SPLIT_NODE], edges=(edge,), outputs=outputs)
        plan = ExecutionPlan.from_workflow(flow, dispatcher)
        settings = ExecutionSettings(shutdown_timeout=0.05)
        start = perf_counter()

        with suppress(TimeoutError):
            async with AsyncExecution(settings=settings) as execution:
                stream = await arun_items(execution, plan)
                assert await anext(stream) == {"t": "a"}

        assert perf_counter() - start < 0.25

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
