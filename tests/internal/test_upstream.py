# vim: sw=4:ts=4:expandtab
"""
Provides internal tests for dependency defects that riko works around.

Each test calls the dependency directly and asserts the behavior riko needs, so it
fails until the dependency fixes the defect. A strict xfail then passes unexpectedly
and fails the run, which marks the riko workaround as ready to delete.
"""

from __future__ import annotations

from importlib.resources import files
from io import BytesIO, StringIO, UnsupportedOperation
from typing import TYPE_CHECKING

import pytest
from meza import convert as cv
from meza.fntools import Objectify, chunk
from meza.io import IterStringIO, Reencoder, read_csv, write

from tests import async_test

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from _pytest.mark import ParameterSet


def _reencoder_row(
    data: bytes,
    fromenc: str,
    expected: str,
    error: type[Exception],
    *,
    n: int | None = None,
    id: str,
) -> ParameterSet:
    reason = "meza's Reencoder does not decode this source correctly"
    mark = pytest.mark.xfail(strict=True, raises=error, reason=reason)
    return pytest.param(data, fromenc, n, expected, marks=mark, id=id)


_REENCODER_CASES = [
    _reencoder_row(b"hi\n", "latin-1", "hi\n", UnicodeEncodeError, id="bom-latin-1"),
    _reencoder_row(
        "a\n".encode("utf-16"), "utf-16", "a\n", UnicodeError, id="bom-utf-16"
    ),
    _reencoder_row(
        "a\nb\n".encode("utf-16-le"),
        "utf-16-le",
        "a\nb\n",
        AssertionError,
        id="utf-16-le",
    ),
    _reencoder_row(b"abcdef\n", "utf-8", "ab", AssertionError, n=2, id="read-n"),
]


class TestMeza:
    """meza behaviors that riko currently works around."""

    @pytest.mark.parametrize(("data", "fromenc", "n", "expected"), _REENCODER_CASES)
    def test_reencoder_decodes_with_bom_removal(self, data, fromenc, n, expected):
        f = BytesIO(data)
        reencoder = Reencoder(f, fromenc=fromenc, remove_BOM=True, decode=True)
        assert reencoder.read(n) == expected

    @pytest.mark.xfail(
        strict=True,
        raises=RuntimeError,
        reason="meza's read_csv raises on an empty source",
    )
    def test_read_csv_yields_nothing_for_an_empty_source(self):
        assert list(read_csv(StringIO(""))) == []

    @pytest.mark.xfail(
        strict=True,
        raises=AssertionError,
        reason="meza's Reencoder does not close its source",
    )
    def test_reencoder_close_closes_its_source(self):
        f = BytesIO(b"x\n")
        Reencoder(f, decode=True).close()
        assert f.closed

    @pytest.mark.xfail(
        strict=True, raises=TypeError, reason="meza's Objectify has no length"
    )
    def test_objectify_has_a_length(self):
        assert len(Objectify({"a": 1})) == 1  # pyright: ignore[reportArgumentType]

    @pytest.mark.xfail(
        strict=True,
        raises=TypeError,
        reason="meza's IterStringIO does not support the buffer protocol",
    )
    def test_iterstringio_supports_the_buffer_protocol(self):
        stream = IterStringIO(iter(["ab", "c"]))
        assert bytes(stream) == b"abc"  # pyright: ignore[reportArgumentType]

    @pytest.mark.xfail(
        strict=True, raises=AssertionError, reason="meza does not ship type information"
    )
    def test_meza_ships_type_information(self):
        assert (files("meza") / "py.typed").is_file()

    @pytest.mark.xfail(
        strict=True,
        raises=AssertionError,
        reason="meza's records2json writes sets in hash order",
    )
    def test_records2json_writes_sets_sorted(self):
        assert cv.records2json([{"t": {1, 8}}]).read() == '[{"t": [1, 8]}]'

    @pytest.mark.xfail(
        strict=True,
        raises=AssertionError,
        reason="meza's chunk splits a str into lists of characters",
    )
    def test_chunk_splits_a_str_into_strs(self):
        assert list(chunk("abcdef", 3)) == ["abc", "def"]

    @pytest.mark.xfail(
        strict=True,
        raises=AssertionError,
        reason="meza's write counts characters and whole chunks, not bytes",
    )
    def test_write_returns_the_bytes_written(self, tmp_path):
        path = tmp_path / "out.txt"
        assert write(str(path), StringIO("\u00e9"), chunksize=8) == 2

    @pytest.mark.xfail(
        strict=True,
        raises=AssertionError,
        reason="meza's write encodes each chunk apart, so each gets a byte order mark",
    )
    def test_chunked_write_has_one_byte_order_mark(self, tmp_path):
        path = tmp_path / "out.txt"
        write(str(path), StringIO("abcdefgh"), encoding="utf-16", chunksize=4)
        assert path.read_bytes() == "abcdefgh".encode("utf-16")

    @pytest.mark.xfail(
        strict=True,
        raises=AssertionError,
        reason="meza's records2csv adds a byte order mark the encoding also writes",
    )
    def test_records2csv_leaves_the_mark_to_an_encoding_that_writes_one(self):
        content = cv.records2csv([{"x": 1}], encoding="utf-16", bom=True)
        assert not content.getvalue().startswith("\ufeff")

    @pytest.mark.xfail(
        strict=True,
        raises=UnsupportedOperation,
        reason="meza's write decodes each bytes chunk apart for a text-mode file",
    )
    def test_chunked_bytes_write_to_a_text_file_keeps_multibyte_characters(
        self, tmp_path
    ):
        path = tmp_path / "out.txt"
        write(str(path), BytesIO("\u00e9".encode()), "w", chunksize=1)
        assert path.read_text(encoding="utf-8") == "\u00e9"


async def _gen_tracked(closes: list[str]) -> AsyncIterator[int]:
    try:
        yield 1
        yield 2
    finally:
        closes.append("inner")


class TestAnyio:
    """anyio behaviors that riko currently works around."""

    @pytest.mark.xfail(
        strict=True,
        raises=AssertionError,
        reason="anyio's chain leaves the iterable it is reading open when closed",
    )
    @async_test
    async def test_chain_aclose_closes_the_iterable_it_is_reading(self):
        chain = pytest.importorskip("anyio.itertools").chain
        closes: list[str] = []
        stream = chain([0], _gen_tracked(closes))
        await anext(stream)
        await anext(stream)
        await stream.aclose()
        assert closes == ["inner"]
