"""
Immutable mappings and the helpers that build them.

Holds ``FrozenDict``, the recursive ``freeze``/``json_freeze``/``thaw`` helpers,
``normalize_mapping``, ``instances_freezer``, the attrs converters that check
mappings and freeze them into ``FrozenDict``s, and the ``JSONValue``-based
``InputSchema`` aliases that ``riko.types`` exports.
"""

from __future__ import annotations

from collections.abc import Callable, Hashable, Iterable, Iterator, Mapping, Sequence
from enum import Enum
from typing import TYPE_CHECKING, Literal, Self, overload

import attrs
from typing_extensions import TypeForm, TypeIs

from riko.base._exceptions import InvalidPipelineError
from riko.base._funcutils import map_keys_and_values, map_values
from riko.base._guards import (
    is_dataclass_inst,
    is_known_sequence,
    is_mapping,
    require_mapping,
)
from riko.base._recordutils import serialize_dataclass
from riko.base._require_guards import require_finite, require_instances, require_str

if TYPE_CHECKING:
    from riko.definitions._nodes import RikoNode

    from ._pipedef import Embed
    from ._workflow import (
        Endpoint,
        NodeId,
        OutputName,
        PortEdge,
        ResourceName,
        WorkflowEdge,
    )
    from ._wrappers import Func
    from .modules import AnyConfRule

type FrozenJSON = (
    bool | int | float | str | tuple[FrozenJSON, ...] | FrozenJSONDict | None
)

type FrozenValue = Hashable | Embed

type JSONValue = (
    bool | int | float | str | Sequence[JSONValue] | Mapping[str, JSONValue] | None
)

type InputSchema = Mapping[str, JSONValue]
type RawInputSchema = str | Mapping[str, object]
type InputSchemaLike = InputSchema | RawInputSchema
type InputSchemas = Mapping[str, InputSchema]
type RawInputSchemas = Mapping[str, RawInputSchema]
type InputSchemasLike = InputSchemas | RawInputSchemas

type FrozenConf = FrozenDict[str, FrozenJSON]
type FrozenInputs = FrozenDict[str, FrozenJSON]
type FrozenInputSchema = FrozenDict[str, FrozenJSON]
type FrozenInputSchemas = FrozenDict[str, FrozenInputSchema]
type FrozenOutputs = FrozenDict[OutputName, Endpoint]
type FrozenNodes = FrozenDict[NodeId, RikoNode]
type FrozenPortEdges = tuple[PortEdge, ...]
type FrozenWorkflowEdges = tuple[WorkflowEdge, ...]
type FrozenResources = tuple[ResourceName, ...]
type FrozenParams = FrozenDict[str, FrozenJSON]
type FrozenPolicy = FrozenDict[str, FrozenJSON]
type FrozenWorkflowEdgeCollection = FrozenDict[NodeId, FrozenWorkflowEdges]
type FrozenSetMapping = FrozenDict[NodeId, frozenset[NodeId]]
type Freezer[FV] = Callable[[Mapping[str, object]], FrozenDict[str, FV]]
type MappingConverter[FV] = Callable[[Mapping[str, object]], FrozenDict[str, FV]]
type TypeConverter[T, FV] = Callable[[T], FrozenDict[str, FV]]

type OptionalMappingConverter[FV] = Callable[
    [Mapping[str, object] | None], FrozenDict[str, FV]
]

type OptionalTypeConverter[T, FV] = Callable[[T | None], FrozenDict[str, FV]]


def is_conf_rule(value: object) -> TypeIs[AnyConfRule]:
    return is_dataclass_inst(value) and type(value).__name__.endswith("ConfRule")


def _is_frozen(value: object, json_native: bool) -> bool:
    """Whether ``value`` is frozen."""
    if json_native:
        result = isinstance(value, FrozenJSONDict)
    else:
        result = isinstance(value, FrozenDict)

    return result


def _freeze_mapping[K](
    value: Mapping[K, object],
    json_native: bool,
    mapping_value_func: Func[object] | None,
    parents: frozenset[int],
) -> object:
    """Freezes a mapping."""
    if json_native:
        inner = parents | {id(value)}
        frozen = _json_freeze_items(value, mapping_value_func, inner)
        result: object = FrozenJSONDict._from_frozen(frozen)  # pyright: ignore[reportPrivateUsage]
    else:
        frozen = _freeze_items(value, mapping_value_func=mapping_value_func)
        result = FrozenDict.from_frozen(frozen)

    return result


@overload
def _freeze_value(
    value: object,
    json_native: Literal[True],
    *,
    value_func: Func[object] | None = ...,
    parents: frozenset[int] = ...,
) -> FrozenJSON: ...
@overload
def _freeze_value(
    value: object, json_native: bool = ..., *, parents: frozenset[int] = ...
) -> object: ...
@overload
def _freeze_value[T](
    value: T,
    json_native: bool = ...,
    *,
    value_func: Callable[[T], object] | None = ...,
    parents: frozenset[int] = ...,
) -> object: ...
@overload
def _freeze_value[T](
    value: T,
    *,
    value_func: Callable[[T], object] | None = ...,
    mapping_value_func: Func[object] | None = ...,
) -> object: ...
@overload
def _freeze_value[K, V](
    value: Mapping[K, V],
    json_native: bool = ...,
    *,
    mapping_value_func: Callable[[V], object] | None = ...,
) -> object: ...
def _freeze_value(  # noqa: C901
    value: object,
    json_native: bool = False,
    *,
    value_func: Func[object] | None = None,
    mapping_value_func: Func[object] | None = None,
    parents: frozenset[int] = frozenset(),
) -> object:
    """
    Freezes built-in containers recursively and optionally allows only JSON.

    When only JSON is allowed, rejects containers that hold themselves.

    """
    is_named_tuple = isinstance(value, tuple) and hasattr(value, "_fields")

    if value_func is not None:
        value = value_func(value)

    if isinstance(value, float):
        result = require_finite(value, "a JSON-native float") if json_native else value
    elif (
        value is None or isinstance(value, (str, int)) or _is_frozen(value, json_native)
    ):
        result = value.value if json_native and isinstance(value, Enum) else value
    elif json_native and id(value) in parents:
        msg = f"{type(value).__name__} contains itself, so it is not JSON-native"
        raise InvalidPipelineError(msg)
    elif is_mapping(value):
        result = _freeze_mapping(value, json_native, mapping_value_func, parents)
    elif is_named_tuple and not json_native:
        result = value
    elif is_known_sequence(value):
        inner = parents | {id(value)} if json_native else parents
        result = tuple(
            _freeze_value(item, json_native, parents=inner) for item in value
        )
    elif json_native and is_conf_rule(value):
        data = serialize_dataclass(value, compact=False)
        frozen = _json_freeze_items(data, mapping_value_func)
        result = FrozenJSONDict._from_frozen(frozen)  # pyright: ignore[reportPrivateUsage]
    elif json_native:
        raise InvalidPipelineError(f"{type(value).__name__} is not JSON-native")
    elif isinstance(value, set):
        result = frozenset(value)
    else:
        result = value

    return result


def _freeze_items[K, V](
    data: Mapping[K, V] | Iterable[tuple[K, V]],
    mapping_value_func: Callable[[V], object] | None = None,
) -> dict[K, object]:
    """Freezes each value of a mapping or key/value pairs into a new dict."""
    item = data if is_mapping(data) else dict(data)

    def freeze_item(value: V) -> object:
        return _freeze_value(value, value_func=mapping_value_func)

    return map_values(freeze_item, item)


def _json_freeze_items[K](
    data: Mapping[K, object] | Iterable[tuple[K, object]],
    mapping_value_func: Func[object] | None = None,
    parents: frozenset[int] = frozenset(),
) -> dict[str, FrozenJSON]:
    """Freezes each key and value into a new JSON-native dict."""
    item = data if is_mapping(data) else dict(data)

    def freeze_key(key: K) -> str:
        value = key.value if isinstance(key, Enum) else key
        return require_str(value, what="mapping key")

    def freeze_item(value: object) -> FrozenJSON:
        args = (value, True)
        return _freeze_value(*args, value_func=mapping_value_func, parents=parents)

    return map_keys_and_values(freeze_key, freeze_item, item)


# types.MappingProxyType (as of Python 3.14) is the only built-in read-only mapping,
# and it views its source without copying it, freezing container values, or hashing.
# Replace with the built-in frozendict once the floor reaches Python 3.15. Keep
# `from_frozen` for value freezing.
@attrs.define(frozen=True, slots=True, eq=False, repr=False, init=False)
class FrozenDict[K, V](Mapping[K, V]):
    """
    A read-only mapping whose built-in container values are frozen too.

    It copies its source, a mapping or key/value pairs, and freezes the values as
    ``freeze`` does. It compares equal to any mapping with the same items, hashes when
    its values do, and merges with ``|`` into a new ``FrozenDict``.

    Examples:
        >>> frozen = FrozenDict({"a": [1, {"b": 2}]})
        >>> frozen["a"]
        (1, FrozenDict({'b': 2}))
        >>> frozen == {"a": (1, {"b": 2})}
        True

    """

    _data: Mapping[K, V]

    def __init__(self, data: Mapping[K, V] | Iterable[tuple[K, V]] = (), /) -> None:
        frozen = data._data if isinstance(data, FrozenDict) else _freeze_items(data)
        object.__setattr__(self, "_data", dict(frozen))

    def __getitem__(self, key: K) -> V:
        return self._data[key]

    def __iter__(self) -> Iterator[K]:
        return iter(self._data)

    def __len__(self) -> int:
        return len(self._data)

    def __repr__(self) -> str:
        return f"FrozenDict({dict(self._data)!r})"

    def __hash__(self) -> int:
        return hash(frozenset(self._data.items()))

    def __or__(self, other: Mapping[K, V] | object) -> FrozenDict[K, V]:
        merged = FrozenDict({**self._data, **other}) if is_mapping(other) else None
        return NotImplemented if merged is None else merged

    def __ror__(self, other: Mapping[K, V] | object) -> FrozenDict[K, V]:
        merged = FrozenDict({**other, **self._data}) if is_mapping(other) else None
        return NotImplemented if merged is None else merged

    @staticmethod
    def from_frozen[FK, FV: FrozenValue](data: Mapping[FK, FV]) -> FrozenDict[FK, FV]:
        """Wraps ``data`` whose values the caller has already frozen."""
        frozen: FrozenDict[FK, FV] = object.__new__(FrozenDict)
        object.__setattr__(frozen, "_data", dict(data))  # noqa: PLC2801
        return frozen


class FrozenJSONDict(FrozenDict[str, FrozenJSON]):
    """
    A ``FrozenDict`` whose values are all JSON-native.

    It copies its source, a mapping or key/value pairs, and freezes the values as
    ``json_freeze`` does, which hands one back untouched. It compares equal to any
    mapping with the same items, hashes when its values do, and merges with ``|`` into
    a new ``FrozenDict``.

    Examples:
        >>> frozen = FrozenJSONDict({"a": [1, {"b": 2}]})
        >>> frozen["a"]
        (1, FrozenDict({'b': 2}))
        >>> frozen == FrozenDict({"a": (1, {"b": 2})})
        True

    """

    __slots__ = ()

    def __init__[K](
        self, data: Mapping[K, object] | Iterable[tuple[K, object]] = (), /
    ) -> None:
        if isinstance(data, FrozenJSONDict):
            frozen = data._data
        else:
            frozen = _json_freeze_items(data)

        object.__setattr__(self, "_data", dict(frozen))

    @classmethod
    def _from_frozen(cls, data: Mapping[str, FrozenJSON]) -> Self:
        """Wraps ``data`` whose values the caller has already JSON-frozen."""
        frozen = object.__new__(cls)
        object.__setattr__(frozen, "_data", dict(data))  # noqa: PLC2801
        return frozen


EMPTY_INPUT_SCHEMAS: FrozenInputSchemas = FrozenDict()


@overload
def freeze(value: None) -> None: ...
@overload
def freeze[K, J, V](
    value: Mapping[K, Mapping[J, V]],
) -> FrozenDict[K, FrozenDict[J, V]]: ...
@overload
def freeze[K, V](value: Mapping[K, list[V]]) -> FrozenDict[K, tuple[V, ...]]: ...
@overload
def freeze[K, V](value: Mapping[K, set[V]]) -> FrozenDict[K, frozenset[V]]: ...
@overload
def freeze[K, V, R](
    value: Mapping[K, V], *, mapping_value_func: Callable[[V], R]
) -> FrozenDict[K, R]: ...
@overload
def freeze[K, V](value: Mapping[K, V]) -> FrozenDict[K, V]: ...
@overload
def freeze[K, V](
    value: list[dict[K, V]] | tuple[Mapping[K, V], ...],
) -> tuple[FrozenDict[K, V], ...]: ...
@overload
def freeze[T](value: list[list[T]]) -> tuple[tuple[T, ...], ...]: ...
@overload
def freeze[T](value: list[T] | tuple[T, ...]) -> tuple[T, ...]: ...
@overload
def freeze[T](value: set[T] | frozenset[T]) -> frozenset[T]: ...
@overload
def freeze[T](value: T) -> T: ...
def freeze(value: object, *, mapping_value_func: Func[object] | None = None) -> object:
    """
    Freezes the built-in containers in a value, recursively.

    Mappings become ``FrozenDict``s, lists and tuples become tuples, and sets become
    frozensets. Keeps ``FrozenDict``s, named tuples, and other objects such as a caller
    supplied client as is.

    Args:
        value: The value to freeze.

    Keyword Args:
        mapping_value_func: A function applied to each top-level mapping value before
            it is frozen.

    Returns:
        The value with every built-in container frozen.

    Examples:
        >>> from collections import namedtuple
        >>>
        >>> frozen = freeze({"a": [1, {"b": {2}}], "c": object})
        >>> frozen["a"]
        (1, FrozenDict({'b': frozenset({2})}))
        >>> frozen["c"]
        <class 'object'>
        >>> Point = namedtuple("Point", "x y")
        >>> freeze(Point(1, [2]))
        Point(x=1, y=[2])

    """
    return _freeze_value(value, mapping_value_func=mapping_value_func)


@overload
def json_freeze(value: None) -> None: ...
@overload
def json_freeze(value: Mapping[str, object]) -> FrozenJSONDict: ...
@overload
def json_freeze(value: Mapping[object, object]) -> FrozenJSONDict: ...
@overload
def json_freeze(value: object) -> FrozenJSON: ...
def json_freeze(value: object) -> FrozenJSON:
    """
    Freezes a value into an immutable JSON-native tree.

    Mappings become string-keyed ``FrozenDict``s and lists and tuples become tuples,
    recursively. A value with no JSON form (a set, ``Decimal``, date, bytes,
    non-finite float, non-string key, or any other object) is rejected, so a
    workflow never carries a value that cannot round-trip through JSON.

    Args:
        value: The value to freeze.

    Returns:
        The frozen JSON-native value.

    Raises:
        InvalidPipelineError: When the value is not JSON-native.

    Examples:
        >>> json_freeze({"a": [1, {"b": 2}]})["a"]
        (1, FrozenDict({'b': 2}))
        >>> json_freeze({"a": {1, 2}})
        Traceback (most recent call last):
        ...
        riko.exceptions.InvalidPipelineError: ...d pipeline: set is not JSON-native

    """
    return _freeze_value(value, True)


@overload
def thaw[K, V](value: Mapping[K, V]) -> dict[K, V]: ...
@overload
def thaw(value: object) -> object: ...
def thaw(value: object) -> object:
    """
    Copies a value's containers into plain mutable ones, recursively.

    Undoes ``freeze``: mappings become dicts, tuples become lists, and frozensets become
    sets. Named tuples and any other objects are kept as is.

    Args:
        value: The value to convert.

    Returns:
        A mutable copy of the value.

    Examples:
        >>> from types import MappingProxyType
        >>>
        >>> thaw(freeze({"a": [1, {"b": 2}]}))
        {'a': [1, {'b': 2}]}
        >>> thaw(MappingProxyType({"a": MappingProxyType({"b": 2})}))
        {'a': {'b': 2}}
        >>> thaw(frozenset({1}))
        {1}

    """
    if is_mapping(value):
        result = map_values(thaw, value)
    elif type(value) is tuple:
        result = [thaw(item) for item in value]
    elif type(value) is frozenset:
        result = set(value)
    else:
        result = value

    return result


def instances_freezer[T](
    cls: type[T], what: str, *, error: type[Exception] = InvalidPipelineError
) -> Freezer[T]:
    """
    Builds a freezer that requires every value of a mapping to be a ``cls`` instance.

    Pass it to ``mapping_converter`` or ``optional_mapping_converter`` for a field
    whose values must all share one type.

    Args:
        cls: The class every value must be an instance of.
        what: The name used in error messages.

    Keyword Args:
        error: The exception raised for a value that isn't a ``cls``.

    Returns:
        A freezer that returns the checked mapping as a ``FrozenDict``.

    Examples:
        >>> freezer = instances_freezer(int, "count")
        >>> freezer({"a": 1})
        FrozenDict({'a': 1})
        >>> freezer({"b": "x"})
        Traceback (most recent call last):
        ...
        riko.exceptions.InvalidPipelineError: ...'b' must be of type int, not str

    """

    def freezer(value: Mapping[str, object]) -> FrozenDict[str, T]:
        return FrozenDict(require_instances(cls, value, what, error=error))

    return freezer


@overload
def mapping_converter[FV](
    freezer: Freezer[FV], *, what: str = ..., error: type[Exception] = ...
) -> MappingConverter[FV]: ...
@overload
def mapping_converter[FV, T](
    freezer: Callable[[T], FrozenDict[str, FV]],
    accepted: TypeForm[T],
    /,
    *,
    what: str = ...,
    error: type[Exception] = ...,
) -> TypeConverter[T, FV]: ...
def mapping_converter[FV](
    freezer: Func[FrozenDict[str, FV]],
    *_: object,
    what: str = "value",
    error: type[Exception] = InvalidPipelineError,
) -> Func[FrozenDict[str, FV]]:
    """
    Builds an attrs converter that freezes a required mapping and rejects anything else.

    Pass it as a field's only ``converter`` to retain the ``accepted`` type signature
    (pyright can't infer the type signature when using a list as an attrs converter).

    Args:
        freezer: Freezes the checked mapping, e.g. ``json_freeze``.
        accepted: The type the converter accepts, e.g. ``Conf``.

    Keyword Args:
        what: The name used in the error message.
        error: The exception raised for a value that isn't a mapping.

    Returns:
        A one-argument converter that returns a ``FrozenDict``.

    Examples:
        >>> converter = mapping_converter(json_freeze, what="inputs")
        >>> converter({"ids": [1]})
        FrozenDict({'ids': (1,)})
        >>> converter("abc")
        Traceback (most recent call last):
            ...
        riko.exceptions.InvalidPipelineError: ...inputs must be a mapping, not str

    """

    def converter(value: object) -> FrozenDict[str, FV]:
        return freezer(require_mapping(value, what, error=error))

    return converter


def normalize_mapping[T](item: Mapping[str, T] | None) -> dict[str, T]:
    """
    Normalizes an optional mapping to a new ``dict`` (empty for ``None``).

    Args:
        item: The mapping to copy, or ``None``.

    Returns:
        A new ``dict`` with ``item``'s entries.

    Examples:
        >>> normalize_mapping({"a": 1}), normalize_mapping(None)
        ({'a': 1}, {})

    """
    return {} if item is None else dict(item)


@overload
def optional_mapping_converter[FV](
    freezer: Freezer[FV],
    *,
    default: Mapping[str, object] | None = ...,
    what: str = ...,
    error: type[Exception] = ...,
) -> OptionalMappingConverter[FV]: ...
@overload
def optional_mapping_converter[FV, T](
    freezer: Freezer[FV],
    accepted: TypeForm[T],
    /,
    *,
    default: Mapping[str, object] | None = ...,
    what: str = ...,
    error: type[Exception] = ...,
) -> OptionalTypeConverter[T, FV]: ...
def optional_mapping_converter[FV](
    freezer: Freezer[FV],
    *_: object,
    default: Mapping[str, object] | None = None,
    what: str = "value",
    error: type[Exception] = InvalidPipelineError,
) -> Func[FrozenDict[str, FV]]:
    """
    Builds an attrs converter to freeze mappings or ``None`` and reject anything else.

    Like ``mapping_converter``, pass it as a field's only ``converter`` to retain the
    ``accepted`` type signature (pyright can't infer the type signature when using a
    list as an attrs converter).

    Args:
        freezer: Freezes the checked mapping, e.g. ``json_freeze``.

    Keyword Args:
        default: The mapping to freeze for ``None`` (default: an empty mapping).
        what: The name used in the error message (default: "value").
        error: The exception raised for a value that isn't a mapping or ``None``.

    Returns:
        A one-argument converter that returns a ``FrozenDict``.

    Examples:
        >>> converter = optional_mapping_converter(json_freeze)
        >>> converter(None)
        FrozenDict({})
        >>> converter = optional_mapping_converter(json_freeze, default={"a": 1})
        >>> converter(None)
        FrozenDict({'a': 1})
        >>> converter({"b": 2})
        FrozenDict({'b': 2})

    """
    item: Mapping[str, object] = normalize_mapping(default)

    def converter(value: object) -> FrozenDict[str, FV]:
        mapped = item if value is None else require_mapping(value, what, error=error)
        return freezer(mapped)

    return converter
