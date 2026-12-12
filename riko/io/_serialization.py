"""Serializes item streams into supported output formats."""

from __future__ import annotations

from functools import partial
from inspect import signature
from io import StringIO
from itertools import chain
from json import dumps
from typing import TYPE_CHECKING, Final

from meza import convert as cv
from meza import fntools as ft

from riko.base._funcutils import compose_inner
from riko.base._guards import require_mapping
from riko.base._iterutils import raise_translated, sort_stably
from riko.base._typing import require_enum
from riko.types._enums import Formats
from riko.types._frozendict import thaw

try:
    from csv2ofx.ofx import OFX
except ModuleNotFoundError:
    mapping = OFX = QIF = gen_data = None
else:
    from csv2ofx.mappings.default import mapping
    from csv2ofx.qif import QIF
    from csv2ofx.utils import gen_data

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

    from riko.types._streams import Items
    from riko.types._wrappers import ConversionFunc, ConversionOutput

_SHAPED_FORMATS = frozenset({Formats.GEOJSON, Formats.OFX, Formats.QIF})
_FINANCE_MSG = "The {} converter is unavailable. Install riko with the 'finance' extra."


def records2ofx(items: Items, **_: object) -> Iterable[str]:
    """Serializes items as OFX. Registered only with the ``finance`` extra."""
    if not (OFX and gen_data):
        raise RuntimeError(_FINANCE_MSG.format("ofx"))

    ofx = OFX(mapping)
    groups = ofx.gen_groups(items)
    trxns = ofx.gen_trxns(groups)
    cleaned_trxns = ofx.clean_trxns(trxns)
    data = gen_data(cleaned_trxns)
    return chain(ofx.header(), ofx.gen_body(data), ofx.footer())


def records2qif(items: Items, **_: object) -> Iterable[str]:
    """Serializes items as QIF. Registered only with the ``finance`` extra."""
    if not (QIF and gen_data):
        raise RuntimeError(_FINANCE_MSG.format("qif"))

    qif = QIF(mapping)
    groups = qif.gen_groups(items)
    trxns = qif.gen_trxns(groups)
    cleaned_trxns = qif.clean_trxns(trxns)
    data = gen_data(cleaned_trxns)
    return chain(qif.gen_body(data), qif.footer())


def _build_shape_error(fmt: Formats, cause: KeyError | AttributeError) -> TypeError:
    """Builds the error for items that lack a field the ``fmt`` converter reads."""
    msg = "Items do not fit the {} format: a field is missing or the wrong type ({!r})"
    return TypeError(msg.format(fmt, cause))


class _RecordedItems[T]:
    """Iterates items and records the exception their source raises."""

    def __init__(self, items: Iterable[T]) -> None:
        self.items = items
        self.failure: BaseException | None = None

    def __iter__(self) -> Iterator[T]:
        try:
            yield from self.items
        except BaseException as error:
            self.failure = error
            raise

    def build_error(
        self, fmt: Formats, cause: KeyError | AttributeError
    ) -> TypeError | None:
        """Builds a shape ``TypeError``, or ``None`` if the source raised ``cause``."""
        shaped = fmt in _SHAPED_FORMATS and cause is not self.failure
        return _build_shape_error(fmt, cause) if shaped else None


def _gen_shape_checked[T](
    fmt: Formats, lines: Iterable[str], recorded: _RecordedItems[T]
) -> Iterator[str]:
    """Generates ``lines`` and raises a missing-field error as ``TypeError``."""
    try:
        yield from lines
    except (KeyError, AttributeError) as cause:
        raise_translated(recorded.build_error(fmt, cause), cause)


class _SortedSetEncoder(ft.CustomEncoder):
    """Encodes a set as a sorted array, so output does not depend on hash order."""

    def default(self, obj: object) -> object:
        if isinstance(obj, (set, frozenset)):
            result = sort_stably(obj)
        else:
            result = super().default(obj)

        return result


def records2json(items: Items, *, newline: bool = False, **kwargs: object) -> StringIO:
    """
    Serializes items as a JSON array, or as JSON lines when ``newline`` is set.

    Each JSON line ends in a line terminator, so appended output stays one record per
    line. Keys are sorted, non-ASCII text is kept as is, a set is written as a sorted
    array, and a date as its ISO string.

    Args:
        items: The items to serialize.

    Keyword Args:
        newline: Whether to write one JSON object per line instead of an array.
        kwargs: Extra keyword arguments forwarded to the JSON encoder.

    Returns:
        A buffer holding the serialized items.

    Raises:
        ValueError: If ``newline`` is set with an ``indent``, which would spread a
            record over several lines.

    Examples:
        >>> from datetime import date
        >>>
        >>> records2json([{"tags": {"b", "a"}}]).read()
        '[{"tags": ["a", "b"]}]'
        >>> records2json([{"x": 1}, {"x": 2}], newline=True).read()
        '{"x": 1}\\n{"x": 2}\\n'
        >>> records2json([{"on": date(2026, 10, 15)}]).read()
        '[{"on": "2026-10-15"}]'

    """
    if newline and kwargs.get("indent") is not None:
        raise ValueError("JSON lines cannot be indented")

    options = {"sort_keys": True, "ensure_ascii": False, **kwargs}
    dump = _SortedSetEncoder(**options).encode

    if newline:
        text = "".join(f"{dump(item)}\n" for item in items)
    else:
        text = dump(list(items))

    return StringIO(text)


CONVERSION_FUNCS: dict[Formats, ConversionFunc] = {
    # "array": cv.records2array,
    Formats.CSV: cv.records2csv,
    # "dataframe": cv.records2df,
    Formats.GEOJSON: cv.records2geojson,
    # 'ical': cv.records2ical,
    Formats.JSON: records2json,
    Formats.JSONL: partial(records2json, newline=True),
    # 'kml': cv.records2kml,
    **({Formats.OFX: records2ofx, Formats.QIF: records2qif} if OFX is not None else {}),
}

ENCODING_FORMATS: Final[frozenset[Formats]] = frozenset(
    fmt
    for fmt, convert in CONVERSION_FUNCS.items()
    if "encoding" in signature(convert).parameters
)

GEOJSON_CRS = "urn:ogc:def:crs:OGC:1.3:CRS84"


def _require_converter(fmt: Formats) -> ConversionFunc:
    """Requires a converter to be registered for ``fmt``."""
    if (convert := CONVERSION_FUNCS.get(fmt)) is None:
        raise ValueError(f"the {fmt} format requires the finance extra")

    return convert


def require_conversion_format(fmt: str, what: str = "conversion format") -> Formats:
    """
    Requires ``fmt`` to name a format with a registered converter.

    Args:
        fmt: A format name or ``Formats`` member.

    Keyword Args:
        what: How error messages name the value.

    Returns:
        The matching ``Formats`` member.

    Raises:
        ValueError: If ``fmt`` names no format, or its converter needs an extra that
            is not installed.

    Examples:
        >>> require_conversion_format("csv")
        <Formats.CSV: 'csv'>
        >>> require_conversion_format("xml")
        Traceback (most recent call last):
        ValueError: Invalid conversion format: 'xml'. Expected one of ...

    """
    member = require_enum(Formats, fmt, what, error=ValueError)
    _require_converter(member)
    return member


def build_empty_geojson(*, crs: object = GEOJSON_CRS, **_: object) -> StringIO:
    """
    Builds a GeoJSON feature collection with no features.

    Keyword Args:
        crs: The coordinate reference system name.

    Returns:
        A buffer holding the serialized, featureless collection.

    Examples:
        >>> from json import loads
        >>>
        >>> collection = loads(build_empty_geojson().read())
        >>> collection["features"]
        []
        >>> collection["crs"]["properties"]["name"]
        'urn:ogc:def:crs:OGC:1.3:CRS84'

    """
    crs_name = {"type": "name", "properties": {"name": crs}}
    output = {"type": "FeatureCollection", "features": [], "crs": crs_name}
    return StringIO(dumps(output))


def serialize_items(items: Items, fmt: Formats, **kwargs: object) -> ConversionOutput:
    """
    Serializes ``items`` with the converter registered for ``fmt``.

    An empty stream serializes as nothing, except GeoJSON, which becomes a collection
    with no features.

    Args:
        items: The items to serialize.
        fmt: The output format.

    Keyword Args:
        kwargs: Extra keyword arguments forwarded to the converter.

    Returns:
        The serialized items.

    Raises:
        ValueError: If no converter is registered for ``fmt``.

        TypeError: If an item is not a mapping, or lacks a field ``fmt`` needs (e.g.
            ``type`` for ``geojson``). Raises when read for ``ofx``/``qif``, else when
            building the output.

    Examples:
        >>> from json import loads
        >>> from riko import Formats
        >>>
        >>> serialize_items([{"x": 1}], Formats.JSON).read()
        '[{"x": 1}]'
        >>> loads(serialize_items([], Formats.GEOJSON).read())["features"]
        []

    """
    convert = _require_converter(fmt)
    thaw_mappings = compose_inner(thaw, require_mapping, what="item", error=TypeError)
    thawed = map(thaw_mappings, items)
    first = next(thawed, None)

    if first is None and fmt == Formats.GEOJSON:
        result = build_empty_geojson(**kwargs)
    else:
        stream = thawed if first is None else chain([first], thawed)
        recorded = _RecordedItems(stream)

        try:
            converted = convert(iter(recorded), **kwargs)
        except StopIteration:
            converted = StringIO()
        except (KeyError, AttributeError) as cause:
            raise_translated(recorded.build_error(fmt, cause), cause)

        if isinstance(converted, StringIO) or fmt not in _SHAPED_FORMATS:
            result = converted
        else:
            result = _gen_shape_checked(fmt, converted, recorded)

    return result
