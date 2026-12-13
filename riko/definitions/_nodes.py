# vim: sw=4:ts=4:expandtab
"""
The closed node and edge families a ``Workflow`` graph is built from.

Seven node families (``ModuleNode``/``CallableNode``/``ReadNode``/``WriteNode``/
``CacheNode``/``ActionNode``/``SubscribeNode``) share the identity, resource bindings,
and label of ``Node``. Two edge families (``StreamEdge``/``PublishEdge``) connect their
ports.

Nodes carry declarative intent, never execution state, and no node runs here.
``WriteNode`` and ``ActionNode`` carry a ``backend`` and serialization ``fmt`` rather
than a live resource or write session.

Examples:
    Basic usage::

        >>> from riko.ext import ModuleNode
        >>>
        >>> node = ModuleNode(id="fetch-1", name="fetch", conf={"url": "feed.xml"})
        >>> node.family, node.name, dict(node.conf)
        ('module', 'fetch', {'url': 'feed.xml'})

"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from functools import partial
from inspect import Parameter, signature
from itertools import chain, filterfalse, islice
from keyword import iskeyword
from typing import TYPE_CHECKING, ClassVar, Self

from attrs import define, field
from attrs.validators import is_callable

from riko.base._canonical import canonical_key
from riko.base._exceptions import InvalidPipelineError, build_type_message
from riko.base._funcutils import resolve_str
from riko.base._guards import is_mapping, require_mapping
from riko.base._iterutils import gen_non_null
from riko.base._require_guards import (
    def_from_require,
    def_from_typed_dict,
    narrow_def_from_require,
    normalize_strs,
    require_nonblank_str,
    require_str,
    validator_from_require,
)
from riko.base._sentinels import MISSING, MissingType
from riko.base._typing import require_enum, resolve_enum
from riko.types._enums import Backends, Formats, IdentityMode
from riko.types._frozendict import (
    FrozenConf,
    FrozenDict,
    FrozenJSON,
    FrozenJSONDict,
    FrozenParams,
    FrozenPolicy,
    json_freeze,
    optional_mapping_converter,
)
from riko.types._options import CallOptions
from riko.types._pipedef import Embed
from riko.types._scalars import is_non_null_hashable
from riko.types._workflow import NodeId, PortEdge, ResourceName
from riko.types.modules import (
    ConfValues,
    MaybeFrozenConf,
    has_conf_case_variants,
    normalize_conf_case,
)

from ._inputs import gen_input_references
from ._resource_definition import ResourcesLike
from ._write import WriteMode

if TYPE_CHECKING:
    from riko.types._pipedef import EmbedLike
    from riko.types._scalars import NonNullHashable
    from riko.types._workflow import EdgeFamily, NodeFamily
    from riko.types._wrappers import Func

    from ._workflow_definition import PortEdges
    from ._write import PreparedWrite

type ConfInput = MaybeFrozenConf | Mapping[str, ConfValues]
type CallableVersion = NonNullHashable | MissingType
type FrozenKwargs = FrozenDict[str, FrozenJSON]
type RunnableNode = ModuleNode | CallableNode[object]

_FROZEN_PARAMS: FrozenDict[str, FrozenJSON] = FrozenDict()
_FROZEN_POLICY: FrozenDict[str, FrozenJSON] = FrozenDict()
_RESERVED_KWARGS = frozenset({"item", "context", "resources", "version", "identity"})
NO_OPTIONS = CallOptions()
EMPTY_BINDINGS: FrozenDict[str, ResourceName] = FrozenDict()
FROZEN_CONF: FrozenConf = FrozenDict()

_normalize_backend = partial(require_enum, Backends)
_normalize_format = def_from_require(require_enum, Formats)
_normalize_mode = partial(resolve_enum, WriteMode, default=WriteMode.REPLACE)
_normalize_identity = def_from_require(
    require_enum, IdentityMode, what="CallableNode 'identity'"
)


def _gen_named(*pairs: tuple[object, ...]) -> Iterator[tuple[str, str]]:
    for alias, name in pairs:
        if isinstance(alias, str) and isinstance(name, str) and alias and name:
            yield (alias, name)


def require_binding(
    value: object,
    what: str | None = "value",
    *,
    error: type[Exception] = InvalidPipelineError,
    **_,
) -> FrozenDict[str, ResourceName]:
    """
    Narrows ``value`` to a resource binding (map of local alias to Context name).

    A bare name, or each name of an iterable, is bound to itself.

    Args:
        value: A name, an iterable of names, or a mapping of alias to name.

    Keyword Args:
        what: The name used in error messages.
        error: The exception raised for a malformed binding.

    Returns:
        The binding as a ``FrozenDict`` that maps local alias to Context name.

    Raises:
        error: If ``value`` has the wrong shape, an alias or name isn't a non-empty
            string, or an alias repeats.

    Examples:
        >>> require_binding(["db", "cache"])
        FrozenDict({'db': 'db', 'cache': 'cache'})
        >>> require_binding({"db": "primary_db"})
        FrozenDict({'db': 'primary_db'})

    """
    if isinstance(value, str):
        pairs = [(value, value)]
    elif is_mapping(value):
        pairs = value.items()
    elif isinstance(value, Iterable):
        pairs = [(name, name) for name in value]
    else:
        raise error(f"{what} must be a str, mapping, or iterable of strs")

    named = list(_gen_named(*pairs))

    if len(named) < len(pairs):
        raise error(f"{what} must bind non-empty strings, got {value!r}")
    elif len(dict(named)) < len(named):
        raise error(f"{what} must not repeat an alias, got {value!r}")

    return FrozenDict(named)


def gen_positional_names(func: Func[object] | None, count: int = 1) -> Iterator[str]:
    """Generates the parameter names ``func`` fills by position."""
    try:
        params = iter(() if func is None else signature(func).parameters.values())
    except (TypeError, ValueError):
        params = iter(())

    positional = Parameter.POSITIONAL_OR_KEYWORD

    for param in islice(params, count):
        if param.kind is positional:
            yield param.name


def _freeze_conf(value: Mapping[str, object]) -> FrozenJSONDict:
    """Freezes a conf and keeps only the last key per lowercased spelling."""
    frozen = json_freeze(value)

    if has_conf_case_variants(frozen):
        frozen = json_freeze(require_mapping(normalize_conf_case(frozen)))

    return frozen


optional_str = narrow_def_from_require(require_str)
keys_converter = partial(normalize_strs, what="WriteNode 'keys'")
json_converter = partial(optional_mapping_converter, json_freeze)
binding_converter = narrow_def_from_require(
    require_binding, EMPTY_BINDINGS, "node 'resources'", accepted=ResourcesLike
)
conf_converter = partial(optional_mapping_converter, _freeze_conf, ConfInput)
_options_converter = partial(CallOptions.from_raw, what="ModuleNode 'options'")
_module_conf_converter = conf_converter(what="ModuleNode 'conf'")
_is_alias = lambda name: name.isidentifier() and not iskeyword(name)
_kw_converter = json_converter(what="CallableNode 'kwargs'")


def _normalize_embed_conf(value: EmbedLike, what: str | None = None, **_) -> EmbedLike:
    """Fills an omitted embed ``conf`` with an empty configuration."""
    return value if "conf" in value else {**value, "conf": {}}


def _require_version(value: object, what: str | None = "value", **_) -> CallableVersion:
    """Requires a declared callable version: ``MISSING`` or a ``NonNullHashable``."""
    if value is None:
        raise TypeError(f"{what} must not be None")
    elif not (isinstance(value, MissingType) or is_non_null_hashable(value)):
        expected = "a hashable scalar or a tuple of them"
        raise TypeError(build_type_message(what, expected, value))

    return value


_is_version = validator_from_require(_require_version)


def require_embed_fields(value: Embed, what: str = "embed") -> Embed:
    """Requires an Embed's keys to be well-formed."""
    require_str(value["name"], f"{what} 'name'")
    require_mapping(value["conf"], f"{what} 'conf'")
    optional_str(value.get("id"))
    return value


@define(frozen=True, slots=True, kw_only=True)
class RikoNode:
    """
    The identity, resource bindings, and label every node family carries.

    Attributes:
        id: The workflow-unique node identifier.
        name: The registered implementation the node runs.
        resources: Each resource alias the node uses, bound to a Context resource name.
        label: Optional human-readable node identifier.

    """

    family: ClassVar[NodeFamily]
    id: NodeId = field(validator=validator_from_require(require_nonblank_str))
    name: str = field(validator=validator_from_require(require_nonblank_str))
    resources: FrozenDict[str, ResourceName] = field(
        default=EMPTY_BINDINGS, converter=binding_converter
    )
    label: str | None = field(default=None, converter=optional_str)

    @property
    def referenced_resources(self) -> set[ResourceName]:
        """Collects the Context resource names this node binds."""
        return set(self.resources.values())

    @property
    def referenced_inputs(self) -> set[str]:
        """Collects the workflow input names this node's configuration refers to."""
        return set()


@define(frozen=True, slots=True, kw_only=True)
class ModuleNode(RikoNode):
    """
    A module node: any module, including split/branch/route/union/join/loop.

    Attributes:
        conf: the configuration the node's own module parses.

        options: the call options forwarded to the module callable itself, such as
            ``emit``, ``assign``, ``field``, and ``count``.

        embed: the module a ``loop`` runs once per item, with its own configuration. The
            plan resolves it and the run hands it to ``loop``.

    """

    family: ClassVar[NodeFamily] = "module"
    conf: FrozenConf = field(
        default=FROZEN_CONF, converter=_module_conf_converter, eq=canonical_key
    )
    options: CallOptions = field(default=NO_OPTIONS, converter=_options_converter)
    embed: Embed | None = field(
        default=None,
        converter=[
            def_from_require(require_mapping, what="ModuleNode 'embed'"),
            def_from_require(_normalize_embed_conf),
            def_from_typed_dict(Embed, what="ModuleNode 'embed'"),
            json_freeze,
        ],
        validator=validator_from_require(require_embed_fields, optional=True),
        eq=canonical_key,
    )

    @property
    def referenced_inputs(self) -> set[str]:
        """Collects the workflow input names the conf and the embed conf refer to."""
        embed_conf = None if self.embed is None else self.embed["conf"]
        confs = gen_non_null((self.conf, embed_conf))
        return set(chain.from_iterable(map(gen_input_references, confs)))


@define(frozen=True, slots=True, kw_only=True)
class CallableNode[T](RikoNode):
    """
    A callable node: applies a Python callable to each item it receives.

    The callable is called once per item with that item, then the keyword arguments,
    then each bound resource as a keyword named after its alias. It is compared by
    identity, and has no ``WorkflowDocument`` representation.

    Attributes:
        fn: The callable to apply to each item.

        version: ``fn``'s durable behavior identity (``MISSING`` if not declared).
        identity: How each result's identity relates to its input item, if declared.
        kwargs: The JSON-native keywords passed to ``fn`` with each item.

    Raises:
        InvalidPipelineError: If any of these hold:

            - A resource alias is not a Python identifier.
            - A keyword argument shares a name with a resource alias, ``fn``'s item
              parameter, or a reserved name (``item``, ``context``, ``resources``,
              ``version``, ``identity``).
            - ``kwargs`` is not JSON-native.
            - ``identity`` is not an ``IdentityMode``.

        TypeError: If ``fn`` is not callable or ``version`` is ``None`` or unhashable.

    Examples:
        >>> node = CallableNode(id="len-1", name="len", fn=len, resources="db")
        >>> node.family, dict(node.resources)
        ('callable', {'db': 'db'})
        >>> CallableNode(id="a", name="a", fn=len, resources="db", kwargs={"db": 1})
        Traceback (most recent call last):
            ...
        riko.exceptions.InvalidPipelineError: ...share names with resource...

    """

    family: ClassVar[NodeFamily] = "callable"
    fn: Func[T] = field(eq=id, validator=is_callable())
    version: CallableVersion = field(
        default=MISSING, validator=_is_version, eq=canonical_key
    )
    identity: IdentityMode | None = field(default=None, converter=_normalize_identity)
    kwargs: FrozenKwargs = field(
        default=_FROZEN_PARAMS, converter=_kw_converter, eq=canonical_key
    )

    def __attrs_post_init__(self) -> None:
        params, kwargs = gen_positional_names(self.fn), self.kwargs

        if invalid := sorted(filterfalse(_is_alias, self.resources)):
            msg = f"CallableNode resource aliases must be Python identifiers: {invalid}"
            raise InvalidPipelineError(msg)
        elif shared := sorted(set(self.resources).intersection(self.kwargs)):
            msg = "CallableNode keyword arguments share names with resource aliases: "
            msg += f"{shared}"
            raise InvalidPipelineError(msg)
        elif reserved := sorted(_RESERVED_KWARGS.union(params).intersection(kwargs)):
            msg = f"CallableNode keyword arguments use reserved names: {reserved}"
            raise InvalidPipelineError(msg)

    @property
    def referenced_inputs(self) -> set[str]:
        """Collects the workflow input names the keyword arguments refer to."""
        return set(gen_input_references(self.kwargs))


@define(frozen=True, slots=True, kw_only=True)
class ReadNode(RikoNode):
    """A node that acquires records from a backend, interpreting them via a format."""

    family: ClassVar[NodeFamily] = "read"
    backend: Backends = field(converter=_normalize_backend)
    fmt: Formats | None = field(default=None, converter=_normalize_format)


@define(frozen=True, slots=True, kw_only=True)
class WriteNode(RikoNode):
    """A node that writes an item stream to a backend destination with a format."""

    family: ClassVar[NodeFamily] = "write"
    backend: Backends = field(converter=_normalize_backend)
    dest: str | None = field(default=None, converter=optional_str)
    fmt: Formats | None = field(default=None, converter=_normalize_format)
    mode: WriteMode = field(default=WriteMode.REPLACE, converter=_normalize_mode)
    keys: tuple[str, ...] = field(default=(), converter=keys_converter)

    @classmethod
    def from_prepared(cls, prepared: PreparedWrite, *, id: NodeId) -> Self:
        """
        Builds a write node that records a validated write's destination and intent.

        A target without a ``dest`` leaves the node's ``dest`` unset.

        Args:
            prepared: The validated write to record.

        Keyword Args:
            id: Id of the new write node.

        Returns:
            A ``write`` node with ``prepared``'s backend, destination, format, mode, and
            keys.

        Examples:
            >>> from riko.definitions._targets import build_write
            >>>
            >>> prepared = build_write("out.jsonl", "append")
            >>> node = WriteNode.from_prepared(prepared, id="write-1")
            >>> node.dest, node.fmt, node.mode
            ('out.jsonl', <Formats.JSONL: 'jsonl'>, <WriteMode.APPEND: 'append'>)
            >>> rebuilt = build_write(node.dest, node.mode, fmt=node.fmt)
            >>> rebuilt.operation == prepared.operation
            True

        """
        location: object = getattr(prepared.target, "dest", None)

        return cls(
            id=id,
            name="write",
            backend=prepared.target.backend,
            dest=resolve_str(location, None),
            fmt=prepared.fmt,
            mode=prepared.operation.mode,
            keys=prepared.operation.keys,
        )


@define(frozen=True, slots=True, kw_only=True)
class ActionNode(RikoNode):
    """A node that runs a backend command that is not a data write."""

    family: ClassVar[NodeFamily] = "action"
    backend: Backends = field(converter=_normalize_backend)
    params: FrozenParams = field(
        default=_FROZEN_PARAMS,
        converter=json_converter(what="ActionNode 'params'"),
        eq=canonical_key,
    )


@define(frozen=True, slots=True, kw_only=True)
class CacheNode(RikoNode):
    """A node carrying cache identity and policy, never cache contents."""

    family: ClassVar[NodeFamily] = "cache"
    policy: FrozenPolicy = field(
        default=_FROZEN_POLICY,
        converter=json_converter(what="CacheNode 'policy'"),
        eq=canonical_key,
    )


@define(frozen=True, slots=True, kw_only=True)
class SubscribeNode(RikoNode):
    """A node that sets subscription policy for a published stream."""

    family: ClassVar[NodeFamily] = "subscribe"
    policy: FrozenPolicy = field(
        default=_FROZEN_POLICY,
        converter=json_converter(what="SubscribeNode 'policy'"),
        eq=canonical_key,
    )


@define(frozen=True, slots=True)
class StreamEdge(PortEdge):
    """A stream edge delivering items from a source port to a target port."""

    family: ClassVar[EdgeFamily] = "stream"


@define(frozen=True, slots=True)
class PublishEdge(PortEdge):
    """A publish edge delivering a producer's output stream to a subscribe node."""

    family: ClassVar[EdgeFamily] = "publish"


def get_family_edges(edges: PortEdges, family: EdgeFamily = "stream") -> list[PortEdge]:
    """
    Selects the edges of one family, in listing order.

    Args:
        edges: The edges to select from.

    Keyword Args:
        family: The edge family to keep.

    Returns:
        The ``family`` edges among ``edges``.

    Examples:
        >>> from riko import Endpoint
        >>>
        >>> end = Endpoint("a", "out")
        >>> edges = [StreamEdge(end, end), PublishEdge(end, end)]
        >>> [edge.family for edge in get_family_edges(edges, "publish")]
        ['publish']

    """
    return [edge for edge in edges if edge.family == family]


def require_runnable_node(value: RikoNode) -> RunnableNode:
    if not isinstance(value, (ModuleNode, CallableNode)):
        msg = f"{value.family} node execution is not yet supported"
        raise InvalidPipelineError(msg)

    return value


__all__ = [
    "ActionNode",
    "CacheNode",
    "CallableNode",
    "ModuleNode",
    "PublishEdge",
    "ReadNode",
    "RikoNode",
    "StreamEdge",
    "SubscribeNode",
    "WriteNode",
]
