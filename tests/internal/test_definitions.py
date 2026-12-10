# vim: sw=4:ts=4:expandtab
"""Provides internal tests for definition construction, write targets, and sessions."""

from __future__ import annotations

import json
from collections import ChainMap
from functools import partial, update_wrapper
from itertools import chain
from typing import TYPE_CHECKING, Any, cast, get_args, get_type_hints

import pytest
from attrs import fields_dict

from riko.base._canonical import canonical_bytes
from riko.base._exceptions import ResourceInterpretationWarning
from riko.base._guards import get_async_closer, get_sync_closer
from riko.base._require_guards import typed_dict_keys
from riko.definitions._context import Context
from riko.definitions._nodes import (
    ActionNode,
    CacheNode,
    CallableNode,
    ModuleNode,
    ReadNode,
    StreamEdge,
    SubscribeNode,
    WriteNode,
)
from riko.definitions._normalize import (
    _NODE_BUILDERS,
    _normalize_port,
    build_nodes,
    normalize_edge,
    normalize_outputs,
)
from riko.definitions._pipeline_definition import PipelineDefinition
from riko.definitions._resource_definition import (
    OneShotResource,
    Resource,
    ReusableResource,
)
from riko.definitions._serialize import WorkflowEncoder
from riko.definitions._targets import (
    FileTarget,
    build_write,
    normalize_target,
    resolve_format,
    validate_target_mode,
)
from riko.definitions._workflow_definition import Workflow
from riko.definitions._write import WriteMode, WriteOperation
from riko.types._enums import Formats
from riko.types._frozendict import FrozenDict, FrozenJSONDict, freeze, json_freeze
from riko.types._options import CallOptions, RawCallOptions
from riko.types._resource import (
    AsyncLifecyclePlan,
    LifecycleFactory,
    ResourceStrategy,
    SyncLifecyclePlan,
    ValueFactory,
    ValueFactoryPlan,
    build_factory_plan,
    build_lifecycle_plan,
)
from riko.types._workflow import (
    DocumentNodeFamily,
    Endpoint,
    ParsedPort,
    PortName,
    RawEdge,
    RawEndpoint,
    RawNode,
    parse_port,
)
from riko.types._workflow import PortEdge as EdgeBase
from tests import ROUND_TRIPS, pickle_round_trip
from tests._resources import (
    CREDENTIAL,
    SCALAR,
    VALUE_FACTORIES,
    WRAPPED_VALUES,
    Connection,
    async_callable_factory,
    async_cm_factory,
    async_gen_factory,
    check_credential_and_lazy,
    close_async_connection,
    close_connection,
    sync_callable_factory,
    sync_cm_factory,
    sync_gen_factory,
    wrapped_async_cm_factory,
    wrapped_async_gen_factory,
    wrapped_sync_cm_factory,
    wrapped_sync_gen_factory,
)
from tests._targets import RecordStore
from tests._workflows import require_module_node

if TYPE_CHECKING:
    from contextlib import AbstractContextManager

    from riko.types._wrappers import Func


_RESOLVED = "Expected a resolved resource value"
_NODES = (ModuleNode, ReadNode, WriteNode, ActionNode, CacheNode, SubscribeNode)
_NODE_ALIASES = frozenset({"family", "format"})
_EDGE_ALIASES = frozenset({"family"})
_MERGE = {"mode": "merge"}


def gen_client(*_args: object, **_kwargs: object):
    yield object()


FROZEN_DICT_MERGES = [
    pytest.param(
        FrozenDict({"a": 1}) | {"a": 2, "b": [3]}, {"a": 2, "b": (3,)}, id="or"
    ),
    pytest.param({"a": 2, "b": 3} | FrozenDict({"a": 1}), {"a": 1, "b": 3}, id="ror"),
]


class TestFrozenDict:
    @pytest.mark.parametrize(
        "source", [[("ids", [1])], ChainMap({"ids": [1]})], ids=["pairs", "chain-map"]
    )
    def test_values_are_frozen_from_any_source(self, source: Any):
        assert FrozenDict(source)["ids"] == (1,)

    def test_equal_frozen_dicts_hash_alike(self):
        assert hash(FrozenDict({"a": [1]})) == hash(FrozenDict({"a": (1,)}))

    @pytest.mark.parametrize(("merged", "expected"), FROZEN_DICT_MERGES)
    def test_merging_returns_a_frozen_dict(self, merged: Any, expected: dict):
        assert isinstance(merged, FrozenDict)
        assert merged == expected

    def test_permissive_freeze_keeps_a_frozen_mapping(self):
        frozen = FrozenDict({"a": 1})
        assert freeze(frozen) is frozen

    def test_json_freeze_marks_what_it_builds_and_keeps_it(self):
        frozen = json_freeze({"a": [1, {"b": 2}]})
        plain = FrozenDict({"a": [1, {"b": 2}]})
        restored = pickle_round_trip(frozen)
        copied = FrozenJSONDict(frozen)

        assert json_freeze(frozen) is frozen
        assert (type(copied), copied._data is frozen._data) == (FrozenJSONDict, False)
        assert (frozen == plain, hash(frozen) == hash(plain)) == (True, True)
        assert canonical_bytes(frozen) == canonical_bytes(plain)
        assert (type(restored), restored) == (FrozenJSONDict, frozen)

    def test_the_public_trusted_constructor_never_marks(self):
        wrapped = FrozenJSONDict.from_frozen({"a": 1})
        assert (type(wrapped), json_freeze(wrapped) is wrapped) == (FrozenDict, False)

    def test_an_unhashable_value_makes_it_unhashable(self):
        with pytest.raises(TypeError, match="unhashable type: 'bytearray'"):
            hash(FrozenDict({"a": bytearray()}))


def _sync_generator():
    yield SCALAR


async def _async_generator():
    yield SCALAR


GENERATOR_FUNCS = [
    pytest.param(_sync_generator, id="sync"),
    pytest.param(_async_generator, id="async"),
]


RESOURCE_SHAPES = [
    pytest.param(
        lambda: Resource.from_external(Connection()),
        ResourceStrategy.EXTERNAL,
        False,
        True,
        id="external",
    ),
    pytest.param(
        lambda: Resource(Connection()), ResourceStrategy.VALUE, False, True, id="value"
    ),
    pytest.param(
        lambda: Resource.from_factory(sync_callable_factory, cleanup=close_connection),
        ResourceStrategy.VALUE_FACTORY,
        False,
        False,
        id="sync-value-factory",
    ),
    pytest.param(
        lambda: Resource.from_factory(
            async_callable_factory, cleanup=close_async_connection
        ),
        ResourceStrategy.VALUE_FACTORY,
        True,
        False,
        id="async-value-factory",
    ),
    pytest.param(
        lambda: Resource.from_lifecycle(sync_gen_factory),
        ResourceStrategy.LIFECYCLE,
        False,
        False,
        id="sync-lifecycle",
    ),
    pytest.param(
        lambda: Resource.from_lifecycle(async_gen_factory),
        ResourceStrategy.LIFECYCLE,
        True,
        False,
        id="async-lifecycle",
    ),
]


MARKER_CONSTRUCTION_CASES = [
    pytest.param(lambda: ReusableResource(Connection()), id="reusable-direct"),
    pytest.param(lambda: OneShotResource(Connection()), id="one-shot-direct"),
    pytest.param(lambda: ReusableResource.from_external(Connection()), id="external"),
    pytest.param(
        lambda: OneShotResource.from_factory(dict, cleanup=False), id="factory"
    ),
    pytest.param(lambda: ReusableResource.from_lifecycle(gen_client), id="lifecycle"),
]


CONTEXT_FACTORY_REJECTIONS = [
    pytest.param("scalar", id="scalar"),
    pytest.param("connection", id="connection"),
    pytest.param("sync_contextmanager", id="sync-context-manager"),
    pytest.param("async_contextmanager", id="async-context-manager"),
    pytest.param("one_shot_resource", id="one-shot"),
]


RESOLVED_VALUE_REJECTIONS = [
    pytest.param("scalar", "Must provide a Closable value", id="scalar"),
    pytest.param("sync_contextmanager", _RESOLVED, id="sync-context-manager"),
    pytest.param("async_contextmanager", _RESOLVED, id="async-context-manager"),
    pytest.param("one_shot_resource", _RESOLVED, id="one-shot"),
    pytest.param("external_resource", _RESOLVED, id="external"),
]


CONTEXT_MANAGERS = [
    pytest.param("sync_contextmanager", id="sync"),
    pytest.param("async_contextmanager", id="async"),
]


NON_FACTORY_VALUES = [
    pytest.param("scalar", id="scalar"),
    pytest.param("connection", id="connection"),
    pytest.param("one_shot_resource", id="one-shot"),
    pytest.param("external_resource", id="external"),
]


def cleanup_contextmanager(_: AbstractContextManager[Connection]):
    pass


LIFECYCLE_FACTORY_PLANS = [
    pytest.param(sync_gen_factory, SyncLifecyclePlan, id="sync-gen"),
    pytest.param(async_gen_factory, AsyncLifecyclePlan, id="async-gen"),
    pytest.param(sync_cm_factory, SyncLifecyclePlan, id="sync-cm"),
    pytest.param(async_cm_factory, AsyncLifecyclePlan, id="async-cm"),
    pytest.param(wrapped_sync_gen_factory, SyncLifecyclePlan, id="wraps-sync-gen"),
    pytest.param(wrapped_async_gen_factory, AsyncLifecyclePlan, id="wraps-async-gen"),
    pytest.param(wrapped_sync_cm_factory, SyncLifecyclePlan, id="wraps-sync-cm"),
    pytest.param(wrapped_async_cm_factory, AsyncLifecyclePlan, id="wraps-async-cm"),
    pytest.param(
        partial(sync_cm_factory, credential="key"),
        SyncLifecyclePlan,
        id="partial-sync-cm",
    ),
    pytest.param(
        partial(async_cm_factory, credential="key"),
        AsyncLifecyclePlan,
        id="partial-async-cm",
    ),
]


def _build_self_loop() -> Func[object]:
    def factory() -> object:
        return None

    return update_wrapper(factory, factory)


def _build_partial_loop() -> Func[object]:
    def factory(value: object) -> object:
        return value

    looped = partial(factory, 1)
    update_wrapper(factory, looped)
    return looped


WRAPPER_LOOPS = [
    pytest.param(_build_self_loop, id="self"),
    pytest.param(_build_partial_loop, id="through-partial"),
]
VALUE_FACTORY_PLANS = [
    pytest.param(sync_callable_factory, close_connection, False, id="sync"),
    pytest.param(async_callable_factory, close_async_connection, True, id="async"),
]


@pytest.fixture
def one_shot_resource(connection: Connection) -> Resource[Connection]:
    return Resource(connection)


def check_metadata(
    resource,
    typ: type,
    *,
    external: bool,
    reusable: bool,
    classification: type | None = None,
):
    assert isinstance(resource, typ)
    assert resource.external == external
    assert resource.reusable == reusable

    if classification is not None:
        assert isinstance(resource._plan, classification)


class TestResource:
    @pytest.mark.parametrize("round_trip", ROUND_TRIPS)
    def test_pickle_and_copy_round_trip(self, round_trip):
        resource = Resource.from_factory(gen_client, retries=[1, 2], lazy=True)
        restored = round_trip(resource)

        assert isinstance(restored, ReusableResource)
        assert isinstance(restored._plan, SyncLifecyclePlan)
        assert restored._plan.source is gen_client
        assert restored.lazy
        assert restored._plan.kwargs["retries"] == (1, 2)

    @pytest.mark.parametrize(("factory", "classification"), LIFECYCLE_FACTORY_PLANS)
    def test_lifecycle_factory_metadata[T](
        self, factory: LifecycleFactory[T], classification: type
    ):
        assert isinstance(build_lifecycle_plan(factory), classification)
        test_metadata = partial(check_metadata, classification=classification)

        context = Context().with_resource("factory", factory)
        resource = context.resources["factory"]
        test_metadata(resource, ReusableResource, external=False, reusable=True)

        resource = Resource.from_lifecycle(factory)
        test_metadata(resource, OneShotResource, external=False, reusable=False)

        resource = Resource.from_factory(factory)
        test_metadata(resource, ReusableResource, external=False, reusable=True)

    @pytest.mark.parametrize(("factory", "cleanup", "is_async"), VALUE_FACTORY_PLANS)
    def test_value_factory_metadata[T](
        self, factory: ValueFactory[T], cleanup, is_async: bool
    ):
        plan = build_factory_plan(factory, cleanup=cleanup)
        assert isinstance(plan, ValueFactoryPlan)
        assert plan.is_async is is_async
        test_metadata = partial(check_metadata, typ=ReusableResource, reusable=True)

        resource = Resource.from_external(factory)
        test_metadata(resource, external=True)

        resource = Resource.from_factory(factory, cleanup=cleanup)
        test_metadata(resource, external=False, classification=ValueFactoryPlan)

    @pytest.mark.parametrize(("factory", "cleanup"), VALUE_FACTORIES)
    def test_value_factory_carries_credential_and_lazy[T](
        self, factory: ValueFactory[T], cleanup
    ):
        resource = Resource.from_factory(
            factory, cleanup=cleanup, credential=CREDENTIAL, lazy=True
        )
        check_credential_and_lazy(resource)

    @pytest.mark.parametrize(("fixture", "kwargs"), WRAPPED_VALUES)
    def test_wrapped_values_report_their_metadata(self, fixture, kwargs, request):
        value = request.getfixturevalue(fixture)
        owned = Resource(value, **kwargs)
        check_metadata(owned, OneShotResource, external=False, reusable=False)

        external = Resource.from_external(value)
        check_metadata(external, ReusableResource, external=True, reusable=True)

        context = Context().with_resource("value", external)
        borrowed = context.resources["value"]
        check_metadata(borrowed, ReusableResource, external=True, reusable=True)

    def test_context_manager_lifecycle_metadata(self, sync_contextmanager):
        lifecycle = Resource.from_lifecycle(sync_contextmanager)
        check_metadata(lifecycle, OneShotResource, external=False, reusable=False)

    def test_a_context_manager_cast_as_a_value_factory_warns(self, sync_contextmanager):
        casted = cast(
            "ValueFactory[AbstractContextManager[Connection]]", sync_contextmanager
        )

        with pytest.warns(ResourceInterpretationWarning, match="context manager"):
            factory = Resource.from_factory(casted, cleanup=cleanup_contextmanager)

        check_metadata(factory, ReusableResource, external=False, reusable=True)

    @pytest.mark.parametrize(
        ("build", "strategy", "async_native", "has_value"), RESOURCE_SHAPES
    )
    def test_plan_derived_properties(
        self,
        build: Func[Resource[Any]],
        strategy: ResourceStrategy,
        async_native: bool,
        has_value: bool,
    ):
        resource = build()
        assert resource.strategy is strategy
        assert resource.async_native is async_native

        if has_value:
            assert isinstance(resource.value, Connection)
        else:
            with pytest.raises(AttributeError, match="no value until acquired"):
                _ = resource.value

    @pytest.mark.parametrize("func", GENERATOR_FUNCS)
    def test_generator_object_points_to_from_lifecycle(self, func):
        started = func()
        assert (get_sync_closer(started), get_async_closer(started)) != (None, None)

        with pytest.raises(TypeError, match=r"generator object.*from_lifecycle"):
            Resource(started)

    @pytest.mark.parametrize("factory", [sync_callable_factory, async_callable_factory])
    def test_value_factory_needs_from_factory_and_cleanup[T](
        self, factory: ValueFactory[T]
    ):
        with pytest.raises(TypeError, match=r"Invalid resource factory.*one-shot"):
            Context().with_resource(  # pyright: ignore[reportCallIssue]
                "factory",
                factory,  # pyright: ignore[reportArgumentType]
            )

        with pytest.raises(TypeError, match="Must provide a Closable value"):
            Resource(factory)

        with pytest.raises(TypeError, match="Invalid lifecycle factory"):
            Resource.from_lifecycle(factory)  # pyright: ignore[reportArgumentType]

        with pytest.raises(TypeError, match=r"ValueFactory requires.*cleanup function"):
            Resource.from_factory(factory)  # pyright: ignore[reportArgumentType]

    @pytest.mark.timeout(1)
    @pytest.mark.parametrize("build", WRAPPER_LOOPS)
    def test_a_wrapper_loop_raises(self, build: Func[Func[object]]):
        with pytest.raises(ValueError, match="wrapper loop"):
            Context().with_resource(  # pyright: ignore[reportCallIssue]
                "loop",
                build(),  # pyright: ignore[reportArgumentType]
            )

    @pytest.mark.parametrize("construct", MARKER_CONSTRUCTION_CASES)
    def test_marker_types_cannot_be_constructed(self, construct: Func[object]):
        with pytest.raises(TypeError, match="is a declaration type"):
            construct()

    @pytest.mark.parametrize("fixture", CONTEXT_FACTORY_REJECTIONS)
    def test_context_rejects_a_non_factory_value(self, fixture, request):
        with pytest.raises(TypeError, match="Invalid resource factory"):
            Context().with_resource("value", request.getfixturevalue(fixture))

    @pytest.mark.parametrize(("fixture", "match"), RESOLVED_VALUE_REJECTIONS)
    def test_resource_rejects_an_unresolved_value(self, fixture, match, request):
        with pytest.raises(TypeError, match=match):
            Resource(request.getfixturevalue(fixture))

    @pytest.mark.parametrize("fixture", CONTEXT_MANAGERS)
    def test_a_context_manager_needs_from_lifecycle(self, fixture, request):
        value = request.getfixturevalue(fixture)

        with pytest.raises(TypeError, match=_RESOLVED):
            Resource.from_external(value)

        with pytest.raises(TypeError, match=r"ValueFactory.*cleanup function"):
            Resource.from_factory(value)

    def test_an_external_resource_takes_no_credential_or_lazy(self, external_resource):
        with pytest.raises(TypeError, match=r"credential.*lazy.*LifecycleFactory"):
            Context().with_resource(
                "value", external_resource, credential=CREDENTIAL, lazy=True
            )

    @pytest.mark.parametrize("fixture", NON_FACTORY_VALUES)
    def test_factories_reject_a_non_factory_value(self, fixture, request):
        value = request.getfixturevalue(fixture)

        with pytest.raises(TypeError, match="Invalid lifecycle factory"):
            Resource.from_lifecycle(value)

        with pytest.raises(TypeError, match="Invalid resource factory"):
            Resource.from_factory(value)


class TestResourceFreezing:
    def test_factory_arguments_are_read_only(self):
        resource = Resource.from_factory(
            gen_client, ["arg"], headers={"accept": ["json"]}
        )
        assert isinstance(resource._plan, SyncLifecyclePlan)
        headers = resource._plan.kwargs["headers"]

        assert resource._plan.args == (("arg",),)
        assert isinstance(headers, FrozenDict)
        assert headers["accept"] == ("json",)

    def test_opaque_argument_values_are_untouched(self):
        client = Connection()
        resource = Resource.from_factory(gen_client, client, session=client)

        assert isinstance(resource._plan, SyncLifecyclePlan)
        assert resource._plan.args[0] is client
        assert resource._plan.kwargs["session"] is client


def untyped_inputs(**values: Any) -> dict[str, Any]:
    """Builds inputs whose nested values fall outside the declared scalar type."""
    return values


TYPE_DIFFERENT_NODES = [
    pytest.param(
        ModuleNode(id="a", name="truncate", conf={"count": 1}),
        ModuleNode(id="a", name="truncate", conf={"count": True}),
        id="module-conf",
    ),
    pytest.param(
        CallableNode(id="a", name="round", fn=round, kwargs={"ndigits": 1}),
        CallableNode(id="a", name="round", fn=round, kwargs={"ndigits": True}),
        id="callable-kwargs",
    ),
    pytest.param(
        CallableNode(id="a", name="round", fn=round, version=1),
        CallableNode(id="a", name="round", fn=round, version=True),
        id="callable-version",
    ),
]


class TestWorkflowFields:
    @pytest.mark.parametrize("round_trip", ROUND_TRIPS)
    def test_pickle_and_copy_round_trip(self, round_trip):
        node = ModuleNode(
            id="a",
            name="loop",
            conf=untyped_inputs(rules=[{"field": "x", "nested": {"ids": [1, 2]}}]),
            embed={"name": "tokenizer", "conf": {"delimiter": " "}},
            resources={"db": "primary_db"},
        )
        schemas = {"q": {"type": "string"}}
        flow = Workflow(nodes=[node], outputs={}, input_schemas=schemas)

        restored = round_trip(flow)

        assert restored == flow
        restored_node = require_module_node(restored, "a")
        rules = restored_node.conf["rules"]
        assert isinstance(rules, tuple)
        assert isinstance(rules[0], FrozenDict)
        assert rules == ({"field": "x", "nested": {"ids": (1, 2)}},)
        assert restored_node.resources == {"db": "primary_db"}
        assert isinstance(restored.input_schemas["q"], FrozenDict)

    @pytest.mark.parametrize(("node", "other"), TYPE_DIFFERENT_NODES)
    def test_nodes_with_type_different_values_differ(self, node, other):
        assert node != other
        assert Workflow(nodes=[node]) != Workflow(nodes=[other])

    def test_encoder_rejects_a_value_a_workflow_cannot_hold(self):
        with pytest.raises(TypeError, match="not JSON serializable"):
            json.dumps(object(), cls=WorkflowEncoder)


_EXISTING_IDS = [
    pytest.param((), "fetch-1", id="empty"),
    pytest.param(("fetch-1",), "fetch-2", id="next"),
    pytest.param(("fetch-a",), "fetch-1", id="custom-id"),
    pytest.param(("fetch-2",), "fetch-1", id="gap"),
]
LEGACY_PORTS = [
    pytest.param("_INPUT", "in", "in", id="input"),
    pytest.param("_OTHER", "in", "in:1", id="other"),
    pytest.param("_OTHER2", "in", "in:2", id="other2"),
    pytest.param("_OTHER5", "in", "in:5", id="other5"),
    pytest.param("_OUTPUT", "out", "out", id="output"),
    pytest.param("_OUTPUT1", "out", "out", id="output1"),
    pytest.param("_OUTPUT2", "out", "out:1", id="output2"),
    pytest.param("_OUTPUT4", "out", "out:3", id="output4"),
    pytest.param("out:matched", "out", "out:matched", id="out-matched"),
    pytest.param("in", "in", "in", id="in"),
    pytest.param("count", "in", "in:count", id="count"),
    pytest.param("matched", "out", "out:matched", id="matched"),
]


class TestNormalizeInternals:
    def test_built_parts_pass_through_normalization(self):
        endpoint = Endpoint("a", "out")
        edge = StreamEdge(endpoint, Endpoint("b", "in"))
        node = ModuleNode(id="a", name="fetch", conf={"url": "x"})
        flow = Workflow(nodes=[node], outputs={"default": endpoint})

        assert normalize_edge(edge) is edge
        assert normalize_outputs({"d": endpoint}, [edge], "a", "b") == {"d": endpoint}
        assert build_nodes([node]) == {"a": node} == build_nodes({"a": node})
        assert Workflow.from_raw(flow) == flow

    @pytest.mark.parametrize(("ids", "expected"), _EXISTING_IDS)
    def test_get_node_id_matches_a_normalized_id(self, ids, expected):
        existing = [RawNode(id=node_id, name="fetch") for node_id in ids]
        normalized = list(build_nodes([*existing, RawNode(name="fetch")]))[-1]
        flow = Workflow(nodes=[ModuleNode(id=node_id, name="fetch") for node_id in ids])
        assert flow.get_node_id("fetch") == normalized == expected

    @pytest.mark.parametrize(("legacy", "direction", "canonical"), LEGACY_PORTS)
    def test_normalize_port_maps_open_ended_legacy_series(
        self, legacy, direction, canonical
    ):
        assert _normalize_port(legacy, direction) == canonical

    def test_every_document_node_family_has_a_builder(self):
        families = set(get_args(DocumentNodeFamily.__value__))
        assert set(_NODE_BUILDERS) == families
        assert {builder.family for builder in _NODE_BUILDERS.values()} == families


PARSED_PORTS = [
    pytest.param("in", ParsedPort("in", None, None), id="in"),
    pytest.param("out", ParsedPort("out", None, None), id="out"),
    pytest.param("in:1", ParsedPort("in", 1, None), id="in-1"),
    pytest.param("out:2", ParsedPort("out", 2, None), id="out-2"),
    pytest.param(
        "out:matched", ParsedPort("out", None, PortName("matched")), id="out-matched"
    ),
    pytest.param("in:count", ParsedPort("in", None, PortName("count")), id="in-count"),
]
PORT_KINDS = [
    pytest.param("in", (True, False), id="default"),
    pytest.param("in:1", (False, True), id="positional"),
    pytest.param("in:count", (False, False), id="named"),
]
BAD_PORTS = [
    pytest.param("sideways", "invalid port direction", id="direction-sideways"),
    pytest.param("up:1", "invalid port direction", id="direction-up-1"),
    pytest.param("", "invalid port direction", id="direction-empty"),
    pytest.param("out:-1", "invalid port", id="qualifier-out-negative"),
    pytest.param("out:", "invalid port", id="qualifier-out-empty"),
    pytest.param("out:a b", "invalid port", id="qualifier-out-a-b"),
    pytest.param("in:", "invalid port", id="qualifier-in-empty"),
    pytest.param("in:-1", "invalid port", id="qualifier-in-negative"),
    pytest.param("in:a b", "invalid port", id="qualifier-in-a-b"),
    pytest.param("out:0", "invalid port", id="zero-position"),
]


class TestParsePort:
    @pytest.mark.parametrize(("port", "expected"), PARSED_PORTS)
    def test_parse_port_grammar(self, port, expected):
        assert parse_port(port) == expected

    @pytest.mark.parametrize(("port", "expected"), PORT_KINDS)
    def test_parse_port_kind_predicates(self, port, expected):
        parsed = parse_port(port)

        assert (parsed.is_default, parsed.is_positional) == expected

    @pytest.mark.parametrize(("port", "match"), BAD_PORTS)
    def test_parse_port_rejects(self, port, match):
        with pytest.raises(ValueError, match=match):
            parse_port(port)


def _attrs_fields(*classes) -> set[str]:
    return set(chain.from_iterable(map(fields_dict, classes)))


class TestRawWorkflowFields:
    def test_raw_node_covers_every_node_field(self):
        attrs_keys = _attrs_fields(*_NODES)
        raw_keys = set(RawNode.__annotations__)
        assert not (attrs_keys - raw_keys), f"missing: {sorted(attrs_keys - raw_keys)}"
        assert not (raw_keys - attrs_keys - _NODE_ALIASES), (
            f"unknown: {sorted(raw_keys - attrs_keys - _NODE_ALIASES)}"
        )

    def test_raw_edge_covers_every_edge_field(self):
        attrs_keys = _attrs_fields(EdgeBase)
        raw_keys = set(RawEdge.__annotations__)
        assert not (attrs_keys - raw_keys), f"missing: {sorted(attrs_keys - raw_keys)}"
        assert not (raw_keys - attrs_keys - _EDGE_ALIASES), (
            f"unknown: {sorted(raw_keys - attrs_keys - _EDGE_ALIASES)}"
        )

    def test_raw_endpoint_covers_every_endpoint_field(self):
        attrs_keys = _attrs_fields(Endpoint)
        raw_keys = set(RawEndpoint.__annotations__)
        assert attrs_keys == raw_keys

    def test_raw_call_options_matches_record(self):
        record, raw = get_type_hints(CallOptions), get_type_hints(RawCallOptions)
        assert record.keys() == raw.keys()
        assert all(record[key] == hint | None for key, hint in raw.items())

    def test_call_options_kwargs_covers_every_option(self):
        options = RawCallOptions(emit=True, assign="a", field="f", count="first")
        assert CallOptions(**options).kwargs == options

    def test_raw_requiredness_matches_contract(self):
        assert typed_dict_keys(RawNode)[0] == {"name"}
        assert typed_dict_keys(RawEndpoint)[0] == {"node_id"}
        assert typed_dict_keys(RawEdge)[0] == {"source", "target"}


DEFINITION_SETTING_REJECTIONS = [
    pytest.param({"context": "x"}, "'context' must be of type Context", id="context"),
    pytest.param(
        {"settings": {}}, "'settings' must be of type ExecutionSettings", id="settings"
    ),
]


class TestPipelineDefinitionFields:
    def test_a_context_is_accepted(self):
        context = Context()
        assert PipelineDefinition(context=context).context is context

    @pytest.mark.parametrize(("kwargs", "match"), DEFINITION_SETTING_REJECTIONS)
    def test_run_settings_are_checked_when_built(self, kwargs: Any, match: str):
        with pytest.raises(TypeError, match=match):
            PipelineDefinition(**kwargs)


WRITE_KEY_FORMS = [
    pytest.param({}, (), id="omitted"),
    pytest.param({"keys": ("endpoint_id",)}, ("endpoint_id",), id="tuple"),
    pytest.param({"keys": ["id"]}, ("id",), id="list"),
    pytest.param({"keys": "id"}, ("id",), id="bare-key-not-split"),
]


class TestWriteOperation:
    @pytest.mark.parametrize(("kwargs", "expected"), WRITE_KEY_FORMS)
    def test_keys_normalize_to_a_tuple(self, kwargs: dict[str, Any], expected):
        assert WriteOperation(WriteMode.MERGE, **kwargs).keys == expected

    @pytest.mark.parametrize(
        "mode", [WriteMode.MERGE, "merge"], ids=["member", "string"]
    )
    def test_mode_normalizes_to_a_member(self, mode: WriteMode | str):
        assert WriteOperation(mode).mode is WriteMode.MERGE


class TestNormalizeTarget:
    def test_write_target_passes_through(self):
        target = FileTarget("out.json")
        assert normalize_target(target) is target

    def test_non_target_raises(self):
        with pytest.raises(TypeError, match="cannot resolve"):
            normalize_target(42)  # pyright: ignore[reportArgumentType]


class TestResolveFormat:
    def test_explicit_format_wins(self):
        assert resolve_format("out.csv", "json") == "json"

    def test_invalid_format_raises(self):
        with pytest.raises(ValueError, match="Invalid Formats"):
            resolve_format("out.txt", None)


SUPPORTED_KEY_MODES = [
    pytest.param(WriteMode.MERGE, ("id",), id="match-keyed"),
    pytest.param(WriteMode.APPEND, (), id="idempotent-unkeyed"),
    pytest.param(WriteMode.APPEND, ("id",), id="idempotent-keyed"),
]


class TestValidateTargetMode:
    @pytest.mark.parametrize(("mode", "keys"), SUPPORTED_KEY_MODES)
    def test_supported_key_combinations(self, mode, keys):
        target = RecordStore()
        capabilities = target.get_capabilities()
        assert validate_target_mode(target, mode, capabilities, keys=keys) is None

    def test_match_keyed_without_keys_rejected(self):
        capabilities = RecordStore().get_capabilities()
        with pytest.raises(ValueError, match="requires 'keys'"):
            validate_target_mode(RecordStore(), WriteMode.MERGE, capabilities)


UNSUPPORTED_FILE_MODES = [
    pytest.param("out.csv", "merge", id="merge"),
    pytest.param("out.json", "append", id="append-framed-json"),
    pytest.param("out.geojson", "append", id="append-framed-geojson"),
]
CALL_SITE_REJECTIONS = [
    pytest.param(
        {"mode": "bogus"}, ValueError, "Invalid WriteMode: 'bogus'", id="mode"
    ),
    pytest.param(
        _MERGE | {"keys": 5}, TypeError, "keys must be a string", id="keys-type"
    ),
    pytest.param(
        _MERGE | {"keys": ["a", "a"]}, ValueError, "duplicate keys", id="duplicate-keys"
    ),
]


class TestBuildWrite:
    def test_path_defaults_to_extension_format_and_replace(self):
        prepared = build_write("out.csv")
        assert prepared.fmt is Formats.CSV
        assert prepared.operation.mode is WriteMode.REPLACE

    def test_record_store_binds_match_keys(self):
        prepared = build_write(RecordStore(), "merge", keys="endpoint_id")

        assert prepared.operation.mode is WriteMode.MERGE
        assert prepared.operation.keys == ("endpoint_id",)

    @pytest.mark.parametrize(("dest", "mode"), UNSUPPORTED_FILE_MODES)
    def test_file_unsupported_mode(self, dest, mode):
        with pytest.raises(ValueError, match=f"does not support the '{mode}'"):
            build_write(FileTarget(dest), mode)

    @pytest.mark.parametrize(("kwargs", "error", "match"), CALL_SITE_REJECTIONS)
    def test_build_write_raises_call_site_errors(self, kwargs, error, match):
        with pytest.raises(error, match=match):
            build_write("out.csv", **kwargs)
