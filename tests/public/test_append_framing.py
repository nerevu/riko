# vim: sw=4:ts=4:expandtab
"""Provides public tests that appending items frames a file like one whole write."""

from __future__ import annotations

import csv
import json
from typing import TYPE_CHECKING

import pytest

from riko.modules.write import async_pipe, pipe
from riko.runtime._export import export
from riko.runtime._pipeline import Pipeline
from riko.types.modules import WriteConf
from tests import async_test
from tests._targets import WRITE_NODE_PENDING

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping
    from pathlib import Path

    from riko.types._streams import Item

type Split = tuple[int, ...]

_RECORDS: list[Item] = [{"x": 0, "y": "é"}, {"y": "b", "x": 1}, {"x": 2, "y": "c"}]
_SPLITS = ((3,), (0, 3), (3, 0), (1, 2), (2, 1), (1, 0, 2), (1, 1, 1))
_ENCODINGS = ("utf-8", "utf-8-sig", "utf-16", "utf-16-le", "utf-16-be")
_INCREMENTAL = ["csv", "jsonl"]
_SEED_TEXTS = {"csv": "y,x\r\na,0", "jsonl": '{"x": 0, "y": "a"}'}
_SEED_TAILS = {"unterminated": "", "lf": "\n", "crlf": "\r\n"}

# A seed's id, leading mark, codec, the encoding an append asks for, and its decoder.
_SEED_ENCODINGS = (
    ("utf-8", "", "utf-8", "utf-8", "utf-8"),
    ("utf-8-bom", "﻿", "utf-8", "utf-8", "utf-8-sig"),
    ("utf-16-le-bom", "﻿", "utf-16-le", "utf-16", "utf-16"),
    ("utf-16-be-bom", "﻿", "utf-16-be", "utf-16", "utf-16"),
    ("utf-16-le", "", "utf-16-le", "utf-16-le", "utf-16-le"),
)


def _gen_chunks(split: Split) -> Iterator[list[Item]]:
    start = 0

    for count in split:
        yield _RECORDS[start : start + count]
        start += count


def _gen_appends(
    paths: dict[Split, Path], seed: bytes | None = None
) -> Iterator[tuple[Path, list[Item]]]:
    for split, path in paths.items():
        if seed is not None:
            path.write_bytes(seed)

        for chunk in _gen_chunks(split):
            yield path, chunk


def _get_split_paths(tmp_path: Path, typ: str) -> dict[Split, Path]:
    return {split: tmp_path / f"{'-'.join(map(str, split))}.{typ}" for split in _SPLITS}


def _read_splits(paths: dict[Split, Path]) -> dict[Split, bytes]:
    return {split: p.read_bytes() if p.exists() else b"" for split, p in paths.items()}


def _parse_records(typ: str, text: str) -> list[Mapping[str, object]]:
    """Parses framed text, which has one leading mark at most and no blank lines."""
    lines = text.splitlines()
    assert "﻿" not in text
    assert text.endswith("\n")
    assert all(lines)
    rows = csv.DictReader(lines) if typ == "csv" else map(json.loads, lines)
    return [*rows]


def _read_foreign_splits(
    paths: dict[Split, Path], typ: str, decoder: str
) -> dict[Split, list[Mapping[str, object]]]:
    def read(path: Path) -> list[Mapping[str, object]]:
        return _parse_records(typ, path.read_bytes().decode(decoder))

    return {split: read(path) for split, path in paths.items()}


def _build_foreign_expected(
    typ: str, seed: bytes, decoder: str
) -> list[Mapping[str, object]]:
    seeded = _parse_records(typ, seed.decode(decoder).rstrip("\r\n") + "\n")
    cells = [{key: str(value) for key, value in record.items()} for record in _RECORDS]
    plain = [{**record} for record in _RECORDS]
    return [*seeded, *(cells if typ == "csv" else plain)]


# Each appendable format in each encoding, plus a csv whose ``bom`` option adds a mark.
EXPORT_APPENDS = [
    *(
        pytest.param(typ, {"encoding": encoding}, id=f"{typ}-{encoding}")
        for typ in _INCREMENTAL
        for encoding in _ENCODINGS
    ),
    pytest.param("csv", {"bom": True}, id="csv-bom"),
    pytest.param("csv", {"bom": True, "encoding": "utf-16-le"}, id="csv-bom-utf-16-le"),
]

# A file another tool wrote: a csv header in another column order, any line ending or
# none, and a byte order mark or none, in either utf-16 byte order.
FOREIGN_APPENDS = [
    pytest.param(
        typ,
        f"{mark}{text}{tail}".encode(codec),
        encoding,
        decoder,
        id=f"{typ}-{seed_id}-{tail_id}",
    )
    for typ, text in _SEED_TEXTS.items()
    for tail_id, tail in _SEED_TAILS.items()
    for seed_id, mark, codec, encoding, decoder in _SEED_ENCODINGS
]

# The foreign files a writer without an encoding option appends to.
UTF8_FOREIGN_APPENDS = [
    param for param in FOREIGN_APPENDS if param.values[2] == "utf-8"
]


class TestAppendFraming:
    """Splitting records across appends writes the bytes one whole write would."""

    @pytest.mark.parametrize("binary", [True, False], ids=["binary", "text"])
    @pytest.mark.parametrize("onto_absent", [False, True], ids=["replace", "absent"])
    @pytest.mark.parametrize(("typ", "options"), EXPORT_APPENDS)
    def test_export_appends_frame_like_one_write(
        self, tmp_path, typ, options, onto_absent, binary
    ):
        suffix = "b" if binary else ""
        whole = tmp_path / f"whole.{typ}"
        export(_RECORDS, typ, str(whole), mode=f"w{suffix}", **options)
        paths = _get_split_paths(tmp_path, typ)

        for split, path in paths.items():
            modes = [f"a{suffix}"] * len(split)
            modes[0] = modes[0] if onto_absent else f"w{suffix}"

            for chunk, mode in zip(_gen_chunks(split), modes, strict=True):
                export(chunk, typ, str(path), mode=mode, **options)

        assert _read_splits(paths) == dict.fromkeys(_SPLITS, whole.read_bytes())

    @pytest.mark.parametrize("typ", _INCREMENTAL)
    def test_write_module_appends_frame_like_one_write(self, tmp_path, typ):
        whole = tmp_path / f"whole.{typ}"
        list(pipe(_RECORDS, conf=WriteConf({"dest": whole})))
        paths = _get_split_paths(tmp_path, typ)

        for path, chunk in _gen_appends(paths):
            list(pipe(chunk, conf=WriteConf({"dest": path, "mode": "ab"})))

        assert _read_splits(paths) == dict.fromkeys(_SPLITS, whole.read_bytes())

    @pytest.mark.parametrize("binary", [True, False], ids=["binary", "text"])
    @pytest.mark.parametrize(("typ", "seed", "encoding", "decoder"), FOREIGN_APPENDS)
    def test_export_appends_onto_a_foreign_file(
        self, tmp_path, typ, seed, encoding, decoder, binary
    ):
        paths, mode = _get_split_paths(tmp_path, typ), "ab" if binary else "a"

        for path, chunk in _gen_appends(paths, seed):
            export(chunk, typ, str(path), mode=mode, encoding=encoding)

        expected = _build_foreign_expected(typ, seed, decoder)
        assert _read_foreign_splits(paths, typ, decoder) == dict.fromkeys(
            _SPLITS, expected
        )

    @pytest.mark.parametrize(
        ("typ", "seed", "encoding", "decoder"), UTF8_FOREIGN_APPENDS
    )
    def test_write_module_appends_onto_a_foreign_file(
        self, tmp_path, typ, seed, encoding, decoder
    ):
        paths = _get_split_paths(tmp_path, typ)

        for path, chunk in _gen_appends(paths, seed):
            list(pipe(chunk, conf=WriteConf({"dest": path, "mode": "ab"})))

        expected = _build_foreign_expected(typ, seed, decoder)
        assert _read_foreign_splits(paths, typ, decoder) == dict.fromkeys(
            _SPLITS, expected
        )

    @WRITE_NODE_PENDING
    @pytest.mark.parametrize("typ", _INCREMENTAL)
    def test_pipeline_write_appends_frame_like_one_write(self, tmp_path, typ):
        whole = tmp_path / f"whole.{typ}"
        list(Pipeline().write(whole)(_RECORDS))
        paths = _get_split_paths(tmp_path, typ)

        for path, chunk in _gen_appends(paths):
            list(Pipeline().write(path, mode="append")(chunk))

        assert _read_splits(paths) == dict.fromkeys(_SPLITS, whole.read_bytes())

    @WRITE_NODE_PENDING
    @pytest.mark.parametrize(
        ("typ", "seed", "encoding", "decoder"), UTF8_FOREIGN_APPENDS
    )
    def test_pipeline_write_appends_onto_a_foreign_file(
        self, tmp_path, typ, seed, encoding, decoder
    ):
        paths = _get_split_paths(tmp_path, typ)

        for path, chunk in _gen_appends(paths, seed):
            list(Pipeline().write(path, mode="append")(chunk))

        expected = _build_foreign_expected(typ, seed, decoder)
        assert _read_foreign_splits(paths, typ, decoder) == dict.fromkeys(
            _SPLITS, expected
        )


class TestAsyncAppendFraming:
    """Async writers frame split appends like one whole write too."""

    @pytest.mark.parametrize("typ", _INCREMENTAL)
    @async_test
    async def test_write_module_appends_frame_like_one_write(self, tmp_path, typ):
        whole = tmp_path / f"whole.{typ}"
        _ = [
            item async for item in async_pipe(_RECORDS, conf=WriteConf({"dest": whole}))
        ]
        paths = _get_split_paths(tmp_path, typ)

        for path, chunk in _gen_appends(paths):
            conf = WriteConf({"dest": path, "mode": "ab"})
            _ = [item async for item in async_pipe(chunk, conf=conf)]

        assert _read_splits(paths) == dict.fromkeys(_SPLITS, whole.read_bytes())

    @pytest.mark.parametrize(
        ("typ", "seed", "encoding", "decoder"), UTF8_FOREIGN_APPENDS
    )
    @async_test
    async def test_write_module_appends_onto_a_foreign_file(
        self, tmp_path, typ, seed, encoding, decoder
    ):
        paths = _get_split_paths(tmp_path, typ)

        for path, chunk in _gen_appends(paths, seed):
            conf = WriteConf({"dest": path, "mode": "ab"})
            _ = [item async for item in async_pipe(chunk, conf=conf)]

        expected = _build_foreign_expected(typ, seed, decoder)
        assert _read_foreign_splits(paths, typ, decoder) == dict.fromkeys(
            _SPLITS, expected
        )
