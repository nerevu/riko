# vim: sw=4:ts=4:expandtab
"""Provides public tests for building and running a ``Pipeline``."""

from __future__ import annotations

import gc
import os
import signal
import warnings
from concurrent.futures.process import BrokenProcessPool
from contextlib import nullcontext
from dataclasses import replace
from functools import partial
from math import inf, nan
from operator import itemgetter, methodcaller
from pathlib import Path
from pickle import dumps, loads  # noqa: S403
from time import perf_counter, sleep
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

import pytest

from conftest import QUIET_LEAKS
from riko.bado._backend import async_sleep, checkpoint, fail_after, run
from riko.bado.itertools import alist, as_async, async_map
from riko.base._config import DEF_CONCURRENCY_LIMIT, DEFAULT_OUTPUT
from riko.base._config import settings as config
from riko.base._exceptions import (
    EmptyPipelineError,
    InvalidPipelineError,
    PipelineError,
    PipelineStateError,
)
from riko.base._paths import get_path
from riko.definitions._context import Context
from riko.definitions._nodes import ModuleNode, StreamEdge
from riko.definitions._resource_definition import Resource
from riko.definitions._settings import ExecutionSettings
from riko.definitions._workflow_definition import Workflow
from riko.ext import processor
from riko.modules import split as split_module
from riko.modules._names import Transforms
from riko.runtime._pipeline import Pipeline
from riko.types._enums import Executor, ModuleName
from riko.types._options import CallOptions
from riko.types._pipedef import Embed, PipeDag
from riko.types._workflow import Endpoint
from riko.types.modules import (
    ConfArg,
    FetchRawConf,
    ItemBuilderRawConf,
    Param,
    SortConf,
    SortConfRule,
    StrconcatConf,
    StrReplaceConf,
    StrReplaceConfRule,
    TokenizerRawConf,
)
from tests import X_ROW, X_ROWS, async_test, get_values, skipif_sync
from tests._execution import (
    RELAY_DEFINITION,
    UNION_NODE,
    AsyncCloseAsyncIterator,
    ClosingAsyncIterator,
    RecordingSink,
    adouble,
    agen_source,
    awaitable_source,
    build_async_definition,
    build_sync_definition,
    double,
    gen_closing_seed,
    registered_modules,
    tag_source,
)
from tests._lifecycle import EXPECTED, HASHED, ITEMS, VALUE, tokenized
from tests._resources import (
    CREDENTIAL,
    Connection,
    async_cm_factory,
    async_gen_factory,
    check_credential_and_lazy,
    sync_cm_factory,
    sync_gen_factory,
)
from tests._streams import AsyncPullLog, PullLog
from tests._workflows import require_module_node

if TYPE_CHECKING:
    from collections.abc import Callable, Generator

    from riko.types._pipedef import DagModule
    from riko.types._streams import Item, Items

_FEED = get_path("feed.xml")
_SORT_CONF_RULE = SortConfRule(dir="desc")
_SORT_CONF = SortConf({"rule": _SORT_CONF_RULE})
_OPTIONS = CallOptions(emit=True, field="title")
_TOKENIZER_CONF = TokenizerRawConf(delimiter=ConfArg(type="text", value=" "))
_EMBED = Embed(name="tokenizer", conf=_TOKENIZER_CONF)


class _Mod(ModuleName):
    HASH = "hash"
    TRUNCATE = "truncate"


_HASH = Pipeline.from_module(_Mod.HASH)
_OTHER_NODE = ModuleNode(id="other", name="hash")
_RAW_OUTPUTS = {**_HASH.workflow.outputs, "raw": Endpoint("hash-1", "out")}
_TAGGED = Pipeline(Workflow(_HASH.workflow.nodes, outputs=_RAW_OUTPUTS))
_TRUNCATED = Pipeline().pipe(_Mod.TRUNCATE, conf={"count": 1})
_PARITY_STRR_CONF = StrReplaceConf({"rule": StrReplaceConfRule(find="c", replace="C")})

_STRR_ASSIGN = methodcaller(
    "strreplace", conf=_PARITY_STRR_CONF, options={"assign": "content"}
)

_SMOKE = pytest.mark.smoke
_IN_FLIGHT = DEF_CONCURRENCY_LIMIT + 4
# A stopped run must end well before a blocked worker would finish on its own.
_BLOCK_SECONDS = 10
_STOP_BOUND = 8
_BOOM = pytest.raises(ValueError, match="boom")
_CLEANUP_FAILED = pytest.raises(RuntimeError, match="cleanup failed")
_A, _BB, _CCC = {"content": "a"}, {"content": "bb"}, {"content": "ccc"}
_ASSIGNED = [_A, _BB, {"content": "CCC"}]
_Q_REF = Param(
    key=ConfArg(type="text", value="q"), value=ConfArg(type="int", value={"input": "q"})
)
_Q_CONF = ItemBuilderRawConf(attrs=_Q_REF)
_SEP_CONF = TokenizerRawConf(delimiter=ConfArg(type="text", value={"input": "sep"}))
_Q_DEFAULT = {"type": "integer", "default": 5}
_INTEGER = {"type": "integer"}
_CONTENT_ROWS = [{"content": str(index)} for index in range(20)]
LIFECYCLE_SRC = [{"content": "x"}, {"content": "y"}]
SRC = [{"content": "a"}, {"content": "b"}, {"content": "c"}]

FANIN_PENDING = pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason=(
        "concurrent pulling of fan-in branches is not available yet; a fan-in "
        "pulls its sources one at a time"
    ),
)

PUBSUB_PENDING = pytest.mark.xfail(
    strict=True,
    raises=NotImplementedError,
    reason="Pipeline.subscribe()/publish() are not available yet",
)

PREDICATE_PENDING = pytest.mark.xfail(
    strict=True,
    raises=TypeError,
    reason="gating a node on a per-item predicate is not available yet",
)

BRANCHES = ("fanin_branch_a", "fanin_branch_b", "fanin_branch_c")

READER = "settings_resource_reader"


def boom():
    raise RuntimeError("boom")
    yield  # pragma: no cover


def _fetch_node(index: int, url: str) -> DagModule:
    """Builds one fetch module entry for the fan-in ``PipeDag``."""
    conf = FetchRawConf({"url": ConfArg(type="url", value=url)})
    return {"id": f"f{index}", "type": "fetch", "conf": conf}


def fanned_in_fetches(*urls: str) -> Pipeline:
    """Builds a pipeline whose single union node merges one fetch per url."""
    fetches = [_fetch_node(index, url) for index, url in enumerate(urls)]
    ports = ["in" if index == 0 else f"in:{index}" for index in range(len(urls))]
    wires = [[f"f{index}", "u", port] for index, port in enumerate(ports)]
    union: DagModule = {"id": "u", "type": "union"}
    dag = PipeDag(modules=[*fetches, union], wires=wires)
    return Pipeline(Workflow.parse(dag))


def _by_content(items):
    return sorted(items, key=itemgetter("content"))


def _workflow() -> Workflow:
    return Pipeline.from_module("fetch").workflow


def _dangling() -> Pipeline:
    outputs = {DEFAULT_OUTPUT: Endpoint("ghost-1", "out")}
    return Pipeline(Workflow(_HASH.workflow.nodes, outputs=outputs))


_NON_WORKFLOWS = [
    pytest.param(lambda: [{"x": 1}], r"pipeline\(items\)", id="items"),
    pytest.param(lambda: "fetch", r"from_module\(name\)\?", id="module-name"),
    pytest.param(lambda: ("fetch", {}), r"conf=conf", id="module-pair"),
    pytest.param(lambda: {"nodes": []}, r"Workflow\.parse", id="document"),
    pytest.param(lambda: Pipeline.from_module("sort"), r"\.workflow", id="pipeline"),
    pytest.param(lambda: 3, r"Got 'int'", id="other"),
]


class TestPipelineConstruction:
    def test_module_seed_builds_single_node_workflow(self):
        pipeline = Pipeline.from_module("fetch")
        assert sorted(pipeline.workflow.nodes) == ["fetch-1"]
        assert pipeline.workflow.outputs["default"] == Endpoint("fetch-1", "out")
        assert pipeline.workflow.edges == ()
        assert pipeline.workflow.is_valid

    def test_equal_pipelines_hash_alike(self):
        conf = SortConf(rule=SortConfRule(field="x"))
        pipeline = Pipeline.from_module("sort", conf=conf)
        same = Pipeline.from_module("sort", conf=SortConf(rule=SortConfRule(field="x")))
        assert pipeline == same
        assert hash(pipeline) == hash(same)
        assert hash(pipeline.workflow) == hash(same.workflow)

    def test_pipeline_repr_notes_nodes_and_context(self):
        fetch = Pipeline.from_module("fetch")
        assert repr(fetch) == "Pipeline(fetch-1; outputs: default)"
        bound = Pipeline(context=Context())
        assert repr(bound) == "Pipeline(empty; context)"

    def test_workflow_constructor_keeps_the_workflow(self):
        flow = _workflow()
        assert Pipeline(flow).workflow is flow

    def test_empty_constructor_builds_an_empty_workflow(self):
        pipeline = Pipeline()
        assert dict(pipeline.workflow.nodes) == {}
        assert not pipeline.workflow.is_valid

    @pytest.mark.parametrize(("make", "match"), _NON_WORKFLOWS)
    def test_non_workflow_positional_rejected(self, make, match):
        value = make()

        with pytest.raises(TypeError, match=match):
            Pipeline(value)


def _tag_db(item: Item, db: int) -> dict[str, object]:
    return {**item, "db": db}


def _assert_embed(node):
    """Confirms a node carries the tokenizer embed and its typed configuration."""
    assert isinstance(node, ModuleNode)
    assert node.embed is not None
    assert node.embed["name"] == "tokenizer"
    assert dict(node.embed["conf"]) == {"delimiter": {"type": "text", "value": " "}}
    assert node.options == _OPTIONS


OR_REJECTIONS = [
    pytest.param(lambda p: p | 3, TypeError, "unsupported", id="or"),
    pytest.param(lambda p: 3 | p, TypeError, "unsupported", id="ror"),
    pytest.param(lambda p: p | ("sort", {}), TypeError, "tuple", id="pair"),
    pytest.param(lambda p: p | len, TypeError, r"\.map\(fn\)", id="function"),
    pytest.param(
        lambda p: p | _dangling(), InvalidPipelineError, "missing node", id="dangling"
    ),
    pytest.param(
        lambda p: (
            p.with_resource("db", Resource.from_external(1))
            | p.with_resource("db", Resource.from_external(2))
        ),
        InvalidPipelineError,
        "different resources",
        id="resource-clash",
    ),
    pytest.param(
        lambda p: p | p.with_execution(concurrency=2),
        InvalidPipelineError,
        "execution settings",
        id="settings",
    ),
    pytest.param(
        lambda p: p | p.with_execution(strict=True, overrides={"branch_buffer": 8}),
        InvalidPipelineError,
        "execution settings",
        id="strict-overrides",
    ),
    pytest.param(
        lambda p: p | p.with_context(Context(inputs={"a": 1})),
        InvalidPipelineError,
        "not inputs or a test flag",
        id="context",
    ),
]


class TestPipelineChaining:
    def test_pipe_appends_node_and_edge(self):
        p1 = Pipeline.from_module("fetch")
        p2 = p1.pipe("sort", conf=_SORT_CONF)

        assert sorted(p2.workflow.nodes) == ["fetch-1", "sort-1"]
        assert p2.workflow.outputs["default"] == Endpoint("sort-1", "out")
        expected = StreamEdge(Endpoint("fetch-1", "out"), Endpoint("sort-1", "in"))
        assert p2.workflow.edges == (expected,)
        p2.workflow.validate()

    def test_pipe_leaves_prior_pipeline_unchanged(self):
        p1 = Pipeline.from_module("fetch")
        p2 = p1.pipe("sort")

        assert sorted(p1.workflow.nodes) == ["fetch-1"]
        assert p1.workflow.outputs["default"] == Endpoint("fetch-1", "out")
        assert p2 is not p1

    def test_pipe_skips_an_id_another_module_holds(self):
        node = ModuleNode(id="sort-1", name="reverse")
        flow = Workflow(nodes=[node], outputs={"default": Endpoint("sort-1", "out")})
        pipeline = Pipeline(flow).pipe("sort")
        assert pipeline.workflow.nodes["sort-2"].name == "sort"

    def test_pipe_shares_prior_node_identity(self):
        p1 = Pipeline.from_module("fetch")
        p2 = p1.pipe("sort")
        assert p2.workflow.nodes["fetch-1"] is p1.workflow.nodes["fetch-1"]

    def test_getattr_chains_filter(self):
        pipeline = Pipeline.from_module("fetch").filter(conf={"rule": []})
        assert pipeline.workflow.nodes["filter-1"].name == "filter"

    def test_chained_loop_carries_its_embed_and_options(self):
        pipeline = Pipeline.from_module("itembuilder").loop(
            embed=_EMBED, options=_OPTIONS
        )
        node = pipeline.workflow.nodes["loop-1"]
        _assert_embed(node)
        assert isinstance(node, ModuleNode)
        assert node.conf == {}

    def test_or_copies_a_loop_node_embed_and_options(self):
        looped = Pipeline.from_module("loop", embed=_EMBED, options=_OPTIONS)
        pipeline = Pipeline.from_module("itembuilder") | looped
        _assert_embed(pipeline.workflow.nodes["loop-1"])

    def test_or_chains_a_single_module_pipeline(self):
        pipeline = Pipeline.from_module("fetch") | Pipeline.from_module("sort")
        assert sorted(pipeline.workflow.nodes) == ["fetch-1", "sort-1"]

    def test_or_keeps_node_resources_and_label(self):
        node = ModuleNode(id="hash-1", name="hash", resources="db", label="L")
        hashed = Pipeline(Workflow().with_nodes(node))
        pipeline = Pipeline.from_module("fetch") | hashed
        chained = pipeline.workflow.nodes["hash-1"]
        assert (dict(chained.resources), chained.label) == ({"db": "db"}, "L")
        assert pipeline.workflow.resources == ("db",)

    def test_or_string_matches_attribute_chaining(self):
        via_or = list((Pipeline() | "hash")(SRC))
        via_attr = list(Pipeline().hash()(SRC))
        assert via_or == via_attr
        assert len(via_or) == 3

    def test_duplicate_names_mint_unique_ids(self):
        pipeline = Pipeline.from_module("sort").pipe("sort")
        assert sorted(pipeline.workflow.nodes) == ["sort-1", "sort-2"]

    def test_or_composes_associatively(self):
        sort, reverse = Pipeline.from_module("sort"), Pipeline.from_module("reverse")
        left, right = (sort | reverse) | sort, sort | (reverse | sort)
        assert left.workflow == right.workflow
        assert list(left(ITEMS)) == list(right(ITEMS))
        assert (
            left.workflow.summary == "sort-1 -> reverse-1 -> sort-2; outputs: default"
        )

    def test_or_with_an_empty_pipeline_keeps_the_other_side(self):
        sort = Pipeline.from_module("sort")
        assert (sort | Pipeline()).workflow == sort.workflow
        assert (Pipeline() | sort).workflow == sort.workflow

    def test_or_combines_the_resources_each_side_provides(self):
        db = Resource.from_external(7)
        tagged = Pipeline().map(_tag_db, resources=["db"]).with_resource("db", db)
        pipeline = Pipeline.from_module("sort").with_resource("db", db) | tagged
        assert pipeline.context is not None
        assert dict(pipeline.context.resources) == {"db": db}
        assert list(pipeline(X_ROW)) == [{"x": 1, "db": 7}]

    def test_a_module_name_after_a_stream_asks_to_compose_first(self):
        with pytest.raises(TypeError, match="compose the pipeline first"):
            _ = ITEMS | Pipeline.from_module("sort") | "count"  # pyright: ignore[reportOperatorIssue]

    @pytest.mark.parametrize(
        "name", ["_hidden", "keys", "values", "items", "get", "close", "sortt"]
    )
    def test_getattr_rejects_non_builtin_names(self, name):
        with pytest.raises(AttributeError):
            getattr(Pipeline.from_module("fetch"), name)

    @pytest.mark.parametrize(("combine", "error", "match"), OR_REJECTIONS)
    def test_or_rejects(self, combine, error, match):
        with pytest.raises(error, match=match):
            combine(Pipeline.from_module("fetch"))

    @pytest.mark.xfail(
        strict=True,
        raises=TypeError,
        reason="composing a decorated processor with | is not yet implemented",
    )
    def test_or_composes_a_decorated_processor(self):
        @processor(assign="doubled")
        def doubled(item, extraction, objconf, **kwargs) -> int:
            return item["x"] * 2

        pipeline = Pipeline() | doubled  # pyright: ignore[reportOperatorIssue]
        assert list(pipeline([{"x": 3}])) == [{"x": 3, "doubled": 6}]


ENUM_CHAINS = [
    pytest.param(Pipeline() | _Mod.HASH, "hash-1", 3, id="operator"),
    pytest.param(_TRUNCATED, "truncate-1", 1, id="method"),
]


class TestModuleNameEnum:
    """A ``ModuleName`` enum is accepted anywhere a name string is."""

    def test_seed_stores_plain_string(self):
        node = Pipeline.from_module(_Mod.HASH).workflow.nodes["hash-1"]
        assert node.name == "hash"
        assert type(node.name) is str

    @pytest.mark.parametrize(("pipeline", "node_id", "count"), ENUM_CHAINS)
    def test_enum_through_chaining(self, pipeline, node_id, count):
        assert pipeline.workflow.nodes[node_id].name == node_id.split("-")[0]
        assert len(list(pipeline(SRC))) == count


ASYNC_MODULE_SEEDS = [
    pytest.param(lambda: list(X_ROWS), id="sync-iterable"),
    pytest.param(agen_source, id="async-iterable"),
    pytest.param(awaitable_source, id="awaitable"),
]


class TestPipelineIteration:
    def test_an_empty_pipeline_streams_its_seed_unchanged(self):
        assert list(Pipeline()(X_ROWS)) == list(X_ROWS)
        assert list(Pipeline()({"x": 1})) == [{"x": 1}]

    def test_a_dotted_assignment_leaves_the_seed_untouched(self):
        seed: Items = [{"a": {"b": "hi"}}]
        options = CallOptions(field="a.b", assign="a.c")
        conf = {"rule": {"transform": "upper"}}
        pipeline = Pipeline().strtransform(conf=conf, options=options)
        assert list(pipeline(seed)) == [{"a": {"b": "hi", "c": "HI"}}]
        assert seed == [{"a": {"b": "hi"}}]

    def test_a_dotted_assignment_writes_an_existing_dotted_key(self):
        options = CallOptions(field="a.b", assign="a.b")
        conf = {"rule": {"transform": "upper"}}
        pipeline = Pipeline().strtransform(conf=conf, options=options)
        [item] = pipeline([{"a.b": "hi", "a": {"b": "x"}}])
        assert dict(item) == {"a.b": "HI", "a": {"b": "x"}}

    def test_a_source_seed_runs_through_a_registered_module(self) -> None:
        with registered_modules(build_sync_definition(double, name="doubler")):
            pipeline = X_ROWS | Pipeline.from_module("doubler")
            assert list(pipeline) == [{"x": 2}, {"x": 4}]
            assert list(Pipeline().pipe("doubler")([{"x": 10}])) == [{"x": 20}]

    def test_first_returns_the_default_on_an_empty_run(self):
        assert Pipeline().first([], default={"x": 0}) == {"x": 0}

    def test_first_reads_a_self_starting_pipeline_unseeded(self):
        assert tokenized(VALUE).first(default=None) == EXPECTED[0]

    def test_iterating_a_split_pipeline_reads_its_first_branch(self):
        source = PullLog(X_ROWS[:1])
        pipeline = source | Pipeline.from_module("split")
        assert list(pipeline) == [{"x": 1}]
        assert source.pulled == X_ROWS[:1]

    def test_a_failing_pipeline_does_not_break_another_pipelines_run(self):
        pipeline = tokenized()

        with pytest.raises(RuntimeError, match="boom"):
            list(boom() | _HASH)

        assert len(list(pipeline)) == 3

    def test_first_on_an_empty_pipeline_raises_a_lookup_error(self):
        with pytest.raises(EmptyPipelineError, match="no items") as info:
            Pipeline().first([])

        assert isinstance(info.value, PipelineError)
        assert isinstance(info.value, LookupError)

    def test_first_does_not_leak_stop_iteration_into_an_outer_iterator(self):
        pipeline = Pipeline()

        with pytest.raises(EmptyPipelineError):
            list(map(pipeline.first, [[{"x": 1}], []]))

    def test_iterating_an_empty_pipeline_raises(self):
        with pytest.raises(InvalidPipelineError, match="no nodes"):
            list(Pipeline())

    def test_failing_source_propagates(self):
        pipeline = boom() | _HASH

        with pytest.raises(RuntimeError, match="boom"):
            list(pipeline)


class TestAsyncPipelineIteration:
    @async_test
    async def test_an_empty_pipeline_streams_an_async_seed_unchanged(self):
        async def seed():
            yield {"x": 1}

        assert [item async for item in Pipeline()(seed())] == [{"x": 1}]

    @pytest.mark.parametrize("make_seed", ASYNC_MODULE_SEEDS)
    @async_test
    async def test_a_seed_runs_through_a_registered_async_module(self, make_seed):
        definition = build_async_definition(adouble, name="adoubler")

        with registered_modules(definition):
            pipeline = make_seed() | Pipeline.from_module("adoubler")
            assert [item async for item in pipeline] == [{"x": 2}, {"x": 4}]

    @async_test
    async def test_afirst_on_an_empty_pipeline_raises_a_lookup_error(self):
        pipeline = Pipeline()

        with pytest.raises(EmptyPipelineError):
            await pipeline.afirst([])

        assert await pipeline.afirst([], default=None) is None
        assert await pipeline.afirst([{"x": 1}]) == {"x": 1}

    @async_test
    async def test_async_iterating_a_split_pipeline_reads_its_first_branch(self):
        source = PullLog(X_ROWS[:1])
        pipeline = source | Pipeline.from_module("split")
        assert [item async for item in pipeline] == [{"x": 1}]
        assert source.pulled == X_ROWS[:1]


def _both(build: Callable[[Pipeline], Pipeline]) -> tuple[Items, Items]:
    """Iterate *build*'s pipeline both ways; return ``(sync_result, async_result)``."""
    pipeline = build(tokenized("a,bb,ccc"))
    return list(pipeline), run(alist, pipeline)


PARITY_CASES = [
    pytest.param(methodcaller("count"), [{"count": 3}], id="count", marks=_SMOKE),
    pytest.param(_STRR_ASSIGN, _ASSIGNED, id="strreplace-assign", marks=_SMOKE),
    pytest.param(methodcaller("reverse"), [_CCC, _BB, _A], id="reverse"),
    pytest.param(methodcaller("tail", conf={"count": 1}), [_CCC], id="tail"),
    pytest.param(methodcaller("truncate", conf={"count": 2}), [_A, _BB], id="truncate"),
]


@skipif_sync
class TestOutputParity:
    @pytest.mark.parametrize(("build", "expected"), PARITY_CASES)
    def test_sync_matches_async(self, build: methodcaller, expected: Items):
        sync_result, async_result = _both(build)
        assert sync_result == async_result == expected

    def test_assignment_preserves_parent(self):
        build = lambda pipeline: pipeline.hash(options={"assign": "h"})
        sync_result, async_result = _both(build)
        expected = ["a", "bb", "ccc"]
        assert sync_result == async_result
        assert get_values(sync_result, "content") == expected
        assert all("h" in item for item in sync_result)


RERUNNABLE = [
    pytest.param(tokenized, id="module-source"),
    pytest.param(partial(fanned_in_fetches, _FEED), id="fan-in"),
]


class TestPipelineReiteration:
    @pytest.mark.parametrize("build", RERUNNABLE)
    def test_pipeline_replays(self, build):
        pipeline = build()
        first = list(pipeline)
        assert first
        assert len(list(pipeline)) == len(first)

    def test_a_generator_seed_reruns_when_handed_a_fresh_seed(self):
        assert len(list(_HASH(item for item in LIFECYCLE_SRC))) == len(LIFECYCLE_SRC)
        assert len(list(_HASH(item for item in LIFECYCLE_SRC))) == len(LIFECYCLE_SRC)

    def test_chaining_after_a_run_builds_a_fresh_run(self):
        pipeline = tokenized()
        assert len(list(pipeline)) == 3
        assert list(pipeline.count()) == [{"count": 3}]

    def test_iteration_after_partial_iteration_restarts(self):
        pipeline = tokenized()
        stream = pipeline()
        assert next(stream)
        stream.close()
        assert len(list(pipeline)) == 3


class TestAsyncPipelineReiteration:
    @async_test
    @pytest.mark.parametrize("build", RERUNNABLE)
    async def test_pipeline_replays(self, build):
        pipeline = build()
        first = [item async for item in pipeline]
        assert first
        assert len([item async for item in pipeline]) == len(first)

    @async_test
    async def test_a_generator_seed_reruns_when_handed_a_fresh_seed(self):
        first = [item async for item in _HASH(as_async(LIFECYCLE_SRC))]
        second = [item async for item in _HASH(as_async(LIFECYCLE_SRC))]
        assert len(first) == len(second) == len(LIFECYCLE_SRC)

    @async_test
    async def test_iteration_after_partial_iteration_restarts(self):
        with fail_after(1):
            pipeline = tokenized()
            stream = pipeline()
            assert await anext(stream) == {"content": "a"}
            await stream.aclose()
            assert len([item async for item in pipeline]) == 3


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


CLOSING_SEEDS = [
    pytest.param(gen_closing_seed, id="generator"),
    pytest.param(ClosingAsyncIterator, id="async-iterator"),
    pytest.param(AsyncCloseAsyncIterator, id="async-close-iterator"),
]


class TestClose:
    def test_close_before_the_first_item_never_runs_the_source(self):
        seed = iter(X_ROWS)
        stream = _HASH(seed)
        stream.close()
        assert tuple(seed) == X_ROWS

    @pytest.mark.parametrize("build", RERUNNABLE)
    def test_close_is_idempotent(self, build):
        stream = build()()
        stream.close()
        stream.close()
        assert list(stream) == []

    def test_early_close_stops_a_partially_consumed_run(self):
        source = PullLog(_CONTENT_ROWS)
        stream = _HASH(source)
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

        with _HASH.open(make_seed(closed)) as stream:
            assert next(stream)
            assert closed == []

        assert closed == ["closed"]

    def test_concurrent_open_runs_are_independent(self):

        with _HASH.open(SRC) as left, _HASH.open(SRC[::-1]) as right:
            pairs = [(next(left), next(right)) for _ in SRC]

        lefts, rights = zip(*pairs, strict=True)
        assert get_values(lefts, "content") == ["a", "b", "c"]
        assert get_values(rights, "content") == ["c", "b", "a"]


class TestAsyncClose:
    @async_test
    async def test_close_before_the_first_item_never_runs_the_source(self):
        with fail_after(1):
            source = AsyncPullLog(X_ROWS)
            stream = _HASH(source)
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
            source = AsyncPullLog(_CONTENT_ROWS)
            stream = _HASH(source)
            assert await anext(stream)
            await stream.aclose()
            assert len(source.pulled) < 20
            assert source.closes == 1

    @async_test
    @pytest.mark.parametrize("make_seed", CLOSING_SEEDS)
    async def test_early_close_closes_the_seed(self, make_seed):
        with fail_after(1):
            closed: list[str] = []
            stream = _HASH(make_seed(closed))
            assert await anext(stream)
            assert closed == []
            await stream.aclose()
            assert closed == ["closed"]

    @async_test
    async def test_afirst_closes_its_run_before_returning(self):
        source = AsyncPullLog(_CONTENT_ROWS)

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
            async with _HASH.open(seed()) as stream:
                async for _ in stream:
                    break

                assert closed == []

            assert closed == [True]
            gc.collect()

            for _ in range(5):
                await checkpoint()

    @async_test
    async def test_concurrent_open_runs_are_independent(self):

        async with _HASH.open(SRC) as left, _HASH.open(SRC[::-1]) as right:
            pairs = [(await anext(left), await anext(right)) for _ in SRC]

        lefts, rights = zip(*pairs, strict=True)
        assert get_values(lefts, "content") == ["a", "b", "c"]
        assert get_values(rights, "content") == ["c", "b", "a"]


async def _coro_source():
    return list(LIFECYCLE_SRC)


async def _raising_coro_source():
    raise RuntimeError("boom")


GOOD_SOURCES = [
    pytest.param(lambda: list(LIFECYCLE_SRC), id="sync-iterable"),
    pytest.param(lambda: as_async(LIFECYCLE_SRC), id="async-iterable"),
    pytest.param(_coro_source, id="awaitable"),
]

RAISING_SOURCES = [
    pytest.param(boom, id="sync-iterable"),
    pytest.param(lambda: as_async(boom()), id="async-iterable"),
    pytest.param(_raising_coro_source, id="awaitable"),
]


class TestAsyncSourceAdapter:
    """Every source kind an asynchronous execution accepts."""

    @pytest.mark.parametrize("make_source", GOOD_SOURCES)
    @async_test
    async def test_source_iterates_and_acloses_without_error(self, make_source):
        with fail_after(1):
            stream = make_source() | _HASH
            items = [item async for item in stream]
            await stream.aclose()
            assert len(items) == len(LIFECYCLE_SRC)

    @pytest.mark.parametrize("make_source", RAISING_SOURCES)
    @async_test
    async def test_source_failure_propagates(self, make_source):
        pipeline = make_source() | _HASH

        with pytest.raises(RuntimeError, match="boom"):
            _ = [item async for item in pipeline]


async def _fail(value):
    raise ValueError(f"bad {value}")


IN_FLIGHT_LIMITS = [
    pytest.param(None, DEF_CONCURRENCY_LIMIT, id="default"),
    pytest.param(inf, _IN_FLIGHT, id="unbounded"),
]
BAD_LIMITS = [
    pytest.param(-1, ValueError, "at least 1", id="negative"),
    pytest.param(0, ValueError, "at least 1", id="zero"),
    pytest.param(2.5, TypeError, "an integer or math.inf", id="fraction"),
]


class TestAsyncMap:
    @pytest.mark.parametrize(("limit", "expected"), IN_FLIGHT_LIMITS)
    @async_test
    async def test_limit_bounds_in_flight_calls(self, limit, expected):
        """The default limit caps calls in flight; ``limit=inf`` runs them all."""
        active = peak = 0

        async def track(value):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await async_sleep(0.01)
            active -= 1
            return value

        kwargs = {} if limit is None else {"limit": limit}
        assert await async_map(track, range(_IN_FLIGHT), **kwargs) == list(
            range(_IN_FLIGHT)
        )
        assert peak == expected

    @async_test
    async def test_a_lone_failure_raises_as_itself(self):
        with pytest.raises(ValueError, match="bad 1"):
            await async_map(_fail, [1])

    @async_test
    async def test_several_failures_raise_together(self):
        with pytest.raises(ExceptionGroup) as caught:
            await async_map(_fail, [1, 2])

        assert len(caught.value.exceptions) == 2

    @pytest.mark.parametrize(("limit", "error", "message"), BAD_LIMITS)
    @async_test
    async def test_async_map_rejects_an_invalid_limit(self, limit, error, message):
        with pytest.raises(error, match=f"limit must be {message}"):
            await async_map(_fail, range(3), limit=limit)


UNION_NODE_IDS = [
    pytest.param(
        lambda: Pipeline.union(*(branch.sort() for branch in _HASH.split(2))),
        ["hash-1", "sort-1", "sort-2", "split-1", "union-1"],
        id="chained-split-branches",
    ),
    pytest.param(
        lambda: _HASH.union(Pipeline.union(_HASH, _HASH)),
        ["hash-1", "hash-2", "hash-3", "union-1", "union-2"],
        id="nested-union",
    ),
    pytest.param(
        lambda: _HASH.union(Pipeline(Workflow().with_nodes(_OTHER_NODE))),
        ["hash-1", "other", "union-1"],
        id="parameter-named-node",
    ),
]
UNION_REJECTIONS = [
    pytest.param(Pipeline, InvalidPipelineError, "no nodes", id="empty"),
    pytest.param(lambda: 3, TypeError, "passed to union", id="non-pipeline"),
    pytest.param(_dangling, InvalidPipelineError, "missing node", id="dangling"),
    pytest.param(
        lambda: _HASH.with_execution(concurrency=2),
        InvalidPipelineError,
        "different execution settings",
        id="settings",
    ),
    pytest.param(
        lambda: _HASH.with_context(Context(inputs={"a": 1})),
        InvalidPipelineError,
        "not inputs or a test flag",
        id="context",
    ),
]


class TestPipelineFanIn:
    @pytest.mark.smoke
    def test_fan_in_merges_every_source(self):
        one = len(list(fanned_in_fetches(_FEED)))
        both = len(list(fanned_in_fetches(_FEED, _FEED)))
        assert one
        assert both == 2 * one

    def test_union_merges_pipelines(self):
        fetch = Pipeline.from_module("fetch", conf={"url": _FEED})
        merged = Pipeline.union(fetch, fetch)
        assert len(list(merged)) == len(list(fanned_in_fetches(_FEED, _FEED)))

    def test_union_yields_each_pipeline_in_operand_order(self):
        key = ConfArg(type="text", value="content")
        rows = (_A, _BB, _CCC)
        attrs = (
            Param(key=key, value=ConfArg(type="text", value=r["content"])) for r in rows
        )
        builders = (ItemBuilderRawConf(attrs=a) for a in attrs)
        first, *others = (Pipeline.from_module("itembuilder", conf=c) for c in builders)
        assert list(first.union(*others)) == list(rows)

    @pytest.mark.parametrize(("build", "expected"), UNION_NODE_IDS)
    def test_union_names_each_merged_node(self, build, expected):
        assert sorted(build().workflow.nodes) == expected

    def test_union_keeps_the_execution_settings_of_split_branches(self):
        left, right = _HASH.with_execution(concurrency=4).split(2)
        assert left.union(right).settings == left.settings

    def test_union_without_operands_is_the_same_pipeline(self):
        assert _HASH.union() is _HASH

    @pytest.mark.parametrize(("operand", "error", "match"), UNION_REJECTIONS)
    def test_union_rejects_an_unmergeable_operand(self, operand, error, match):
        with pytest.raises(error, match=match):
            _HASH.union(operand())

    def test_union_rejects_a_named_output_that_differs(self):
        with pytest.raises(
            InvalidPipelineError, match=r"workflow output\(s\): \['raw'\]"
        ):
            _TAGGED.union(_TAGGED)

    def test_union_rejects_an_empty_operand_before_merging_any(self):
        with pytest.raises(InvalidPipelineError, match="no nodes"):
            _TAGGED.union(_TAGGED, Pipeline())


class TestAsyncPipelineFanIn:
    @pytest.mark.smoke
    @async_test
    async def test_fan_in_merges_every_source(self):
        single = fanned_in_fetches(_FEED)
        doubled = fanned_in_fetches(_FEED, _FEED)
        one = len([item async for item in single])
        both = len([item async for item in doubled])
        assert one
        assert both == 2 * one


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


class TestWithExecution:
    def test_defaults(self):
        pipeline = Pipeline.from_module("fetch")
        assert pipeline.settings == ExecutionSettings()
        assert pipeline.settings.executor is Executor.AUTO
        assert pipeline.settings.concurrency is None
        assert pipeline.settings.ordered is False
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
        pipeline = _HASH.with_execution(overrides={"branch_buffer": 8})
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
            executor="process", concurrency=2, shutdown_timeout=shutdown_timeout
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
        parallel = [item async for item in pipeline.with_execution(concurrency=4)]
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
        source = AsyncPullLog(_CONTENT_ROWS)
        pipeline = _HASH.with_execution(concurrency=2, ordered=ordered)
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
            pipeline = _HASH.with_execution(concurrency=2, ordered=ordered)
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
    @pytest.mark.parametrize("ordered", [False, True])
    @pytest.mark.anyio
    async def test_fan_in_yields_every_branch(self, branch_log, ordered):
        pipeline = _fanned_in(BRANCHES[:2]).with_execution(
            concurrency=2, ordered=ordered
        )
        items = [item async for item in pipeline]
        assert sorted(item["content"] for item in items) == sorted(BRANCHES[:2])

    @FANIN_PENDING
    @pytest.mark.parametrize("ordered", [False, True])
    @pytest.mark.anyio
    async def test_branches_are_pulled_concurrently(self, branch_log, ordered):
        pipeline = _fanned_in(BRANCHES[:2]).with_execution(
            concurrency=2, ordered=ordered
        )
        assert len([item async for item in pipeline]) == 2
        assert [event for event, _ in branch_log[:2]] == ["start", "start"]

    @FANIN_PENDING
    @pytest.mark.anyio
    async def test_more_branches_than_limit_stay_bounded(self, branch_log):
        pipeline = _fanned_in(BRANCHES).with_execution(concurrency=2)
        assert len([item async for item in pipeline]) == 3
        active, peak = 0, 0

        for event, _ in branch_log:
            active += 1 if event == "start" else -1
            peak = max(peak, active)

        assert peak == 2


FREEZING_CONTEXTS = [
    pytest.param(lambda inputs: Context(inputs=inputs), id="constructor"),
    pytest.param(lambda inputs: Context().replace(inputs=inputs), id="replace"),
]


class TestContext:
    def test_context_with_resource_is_immutable_copy(self):
        base = Context(test=True)
        resource = Resource.from_factory(sync_gen_factory)
        derived = base.with_resource("resource", resource)

        assert "resource" not in base.resources
        assert derived.resources["resource"] is resource
        assert derived.test
        assert derived is not base

    def test_inputs_mapping_is_read_only(self):
        context = Context(inputs={"count": 2})
        assert context.inputs is not None

        with pytest.raises(TypeError):
            context.inputs["count"] = 3  # pyright: ignore[reportIndexIssue]

    def test_replace_returns_an_independent_snapshot(self):
        base = Context(test=False)
        derived = base.replace(test=True)

        assert (base.test, derived.test) == (False, True)

    @pytest.mark.parametrize("build", FREEZING_CONTEXTS)
    def test_inputs_are_frozen_copies(self, build):
        tags = ["a"]
        context = build({"tags": tags, "meta": {"ids": [1]}})
        tags.append("b")
        assert context.inputs is not None
        assert context.inputs["tags"] == ("a",)
        meta = context.inputs["meta"]
        assert meta["ids"] == (1,)

        with pytest.raises(TypeError):
            meta["ids"] = ()

    def test_roundtrips_through_pickle(self):
        base = Context(inputs={"count": 2}, test=True)
        context = base.with_resource("client", Resource.from_external(Connection()))
        restored = cast("Context", loads(dumps(context)))  # noqa: S301

        assert restored.test is True
        assert restored.inputs == {"count": 2}
        assert list(restored.resources) == ["client"]

        with pytest.raises(AttributeError):
            restored.test = False  # pyright: ignore[reportAttributeAccessIssue]

    def test_resources_mapping_is_read_only(self):
        context = Context()

        with pytest.raises(TypeError):
            context.resources["db"] = object()  # pyright: ignore[reportIndexIssue]

    @pytest.mark.parametrize("inputs", ["abc", [("a", 1)]])
    def test_non_mapping_inputs_are_rejected(self, inputs: Any):
        with pytest.raises(TypeError, match="Context 'inputs' must be a mapping"):
            Context(inputs=inputs)

    def test_non_json_input_values_are_rejected(self):
        with pytest.raises(InvalidPipelineError, match="set is not JSON-native"):
            Context(inputs={"tags": {"a"}})  # pyright: ignore[reportArgumentType]

    def test_resources_must_be_reusable(self):
        with pytest.raises(
            TypeError, match="Context resource 'r' must be of type ReusableResource"
        ):
            Context(_resources={"r": Connection()})  # pyright: ignore[reportArgumentType]

    @pytest.mark.parametrize("resources", ["abc", None])
    def test_non_mapping_resources_are_rejected(self, resources: Any):
        with pytest.raises(TypeError, match="Context 'resources' must be a mapping"):
            Context(_resources=resources)

    @pytest.mark.parametrize("name", ["inputs", "resources"])
    def test_private_fields_cannot_be_set(self, name: str):
        context = Context()

        with pytest.raises(AttributeError):
            setattr(context, name, None)

        with pytest.raises(AttributeError):
            delattr(context, name)

    def test_fields_cannot_be_reassigned(self):
        context = Context()

        with pytest.raises(AttributeError):
            context.test = True  # pyright: ignore[reportAttributeAccessIssue]


class TestResource:
    """
    Keep resource definitions structurally immutable and their constructors strict.

    Fields cannot be reassigned and definition-owned containers are read-only, but
    Riko does not recursively freeze arbitrary referenced values. Do not restore
    public setters; mutable resolved state belongs to the execution layer.
    """

    def test_referenced_value_is_not_frozen(self):
        connection = Connection()
        resource = Resource.from_external(connection)
        connection.opened = False
        assert resource.value is connection

        if isinstance(resource.value, Connection):
            assert resource.value.closed

    @pytest.mark.parametrize(
        "factory",
        [sync_gen_factory, async_gen_factory, sync_cm_factory, async_cm_factory],
    )
    def test_credential_and_lazy_carried(self, factory):
        context = Context().with_resource(
            "factory", factory, credential=CREDENTIAL, lazy=True
        )
        resource = context.resources["factory"]
        check_credential_and_lazy(resource)

        resource = Resource.from_lifecycle(factory, credential=CREDENTIAL, lazy=True)
        check_credential_and_lazy(resource)

        resource = Resource.from_factory(factory, credential=CREDENTIAL, lazy=True)
        check_credential_and_lazy(resource)

    def test_external_value_fields_are_read_only(self):
        resource = Resource.from_external(Connection())

        with pytest.raises(AttributeError):
            resource.value = object()  # pyright: ignore[reportAttributeAccessIssue]

        with pytest.raises(AttributeError):
            resource.credential = "other"  # pyright: ignore[reportAttributeAccessIssue]

        with pytest.raises(AttributeError):
            resource.lazy = True  # pyright: ignore[reportAttributeAccessIssue]

    @pytest.mark.parametrize(
        "factory",
        [sync_gen_factory, async_gen_factory, sync_cm_factory, async_cm_factory],
    )
    def test_lifecycle_factory_is_not_a_value(self, factory):
        with pytest.raises(TypeError, match="Expected a resolved resource"):
            Resource(factory)

        with pytest.raises(TypeError, match="Expected a resolved resource"):
            Resource.from_external(factory)

        with pytest.raises(TypeError, match="Cleanup is not allowed"):
            Resource.from_factory(factory, cleanup=False)


def _open_db() -> Generator[str]:
    yield "conn"


def _reader_workflow() -> Workflow:
    """Builds a one-node workflow whose module declares a ``primary`` resource."""
    node = ModuleNode(id="n", name=READER, resources={"slot": "primary"})
    return Workflow(
        nodes=[node],
        edges=(),
        outputs={"default": Endpoint(node.id, "out")},
        input_schemas={},
        resources=("primary",),
    )


@pytest.fixture
def reader():
    @tag_source
    def read(_items=None, **kwargs):
        yield {"got": kwargs["resources"]["slot"]}

    with registered_modules(build_sync_definition(read, name=READER)):
        yield READER


class TestPipelineEnvironmentBinding:
    def test_with_context_derives_without_changing_the_original(self):
        context = Context(inputs={"limit": 5})
        base = Pipeline.from_module("fetch")
        pipeline = base.with_context(context)
        assert pipeline.context is context
        assert base.context is None
        assert pipeline.sort().context is context

    def test_with_input_schemas_merges_schemas(self):
        base = Pipeline.from_module("fetch").with_input_schemas(feed={"type": "string"})
        pipeline = base.with_input_schemas(limit={"type": "integer"})
        expected = {"feed": {"type": "string"}, "limit": {"type": "integer"}}
        assert pipeline.workflow.input_schemas == expected
        assert base.workflow.input_schemas == {"feed": {"type": "string"}}

    def test_with_resource_extends_the_bound_context(self):
        context = Context(inputs={"limit": 5})
        base = Pipeline.from_module("fetch").with_context(context)
        pipeline = base.with_resource("db", _open_db)
        assert pipeline.context is not None
        assert pipeline.context.inputs == context.inputs
        assert sorted(pipeline.context.resources) == ["db"]
        assert dict(context.resources) == {}

    def test_bound_resource_reaches_the_module(self, reader):
        pipeline = Pipeline(_reader_workflow()).with_resource("primary", _open_db)
        assert list(pipeline) == [{"got": "conn"}]

    def test_with_resource_rejects_factory_options_on_a_resource(self):
        pipeline = Pipeline.from_module("fetch").with_resource("db", _open_db)
        assert pipeline.context is not None
        resource = pipeline.context.resources["db"]

        with pytest.raises(TypeError, match="LifecycleFactory"):
            pipeline.with_resource(  # pyright: ignore[reportCallIssue]
                "other",
                resource,
                lazy=True,  # pyright: ignore[reportArgumentType]
            )


_RESOLVED_INPUTS = [
    pytest.param(Context(inputs={"q": 2, "other": "x"}), [{"q": 2}], id="given"),
    pytest.param(Context(test=True), [{"q": 5}], id="default-under-test"),
    pytest.param(Context(), [{"q": 5}], id="default"),
    pytest.param(None, [{"q": 5}], id="no-context"),
]

_INPUT_ERRORS = [
    pytest.param(_INTEGER, None, r"workflow input\(s\): \['q'\]", id="missing"),
    pytest.param(_INTEGER, {"q": "x"}, "workflow input 'q' is invalid", id="invalid"),
    pytest.param({"type": "nope"}, {"q": 1}, "schema: data.type", id="bad-type"),
    pytest.param(
        {"type": "string", "pattern": "["}, {"q": "x"}, "invalid schema", id="bad-regex"
    ),
]


class TestWorkflowInputs:
    @pytest.mark.parametrize(("context", "expected"), _RESOLVED_INPUTS)
    def test_a_module_conf_reference_reads_the_resolved_input(self, context, expected):
        builder = Pipeline.from_module("itembuilder", conf=_Q_CONF)
        pipeline = builder.with_input_schemas(q=_Q_DEFAULT).with_context(context)
        assert list(pipeline) == expected

    @async_test
    async def test_a_module_conf_reference_reads_the_input_async(self):
        builder = Pipeline.from_module("itembuilder", conf=_Q_CONF)
        pipeline = builder.with_input_schemas(q=_Q_DEFAULT)
        assert [item async for item in pipeline] == [{"q": 5}]

    def test_a_loop_embed_reference_reads_the_input(self):
        embed = Embed(name="tokenizer", conf=_SEP_CONF)
        looped = Pipeline.from_module("loop", embed=embed, options={"emit": True})
        typed = looped.with_input_schemas(sep={"type": "string"})
        pipeline = typed.with_context(Context(inputs={"sep": ","}))
        assert list(pipeline([{"content": "a,b"}])) == [_A, {"content": "b"}]

    @pytest.mark.parametrize(("schema", "inputs", "match"), _INPUT_ERRORS)
    def test_a_bad_input_raises_before_a_resource_is_acquired(
        self, reader, schema, inputs, match
    ):
        entered: list[bool] = []

        def open_db():
            entered.append(True)
            yield "conn"

        typed = Pipeline(_reader_workflow()).with_input_schemas(q=schema)
        context = Context(inputs=inputs).with_resource("primary", open_db)

        with pytest.raises(InvalidPipelineError, match=match):
            list(typed.with_context(context))

        assert entered == []


class TestAsyncPipelineEnvironmentBinding:
    @async_test
    async def test_bound_resource_reaches_the_module_async(self, reader):
        pipeline = Pipeline(_reader_workflow()).with_context(
            Context().with_resource("primary", _open_db)
        )
        assert [item async for item in pipeline] == [{"got": "conn"}]


@PUBSUB_PENDING
class TestPipelineSubscriptions:
    """Named local subscriptions fed by a publishing pipeline."""

    def test_published_items_interleave_with_the_sender(self):
        seen: list[object] = []
        events = Pipeline.subscribe("receiver1", func=seen.append)
        stream = iter(tokenized(VALUE).publish(events))

        assert next(stream) == EXPECTED[0]
        assert seen == EXPECTED[:1]
        assert next(stream) == EXPECTED[1]
        assert seen == EXPECTED[:2]

    def test_every_subscription_receives_the_whole_batch_in_order(self):
        first_seen: list[object] = []
        second_seen: list[object] = []
        first = Pipeline.subscribe("receiver1", func=first_seen.append)
        second = Pipeline.subscribe("receiver2", func=second_seen.append)
        sender = tokenized(VALUE).publish(first).publish(second)

        assert list(sender) == EXPECTED
        assert first_seen == EXPECTED
        assert second_seen == EXPECTED

    def test_publishing_twice_reaches_one_subscription(self):
        seen: list[object] = []
        events = Pipeline.subscribe("shared", func=seen.append)
        pipeline = Pipeline().hash().publish(events)

        assert len(list(pipeline([{"content": "a"}]))) == 1
        assert len(list(pipeline([{"content": "b"}]))) == 1
        assert len(seen) == 2

    def test_a_finished_publisher_leaves_the_subscription_open(self):
        seen: list[object] = []
        events = Pipeline.subscribe("shared", func=seen.append)
        first = iter(Pipeline().publish(events)([{"n": 1}]))
        second = iter(Pipeline().publish(events)([{"n": 2}]))

        assert list(first) == [{"n": 1}]
        assert list(second) == [{"n": 2}]
        assert seen == [{"n": 1}, {"n": 2}]

    def test_closing_the_publisher_keeps_what_it_delivered(self):
        seen: list[object] = []
        events = Pipeline.subscribe("abandoned", func=seen.append)
        stream = Pipeline().publish(events)([{"x": 0}, {"x": 1}])
        first = next(stream)
        stream.close()

        assert seen == [first]

    def test_idle_drain_returns_promptly(self):
        started = perf_counter()
        assert list(Pipeline.subscribe("idle")) == []
        assert perf_counter() - started < 0.5

    def test_draining_after_publishing_starts_a_fresh_empty_run(self):
        events = Pipeline.subscribe("fresh")
        assert list(tokenized(VALUE).publish(events)) == EXPECTED
        assert list(events) == []


_BAD_SPLITS = [
    pytest.param(0, "at least one branch", id="zero"),
    pytest.param(-1, "at least one branch", id="negative"),
    pytest.param(2.0, "must be an integer", id="float"),
    pytest.param("2", "must be an integer", id="str"),
    pytest.param(True, "must be an integer", id="bool"),
]
_SPLIT_BRANCHES = [
    pytest.param(lambda: _HASH.split(2), id="one-split"),
    pytest.param(lambda: (_HASH.split(2)[0], _HASH.split(2)[1]), id="separate-splits"),
]


class TestSplit:
    """Streaming fan-out into independently consumable branches."""

    def test_both_branches_yield_the_same_first_item(self):
        left, right = tokenized(VALUE).split(2)
        assert left.first() == EXPECTED[0]
        assert right.first() == EXPECTED[0]

    def test_reading_a_branch_past_the_split_count_fails_before_reading(self):
        seed = iter(X_ROWS)
        node = ModuleNode(id="split-1", name="split", conf={"splits": 2})
        outputs = {"default": Endpoint("split-1", "out:2")}
        pipeline = Pipeline(Workflow(nodes=[node], outputs=outputs))

        with pytest.raises(InvalidPipelineError, match="no output port 'out:2'"):
            list(pipeline(seed))

        assert tuple(seed) == X_ROWS

    def test_split_records_its_count_and_isolation_in_the_node_conf(self):
        shared, *_ = Pipeline().split(3, isolate=False)
        node = require_module_node(shared.workflow, "split-1")
        assert dict(node.conf) == {"splits": 3, "isolate": False}

    @pytest.mark.parametrize("build", _SPLIT_BRANCHES)
    def test_union_of_split_branches_reads_the_upstream_once(self, build):
        source = PullLog(_CONTENT_ROWS[:3])
        left, right = build()
        merged = Pipeline.union(left, right)
        assert len(list(merged(source))) == 6
        assert source.pulled == tuple(_CONTENT_ROWS[:3])

    @pytest.mark.parametrize(("splits", "match"), _BAD_SPLITS)
    def test_splitting_into_an_invalid_count_fails(self, splits: object, match: str):
        with pytest.raises(InvalidPipelineError, match=match):
            Pipeline().split(splits)  # pyright: ignore[reportArgumentType]

    @pytest.mark.xfail(
        strict=True,
        raises=PipelineError,
        reason="per-run branch buffer overrides are not honored yet",
    )
    def test_a_branch_buffer_override_lets_a_branch_lag_past_the_default(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setattr(split_module, "settings", replace(config, branch_buffer=1))
        split = ModuleNode(id="split-1", name="split", conf={"splits": 2})
        union = ModuleNode(id="union-1", name="union")
        ports = [("out", "in"), ("out:1", "in:1")]
        edges = [
            StreamEdge(Endpoint("split-1", out), Endpoint("union-1", port))
            for out, port in ports
        ]
        outputs = {"default": Endpoint("union-1", "out")}
        flow = Workflow(nodes=[split, union], edges=edges, outputs=outputs)
        pipeline = Pipeline(flow).with_execution(overrides={"branch_buffer": inf})
        rows = _CONTENT_ROWS[:2]
        assert len(list(pipeline(rows))) == 2 * len(rows)


@PREDICATE_PENDING
class TestPipelineConditionalNodes:
    """A node gated on a per-item predicate rather than applied to every item."""

    def test_a_gated_node_runs_only_for_matching_items(self):
        items = [{"kind": "hourly", "rate": "$1"}, {"kind": "fixed", "rate": "$1"}]
        part = [{"subkey": "rate", "type": "text"}, " / hr"]
        pipeline = Pipeline().strconcat(
            conf=StrconcatConf({"part": part}),
            options={"assign": "rate"},
            skip_if=lambda item: item.get("kind") != "hourly",
        )
        assert get_values(pipeline(items), "rate") == ["$1 / hr", "$1"]


def _first_in_open(pipeline: Pipeline, seed: Items | None = None) -> object:
    with pipeline.open(seed) as stream:
        item = next(stream)

    return item


async def _alist_pipeline(pipeline: Pipeline) -> list[object]:
    return [item async for item in pipeline]


async def _afirst_in_open(pipeline: Pipeline, seed: Items | None = None) -> object:
    async with pipeline.open(seed) as stream:
        item = await anext(stream)

    return item


UNSEEDED_RUNS = [
    pytest.param(list, id="iter"),
    pytest.param(_first_in_open, id="open"),
    pytest.param(Pipeline.first, id="first"),
]
ASYNC_UNSEEDED_RUNS = [
    pytest.param(_alist_pipeline, id="iter"),
    pytest.param(_afirst_in_open, id="open"),
    pytest.param(Pipeline.afirst, id="first"),
]


class TestPipelineSeeding:
    """A run takes its seed per call; one whose first node needs input requires it."""

    def test_ror_on_a_stream_seeds_a_run(self):
        counted = Pipeline.from_module("count")
        assert list(_HASH(SRC) | counted) == [{"count": 3}]

    @pytest.mark.parametrize("run", UNSEEDED_RUNS)
    def test_an_unseeded_pipeline_requires_a_seed(self, run):
        pipeline = Pipeline.from_module(Transforms.REVERSE)

        with pytest.raises(InvalidPipelineError, match=r"'reverse-1'.*requires a seed"):
            run(pipeline)


class TestAsyncPipelineSeeding:
    @pytest.mark.parametrize("run", ASYNC_UNSEEDED_RUNS)
    @async_test
    async def test_an_unseeded_pipeline_requires_a_seed_async(self, run):
        pipeline = Pipeline.from_module(Transforms.REVERSE)

        with pytest.raises(InvalidPipelineError, match=r"'reverse-1'.*requires a seed"):
            await run(pipeline)


def _is_unclosed_run_warning(warning: warnings.WarningMessage) -> bool:
    return "unclosed pipeline run" in str(warning.message)


def _start_and_drop(pipeline: Pipeline) -> None:
    stream = pipeline(SRC)
    next(stream)


def _gen_failing_cleanup() -> Generator[Item]:
    """Yields ``SRC``, then fails while closing."""
    try:
        yield from SRC
    finally:
        raise RuntimeError("cleanup failed")


def _fail_cleanup(_value: object) -> None:
    raise RuntimeError("cleanup failed")


def _fail_in_open(pipeline: Pipeline, seed: Items) -> None:
    with pipeline.open(seed) as stream:
        assert next(stream)
        raise ValueError("body")


async def _afail_in_open(pipeline: Pipeline, seed: Items) -> None:
    async with pipeline.open(seed) as stream:
        assert await anext(stream)
        raise ValueError("body")


def _gen_contexts(error: BaseException | None) -> Generator[BaseException]:
    while error is not None:
        yield error
        error = error.__context__


FAILING_CLEANUPS = [
    pytest.param(
        Pipeline()
        .map(_tag_db, resources=["db"])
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


ABANDONED_ASYNC_RUNS = [
    pytest.param(_HASH, id="ordered"),
    pytest.param(
        _HASH.with_execution(concurrency=2, ordered=False),
        marks=pytest.mark.xfail(
            strict=True,
            raises=RuntimeError,
            reason="abandoning an unordered async run without cancelling the caller "
            "is not yet implemented",
        ),
        id="unordered",
    ),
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
            _start_and_drop(_HASH)

    @pytest.mark.parametrize("finish", FINISHES)
    def test_dropping_a_finished_or_closed_stream_does_not_warn(self, finish):
        stream = _HASH(SRC)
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
            _first_in_open(pipeline, seed())

    @pytest.mark.parametrize(("pipeline", "seed"), FAILING_CLEANUPS)
    def test_a_failed_cleanup_replaces_the_with_block_error(self, pipeline, seed):
        with pytest.raises(RuntimeError, match="cleanup failed") as info:
            _fail_in_open(pipeline, seed())

        assert ValueError in map(type, _gen_contexts(info.value))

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

    @async_test
    async def test_mixing_sync_and_async_iteration_raises(self):
        sync_stream = _HASH(SRC)
        async_stream = _HASH(SRC)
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

    @pytest.mark.parametrize(("pipeline", "seed"), FAILING_CLEANUPS)
    @async_test
    async def test_a_failed_cleanup_replaces_the_async_with_block_error(
        self, pipeline, seed
    ):
        with _CLEANUP_FAILED:
            await _afail_in_open(pipeline, seed())

    @async_test
    async def test_async_with_on_a_stream_points_at_open(self):
        stream = Pipeline()(SRC)

        with pytest.raises(TypeError, match="open"):
            async with stream:  # pyright: ignore[reportGeneralTypeIssues]
                pass
