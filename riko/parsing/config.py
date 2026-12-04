"""
Configuration parsing and per-item resolution helpers.

Examples:
    >>> from riko.parsing.config import resolve_conf
    >>>
    >>> resolve_conf(conf={"type": "text", "value": "hello"})
    'hello'

Attributes:
    SKIP_SWITCH: Text predicates used by ``get_skip`` configuration rules.

"""

from __future__ import annotations

import re
import typing
from collections.abc import Callable, Iterator, Mapping, Sequence
from time import struct_time
from typing import TYPE_CHECKING

from riko.base._dotdict import DotDict
from riko.base._exceptions import InvalidPipelineError
from riko.base._funcutils import casefold_keys
from riko.base._guards import is_dataclass_inst, is_mapping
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
    from riko.types.modules import ConfArg

logger: Logger = get_logger(__name__)


SKIP_SWITCH: dict[str, Callable[[str, str], bool]] = {
    "contains": lambda text, value: text.lower() in value.lower(),
    "intersection": lambda text, value: bool(set(text).intersection(value)),
    "search": lambda text, value: re.search(text, value, re.IGNORECASE) is not None,
}


def _get_subkey(conf: Mapping[str, object]) -> str | None:
    """Gets the item field a configuration value reads, or ``None`` if unset."""
    subkey = conf.get("subkey")
    return subkey if isinstance(subkey, str) and subkey != "" else None


def conf_is_dynamic(conf: object, **terminals: object) -> bool:
    """
    Reports whether configuration requires per-item parsing.

    Args:
        conf: Configuration value to inspect recursively.

    Keyword Args:
        terminals: Named input streams that terminal references may resolve to.

    Returns:
        ``True`` when ``conf`` contains a non-empty subkey or a terminal reference that
        depends on an input item, otherwise ``False``.

    Examples:
        >>> conf_is_dynamic({'type': 'text', 'value': 'hello'})
        False
        >>> conf_is_dynamic({'type': 'text', 'subkey': 'title'})
        True

    """
    is_dynamic = False

    if is_mapping(conf):
        folded = casefold_keys(conf)

        if _get_subkey(folded) is not None or is_terminal_ref(folded, **terminals):
            is_dynamic = True
        else:
            is_dynamic = any(conf_is_dynamic(arg, **terminals) for arg in conf.values())
    elif isinstance(conf, Sequence) and not isinstance(conf, str):
        is_dynamic = any(conf_is_dynamic(arg, **terminals) for arg in conf)

    return is_dynamic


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


def resolve_conf[VT](
    item: Item | None = None, conf: VT | None = None, **terminals: object
) -> VT | None:
    """
    Resolves configuration against an item.

    Reads subkeys from ``item``, takes the next value of each referenced named input
    stream, and casts typed values. Resolves plain mappings and sequences recursively.
    Lowercases mapping keys; and matches the ``type``, ``value``, ``terminal``, and
    ``subkey`` keys case-insensitively.

    Keyword Args:
        item: Input item used to resolve subkey references.
        conf: Configuration value to resolve recursively.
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
        >>> parsed = resolve_conf(item, conf=conf)
        >>> parsed["count"], parsed["base"]
        ('all', 'http://example.com')
        >>> parsed["param"]
        [{'key': 'q', 'value': 'the title'}, {'key': 'v', 'value': '1.0'}]
        >>> resolve_conf(conf={'type': 'text', 'value': 'hello'})
        'hello'

    """

    def resolve(value: object):
        return resolve_conf(item, value, **terminals)

    if is_dataclass_inst(conf):
        value: object = serialize_dataclass(conf, compact=False)
    else:
        value = conf

    if is_mapping(value):
        folded = casefold_keys(value)

        if (subkey := _get_subkey(folded)) is not None:
            parsed = DotDict.dictize(item).get(subkey) if is_mapping(item) else None
        elif is_terminal_ref(folded, **terminals):
            name = replacer(folded[TERMINAL_KEY], "")

            if (stream := terminals.get(name)) is None:
                parsed = None
            else:
                streamed = require_instance(Iterator, stream, f"terminal {name!r}")
                parsed = next(streamed, None)
        elif is_type_value(folded):
            parsed = _cast_conf_arg(folded)
        else:
            parsed = {str(k).lower(): resolve(v) for k, v in value.items()}
    elif isinstance(value, (str, struct_time)) or not isinstance(value, Sequence):
        parsed = value
    else:
        parsed = [resolve(c) for c in value]

    return typing.cast("VT | None", parsed)  # noqa: TID251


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
