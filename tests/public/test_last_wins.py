# vim: sw=4:ts=4:expandtab
"""Provides public tests that a second thing under one name raises or wins by rule."""

from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING

import pytest

from riko.bado.itertools import alist
from riko.base._exceptions import InvalidPipelineError
from riko.definitions._context import Context
from riko.definitions._module_definition import ModuleDefinition
from riko.definitions._resource_definition import Resource
from riko.definitions._workflow_definition import Workflow
from riko.modules import fetchdata
from riko.runtime._module_registry import module_registry, register_module
from riko.runtime._pipeline import Pipeline
from riko.runtime._registrations import temporary_registrations
from riko.runtime._target_registry import register_target, target_registry
from riko.runtime._workflow_resolver import register_workflow_store
from riko.types.modules import ConfArg, FetchRawConf
from tests import OUT_MODULE, TESTS_DIR, async_test
from tests._workflows import INPUT_MODULE, WRITE_NODE, build_wire

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from riko.types._streams import Item

_BACKEND = "last-wins"
_NAME = "lastwins"
_STORE_DIR = TESTS_DIR / "workflows"
_SEED = [{"x": 0}]
_FETCH_NODES = [{"id": "a", "name": "fetch"}]
_FETCH_MODULE = {"id": "f", "type": "fetch", "conf": {}}
_FEED = FetchRawConf(url=ConfArg(type="url", value={"input": "feed"}))
_STRING = {"type": "string"}
_NUMBER = {"type": "number"}
_CASE_CONF = {"attrs": {"value": "lower"}, "Attrs": {"value": "up"}}
_WIRED_TO_OUTPUT = build_wire("w", "i", "_OUTPUT")


def _gen_tag(*_: object, **__: object) -> Iterator[Item]:
    yield {"tag": 1}


def _add_db(item: Item, db: object, **_: object) -> dict[str, object]:
    return {**item, "db": db}


def _keep(item: Item, **_: object) -> Item:
    return item


def _build_definition(name: str = _NAME) -> ModuleDefinition:
    return ModuleDefinition(name=name, sync_pipe=_gen_tag)  # pyright: ignore[reportArgumentType]


def _build_target(backend: str = _BACKEND) -> type:
    return type("Target", (), {"backend": backend})


def _register_module_twice(*, replace: bool = False) -> bool:
    second = _build_definition()
    register_module(_build_definition())
    register_module(second, replace=replace)
    return module_registry.load_definition(_NAME) is second


def _register_target_twice(*, replace: bool = False) -> bool:
    second = _build_target()
    register_target(_build_target())
    register_target(second, replace=replace)
    return target_registry.resolve(_BACKEND) is second


def _register_store_twice(kind: str, *, replace: bool = False) -> None:
    store = {"directory": _STORE_DIR, "package": "tests.pyworkflows"}[kind]
    register_workflow_store(**{kind: store}, replace=True)
    register_workflow_store(**{kind: store}, replace=replace)


def _build_item(node_id: str, value: int) -> dict[str, object]:
    conf = {"attrs": {"key": "k", "value": value}}
    return {"id": node_id, "name": "itembuilder", "conf": conf}


def _build_dag(name: str, *ports: str | None) -> dict[str, object]:
    """Builds a bare DAG wiring one source per port into node ``u`` (a ``name``)."""
    ids = "abcdef"[: len(ports) + 1]
    modules = [
        *(_build_item(i, n) for n, i in enumerate(ids, 1)),
        {"id": "u", "name": name},
    ]
    pairs = zip(ids[1:], ports, strict=True)
    wires = [[ids[0], "u"], *([i, "u"] if p is None else [i, "u", p] for i, p in pairs)]
    return {"modules": modules, "wires": wires}


def _run(raw: dict[str, object]) -> list[Item]:
    return list(Pipeline(Workflow.parse(raw)))


def _two_input_modules(second: dict[str, object]) -> dict[str, object]:
    wire = build_wire("w2", "j", "_OUTPUT")
    modules = [INPUT_MODULE, {"id": "j", "type": "input", "conf": second}, OUT_MODULE]
    return {"modules": modules, "wires": [_WIRED_TO_OUTPUT, wire]}


def _with_db(*values: object) -> Pipeline[dict[str, object]]:
    pipeline = Pipeline().map(_add_db, resources=["db"])

    for value in values:
        pipeline = pipeline.with_resource("db", Resource.from_external(value))

    return pipeline


def _with_feed(schema: dict[str, str]) -> Pipeline:
    return Pipeline.from_module("fetch", conf=_FEED).with_input_schemas(feed=schema)


def _get_union_resources(pipeline: Pipeline) -> list[str]:
    context = Pipeline.union(pipeline, pipeline).context
    assert context is not None
    return sorted(context.resources)


def _with_resource(name: str, value: object) -> Pipeline:
    resource = Resource.from_external(value)
    return Pipeline.from_module(name).with_resource("db", resource)


def _read_literal_key() -> object:
    """Reads a dotted key held literally beside the nested path it spells."""
    from riko.base._dotdict import DotDict  # noqa: PLC0415 (absent on older trees)

    return DotDict({"a.b": 1, "a": {"b": 2}}).get("a.b")


def _fetch_duplicate_key(folder: Path) -> list[Item]:
    path = folder / "data.json"
    path.write_text('{"items": [{"a": 1, "a": 2}]}')
    return list(fetchdata.pipe(conf={"url": path.as_uri(), "path": "items"}))


# Each row: a registration and the match of the ``ValueError`` it raises.
REGISTRATIONS = [
    pytest.param(_register_module_twice, "already registered", id="module-twice"),
    pytest.param(
        partial(register_module, _build_definition("count")),
        "shadows a built-in module",
        id="module-over-built-in",
    ),
    pytest.param(_register_target_twice, "already registered", id="target-twice"),
    pytest.param(
        partial(register_target, _build_target("file")),
        "shadows a built-in target",
        id="target-over-built-in",
    ),
    pytest.param(
        partial(_register_store_twice, "directory"),
        "document store already registered",
        id="directory-store-twice",
    ),
    pytest.param(
        partial(_register_store_twice, "package"),
        "module store already registered",
        id="package-store-twice",
    ),
]

# Each row: a document read that holds one name twice, and the error's match.
DOCUMENT_COLLISIONS = [
    pytest.param(
        partial(
            Workflow.parse,
            '{"nodes": [{"name": "fetch"}], "nodes": [{"name": "count"}]}',
        ),
        "duplicate key 'nodes'",
        id="duplicate-top-level-key",
    ),
    pytest.param(
        partial(
            Workflow.parse,
            '{"nodes": [{"name": "fetch", "conf": {"url": "a", "url": "b"}}]}',
        ),
        "duplicate key 'url'",
        id="duplicate-nested-key",
    ),
    pytest.param(
        partial(Workflow.parse, '{"modules": [{"name": "fetch"}], "modules": []}'),
        "duplicate key 'modules'",
        id="dag-duplicate-key",
    ),
    pytest.param(
        partial(
            Workflow.from_raw,
            {"nodes": [{"id": "a", "name": "fetch"}, {"id": "a", "name": "filter"}]},
        ),
        "duplicate node id",
        id="duplicate-ids",
    ),
    pytest.param(
        partial(
            Workflow.parse,
            {"modules": [_FETCH_MODULE, {**_FETCH_MODULE, "type": "count"}]},
        ),
        "duplicate node id",
        id="pipe-definition-duplicate-ids",
    ),
    pytest.param(
        partial(_run, {"modules": [_build_item("a", 1), _build_item("a", 2)]}),
        "duplicate node id",
        id="dag-duplicate-ids",
    ),
    pytest.param(
        partial(Workflow.from_raw, {"nodes": {"a": {"id": "b", "name": "fetch"}}}),
        "conflicts",
        id="mapping-key-conflicts-inner-id",
    ),
    pytest.param(
        partial(
            Workflow.from_raw,
            {"nodes": [{"name": "itembuilder", "format": "csv", "fmt": "json"}]},
        ),
        "conflicting node 'fmt'/'format'",
        id="format-disagrees-with-fmt",
    ),
    pytest.param(
        partial(
            Workflow.from_raw,
            {"nodes": [{"name": "itembuilder", "format": "csv", "fmt": None}]},
        ),
        "conflicting node 'fmt'/'format'",
        id="format-over-null-fmt",
    ),
    pytest.param(
        partial(Workflow.from_raw, {"nodes": [{**WRITE_NODE, "keys": ["a", "a"]}]}),
        "duplicate WriteNode 'keys'",
        id="keys-duplicate",
    ),
    pytest.param(
        partial(Workflow.from_raw, {"nodes": _FETCH_NODES, "resources": ["db", "db"]}),
        "duplicate Workflow 'resources'",
        id="duplicate-resources",
    ),
    pytest.param(
        partial(
            Workflow.parse,
            {
                "modules": [
                    {"id": "f", "type": "fetch", "conf": {"URL": "x", "url": "y"}}
                ]
            },
        ),
        "differ only in case",
        id="case-colliding-conf-keys",
    ),
    pytest.param(
        partial(
            Workflow.parse,
            {
                "modules": [
                    {
                        "id": "f",
                        "type": "fetch",
                        "conf": {"url": {"VALUE": 1, "value": 2}},
                    }
                ]
            },
        ),
        "differ only in case",
        id="nested-case-colliding-conf-keys",
    ),
    pytest.param(
        partial(
            Workflow.parse,
            {
                "modules": [
                    {**INPUT_MODULE, "conf": {"name": "q", "input_key": "k"}},
                    OUT_MODULE,
                ]
            },
        ),
        "conflicting input 'name'/'input_key'",
        id="input-name-key-clash",
    ),
    pytest.param(
        partial(
            Workflow.parse,
            {
                "modules": [
                    INPUT_MODULE,
                    {**INPUT_MODULE, "id": "j", "conf": {"name": "q"}},
                    OUT_MODULE,
                ]
            },
        ),
        "gives input 'q' two different schemas",
        id="input-schema-clash",
    ),
    pytest.param(
        partial(Workflow.parse, {"modules": [{"name": "fetch", "type": "count"}]}),
        "conflicting module 'name'/'type'",
        id="dag-name-and-type",
    ),
    pytest.param(
        partial(_run, _build_dag("hash", None)),
        "multiple stream edges",
        id="two-wires-into-in",
    ),
    pytest.param(
        partial(_run, _build_dag("union", "in:1", "in:1")),
        "multiple stream edges",
        id="two-wires-into-in-1",
    ),
    pytest.param(
        partial(_run, _build_dag("join", "other", "other")),
        "multiple stream edges",
        id="two-wires-into-a-named-port",
    ),
]

# Each processor port name the call itself fills.
RESERVED_PORTS = ["test", "inputs", "conf", "count"]

# Each row: a pipeline build that holds one name twice, and the error's match.
PIPELINE_COLLISIONS = [
    pytest.param(
        lambda: Pipeline.union(_with_resource("fetch", 1), _with_resource("fetch", 2)),
        "different resources named",
        id="union-resources",
    ),
    pytest.param(
        lambda: _with_resource("fetch", 1) | _with_resource("count", 2),
        "different resources named",
        id="or-resources",
    ),
    pytest.param(
        lambda: Pipeline.union(_with_feed(_STRING), _with_feed(_NUMBER)),
        "different schemas",
        id="union-input-schemas",
    ),
    pytest.param(
        lambda: _with_feed(_STRING).with_input_schemas(feed=_NUMBER),
        "different schemas",
        id="input-schemas-twice",
    ),
    pytest.param(
        lambda: Pipeline().map(_keep, resources=["db", "db"]),
        "must not repeat an alias",
        id="map-repeated-alias",
    ),
    pytest.param(
        lambda: Pipeline().map(_keep, resources="db", db=1),
        "share names",
        id="alias-collision",
    ),
    pytest.param(
        lambda: Pipeline().map(_keep, context=1), "reserved names", id="context-kwarg"
    ),
    pytest.param(
        lambda: Pipeline().map(_keep, item=1), "reserved names", id="item-kwarg"
    ),
]

# Each row: a build whose second name is allowed, and the value it gives.
SAFE = [
    pytest.param(
        lambda _: _register_module_twice(replace=True), True, id="module-replace"
    ),
    pytest.param(
        lambda _: _register_target_twice(replace=True), True, id="target-replace"
    ),
    pytest.param(
        lambda _: _register_store_twice("directory", replace=True),
        None,
        id="store-replace",
    ),
    pytest.param(_fetch_duplicate_key, [{"a": 2}], id="fetched-json-keeps-last"),
    pytest.param(
        lambda _: _run(_build_dag("union", "count")), [{"k": 1}], id="operator-count"
    ),
    pytest.param(
        lambda _: _run(_build_dag("union", "in:1", "in:5")),
        [{"k": 1}, {"k": 2}, {"k": 3}],
        id="sparse-ports",
    ),
    pytest.param(
        lambda _: register_module(_build_definition("Sort")), None, id="case-distinct"
    ),
    pytest.param(
        lambda _: sorted(Pipeline.from_module("sort").pipe("sort").workflow.nodes),
        ["sort-1", "sort-2"],
        id="duplicate-names-mint-unique-ids",
    ),
    pytest.param(
        lambda _: _get_union_resources(_with_resource("fetch", _SEED)),
        ["db"],
        id="same-resource-in-a-union",
    ),
    pytest.param(
        lambda _: (
            Workflow.parse(
                _two_input_modules({"name": "q", "default": "x"})
            ).input_schemas
        ),
        {"q": {"type": "string", "default": "x"}},
        id="identical-inputs",
    ),
    pytest.param(
        lambda _: (
            Workflow.parse(
                _two_input_modules({"name": "q", "input_key": "q", "default": "x"})
            ).input_schemas
        ),
        {"q": {"type": "string", "default": "x"}},
        id="input-key-matches-name",
    ),
    pytest.param(
        lambda _: (
            Workflow.from_raw(
                {"nodes": [{"id": "n", "name": "itembuilder", "conf": _CASE_CONF}]}
            )
            .module_nodes["n"]
            .conf
        ),
        {"Attrs": {"value": "up"}},
        id="case-colliding-conf-keys-merge",
    ),
    pytest.param(
        lambda _: list(_with_db(1, 2)(_SEED)), [{"x": 0, "db": 2}], id="with-resource"
    ),
    pytest.param(
        lambda _: list(
            _with_db(2).with_context(
                Context().with_resource("db", Resource.from_external(1))
            )(_SEED)
        ),
        [{"x": 0, "db": 1}],
        id="with-context-replaces",
    ),
    pytest.param(lambda _: _read_literal_key(), 1, id="dotdict-literal"),
    pytest.param(
        lambda _: dict(
            _with_feed(_STRING).with_input_schemas(feed=_STRING).workflow.input_schemas
        ),
        {"feed": _STRING},
        id="identical-input-schemas",
    ),
]


class TestLastWins:
    """A second thing under one name raises, unless a rule says which one wins."""

    @pytest.mark.parametrize(("build", "expected"), SAFE)
    def test_an_allowed_second_name_gives_its_winner(self, tmp_path, build, expected):
        with temporary_registrations():
            assert build(tmp_path) == expected

    @pytest.mark.parametrize(("build", "match"), REGISTRATIONS)
    def test_a_second_registration_raises(self, build, match):
        with temporary_registrations(), pytest.raises(ValueError, match=match):
            build()

    @pytest.mark.parametrize(("build", "match"), DOCUMENT_COLLISIONS)
    def test_a_document_holding_one_name_twice_raises(self, build, match):
        with pytest.raises(InvalidPipelineError, match=match):
            build()

    @pytest.mark.parametrize("port", RESERVED_PORTS)
    def test_a_processor_port_the_call_fills_raises(self, port):
        with pytest.raises(InvalidPipelineError, match="use a reserved name"):
            _run(_build_dag("hash", port))

    @pytest.mark.parametrize(("build", "match"), PIPELINE_COLLISIONS)
    def test_a_pipeline_holding_one_name_twice_raises(self, build, match):
        with pytest.raises(InvalidPipelineError, match=match):
            build()


class TestAsyncLastWins:
    """An async run rejects a processor port the call fills, as a sync run does."""

    @pytest.mark.parametrize("port", RESERVED_PORTS)
    @async_test
    async def test_a_processor_port_the_call_fills_raises(self, port):
        with pytest.raises(InvalidPipelineError, match="use a reserved name"):
            await alist(Pipeline(Workflow.parse(_build_dag("hash", port))))
