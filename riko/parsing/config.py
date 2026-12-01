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
from collections.abc import Callable, Sequence
from functools import partial
from time import struct_time
from typing import TYPE_CHECKING

from riko.base._funcutils import map_values
from riko.base._guards import is_dataclass_inst, is_mapping
from riko.base._recordutils import serialize_dataclass
from riko.base._sentinels import is_sentinel
from riko.coercion._sequences import listize
from riko.types._values import RikoValue
from riko.types.modules import is_type_value

from ._dotdict import DotDict

if TYPE_CHECKING:
    from riko.types._options import SkipIf
    from riko.types._streams import Item, ItemOrValue, ItemValue


SKIP_SWITCH: dict[str, Callable[[str, str], bool]] = {
    "contains": lambda text, value: text.lower() in value.lower(),
    "intersection": lambda text, value: bool(set(text).intersection(value)),
    "search": lambda text, value: re.search(text, value, re.IGNORECASE) is not None,
}


def conf_is_dynamic(conf: object, **kwargs: object) -> bool:
    """
    Reports whether configuration requires per-item parsing.

    Args:
        conf: Configuration value to inspect recursively.

    Keyword Args:
        kwargs: Sentinel values used when identifying dynamic configuration.

    Returns:
        ``True`` when ``conf`` contains a subkey or sentinel that depends on an
        input item, otherwise ``False``.

    Examples:
        >>> conf_is_dynamic({'type': 'text', 'value': 'hello'})
        False
        >>> conf_is_dynamic({'type': 'text', 'subkey': 'title'})
        True

    """
    is_dynamic = False

    if is_mapping(conf):
        if "subkey" in conf or is_sentinel(conf, **kwargs):
            is_dynamic = True
        else:
            is_dynamic = any(conf_is_dynamic(arg, **kwargs) for arg in conf.values())
    elif isinstance(conf, Sequence) and not isinstance(conf, str):
        is_dynamic = any(conf_is_dynamic(arg, **kwargs) for arg in conf)

    return is_dynamic


def resolve_conf[VT](
    item: Item | None = None,
    conf: VT | None = None,
    default: VT | None = None,
    **kwargs: VT,
) -> VT | None:
    """
    Resolves configuration against an item by expanding subkeys and sentinels.

    Keyword Args:
        item: Input item used to resolve subkey references.
        conf: Configuration value to parse recursively.
        default: Value returned when ``conf`` does not produce another value.
        kwargs: Sentinel values and options forwarded while resolving config.

    Returns:
        The resolved configuration value, or ``default`` when unresolved.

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
        >>> parsed = resolve_conf(item, conf=conf, objectify=True)
        >>> parsed["count"], parsed["base"]
        ('all', 'http://example.com')
        >>> parsed["param"]
        [{'key': 'q', 'value': 'the title'}, {'key': 'v', 'value': '1.0'}]
        >>> resolve_conf(conf={'type': 'text', 'value': 'hello'})
        'hello'

    """
    parsed = default
    dd_conf = DotDict.dictize([])

    if is_dataclass_inst(conf):
        d_conf: dict[str, VT] | VT | None = serialize_dataclass(conf, compact=False)
    else:
        d_conf = conf

    dd_conf = DotDict.dictize(d_conf)

    if isinstance(dd_conf, DotDict):
        if subkey := dd_conf.get("subkey"):
            dd_item = DotDict.dictize(item) if item else DotDict[RikoValue]()
            parsed = dd_item.get(typing.cast("str", subkey), **kwargs)  # noqa: TID251
        elif is_sentinel(dd_conf, **kwargs) or is_type_value(dd_conf):
            parsed = typing.cast("DotDict[VT]", dd_conf).get()  # noqa: TID251
        else:
            parse = partial(resolve_conf, item, **kwargs)
            _parsed = map_values(parse, dd_conf.asdict(key=None, **kwargs))
            parsed = typing.cast("VT", _parsed)  # noqa: TID251
    elif isinstance(dd_conf, (str, struct_time)):
        parsed = dd_conf
    elif isinstance(dd_conf, (list, tuple, Sequence)):
        _parsed = [resolve_conf(item, c, **kwargs) for c in dd_conf]
        parsed = typing.cast("VT", _parsed)  # noqa: TID251
    elif dd_conf is not None:
        parsed = typing.cast("VT", dd_conf)  # noqa: TID251

    return parsed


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
            elif is_mapping(_skip) and (field := _skip["field"]):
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
    item: ItemOrValue | None = None, field: str = "", **kwargs: object
) -> ItemValue:
    """
    Extracts a configured field from an item.

    Keyword Args:
        item: Mapping, ``DotDict``, or scalar value to inspect.
        field: Field name to extract; an empty name returns ``item`` unchanged.
        kwargs: Dynamic values forwarded to ``DotDict.get``.

    Returns:
        The requested field value, ``None`` when an ordinary mapping lacks the
        field, or ``item`` itself when no field is requested.

    Examples:
        >>> get_field({"title": "hello"}, "title")
        'hello'
        >>> get_field({"title": "hello"})
        {'title': 'hello'}
        >>> get_field({"title": "hello"}, "missing")

    """
    if field and isinstance(item, DotDict):
        value = item.get(field, **typing.cast("dict[str, RikoValue]", kwargs))  # noqa: TID251
    elif field and is_mapping(item):
        value = item.get(field)
    else:
        value = item

    return value
