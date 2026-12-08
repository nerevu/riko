"""
Configuration parsing and per-item resolution helpers.

Examples:
    >>> from riko.parsing.config import normalize_conf, resolve_conf
    >>>
    >>> resolve_conf(conf=normalize_conf({"type": "text", "value": "hello"}))
    'hello'

Attributes:
    NormalizedConf: Configuration as ``normalize_conf`` builds it. The only form
        ``resolve_conf`` and ``conf_is_dynamic`` take.

    SKIP_SWITCH: Text predicates used by ``get_skip`` configuration rules.

"""

from __future__ import annotations

import re
import typing
from collections.abc import Callable, Iterator, Mapping, Sequence
from time import struct_time
from typing import TYPE_CHECKING, NewType

from riko.base._dotdict import DotDict
from riko.base._exceptions import InvalidPipelineError
from riko.base._funcutils import map_values
from riko.base._guards import is_dataclass_inst, is_mapping
from riko.base._iterutils import gen_nested_mappings
from riko.base._logging import get_logger
from riko.base._recordutils import serialize_dataclass
from riko.base._require_guards import require_instance
from riko.base._strutils import replacer
from riko.coercion._sequences import listize
from riko.coercion.cast import cast_value, resolve_cast_type
from riko.types._enums import CastType
from riko.types.modules import TERMINAL_KEY, is_terminal_ref, is_type_value

if TYPE_CHECKING:
    from logging import Logger

    from riko.types._options import SkipIf
    from riko.types._streams import Item, ItemOrValue, ItemValue
    from riko.types.modules import AnyModuleConf, ConfArg

logger: Logger = get_logger(__name__)

NormalizedConf = NewType("NormalizedConf", Mapping[str, object])

SKIP_SWITCH: dict[str, Callable[[str, str], bool]] = {
    "contains": lambda text, value: text.lower() in value.lower(),
    "intersection": lambda text, value: bool(set(text).intersection(value)),
    "search": lambda text, value: re.search(text, value, re.IGNORECASE) is not None,
}


def _get_subkey(conf: Mapping[str, object]) -> str | None:
    """Gets the item field a configuration value reads, or ``None`` if unset."""
    subkey = conf.get("subkey")
    return subkey if isinstance(subkey, str) and subkey != "" else None


def _normalize(value: object) -> object:
    """Normalizes a nested configuration value, recursing into mappings and lists."""
    if is_dataclass_inst(value):
        normalized = normalize_conf(serialize_dataclass(value, compact=False))
    elif is_mapping(value):
        normalized = normalize_conf(value)
    elif isinstance(value, (str, struct_time)) or not isinstance(value, Sequence):
        normalized = value
    else:
        normalized = [_normalize(c) for c in value]

    return normalized


def normalize_conf(conf: Mapping[str, object]) -> NormalizedConf:
    """
    Normalizes configuration into the form ``resolve_conf`` reads.

    Serializes dataclasses, lowercases mapping keys (the last colliding key, if any,
    wins), and turns sequences into lists.

    Examples:
        >>> normalize_conf({"URL": {"Type": "text", "Value": {"Key": 1}}, "N": (1,)})
        {'url': {'type': 'text', 'value': {'Key': 1}}, 'n': [1]}

    """
    lowered = {str(k).lower(): v for k, v in conf.items()}
    is_arg = is_type_value(lowered)
    return NormalizedConf(lowered if is_arg else map_values(_normalize, lowered))


def conf_is_dynamic(conf: NormalizedConf, **terminals: object) -> bool:
    """
    Reports whether configuration requires per-item parsing.

    Args:
        conf: Normalized configuration to inspect.

    Keyword Args:
        terminals: Named input streams that terminal references may resolve to.

    Returns:
        ``True`` when ``conf`` contains a non-empty subkey or a terminal reference that
        depends on an input item, otherwise ``False``.

    Examples:
        >>> conf_is_dynamic(normalize_conf({'type': 'text', 'value': 'hello'}))
        False
        >>> conf_is_dynamic(normalize_conf({'type': 'text', 'subkey': 'title'}))
        True

    """
    return any(
        _get_subkey(found) is not None or is_terminal_ref(found, **terminals)
        for found in gen_nested_mappings(conf)
    )


def _cast_conf_arg(arg: ConfArg) -> object:
    """Converts a typed configuration value to the type it declares."""
    if is_mapping(parsed := arg["value"]):
        msg = f"unresolved input reference {dict(parsed)!r}: run it in a workflow "
        raise InvalidPipelineError(msg + "that gives the input a schema")

    typ = arg.get("type")
    casted: object = parsed

    if not typ or (typ == CastType.TEXT and isinstance(parsed, str)):
        pass
    elif typ == CastType.LOCATION:
        logger.warning(f"Location type not supported! Not casting {parsed=}.")
    elif typ != "module":
        casted = cast_value(parsed, resolve_cast_type(typ))

    return casted


def _resolve(item: Item | None, value: object, **terminals: object) -> object:
    """Resolves a normalized configuration value against an item, recursively."""
    if is_mapping(value):
        if (subkey := _get_subkey(value)) is not None:
            parsed = DotDict.dictize(item).get(subkey) if is_mapping(item) else None
        elif is_terminal_ref(value, **terminals):
            name = replacer(value[TERMINAL_KEY], "")

            if (stream := terminals.get(name)) is None:
                parsed = None
            else:
                streamed = require_instance(Iterator, stream, f"terminal {name!r}")
                parsed = next(streamed, None)
        elif is_type_value(value):
            parsed = _cast_conf_arg(value)
        else:
            parsed = {k: _resolve(item, v, **terminals) for k, v in value.items()}
    elif isinstance(value, list):
        parsed = [_resolve(item, c, **terminals) for c in value]
    else:
        parsed = value

    return parsed


def resolve_conf(
    item: Item | None = None, conf: NormalizedConf | None = None, **terminals: object
) -> AnyModuleConf | None:
    """
    Resolves configuration against an item.

    Reads subkeys from ``item``, takes the next value of each referenced named input
    stream, and casts typed values. Resolves plain mappings and sequences recursively.

    Keyword Args:
        item: Input item used to resolve subkey references.
        conf: Normalized configuration to resolve.
        terminals: Named input streams that terminal references resolve to.

    Returns:
        The resolved configuration value.

    Examples:
        >>> param = {
        ...     "key": {"type": "text", "value": "q"},
        ...     "value": {"type": "text", "subkey": "title"}
        ... }
        >>> params = [
        ...     param,
        ...     {
        ...         "key": {"type": "text", "value": "v"},
        ...         "value": {"type": "text", "value": "1.0"}
        ...     }
        ... ]
        >>> conf = {
        ...     "count": {"type": "text", "value": "all"},
        ...     "type": "urlbuilder",
        ...     "BASE": {"type": "text", "value": "http://example.com"},
        ...     "PARAM": params
        ... }
        >>> item = {"title": "the title"}
        >>> parsed = resolve_conf(item, conf=normalize_conf(conf))
        >>> parsed["count"], parsed["base"]
        ('all', 'http://example.com')
        >>> parsed["param"]
        [{'key': 'q', 'value': 'the title'}, {'key': 'v', 'value': '1.0'}]
        >>> resolve_conf(conf=normalize_conf({'type': 'text', 'value': 'hello'}))
        'hello'

    """
    parsed = _resolve(item, conf, **terminals)
    return typing.cast("AnyModuleConf | None", parsed)  # noqa: TID251


def get_skip(item: ItemOrValue, skip_if: SkipIf | None = None, **_: object) -> bool:
    """
    Determines whether or not to skip an item.

    Args:
        item: The entry to process.

    Keyword Args:
        skip_if: The skipping criteria. A rule with only a ``field`` skips an item
            whose field is missing or ``None``; or, with ``include``, one whose field
            is present. ``0``, ``False``, and ``""`` count as present.

    Returns:
        Whether or not to skip.

    Examples:
        >>> item = {"content": "Some content"}
        >>> get_skip(item, lambda x: x["content"] == "Some content")
        True
        >>> get_skip(item)
        False
        >>> get_skip(item, {"field": "content", "text": "some"})
        True
        >>> get_skip(item, {"field": "content", "text": "some", "include": True})
        False

    """
    item = item or {}
    skip = False

    if is_mapping(item):
        for _skip in listize(skip_if):
            if callable(_skip):
                skip = _skip(item)
            elif is_mapping(_skip) and (field := _skip["field"]) is not None:
                value = item.get(field)

                if (text := _skip.get("text")) is None:
                    present = value is not None
                    skip = present if _skip.get("include") else not present
                elif value is None:
                    skip = not _skip.get("include")
                else:
                    op = str(_skip.get("op", "contains"))
                    match = SKIP_SWITCH[op](str(text), str(value))
                    skip = not match if _skip.get("include") else match

            if skip:
                break

    return skip


def get_field(
    item: ItemOrValue | None = None, field: str = "", **_: object
) -> ItemValue:
    """
    Gets a configured field from an item.

    Keyword Args:
        item: Mapping, ``DotDict``, or scalar value to inspect.
        field: Field name to read; an empty name returns ``item`` unchanged.

    Returns:
        The requested field value, ``None`` when a mapping lacks the field, or ``item``
        when no field is requested.

    Examples:
        >>> get_field({"title": "hello"}, "title")
        'hello'
        >>> get_field({"title": "hello"})
        {'title': 'hello'}
        >>> get_field({"title": "hello"}, "missing")

    """
    return item.get(field) if field and is_mapping(item) else item
