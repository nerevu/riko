# vim: sw=4:ts=4:expandtab
"""
The single shorthand normalization boundary for ``Workflow`` graphs.

Flexible workflow mappings are turned into the strict nodes, edges, outputs, and input
schemas ``Workflow.from_raw`` builds a ``Workflow`` from. No other subsystem has to
reinterpret shorthand. This is the structural, contract-free pass. Malformed structure
raises ``InvalidPipelineError``.

"""

from __future__ import annotations

import typing
from collections import defaultdict
from functools import partial
from itertools import count, starmap
from typing import TYPE_CHECKING, Any, get_args

from attrs import AttrsInstance

from riko.base._config import DEFAULT_OUTPUT, INPUT_PORT, OTHER_PORT, OUTPUT_PORT
from riko.base._exceptions import InvalidPipelineError
from riko.base._funcutils import resolve_str
from riko.base._graph import edges_to_graph, leaves
from riko.base._guards import is_mapping, require_listlike, require_mapping
from riko.base._iterutils import gen_non_null
from riko.base._recordutils import serialize_attrs
from riko.base._require_guards import (
    require_from_attrs,
    require_from_typed_dict,
    require_str,
)
from riko.types._workflow import (
    OUT,
    PORT_DIRECTIONS,
    EdgeFamily,
    Endpoint,
    NodeId,
    Port,
    PortDirection,
    PortEdge,
    RawEdge,
    RawEndpoint,
    RawNode,
    RawPort,
    RawWorkflow,
    parse_port,
)

from ._inputs import normalize_input_schema
from ._nodes import (
    ActionNode,
    CacheNode,
    CallableNode,
    ModuleNode,
    PublishEdge,
    ReadNode,
    RikoNode,
    StreamEdge,
    SubscribeNode,
    WriteNode,
    get_family_edges,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Mapping

    from riko.types._frozendict import InputSchemas, InputSchemasLike

    from ._workflow_definition import (
        EdgeLike,
        EndpointLike,
        NodeLike,
        NodesLike,
        Outputs,
        OutputsLike,
        PortEdges,
        RikoNodeCollection,
        Workflow,
    )

_ALIASES: Mapping[str, Mapping[str, str]] = {"node": {"format": "fmt"}, "edge": {}}
_REJECTED_EDGE_KEYS = frozenset({"src", "tgt", "from", "to"})

_NODE_BUILDERS: Mapping[str, type[RikoNode]] = {
    "module": ModuleNode,
    "read": ReadNode,
    "write": WriteNode,
    "action": ActionNode,
    "cache": CacheNode,
    "subscribe": SubscribeNode,
}

require_raw_endpoint = require_from_typed_dict(RawEndpoint, "Endpoint")
require_raw_edge = require_from_typed_dict(RawEdge, "PortEdge")
require_raw_workflow = require_from_typed_dict(RawWorkflow, "Workflow")


def _normalize_port(port: RawPort, direction: PortDirection) -> Port:
    """
    Maps a legacy or bare named port to the canonical grammar for ``direction``.

    A legacy ``_OTHER``/``_OUTPUT`` ``port`` may end in a series number. An absent
    number defaults to ``1``.

    """
    other = port.removeprefix(OTHER_PORT)
    output = port.removeprefix(OUTPUT_PORT)

    if not port or port in PORT_DIRECTIONS:
        result = port
    elif port == INPUT_PORT:
        result = "in"
    elif port == OUTPUT_PORT:
        result = OUT
    elif port.startswith(OTHER_PORT) and (other == "" or other.isdigit()):
        result = f"in:{int(other) if other else 1}"
    elif port.startswith(OUTPUT_PORT) and output.isdigit():
        index = int(output) - 1
        result = OUT if index < 1 else f"{OUT}:{index}"
    elif port.isidentifier():
        result = f"{direction}:{port}"
    else:
        result = port

    return result


def _validate_port(port: Port) -> None:
    """Rejects an empty port or a malformed ``in``/``out`` directional form."""
    try:
        parse_port(port)
    except ValueError as e:
        raise InvalidPipelineError(f"invalid port: {port!r}") from e


def _resolve_aliases[T](raw: Mapping[str, T], kind: str) -> dict[str, T]:
    """Folds each aliased field onto its name and accepts both only when they agree."""
    aliases = dict(raw)

    for alias, name in _ALIASES[kind].items():
        if alias in aliases:
            value = aliases.pop(alias)

            if value != (primary := aliases.setdefault(name, value)):
                what = f"{kind} {name!r}/{alias!r}"
                msg = f"conflicting {what}: {primary!r} and {value!r}"
                raise InvalidPipelineError(msg)

    return aliases


def _build_node(raw: NodeLike) -> RikoNode:
    """Dispatches a ``RawNode`` to its closed node family builder."""
    if isinstance(raw, RikoNode):
        node = raw
    elif "type" in raw:
        hint = "a module goes in 'name', a node family in 'family'"
        msg = f"unknown node key 'type': {hint}"
        raise InvalidPipelineError(msg)
    else:
        aliases = _resolve_aliases(raw, "node")
        _family = aliases.pop("family", None)
        family = resolve_str(_family, "module")

        if family == CallableNode.family:
            msg = "a workflow document cannot hold a callable node. "
            msg += "Chain the callable with Pipeline.map instead"
            raise InvalidPipelineError(msg)
        elif (builder := _NODE_BUILDERS.get(family)) is None:
            raise InvalidPipelineError(f"unknown node family: {family!r}")

        require_from_attrs(builder)(aliases)
        node = builder(**typing.cast("dict[str, Any]", aliases))  # noqa: TID251

    return node


def get_free_occurrence(name: str, taken: Iterable[str], start: int = 1) -> int:
    """
    Gets the first occurrence number from ``start`` whose ``<name>-<n>`` id is free.

    Args:
        name: The node name the id is based on.
        taken: The ids already in use.

    Keyword Args:
        start: The first occurrence number to try.

    Returns:
        The occurrence number of the first ``<name>-<n>`` not in ``taken``.

    Examples:
        >>> get_free_occurrence("fetch", ("fetch-1", "fetch-2"))
        3
        >>> get_free_occurrence("fetch", ["fetch-2"])
        1
        >>> get_free_occurrence("fetch", ["fetch-1"], start=3)
        3

    """
    _taken = frozenset(taken)
    return next(n for n in count(start) if f"{name}-{n}" not in _taken)


def _gen_nodes(*nodes: NodeLike) -> Iterator[NodeLike]:
    """Pairs list-authored nodes with explicit or generated ``<name>-<occurrence>``."""
    _taken = (n.id if isinstance(n, RikoNode) else n.get("id") for n in nodes)
    taken = set(gen_non_null(_taken, func=str))
    counts: dict[str, int] = defaultdict(int)

    for node in nodes:
        if isinstance(node, RikoNode):
            yield node
        else:
            if (node_id := node.get("id")) is None:
                name = require_str(node.get("name"), "node 'name'")
                counts[name] = get_free_occurrence(name, taken, counts[name] + 1)
                node_id = f"{name}-{counts[name]}"
                taken.add(node_id)

            yield {"id": str(node_id)} | {k: v for k, v in node.items() if k != "id"}


def _keyed_node(key: NodeId, raw_node: NodeLike) -> NodeLike:
    """Applies the authoritative mapping key and rejects a conflicting inner ``id``."""
    if isinstance(raw_node, RikoNode):
        inner: object = raw_node.id
        keyed: NodeLike = raw_node
    else:
        inner = raw_node.get("id")
        keyed = {**raw_node, "id": key}

    if inner is not None and str(inner) != str(key):
        raise InvalidPipelineError(f"node id {inner!r} conflicts with its key {key!r}")

    return keyed


def build_nodes(raw_nodes: NodesLike) -> RikoNodeCollection:
    """
    Builds canonical id-keyed nodes from list- or mapping-authored nodes.

    A listed node without an ``id`` gets ``<name>-<occurrence>``. A mapping key is the
    node's id.

    Args:
        raw_nodes: The authored nodes, listed or keyed by id.

    Returns:
        The built nodes keyed by id.

    Raises:
        InvalidPipelineError: If a node is malformed or two nodes share an id.

    Examples:
        >>> list(build_nodes([{"name": "fetch"}, {"name": "fetch"}]))
        ['fetch-1', 'fetch-2']

    """
    _nodes: Iterable[NodeLike]

    if is_mapping(raw_nodes):
        _nodes = starmap(_keyed_node, raw_nodes.items())
    else:
        _nodes = (
            node if isinstance(node, RikoNode) else require_mapping(node, "node")
            for node in require_listlike(raw_nodes, "nodes")
        )

    built = [_build_node(node) for node in _gen_nodes(*_nodes)]
    result = {node.id: node for node in built}

    if len(built) != len(result):
        raise InvalidPipelineError("duplicate node id")

    return result


def resolve_port(port: RawPort | None, default: RawPort) -> RawPort:
    """Resolves an authored endpoint port."""
    return resolve_str(port, default)


def _normalize_endpoint(default_port: PortDirection, raw: EndpointLike) -> Endpoint:
    """Normalizes an authored endpoint into a canonical node id and port reference."""
    if isinstance(raw, Endpoint):
        result = raw
    else:
        endpoint = require_raw_endpoint(require_mapping(raw, "endpoint"))
        node_id = require_str(endpoint.get("node_id"), "edge endpoint 'node_id'")
        raw_port = resolve_port(endpoint.get("port"), default_port)
        port = _normalize_port(raw_port, default_port)
        _validate_port(port)
        result = Endpoint(node_id, port)

    return result


def _resolve_edge_family(
    family: str | None, target: Endpoint, nodes: RikoNodeCollection | None
) -> bool:
    """Resolves whether an edge publishes."""
    if family is None:
        node = None if nodes is None else nodes.get(target.node_id)
        publish = isinstance(node, SubscribeNode)
    elif family in get_args(EdgeFamily.__value__):
        publish = family == "publish"
    else:
        raise InvalidPipelineError(f"unknown edge family: {family!r}")

    return publish


def normalize_edge(raw: EdgeLike, nodes: RikoNodeCollection | None = None) -> PortEdge:
    """
    Normalizes an authored edge into a stream or publish edge.

    An edge without a ``family`` publishes when its target is a subscribe node.

    Args:
        raw: The authored edge: ``source`` and ``target`` endpoints, and an optional
            ``family``.

    Keyword Args:
        nodes: The workflow nodes keyed by id, or ``None`` when there are none to check
            the target against.

    Returns:
        The ``StreamEdge`` or ``PublishEdge``.

    Raises:
        InvalidPipelineError: If the edge or an endpoint is malformed.

    Examples:
        >>> source, target = {"node_id": "a"}, {"node_id": "b"}
        >>> edge = normalize_edge({"source": source, "target": target})
        >>> edge.source
        Endpoint(node_id='a', port='out')
        >>> edge.target
        Endpoint(node_id='b', port='in')

    """
    if isinstance(raw, PortEdge):
        result = raw
    elif present := _REJECTED_EDGE_KEYS.intersection(raw):
        raise InvalidPipelineError(f"use 'source'/'target', not {sorted(present)}")
    else:
        edge = require_raw_edge(_resolve_aliases(raw, "edge"))
        source = _normalize_endpoint("out", edge["source"])
        target = _normalize_endpoint("in", edge["target"])
        publish = _resolve_edge_family(edge.get("family"), target, nodes)
        result = PublishEdge(source, target) if publish else StreamEdge(source, target)

    return result


def normalize_outputs(
    raw: OutputsLike | None, edges: PortEdges, *node_ids: NodeId
) -> Outputs:
    """
    Normalizes the workflow outputs (endpoints keyed by name).

    Omitted outputs default to the ``out`` port of the one node that feeds no other
    node. When several nodes feed no other node, they default to none.

    Args:
        raw: The authored outputs keyed by name, or ``None`` when omitted.
        edges: The normalized workflow edges.

    Keyword Args:
        node_ids: The workflow node ids.

    Returns:
        The output endpoints keyed by name.

    Raises:
        InvalidPipelineError: If the outputs, an output name, or an endpoint are
            malformed.

    Examples:
        >>> normalize_outputs(None, [], "fetch-1")
        {'default': Endpoint(node_id='fetch-1', port='out')}
        >>> normalize_outputs({"errors": {"node_id": "a", "port": "out:1"}}, [], "a")
        {'errors': Endpoint(node_id='a', port='out:1')}

    """
    if raw is None:
        pairs = ((e.source.node_id, e.target.node_id) for e in get_family_edges(edges))
        ends = leaves(edges_to_graph(pairs, *node_ids))
        result = {DEFAULT_OUTPUT: Endpoint(ends[0], OUT)} if len(ends) == 1 else {}
    else:
        outputs = require_mapping(raw, "outputs")
        normalize = partial(_normalize_endpoint, "out")
        result = {
            require_str(name, "output name"): normalize(output)
            for name, output in outputs.items()
        }

    return result


def normalize_input_schemas(raw: InputSchemasLike | None) -> InputSchemas:
    """
    Normalizes the inputs' schemas into full JSON Schemas.

    Args:
        raw: Each input's schema (a type name or JSON Schema) keyed by input name, or
            ``None``.

    Returns:
        Each input's JSON Schema keyed by input name.

    Raises:
        InvalidPipelineError: If ``raw`` is not a mapping, an input's name is not a
            ``str``, or an input's schema is neither a type name nor a mapping.

    Examples:
        >>> schemas = normalize_input_schemas({"limit": "integer"})
        >>> {k: dict(v) for k, v in schemas.items()}
        {'limit': {'type': 'integer'}}

    """
    schemas = {} if raw is None else require_mapping(raw, "input_schemas")
    return {
        require_str(name, "input name"): normalize_input_schema(schema)
        for name, schema in schemas.items()
    }


def _gen_raw[K, V: AttrsInstance, R](
    values: Mapping[K, V], raw: type[R]
) -> Iterator[tuple[K, R]]:
    def extra(value: V) -> dict[str, str]:
        if isinstance(value, (RikoNode, PortEdge)):
            result = {"family": value.family}
        else:
            result = {}

        return result

    for key, _value in values.items():
        yield key, raw(**serialize_attrs(_value, recurse=True), **extra(_value))


def build_raw_workflow(flow: Workflow) -> RawWorkflow:
    """
    Builds the shorthand mapping a built workflow normalizes from.

    Args:
        flow: The ``Workflow`` to convert.

    Returns:
        The ``RawWorkflow`` describing the same graph.

    Raises:
        InvalidPipelineError: If the workflow has a callable node.

    """
    flow.validate_document_nodes()
    edges = dict(zip(count(), flow.edges, strict=False))

    return RawWorkflow(
        {
            "nodes": dict(_gen_raw(flow.nodes, RawNode)),
            "edges": [v for _, v in _gen_raw(edges, RawEdge)],
            "outputs": dict(_gen_raw(flow.outputs, RawEndpoint)),
            "input_schemas": flow.input_schemas,
            "resources": flow.resources,
            "version": flow.version,
        }
    )


__all__ = [
    "build_nodes",
    "build_raw_workflow",
    "normalize_edge",
    "normalize_input_schemas",
    "normalize_outputs",
    "require_raw_workflow",
    "resolve_port",
]
