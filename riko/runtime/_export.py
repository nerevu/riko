# vim: sw=4:ts=4:expandtab
"""
Stream export and the serialization formats it supports.

Examples:
    Basic usage::

        >>> from riko import export
        >>>
        >>> items = [{"x": 1}, {"x": 2}]
        >>> export(items, "csv").getvalue().splitlines()
        ['x', '1', '2']

"""

from __future__ import annotations

from codecs import lookup
from io import BytesIO, StringIO
from itertools import chain
from os import PathLike
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Never, TextIO, overload

from meza import io

from riko.base._config import ENCODING
from riko.base._sentinels import MISSING, MissingType
from riko.definitions._targets import FILE_APPEND_FORMATS
from riko.io._serialization import (
    CONVERSION_FUNCS,
    ENCODING_FORMATS,
    require_conversion_format,
    serialize_items,
)
from riko.io._sync import ends_with_newline, get_newline, read_csv_header
from riko.types._enums import Formats

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from riko.definitions._write import ExportType
    from riko.types._streams import Item, Items
    from riko.types._wrappers import ConversionOutput

type _Destination = str | TextIO

_COLLECTION_TYPES = frozenset({"list", "tuple"})
_WIDE_CODECS = ("utf-16", "utf-32")
_WRITING_MODES = frozenset("wax")

__all__ = ["Formats", "export", "list_formats"]


def list_formats() -> list[str]:
    """
    Collects every available serialization format.

    Only lists serialized representations. The ``list``/``tuple`` collection
    materializations that ``export`` also accepts are not formats. ``ofx`` and ``qif``
    are present only with the ``finance`` extra installed.

    Examples:
        >>> formats = list_formats()
        >>> formats[:4]
        ['csv', 'geojson', 'json', 'jsonl']

    """
    return sorted(map(str, CONVERSION_FUNCS))


def _resolve_option[T](value: T | MissingType, default: T) -> T:
    """Resolves an omitted writer option to its default."""
    return default if isinstance(value, MissingType) else value


def _build_appended_rows(items: Items, path: Path, encoding: str) -> Items:
    """
    Builds the csv rows to append to ``path`` in its header's column order.

    Leaves ``items`` in their original order when ``path`` is missing or empty.

    Raises:
        ValueError: If a record has a field the header lacks. Nothing is written then.

    """
    records = list(items)

    if header := read_csv_header(path, encoding):
        if unknown := sorted(set(chain.from_iterable(records)).difference(header)):
            msg = f"Cannot append fields {unknown} to a csv file with {header=}"
            raise ValueError(msg)

        records = [{key: record.get(key, "") for key in header} for record in records]

    return records


def _has_byte_order(encoding: str) -> bool:
    """Whether ``encoding`` writes a byte order mark or is a UTF-16/UTF-32 codec."""
    return bool("".encode(encoding)) or lookup(encoding).name.startswith(_WIDE_CODECS)


def _build_content(
    items: Items, fmt: Formats, encoding: str, **options: object
) -> ConversionOutput:
    """
    Builds the serialized content an export writes.

    Drops ``bom`` when the encoding writes its own.
    """
    if fmt in ENCODING_FORMATS:
        options["encoding"] = encoding

    if options.get("bom") and "".encode(encoding):
        options["bom"] = False

    return serialize_items(items, fmt, **options)


def _write_destination(
    f: _Destination,
    content: ConversionOutput,
    mode: str,
    encoding: str,
    **options: object,
) -> int:
    """
    Writes ``content`` to ``f`` and counts what it wrote.

    The count is in bytes, except for an in-memory text buffer which reports characters
    since it has no encoding. An append that has content to write first ends an
    unterminated last line in ``f``.
    """
    if isinstance(f, (str, PathLike)):
        path = Path(f)
        size = path.stat().st_size if "a" in mode and path.exists() else 0
        is_empty, body = False, content

        if isinstance(content, StringIO):
            is_empty = not (text := content.getvalue())

            if "b" in mode:
                initial = text.encode(encoding) if text != "" else b""
                body: ConversionOutput | BytesIO = BytesIO(initial)

        if size and not is_empty and not ends_with_newline(path, encoding):
            with path.open("ab") as handle:
                handle.write(get_newline(encoding))

        io.write(f, body, mode, encoding=encoding, **options)
        result = path.stat().st_size - size
    elif f.seekable():
        start = f.tell()
        io.write(f, content, mode, encoding=encoding, **options)
        result = f.tell() - start
    else:
        result = io.write(f, content, mode, encoding=encoding, **options)

    return result


def _validate_writer_options(
    typ: ExportType,
    f: _Destination | None,
    converter_options: Mapping[str, object],
    **options: object,
) -> None:
    """Validates that writer options are only given with a serialized destination."""
    given = [name for name, value in options.items() if value is not MISSING]
    passed = [*([] if f is None else ["f"]), *given, *converter_options]
    msg = "Writer option(s) given with"

    if typ in _COLLECTION_TYPES and passed:
        raise TypeError((msg + " export type {}: {}").format(typ, ", ".join(passed)))

    if f is None and given:
        raise TypeError((msg + "out a destination: {}").format(", ".join(given)))


def _require_export_format(typ: str) -> Formats:
    """Requires ``typ`` to name an export serialization format."""
    try:
        fmt = require_conversion_format(typ, "export type")
    except ValueError as e:
        msg = str(e).replace("Expected one of ", "Expected one of list, tuple, ")
        raise ValueError(msg) from e

    return fmt


@overload
def export(
    items: Items,
    typ: Literal["list"] = ...,
    f: None = ...,
    *,
    mode: Never = ...,
    encoding: Never = ...,
    chunksize: Never = ...,
    length: Never = ...,
    bar_len: Never = ...,
    **options: Never,
) -> list[Item]: ...
@overload
def export(
    items: Items,
    typ: Literal["tuple"],
    f: None = ...,
    *,
    mode: Never = ...,
    encoding: Never = ...,
    chunksize: Never = ...,
    length: Never = ...,
    bar_len: Never = ...,
    **options: Never,
) -> tuple[Item, ...]: ...
@overload
def export(
    items: Items,
    typ: Literal[
        "csv",
        "json",
        "jsonl",
        "geojson",
        "ofx",
        "qif",
        Formats.CSV,
        Formats.JSON,
        Formats.JSONL,
        Formats.GEOJSON,
        Formats.OFX,
        Formats.QIF,
    ],
    f: _Destination,
    *,
    mode: str = ...,
    encoding: str = ...,
    chunksize: int | None = ...,
    length: int = ...,
    bar_len: int = ...,
    **options: object,
) -> int: ...
@overload
def export(
    items: Items,
    typ: Literal[
        "csv",
        "json",
        "jsonl",
        "geojson",
        Formats.CSV,
        Formats.JSON,
        Formats.JSONL,
        Formats.GEOJSON,
    ],
    f: None = ...,
    *,
    mode: Never = ...,
    encoding: Never = ...,
    chunksize: Never = ...,
    length: Never = ...,
    bar_len: Never = ...,
    **options: object,
) -> StringIO: ...
@overload
def export(
    items: Items,
    typ: Literal["ofx", "qif", Formats.OFX, Formats.QIF],
    f: None = ...,
    *,
    mode: Never = ...,
    encoding: Never = ...,
    chunksize: Never = ...,
    length: Never = ...,
    bar_len: Never = ...,
    **options: object,
) -> Iterable[str]: ...
@overload
def export(
    items: Items,
    typ: ExportType,
    f: _Destination,
    *,
    mode: str = ...,
    encoding: str = ...,
    chunksize: int | None = ...,
    length: int = ...,
    bar_len: int = ...,
    **options: object,
) -> int | Items: ...
@overload
def export(
    items: Items,
    typ: ExportType = ...,
    f: None = ...,
    *,
    mode: Never = ...,
    encoding: Never = ...,
    chunksize: Never = ...,
    length: Never = ...,
    bar_len: Never = ...,
    **options: object,
) -> ConversionOutput | Items: ...
def export(
    items: Items,
    typ: ExportType = "list",
    f: _Destination | None = None,
    *,
    mode: str | MissingType = MISSING,
    encoding: str | MissingType = MISSING,
    chunksize: int | MissingType | None = MISSING,
    length: int | MissingType = MISSING,
    bar_len: int | MissingType = MISSING,
    **options: object,
) -> int | ConversionOutput | Items:
    """
    Converts a stream to ``typ``, optionally writing it to ``f``.

    Args:
        items: The stream to convert.

    Keyword Args:
        typ: The export type. ``list``/``tuple`` return ``items``. A ``Formats`` value
            serializes.

        f: The path or file the serialized output is written to.

        mode: The mode a destination path is opened in (default: "wb+"). Only valid with
            ``f``, like the other writer options below. Only ``csv`` and ``jsonl`` can
            be appended to. Refuses modes that neither truncate, create, nor append
            (e.g. "r+b"). Adds a newline when appending to a path whose last line has
            none.

        encoding: The codec to encode ``f`` with (default: "utf-8"). A format whose
            converter takes an encoding, e.g. ``csv``, gets it too.

        chunksize: The number of characters written at a time in a text ``mode``, or
            bytes in a binary one (default: all).

        length: The expected output length used to log write progress (default: 0, no
            logging).

        bar_len: The width of the logged progress bar (default: 50).

        options: Passed through to the format's converter, e.g. ``skip_header`` for
            ``csv`` or ``indent`` for ``json``.

    Returns:
        - The items for ``list``/``tuple``
        - A ``StringIO`` for a ``Formats`` value (an iterable of lines for ``ofx``/
          ``qif``)
        - The number of bytes written when ``f`` is given:
            - Or the number of characters for an in-memory text buffer (one with no
              encoding)
            - Or the writer's own approximate count for a file that cannot seek
            - Including an added line ending before appending to a path

    Raises:
        ValueError: If
            - ``typ`` is neither ``list``/``tuple`` nor a known format
            - a destination path's ``mode`` neither truncates, creates, nor appends
              (e.g. "r+b")
            - it appends a format other than ``csv``/``jsonl``
            - it appends to a non-empty file with ``bom`` or in a byte-order-mark/
              UTF-16/UTF-32 encoding (e.g., ``utf-8-sig`` or ``utf-16-le``)
            - it appends a ``csv`` record with a field the file's header lacks
            - a later ``csv`` record has a field the first record lacks.

        TypeError: If a writer option is given without ``f``, or ``f`` (or any writer or
            converter option) is given with ``list``/``tuple``; or a record is not a
            mapping or lacks a field the format needs (e.g., ``type`` for ``geojson``).

    Examples:
        >>> items = [{"x": 1}, {"x": 2}]
        >>>
        >>> export(items)
        [{'x': 1}, {'x': 2}]
        >>> export(items, "csv").getvalue().splitlines()
        ['x', '1', '2']
        >>> export(items, "csv", skip_header=True).getvalue().splitlines()
        ['1', '2']

    """
    result: int | ConversionOutput | Items
    kwargs = {"mode": mode, "encoding": encoding, "length": length, "bar_len": bar_len}
    _validate_writer_options(typ, f, options, chunksize=chunksize, **kwargs)

    if typ == "list":
        result = list(items)
    elif typ == "tuple":
        result = tuple(items)
    elif f is None:
        result = serialize_items(items, _require_export_format(typ), **options)
    else:
        fmt = _require_export_format(typ)
        text_encoding = _resolve_option(encoding, ENCODING)
        writer_mode = _resolve_option(mode, "wb+")

        if isinstance(f, (str, PathLike)):
            path = Path(f)
            append_mode = "a" in writer_mode
            is_append = append_mode and path.is_file() and path.stat().st_size > 0

            if not _WRITING_MODES.intersection(writer_mode):
                msg = "Export mode {!r} neither truncates, creates, nor appends"
                raise ValueError(msg.format(writer_mode))
            elif append_mode and fmt not in FILE_APPEND_FORMATS:
                msg = "The {} format does not support append mode {!r}"
                raise ValueError(msg.format(fmt, writer_mode))
            elif is_append and (
                (bom := options.get("bom")) or _has_byte_order(text_encoding)
            ):
                marker = "bom=True" if bom else f"the {text_encoding} encoding"
                msg = f"Cannot append to a non-empty file with {marker}. Write a new "
                raise ValueError(msg + "file, or append in an encoding such as utf-8.")
            elif fmt == Formats.CSV and is_append:
                items = _build_appended_rows(items, path, text_encoding)
                options["skip_header"] = True

        content = _build_content(items, fmt, text_encoding, **options)
        wargs = (f, content, writer_mode, text_encoding)
        result = _write_destination(
            *wargs,
            chunksize=_resolve_option(chunksize, None),
            length=_resolve_option(length, 0),
            bar_len=_resolve_option(bar_len, 50),
        )

    return result
