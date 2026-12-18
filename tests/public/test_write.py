# vim: sw=4:ts=4:expandtab
"""Provides public tests for write targets and for writing and exporting items."""

from __future__ import annotations

import csv
import json
import os
import re
import tempfile
from codecs import BOM_UTF8, BOM_UTF16_BE, BOM_UTF16_LE
from io import BytesIO, StringIO
from typing import TYPE_CHECKING, cast

import pytest

from riko.bado._backend import CancelScope, checkpoint
from riko.base._exceptions import InvalidPipelineError, UnsupportedTargetError
from riko.base._funcutils import map_values
from riko.definitions._nodes import ModuleNode, StreamEdge, WriteNode
from riko.definitions._targets import FileTarget
from riko.definitions._workflow_definition import Workflow
from riko.definitions._write import WriteCapabilities, WriteMode
from riko.io._async import async_get_temp_path, async_write
from riko.io._sync import get_temp_path
from riko.modules.fetchdata import pipe as fetchdata_pipe
from riko.modules.write import async_pipe, pipe
from riko.runtime._export import export, list_formats
from riko.runtime._pipeline import Pipeline
from riko.types._enums import Formats
from riko.types._workflow import Endpoint
from riko.types.modules import WriteConf
from tests import TRANSACTIONS, async_test, is_installed
from tests._lifecycle import EXPECTED, HASHED, ITEMS, VALUE, tokenized
from tests._targets import WRITE_NODE_PENDING, RecordStore

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping
    from pathlib import Path

    from riko.types._streams import AsyncStream, Item

type Split = tuple[int, ...]

_RECORDS: list[Item] = [{"x": 0, "y": "é"}, {"y": "b", "x": 1}, {"x": 2, "y": "c"}]
_SPLITS = ((3,), (0, 3), (3, 0), (1, 2), (2, 1), (1, 0, 2), (1, 1, 1))
_ENCODINGS = ("utf-8", "cp500")
_INCREMENTAL = ["csv", "jsonl"]
_SEED_TEXTS = {"csv": "y,x\r\na,0", "jsonl": '{"x": 0, "y": "a"}'}
_SEED_TAILS = {"unterminated": "", "lf": "\n", "crlf": "\r\n"}

# A seed's id, leading mark, codec, the encoding an append asks for, and its decoder.
_SEED_ENCODINGS = (
    ("utf-8", "", "utf-8", "utf-8", "utf-8"),
    ("utf-8-bom", "﻿", "utf-8", "utf-8", "utf-8-sig"),
    ("cp500", "", "cp500", "cp500", "cp500"),
)

JSON_BYTES = b'[{"x": 0}, {"x": 1}, {"x": 2}]'
WRITE_ONLY_BYTES = b'{"x": 0}\n'


PARITY_WRITES = [
    pytest.param("json", JSON_BYTES, id="json"),
    pytest.param("csv", b"x\r\n0\r\n1\r\n2\r\n", id="csv"),
]


NESTED_DOTDICT_WRITES = [
    pytest.param("json", b'[{"a": {"b": [1, {"c": 2}]}}]', id="json"),
    pytest.param("jsonl", b'{"a": {"b": [1, {"c": 2}]}}', id="jsonl"),
]


SKIPPED_TARGETS = [pytest.param({"fmt": "json", "dest": None}, id="missing-dest")]

INVALID_FORMATS = ["bogus", "list", "tuple"]


def _skipped_conf(path, conf) -> WriteConf:
    """Builds an unwritable conf aimed at ``path`` (``dest: None`` drops it)."""
    target = {"dest": path} | conf
    return cast("WriteConf", {k: v for k, v in target.items() if v is not None})


FINANCE_WRITES = [
    pytest.param("ofx", b"<OFX>", id="ofx"),
    pytest.param("qif", b"!Account", id="qif"),
]


class TestWrite:
    @pytest.mark.finance
    @pytest.mark.parametrize(("fmt", "marker"), FINANCE_WRITES)
    def test_write_module_writes_transactions(self, tmp_path, fmt, marker):
        path = tmp_path / f"out.{fmt}"
        list(pipe(TRANSACTIONS, conf=WriteConf({"dest": path, "fmt": fmt})))
        assert marker in path.read_bytes()

    @pytest.mark.finance
    @pytest.mark.parametrize(("fmt", "marker"), FINANCE_WRITES)
    @async_test
    async def test_async_write_module_writes_transactions(self, tmp_path, fmt, marker):
        path = tmp_path / f"out.{fmt}"
        result = async_pipe(TRANSACTIONS, conf=WriteConf({"dest": path, "fmt": fmt}))
        _ = [item async for item in result]
        assert marker in path.read_bytes()

    def test_sync_preserves_sequence(self, tmp_path):
        conf = WriteConf({"dest": str(tmp_path / "out.json")})
        assert list(pipe(ITEMS, conf=conf)) == ITEMS

    @async_test
    async def test_async_preserves_sequence(self, tmp_path):
        conf = WriteConf({"dest": str(tmp_path / "out.json")})
        result = async_pipe(ITEMS, conf=conf)
        assert [item async for item in result] == ITEMS

    @async_test
    async def test_async_source_is_written(self, tmp_path):
        async def source() -> AsyncStream:
            for item in ITEMS:
                yield item

        path = tmp_path / "out.json"
        result = async_pipe(source(), conf=WriteConf({"dest": path, "fmt": "json"}))
        assert [item async for item in result] == ITEMS
        assert path.read_bytes() == JSON_BYTES

    @pytest.mark.parametrize(("fmt", "expected"), PARITY_WRITES)
    @async_test
    async def test_sync_and_async_write_identical_bytes(self, tmp_path, fmt, expected):
        sync_path, async_path = tmp_path / f"sync.{fmt}", tmp_path / f"async.{fmt}"
        list(pipe(ITEMS, conf=WriteConf({"dest": sync_path, "fmt": fmt})))
        conf = WriteConf({"dest": async_path, "fmt": fmt})
        _ = [item async for item in async_pipe(ITEMS, conf=conf)]
        assert sync_path.read_bytes() == expected
        assert async_path.read_bytes() == expected

    @pytest.mark.parametrize(("fmt", "expected"), NESTED_DOTDICT_WRITES)
    def test_nested_dotdict_items(self, tmp_path, fmt, expected):
        source = tmp_path / "nested.json"
        source.write_text('[{"a": {"b": [1, {"c": 2}]}}]')
        items = list(fetchdata_pipe(conf={"url": source.as_uri()}))
        path = tmp_path / f"out.{fmt}"
        list(pipe(items, conf=WriteConf({"dest": path, "fmt": fmt})))
        assert path.read_bytes().strip() == expected

    def test_set_values_are_written_sorted_under_any_hash_seed(self, hash_seed_probes):
        expected = '"tags": ["alpha", "beta", "delta", "gamma"]'
        written = [probes["set_write"] for probes in hash_seed_probes.values()]
        assert all(expected in text for text in written)

    @pytest.mark.parametrize("conf", SKIPPED_TARGETS)
    def test_sync_bad_target_skips_but_passes_through(self, tmp_path, conf):
        path = tmp_path / "out"
        assert list(pipe(ITEMS, conf=_skipped_conf(path, conf))) == ITEMS
        assert not path.exists()

    @pytest.mark.parametrize("conf", SKIPPED_TARGETS)
    @async_test
    async def test_async_bad_target_skips_but_passes_through(self, tmp_path, conf):
        path = tmp_path / "out"
        result = async_pipe(ITEMS, conf=_skipped_conf(path, conf))
        assert [item async for item in result] == ITEMS
        assert not path.exists()

    @pytest.mark.parametrize("fmt", INVALID_FORMATS)
    def test_sync_invalid_fmt_fails(self, tmp_path, fmt):
        path = tmp_path / "out"

        with pytest.raises(ValueError, match=f"Invalid Formats: '{fmt}'"):
            list(pipe(ITEMS, conf=WriteConf({"dest": path, "fmt": fmt})))

        assert not path.exists()

    @pytest.mark.parametrize("fmt", INVALID_FORMATS)
    @async_test
    async def test_async_invalid_fmt_fails(self, tmp_path, fmt):
        path = tmp_path / "out"

        with pytest.raises(ValueError, match=f"Invalid Formats: '{fmt}'"):
            _ = [
                item
                async for item in async_pipe(
                    ITEMS, conf=WriteConf({"dest": path, "fmt": fmt})
                )
            ]

        assert not path.exists()

    def test_sync_csv_extension(self, tmp_path):
        path = tmp_path / "out.csv"
        list(pipe(ITEMS, conf=WriteConf({"dest": path})))
        assert path.read_bytes().split() == [b"x", b"0", b"1", b"2"]

    @async_test
    async def test_async_csv_extension(self, tmp_path):
        path = tmp_path / "out.csv"
        result = async_pipe(ITEMS, conf=WriteConf({"dest": path}))
        _ = [item async for item in result]
        assert path.read_bytes().split() == [b"x", b"0", b"1", b"2"]

    def test_explicit_target_overrides_extension(self, tmp_path):
        path = tmp_path / "out.csv"
        list(pipe(ITEMS, conf=WriteConf({"dest": path, "fmt": "json"})))
        assert path.read_bytes() == JSON_BYTES

    def test_unknown_extension_fails(self, tmp_path):
        path = tmp_path / "out.dat"
        path.write_bytes(b"stale")

        with pytest.raises(ValueError, match="Invalid Formats: 'dat'"):
            list(pipe(ITEMS, conf=WriteConf({"dest": path})))

        assert path.read_bytes() == b"stale"


class TestPipelineWriteDefinition:
    """The ``write`` verb validates its destination when the node is declared."""

    def test_declares_the_resolved_format_and_mode(self, tmp_path):
        pipeline = Pipeline().write(tmp_path / "out.csv", mode="append")
        node = pipeline.workflow.nodes["write-1"]
        assert isinstance(node, WriteNode)
        assert (node.fmt, node.mode, node.keys) == (Formats.CSV, WriteMode.APPEND, ())

    def test_file_rejects_keys(self, tmp_path):
        with pytest.raises(ValueError, match="forbids 'keys'"):
            Pipeline().write(tmp_path / "out.csv", keys="x")

    def test_destination_rejects_module_arguments(self, tmp_path):
        with pytest.raises(TypeError, match="not both"):
            Pipeline().write(tmp_path / "out.csv", conf=WriteConf({}))

    @pytest.mark.xfail(
        strict=True,
        raises=pytest.fail.Exception,
        reason="the write module stays reachable until write nodes execute: write() "
        "without a destination chains that module instead of requiring a destination",
    )
    def test_requires_a_destination(self):
        with pytest.raises(TypeError):
            Pipeline().write()


@WRITE_NODE_PENDING
class TestPipelineWrite:
    """The ``write`` verb at the pipeline level, once a write node can run."""

    def test_passthrough_preserves_stream(self, tmp_path):
        pipeline = Pipeline().write(tmp_path / "out.json")
        assert list(pipeline(ITEMS)) == ITEMS

    def test_passthrough_reaches_a_target_without_a_path(self):
        assert list(Pipeline().write(RecordStore())(ITEMS)) == ITEMS

    def test_writes_mid_chain(self, tmp_path):
        path = tmp_path / "out.json"
        pipeline = Pipeline().write(path).tail(conf={"count": 1})
        assert list(pipeline(ITEMS)) == [{"x": 2}]
        assert path.read_bytes() == JSON_BYTES

    def test_replace_defers_truncation_until_consumed(self, tmp_path):
        path = tmp_path / "out.jsonl"
        path.write_bytes(b'{"old": 1}\n')
        pipeline = Pipeline().write(path, mode="replace")
        assert path.read_bytes() == b'{"old": 1}\n'
        list(pipeline(ITEMS))
        assert path.read_bytes() == b'{"x": 0}\n{"x": 1}\n{"x": 2}\n'

    def test_graceful_close_finalizes_prefix(self, tmp_path):
        path = tmp_path / "out.json"
        stream = Pipeline().write(path)(ITEMS)
        next(stream)
        stream.close()
        assert path.read_bytes() == b'[{"x": 0}]'

    def test_exception_aborts(self, tmp_path):
        def seed():
            yield ITEMS[0]
            raise RuntimeError("boom")

        path = tmp_path / "out.json"

        with pytest.raises(RuntimeError, match="boom"):
            list(Pipeline().write(path)(seed()))

        assert not path.exists()

    def test_csv_writes_the_header_once(self, tmp_path):
        path = tmp_path / "out.csv"
        list(Pipeline().write(path)(ITEMS))
        assert path.read_bytes() == b"x\r\n0\r\n1\r\n2\r\n"

    def test_composes_after_a_chain(self, tmp_path):
        path = tmp_path / "out.json"
        pipeline = Pipeline.from_module("sort") | Pipeline().write(path)
        assert list(pipeline(ITEMS)) == ITEMS
        assert path.read_bytes() == JSON_BYTES

    def test_jsonl_has_no_array(self, tmp_path):
        path = tmp_path / "out.jsonl"
        list(Pipeline().write(path)(ITEMS))
        assert path.read_bytes() == b'{"x": 0}\n{"x": 1}\n{"x": 2}\n'

    def test_leaf_write_produces_one_framed_document(self, tmp_path):
        path = tmp_path / "out.json"
        pipeline = HASHED.write(path)
        assert len(list(pipeline(ITEMS))) == len(ITEMS)
        assert path.read_bytes().startswith(b"[")
        assert path.read_bytes().endswith(b"]")

    def test_write_does_not_rerun_preceding_module(self, tmp_path):
        through = list(HASHED.write(tmp_path / "out.json")(ITEMS))
        assert through == list(HASHED(ITEMS))

    def test_non_file_target_execution_unsupported(self):
        pipeline = Pipeline().write(RecordStore())

        with pytest.raises(UnsupportedTargetError, match="RecordStore"):
            list(pipeline(ITEMS))

    @pytest.mark.xfail(
        strict=True,
        raises=InvalidPipelineError,
        reason="a write node that feeds no workflow output does not execute yet",
    )
    def test_a_write_node_off_every_output_path_still_writes(self, tmp_path):
        path = tmp_path / "out.json"
        nodes = [
            ModuleNode(id="a", name="sort"),
            WriteNode(id="w", name="write", backend="file", dest=str(path)),
        ]
        edge = StreamEdge(Endpoint("a", "out"), Endpoint("w", "in"))
        outputs = {"default": Endpoint("a", "out")}
        flow = Workflow(nodes=nodes, edges=[edge], outputs=outputs)
        flow.validate()
        assert list(Pipeline(flow)(ITEMS)) == ITEMS
        assert path.read_bytes() == JSON_BYTES


class TestFormats:
    def test_format_values(self):
        assert [f.value for f in Formats] == [  # reuse-ok: get_envelope_values
            "csv",
            "geojson",
            "json",
            "jsonl",
            "ofx",
            "qif",
        ]


EXPORT_OPTIONS = [
    pytest.param("csv", {"mode": "w"}, "x,y\n1,2\n", id="csv-writer-mode"),
    pytest.param("csv", {"chunksize": 1}, "x,y\n1,2\n", id="csv-chunksize"),
    pytest.param("csv", {"skip_header": True}, "1,2\n", id="csv-converter"),
    pytest.param("json", {"encoding": "utf8"}, '[{"x": 1, "y": 2}]', id="json"),
]

WRITER_OPTIONS = [
    pytest.param("csv", {"mode": "w"}, id="mode"),
    pytest.param("csv", {"encoding": "utf8"}, id="encoding"),
    pytest.param("csv", {"chunksize": None}, id="chunksize"),
    pytest.param("csv", {"length": 0}, id="length"),
    pytest.param("csv", {"bar_len": 50}, id="bar_len"),
]

ITEM_EXPORT_OPTIONS = [
    pytest.param("list", ("out.csv",), {}, "f", id="list-destination"),
    pytest.param("tuple", (), {"skip_header": True}, "skip_header", id="tuple-option"),
    pytest.param("tuple", (), {"mode": "w"}, "mode", id="tuple-writer-option"),
    pytest.param("list", (), {"mode": "w"}, "mode", id="list-writer-option"),
    pytest.param("list", (), {"indent": 2}, "indent", id="list-converter"),
]

WHOLE_DOCUMENT_APPENDS = [
    pytest.param("json", "ab", id="json"),
    pytest.param("geojson", "a", id="geojson"),
]


class _UnseekableText(StringIO):
    """Stands in for a text stream that cannot seek, such as a pipe."""

    def seekable(self) -> bool:
        return False


# Formats appended onto a file whose last line has no line ending, and their options.
UNTERMINATED_APPENDS = [
    pytest.param("csv", {"skip_header": True}, b"x\r\n0", b"x\r\n0\n1\r\n", id="csv"),
    pytest.param("jsonl", {}, b'{"x": 0}', b'{"x": 0}\n{"x": 1}\n', id="jsonl"),
]


_APPEND_ENCODINGS = ("utf-8", "cp500")

# A jsonl append in each encoding to a file whose last line ends with or lacks a
# newline, and an empty append, which leaves an unterminated file unchanged.
ENCODED_APPENDS = [
    *(
        pytest.param(enc, tail, [{"x": 1}], id=f"{enc}-{name}")
        for enc in _APPEND_ENCODINGS
        for tail, name in (("\n", "terminated"), ("", "unterminated"))
    ),
    pytest.param("utf-8", "", [], id="empty"),
]

_MARKED_OPTIONS = (
    ("utf-16", {"encoding": "utf-16"}),
    ("utf-32", {"encoding": "utf-32"}),
    ("utf-8-sig", {"encoding": "utf-8-sig"}),
    ("utf16-alias", {"encoding": "UTF16"}),
    ("utf-16-le", {"encoding": "utf-16-le"}),
    ("utf-16-be-alias", {"encoding": "UTF_16BE"}),
    ("utf-32-be", {"encoding": "utf-32-be"}),
    ("bom", {"bom": True}),
    ("bom-utf-16-le", {"bom": True, "encoding": "utf-16-le"}),
)

# An append with ``bom``, or in a byte-order-mark or UTF-16/UTF-32 encoding, in a
# binary and a text mode.
MARKED_APPENDS = [
    pytest.param(mode, options, id=f"{name}-{mode}")
    for name, options in _MARKED_OPTIONS
    for mode in ("ab", "a")
]

_FRESH_MARKED_OPTIONS = (("utf-16", {"encoding": "utf-16"}), ("bom", {"bom": True}))
_FRESH_STATES = ((False, "missing"), (True, "empty"))

# A marked append onto a missing or an empty file, which writes one leading mark.
FRESH_MARKED_APPENDS = [
    pytest.param(options, is_empty, mode, id=f"{name}-{state}-{mode}")
    for name, options in _FRESH_MARKED_OPTIONS
    for is_empty, state in _FRESH_STATES
    for mode in ("ab", "a")
]

TEXT_CHUNKS = {"mode": "w", "chunksize": 4}

# CSV writes whose encoding or ``bom`` option adds a byte order mark, chunked or not.
BOM_WRITES = [
    pytest.param("utf-16", "utf-16", {"bom": True}, id="utf-16-bom"),
    pytest.param("utf-8", "utf-8-sig", {"bom": True}, id="utf-8-bom"),
    pytest.param("utf-16", "utf-16", {"chunksize": 4}, id="utf-16-chunked"),
    pytest.param("utf-8-sig", "utf-8-sig", {"chunksize": 4}, id="utf-8-sig-chunked"),
    pytest.param("utf-16", "utf-16", {"mode": "w"}, id="utf-16-text"),
    pytest.param("utf-16", "utf-16", TEXT_CHUNKS, id="utf-16-text-chunked"),
    pytest.param("utf-8-sig", "utf-8-sig", {"mode": "w"}, id="utf-8-sig-text"),
    pytest.param("utf-8-sig", "utf-8-sig", TEXT_CHUNKS, id="utf-8-sig-text-chunked"),
]

ACCENTED = [{"x": "\u00e9"}]

# Writes whose written byte count differs from their character or chunk count.
BYTE_COUNTS = [
    pytest.param([{"x": 1}], {"chunksize": 8}, id="short-last-chunk"),
    pytest.param(ACCENTED, {}, id="multibyte"),
    pytest.param(ACCENTED, {"mode": "w", "chunksize": 1}, id="text-chunked"),
    pytest.param(ACCENTED, {"mode": "w+", "chunksize": 1}, id="text-update-chunked"),
    pytest.param(
        ACCENTED, {"mode": "w+", "encoding": "utf-16"}, id="utf-16-text-update"
    ),
]


@pytest.fixture
def write_only_jsonl(tmp_path):
    """A jsonl file its owner may write but not read."""
    if os.geteuid() == 0:
        pytest.skip("root ignores file permissions")

    path = tmp_path / "out.jsonl"
    path.write_bytes(WRITE_ONLY_BYTES)
    path.chmod(0o200)
    yield path
    path.chmod(0o600)


class TestExportFormats:
    """``export`` serializes each format and routes its writer and converter options."""

    def test_member_and_string_export_identically(self):
        items = [{"a": 1}]
        assert (
            export(items, Formats.JSON).getvalue() == export(items, "json").getvalue()
        )

    @pytest.mark.parametrize(("typ", "kwargs", "expected"), EXPORT_OPTIONS)
    def test_routes_writer_and_converter_options(self, tmp_path, typ, kwargs, expected):
        path = tmp_path / f"out.{typ}"
        export([{"x": 1, "y": 2}], typ, str(path), **kwargs)
        assert path.read_text() == expected

    def test_finance_targets_track_csv2ofx(self):
        """``ofx``/``qif`` formats appear only when the finance extra is present."""
        finance_targets = {"ofx", "qif"}
        targets = set(list_formats())

        if is_installed("csv2ofx"):
            assert finance_targets <= targets
        else:
            assert not (finance_targets & targets)

    @pytest.mark.parametrize(
        ("typ", "kwargs", "existing", "expected"), UNTERMINATED_APPENDS
    )
    def test_append_ends_an_unterminated_last_line_first(
        self, tmp_path, typ, kwargs, existing, expected
    ):
        path = tmp_path / f"out.{typ}"
        path.write_bytes(existing)
        export([{"x": 1}], typ, str(path), mode="ab", **kwargs)
        assert path.read_bytes() == expected

    @pytest.mark.parametrize(("encoding", "tail", "items"), ENCODED_APPENDS)
    def test_append_starts_a_new_line_in_the_files_encoding(
        self, tmp_path, encoding, tail, items
    ):
        path = tmp_path / "out.jsonl"
        existing = f'{{"x": 0}}{tail}'.encode(encoding)
        path.write_bytes(existing)
        records = ['{"x": 0}', *(f'{{"x": {item["x"]}}}' for item in items)]
        expected = "".join(f"{r}\n" for r in records) if items else f'{{"x": 0}}{tail}'
        count = export(items, "jsonl", str(path), mode="ab", encoding=encoding)
        assert path.read_bytes() == expected.encode(encoding)
        assert path.read_bytes().decode(encoding).splitlines() == records
        assert count == path.stat().st_size - len(existing)

    def test_append_to_an_unreadable_file_raises(self, write_only_jsonl):
        with pytest.raises(PermissionError):
            export([{"x": 1}], "jsonl", str(write_only_jsonl), mode="ab")

        write_only_jsonl.chmod(0o600)
        assert write_only_jsonl.read_bytes() == WRITE_ONLY_BYTES

    @pytest.mark.parametrize(("mode", "options"), MARKED_APPENDS)
    def test_a_marked_append_to_a_non_empty_file_raises_before_writing(
        self, tmp_path, mode, options
    ):
        path = tmp_path / "out.csv"
        seed = "x\r\n0\r\n".encode(str(options.get("encoding", "utf-8")))
        path.write_bytes(seed)

        with pytest.raises(ValueError, match="Cannot append to a non-empty file"):
            export([{"x": 1}], "csv", str(path), mode=mode, **options)

        assert path.read_bytes() == seed

    @pytest.mark.parametrize(("options", "is_empty", "mode"), FRESH_MARKED_APPENDS)
    def test_a_marked_append_to_a_fresh_file_writes_one_mark(
        self, tmp_path, options, is_empty, mode
    ):
        whole, path = tmp_path / "whole.csv", tmp_path / "out.csv"
        export([{"x": 1}], "csv", str(whole), mode=mode.replace("a", "w"), **options)

        if is_empty:
            path.touch()

        export([{"x": 1}], "csv", str(path), mode=mode, **options)
        assert path.read_bytes() == whole.read_bytes()

    def test_an_empty_append_never_reads_the_file(self, write_only_jsonl):
        assert export([], "jsonl", str(write_only_jsonl), mode="ab") == 0
        write_only_jsonl.chmod(0o600)
        assert write_only_jsonl.read_bytes() == WRITE_ONLY_BYTES

    def test_a_mode_that_neither_truncates_creates_nor_appends_raises(self, tmp_path):
        path = tmp_path / "out.json"
        path.write_bytes(b" " * 8)

        with pytest.raises(ValueError, match="neither truncates, creates, nor appends"):
            export([{"x": 1}], "json", str(path), mode="r+b")

        assert path.read_bytes() == b" " * 8

    def test_an_open_file_ignores_the_mode_a_path_would_open_in(self):
        f = StringIO()
        assert export([{"x": 1}], "csv", f, mode="r+") == 6
        assert f.getvalue() == "x\r\n1\r\n"

    def test_indented_jsonl_raises_before_writing(self, tmp_path):
        path = tmp_path / "out.jsonl"

        with pytest.raises(ValueError, match="cannot be indented"):
            export([{"x": 1}], "jsonl", str(path), indent=2)

        assert not path.exists()

    @pytest.mark.parametrize(("items", "kwargs"), BYTE_COUNTS)
    def test_returns_the_bytes_written(self, tmp_path, items, kwargs):
        path = tmp_path / "out.json"
        assert export(items, "json", str(path), **kwargs) == path.stat().st_size
        assert json.loads(path.read_text(kwargs.get("encoding", "utf-8"))) == items

    def test_an_unseekable_file_returns_the_writers_count(self):
        f = _UnseekableText()
        assert export([{"x": 1}], "json", f) == len(f.getvalue())

    def test_returns_the_bytes_written_to_an_open_file(self, tmp_path):
        path = tmp_path / "out.json"

        with path.open("w", encoding="utf-8") as f:
            count = export([{"x": "\u00e9"}], "json", f)

        assert count == path.stat().st_size

    @pytest.mark.parametrize(("typ", "mode"), WHOLE_DOCUMENT_APPENDS)
    def test_whole_document_append_raises(self, tmp_path, typ, mode):
        path = tmp_path / f"out.{typ}"

        with pytest.raises(ValueError, match="does not support append mode"):
            export([{"x": 1}], typ, str(path), mode=mode)

        assert not path.exists()

    @pytest.mark.parametrize(("encoding", "decoder", "options"), BOM_WRITES)
    def test_a_csv_has_one_byte_order_mark(self, tmp_path, encoding, decoder, options):
        """Decoding strips the one leading mark, so the header reads plain ``x``."""
        path = tmp_path / "out.csv"
        records = [{"x": i} for i in range(6)]
        export(records, "csv", str(path), encoding=encoding, **options)
        data = path.read_bytes()
        assert data.startswith((BOM_UTF8, BOM_UTF16_LE, BOM_UTF16_BE))
        assert data.decode(decoder).splitlines() == ["x", *map(str, range(6))]

    def test_csv_append_writes_in_the_files_column_order(self, tmp_path):
        path = tmp_path / "out.csv"
        export([{"a": 1, "b": 2}], "csv", str(path))
        export([{"b": 20, "a": 10}], "csv", str(path), mode="ab", skip_header=True)
        assert path.read_bytes() == b"a,b\r\n1,2\r\n10,20\r\n"

    def test_csv_append_of_a_field_the_header_lacks_raises(self, tmp_path):
        path = tmp_path / "out.csv"
        export([{"a": 1}], "csv", str(path))

        with pytest.raises(ValueError, match=r"Cannot append fields \['c'\]"):
            export([{"c": 5}], "csv", str(path), mode="ab", skip_header=True)

        assert path.read_bytes() == b"a\r\n1\r\n"

    @pytest.mark.parametrize(("typ", "kwargs"), WRITER_OPTIONS)
    def test_writer_option_without_a_destination_raises(self, typ, kwargs):
        with pytest.raises(TypeError, match=next(iter(kwargs))):
            export([{"x": 1}], typ, **kwargs)

    @pytest.mark.parametrize(("typ", "args", "kwargs", "name"), ITEM_EXPORT_OPTIONS)
    def test_item_export_with_a_writer_option_raises(self, typ, args, kwargs, name):
        msg = f"Writer option(s) given with export type {typ}: {name}"

        with pytest.raises(TypeError, match=f"{re.escape(msg)}$"):
            export([{"x": 1}], typ, *args, **kwargs)

    def test_rejects_unknown_format(self):
        msg = "Invalid export type: 'xml'. Expected one of list, tuple, csv"

        with pytest.raises(ValueError, match=re.escape(msg)):
            export([{"x": 1}], "xml")


class TestExportPipeline:
    """``export`` accepts a ``Pipeline`` wherever it accepts a stream."""

    def test_pipeline_exports_its_items(self):
        pipeline = tokenized(VALUE)
        assert export(pipeline) == EXPECTED

    def test_pipeline_serializes(self):
        pipeline = tokenized(VALUE)
        lines = export(pipeline, Formats.CSV).getvalue().splitlines()
        assert lines == ["content", "once is 1x", "twice is 2x", "thrice is 3x"]


FINANCE_EXPORTS = [
    pytest.param("ofx", "DATA:OFXSGML", "<STMTTRN>", len(TRANSACTIONS), id="ofx-txns"),
    pytest.param("qif", "!Account", "Checking", 1, id="qif-account-header"),
]


@pytest.mark.finance
class TestExportFinance:
    """The ``ofx``/``qif`` formats, available only with the ``finance`` extra."""

    @pytest.mark.parametrize(("fmt", "prefix", "fragment", "count"), FINANCE_EXPORTS)
    def test_export_serializes_transactions(self, fmt, prefix, fragment, count):
        text = "".join(export(TRANSACTIONS, fmt))
        assert text.startswith(prefix)
        assert text.count(fragment) == count

    @pytest.mark.parametrize(("fmt", "prefix", "fragment", "count"), FINANCE_EXPORTS)
    def test_export_writes_transactions_to_a_file(
        self, tmp_path, fmt, prefix, fragment, count
    ):
        path = tmp_path / f"out.{fmt}"
        written = export(TRANSACTIONS, fmt, path)
        text = path.read_text()
        assert (text.startswith(prefix), text.count(fragment)) == (True, count)
        assert written == path.stat().st_size


ASYNC_WRITE_ITERABLES = [
    pytest.param(["a", "b"], "w", 2, b"ab", id="str-list"),
    pytest.param(iter(["a", "b"]), "w", 2, b"ab", id="str-iterator"),
    pytest.param([b"a", b"b"], "wb", 2, b"ab", id="bytes-list"),
    pytest.param(iter(["a", "é"]), "wb", 3, "aé".encode(), id="str-iterator-binary"),
    pytest.param(iter([b"a", b"b"]), "w", 2, b"ab", id="bytes-iterator-text"),
]


SPLIT_MULTIBYTE_WRITES = [
    pytest.param(iter([b"h\xc3", b"\xa9llo"]), None, id="iterator"),
    pytest.param("héllo".encode(), 2, id="bytes"),
    pytest.param(BytesIO("héllo".encode()), 2, id="bytes-io"),
]


class TestAsyncWriteIterables:
    """``async_write`` writes each ``str``/``bytes`` element of an iterable."""

    @pytest.mark.parametrize(
        ("content", "mode", "written", "expected"), ASYNC_WRITE_ITERABLES
    )
    @async_test
    async def test_async_write_writes_every_element(
        self, tmp_path, content, mode, written, expected
    ):
        path = tmp_path / "out.txt"
        assert await async_write(path, content, mode=mode) == written
        assert path.read_bytes() == expected

    @pytest.mark.parametrize(("content", "chunksize"), SPLIT_MULTIBYTE_WRITES)
    @async_test
    async def test_decodes_a_character_split_across_chunks(
        self, tmp_path, content, chunksize
    ):
        path = tmp_path / "out.txt"
        assert await async_write(path, content, mode="w", chunksize=chunksize) == 5
        assert path.read_text(encoding="utf-8") == "héllo"


class TestGetTempPath:
    """A temporary path starts unoccupied, and only a kept one survives the exit."""

    @pytest.fixture(autouse=True)
    def isolated_tempdir(self, monkeypatch, tmp_path):
        monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))

    def test_sync_path_is_kept(self):
        with get_temp_path("items.csv", delete=False) as temp_path:
            assert not temp_path.exists()
            assert temp_path.name == "items.csv"
            temp_path.write_text("x")

        assert temp_path.exists()

    @async_test
    async def test_async_path_is_kept(self):
        async with async_get_temp_path("items.csv", delete=False) as temp_path:
            assert not temp_path.exists()
            assert temp_path.name == "items.csv"
            temp_path.write_text("x")

        assert temp_path.exists()

    @async_test
    async def test_async_dir_is_removed_on_cancel(self):
        paths: list[Path] = []

        with CancelScope() as scope:
            async with async_get_temp_path("items.csv") as temp_path:
                paths.append(temp_path)
                temp_path.write_text("x")
                scope.cancel()
                await checkpoint()

        assert not paths[0].parent.exists()


class TestWriteMode:
    def test_mode_values(self):
        modes = [m.value for m in WriteMode]  # reuse-ok: get_envelope_values
        assert modes == ["append", "merge", "replace", "delete"]


class TestWriteCapabilities:
    def test_appendable_derived_from_modes(self):
        appendable = WriteCapabilities(modes=frozenset({WriteMode.APPEND}))
        unappendable = WriteCapabilities(modes=frozenset({WriteMode.REPLACE}))

        assert appendable.appendable is True
        assert unappendable.appendable is False

    def test_serializes_derived_from_format(self):
        serializing = WriteCapabilities(modes=frozenset(), fmt=Formats.CSV)
        native = WriteCapabilities(modes=frozenset())

        assert serializing.serializes is True
        assert native.serializes is False

    def test_keyed_modes_is_union(self):
        caps = WriteCapabilities(
            modes=frozenset(WriteMode),
            match_keyed_modes=frozenset({WriteMode.MERGE}),
            idempotent_modes=frozenset({WriteMode.APPEND}),
        )

        assert caps.keyed_modes == frozenset({WriteMode.MERGE, WriteMode.APPEND})

    def test_mode_sets_are_frozen_copies_of_the_input(self):
        modes, keyed = {WriteMode.APPEND, WriteMode.MERGE}, {WriteMode.MERGE}
        caps = WriteCapabilities(modes=modes, match_keyed_modes=keyed)
        modes.clear()
        keyed.add(WriteMode.APPEND)

        expected = WriteCapabilities(
            modes=frozenset({WriteMode.APPEND, WriteMode.MERGE}),
            match_keyed_modes=frozenset({WriteMode.MERGE}),
        )
        assert caps == expected
        assert hash(caps) == hash(expected)

    def test_keyed_modes_must_be_subset_of_modes(self):
        with pytest.raises(ValueError, match="not present in modes"):
            WriteCapabilities(
                modes=frozenset({WriteMode.REPLACE}),
                match_keyed_modes=frozenset({WriteMode.MERGE}),
            )

    def test_match_and_idempotent_must_not_overlap(self):
        with pytest.raises(ValueError, match="must not overlap"):
            WriteCapabilities(
                modes=frozenset({WriteMode.MERGE}),
                match_keyed_modes=frozenset({WriteMode.MERGE}),
                idempotent_modes=frozenset({WriteMode.MERGE}),
            )


class TestFileTarget:
    @pytest.mark.parametrize(
        ("dest", "appendable", "incremental"),
        [("out.csv", True, True), ("out.geojson", False, False)],
    )
    def test_target_owns_format_behavior(self, dest, appendable, incremental):
        capabilities = FileTarget(dest).get_capabilities()

        assert capabilities.serializes is True
        assert capabilities.appendable is appendable
        assert (WriteMode.APPEND in capabilities.modes) is appendable
        assert capabilities.incremental is incremental
        assert WriteMode.REPLACE in capabilities.modes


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

    return map_values(read, paths)


def _build_foreign_expected(
    typ: str, seed: bytes, decoder: str
) -> list[Mapping[str, object]]:
    seeded = _parse_records(typ, seed.decode(decoder).rstrip("\r\n") + "\n")
    cells = [map_values(str, record) for record in _RECORDS]
    plain = [{**record} for record in _RECORDS]
    return [*seeded, *(cells if typ == "csv" else plain)]


# Each appendable format in each encoding without a byte order mark.
EXPORT_APPENDS = [
    *(
        pytest.param(typ, {"encoding": encoding}, id=f"{typ}-{encoding}")
        for typ in _INCREMENTAL
        for encoding in _ENCODINGS
    )
]

# A file another tool wrote: a csv header in another column order, any line ending or
# none, and a utf-8 byte order mark or none.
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
