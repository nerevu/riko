# vim: sw=4:ts=4:expandtab
"""
Sort-key construction and grouping helpers used by built-in modules.

Attributes:
    SORT_FILLER: Orderable stand-in (``-inf``) for a sort value that cannot be cast.
    DATELIKE_TYPES: Cast types reduced to epoch timestamps for sorting.
    INVALID_TYPES: Cast types with no usable sort value or typed default.
    SORTABLE_TYPES: Types a sort key may hold; any other value sorts by the default.

"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, ItemsView, Iterable, Iterator, Mapping
from datetime import UTC, date, tzinfo
from datetime import datetime as dt
from decimal import Decimal
from math import inf, isnan
from time import struct_time
from typing import TYPE_CHECKING, Literal, TypeVar

from riko.base._guards import is_mapping
from riko.base._logging import get_logger
from riko.coercion._dates import date_to_datetime, resolve_aware_datetime
from riko.coercion.cast import CAST_SWITCH, cast_value, resolve_cast_type
from riko.types._enums import CastType
from riko.types._scalars import PrimitiveValue, SortableValue, is_datedict

if TYPE_CHECKING:
    from logging import Logger

logger: Logger = get_logger(__name__)

SORT_FILLER = -inf
DATELIKE_TYPES = frozenset({CastType.DATE, CastType.DATETIME})
INVALID_TYPES = frozenset({CastType.LOCATION, CastType.NONE})
SORTABLE_TYPES = (str, int, float, Decimal, dt, date, struct_time)
B = TypeVar("B", Literal[True], Literal[False])


def _resolve_uncastable(
    value: object, msg: str, default: SortableValue
) -> SortableValue:
    """
    Handles a value that cannot be cast for a sort key, degrading by type.

    An orderable scalar (``SORTABLE_TYPES``) is returned uncast. Anything else,
    containers included, is replaced with ``default``. Every branch logs a warning
    rather than raising, so a heterogeneous stream still sorts.

    Args:
        value: The value that failed casting.
        msg: The warning prefix describing the failed cast.
        default: The orderable filler used for non-scalar values.

    Returns:
        The original value when it is already orderable, else ``default``.

    """
    if isinstance(value, SORTABLE_TYPES):
        msg += ". Returning value without casting."
        casted = value
    else:
        msg += ". Returning default value."
        casted = default

    logger.warning(msg)
    return casted


def _warn_and_default(type_name: str, default: SortableValue) -> SortableValue:
    msg = f"Received non-sortable {type_name} value. Returning default instead."
    logger.warning(msg)
    return default


def _resolve_default(
    cast_type: CastType | None, default: PrimitiveValue | None
) -> SortableValue:
    """
    Resolves the sort-key default for a cast type, kept orderable.

    A cast default marks "no value" and may be non-orderable (``NaN`` for ``float``/
    ``decimal``, ``None`` for dates). Those and all date-like types collapse to
    ``SORT_FILLER`` (``-inf``), which compares against real keys. A falsy-but-valid
    caller default (``0``/``False``) is preserved. Only ``None`` and a mapping default
    fall back to the empty string, as does a cast type with no usable typed default.

    Args:
        cast_type: The cast type, or ``None`` for no casting.
        default: The caller-supplied default, if any.

    Returns:
        An orderable default suitable as a sort-key filler.

    """
    _default = ""

    if default is None:
        if cast_type is not None and cast_type not in INVALID_TYPES:
            cast_default = CAST_SWITCH[cast_type].get("default")
            unorderable = isinstance(cast_default, (float, Decimal)) and isnan(
                cast_default
            )

            if unorderable or cast_type in DATELIKE_TYPES:
                _default = SORT_FILLER
            elif cast_default is not None and not is_mapping(cast_default):
                _default = cast_default
    elif is_mapping(default):
        logger.warning(f"Invalid {default=}. Setting to empty string.")
    else:
        _default = default

    return _default


def _cast_timestamp(value: date, fallback_tzinfo: tzinfo) -> float:
    """Casts a date or datetime to a POSIX timestamp."""
    if isinstance(value, dt):
        aware = resolve_aware_datetime(value, fallback_tzinfo=fallback_tzinfo)
    else:
        aware = date_to_datetime(value, fallback_tzinfo=fallback_tzinfo)

    return aware.timestamp()


def def_itemgetter(
    attr: str,
    default: PrimitiveValue | None = None,
    typ: str | None = None,
    fallback_tzinfo: tzinfo = UTC,
) -> Callable[[Mapping[str, object] | PrimitiveValue], SortableValue]:
    """
    Like operator.itemgetter but fills in missing fields with a typed default.

    Args:
        attr: The field read from each item.

    Keyword Args:
        default: The value used when the field is missing or uncastable.
        typ: Optional cast type applied to the value.
        fallback_tzinfo: Timezone assigned to naive datetimes before they are
            reduced to sortable timestamps.

    Returns:
        A key function mapping an item to a sortable value.

    Examples:
        >>> keyfunc = def_itemgetter("n", typ="int")
        >>> keyfunc({"n": 5})
        5
        >>> keyfunc({})
        0

        # an invalid number sorts via -inf, not NaN
        >>> keyfunc = def_itemgetter("n", typ="float")
        >>> keyfunc({}), keyfunc({"n": "abc"})
        (-inf, -inf)

    """
    typ_ = resolve_cast_type(typ)
    cast_type = None if typ_ is CastType.PASS else typ_
    sort_default = _resolve_default(cast_type, default)
    invalid_type = cast_type in INVALID_TYPES

    def keyfunc(item: Mapping[str, object] | PrimitiveValue) -> SortableValue:
        value = item.get(attr) if is_mapping(item) else item
        msg = f"Invalid cast type={typ} for key '{attr}'"

        if invalid_type:
            casted = _resolve_uncastable(value, msg, sort_default)
        elif cast_type is not None:
            casted = cast_value(value, cast_type)
        elif is_datedict(value):
            casted = value["utime"]
        elif isinstance(value, SORTABLE_TYPES):
            casted = value
        elif value is not None:
            casted = _warn_and_default(type(value).__name__, sort_default)
        else:
            casted = sort_default

        if cast_type in DATELIKE_TYPES and isinstance(casted, (date, dt)):
            casted = _cast_timestamp(casted, fallback_tzinfo)

        unsortable = not isinstance(casted, SORTABLE_TYPES)

        if unsortable or (isinstance(casted, (float, Decimal)) and isnan(casted)):
            casted = sort_default

        return casted

    return keyfunc


def build_sort_key(
    attr: str,
    default: PrimitiveValue | None = None,
    typ: str | None = None,
    fallback_tzinfo: tzinfo = UTC,
) -> Callable[[Mapping[str, object] | PrimitiveValue], tuple[bool, SortableValue]]:
    """
    Builds a sort key that tracks whether the sorted item contains the sort field.

    The key is a ``(present, value)`` pair, so an item without the field never
    has its filler compared against real values and sorts first ascending (last
    descending) whatever the cast type. A ``default`` stands in for the missing
    field instead, cast like any other value, so the item sorts among the rest.
    A present but uncastable value still degrades to the orderable filler
    ``def_itemgetter`` supplies.

    Args:
        attr: The field read from each item.

    Keyword Args:
        default: The value an item lacking ``attr`` sorts by, if any.
        typ: Optional cast type applied to the value.
        fallback_tzinfo: Fallback timezone assigned to naive datetimes

    Returns:
        A key function mapping an item to a ``(present, value)`` pair.

    Examples:
        >>> keyfunc = build_sort_key("n", typ="int")
        >>> keyfunc({"n": "-5"}), keyfunc({}), keyfunc({"n": "abc"})
        ((True, -5), (False, 0), (True, 0))
        >>> sorted([{"n": 3}, {}, {"n": -5}], key=build_sort_key("n"))
        [{}, {'n': -5}, {'n': 3}]
        >>> sorted([{"n": 3}, {}, {"n": -5}], key=build_sort_key("n", 0))
        [{'n': -5}, {}, {'n': 3}]

    """
    keyfunc = def_itemgetter(attr, typ=typ, fallback_tzinfo=fallback_tzinfo)

    def key(item: Mapping[str, object] | PrimitiveValue) -> tuple[bool, SortableValue]:
        value = item.get(attr) if is_mapping(item) else item

        if value is None and default is not None:
            keyed = (True, keyfunc(default))
        else:
            keyed = (value is not None, keyfunc(item))

        return keyed

    return key


def build_group_key(
    attr: str, default: PrimitiveValue | None = None, ignore_case: bool = False
) -> Callable[[Mapping[str, object] | PrimitiveValue], str]:
    """
    Builds the key function ``group_by`` groups items by.

    Args:
        attr: The field read from each item.

    Keyword Args:
        default: The value used when an item lacks ``attr``.
        ignore_case: Whether the key should be case insensitive.

    Returns:
        A function mapping an item to the stringified value of ``attr``.

    Examples:
        >>> build_group_key("k", ignore_case=True)({"k": "A"})
        'a'

    """
    keyfunc = def_itemgetter(attr, default)

    def group_key(item: Mapping[str, object] | PrimitiveValue) -> str:
        key = str(keyfunc(item))
        return key.casefold() if ignore_case else key

    return group_key


def gen_keyed[T: Mapping[str, object]](
    content: Iterable[T], attr: str, name: str
) -> Iterator[tuple[str, T]]:
    """
    Generates each item that holds a value for a field, paired with its group key.

    Keeps a present falsy value, e.g., ``""``. Skips only a missing field or a ``None``
    value, and keys items as ``group_by`` does, one item at a time. Warns (once
    ``content`` runs out) how many items were skipped.

    Args:
        content: The items to key.
        attr: The field each item must hold and is grouped by.
        name: The module the warning names.

    Yields:
        ``(group key, item)`` pairs.

    Examples:
        >>> list(gen_keyed([{"k": ""}, {}, {"k": 0}], "k", "count"))
        [('', {'k': ''}), ('0', {'k': 0})]

    """
    group_key = build_group_key(attr)
    skipped = 0

    for item in content:
        if item.get(attr) is None:
            skipped += 1
        else:
            yield group_key(item), item

    if skipped:
        noun = "item" if skipped == 1 else "items"
        logger.warning(f"{name} skipped {skipped} {noun} without a value for {attr!r}")


def group_by[T: Mapping[str, object] | PrimitiveValue](
    content: Iterable[T],
    attr: str,
    default: PrimitiveValue | None = None,
    ignore_case: bool = False,
) -> ItemsView[str, list[T]]:
    """
    Groups items by the stringified value of a field.

    Args:
        content: The items to group.
        attr: The field read from each item.

    Keyword Args:
        default: The value used when an item lacks ``attr``.
        ignore_case: Whether grouping should be case insensitive.

    Returns:
        A view of ``(group value, items)`` pairs, one per distinct value, in first-seen
        order.

    Examples:
        >>> items = [{"k": "a"}, {"k": "b"}, {"k": "A"}]
        >>> sorted((k, len(v)) for k, v in group_by(items, "k"))
        [('A', 1), ('a', 1), ('b', 1)]
        >>> [(k, len(v)) for k, v in group_by(items, "k", ignore_case=True)]
        [('a', 2), ('b', 1)]

    """
    group_key = build_group_key(attr, default, ignore_case)
    groups = defaultdict(list)

    for item in content:
        groups[group_key(item)].append(item)

    return groups.items()
