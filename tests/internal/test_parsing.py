# vim: sw=4:ts=4:expandtab
"""Provides internal tests for DotDict, conf resolution, and document parsing."""

from __future__ import annotations

from collections import namedtuple
from dataclasses import make_dataclass
from io import BytesIO, StringIO
from json import dumps
from operator import itemgetter, methodcaller
from time import gmtime
from typing import cast

import pytest
from urllib3.response import HTTPResponse

from riko.base._dotdict import DotDict, match_key
from riko.base._exceptions import InvalidPipelineError
from riko.base._funcutils import map_values
from riko.base._paths import get_path
from riko.base._sentinels import MISSING
from riko.io._sync import Fetch
from riko.parsing import documents
from riko.parsing.config import conf_is_dynamic, get_skip, normalize_conf, resolve_conf
from riko.parsing.documents import XML_PARSER, any2dict
from tests._loopback import ForwardOnly

_TERMINAL_REF = {"terminal": "rep", "type": "text"}
_IMG_ITEM = {"img": {"src": "a.png"}}
_IMG_SUBKEY = {"subkey": "img.src", "type": "text"}
SKIP_ITEM = {"content": "Some content"}
STREAMED_JSON_RECORDS = [{"id": index, "text": "x" * 100} for index in range(100)]
CASE_DUPLICATE_JSON = '{"X": [{"a": 1}], "x": [{"a": 2}]}'

DOTDICT_DELETES = [
    pytest.param(
        {"author": "bar", "title": "foo"}, "author", {"title": "foo"}, id="root"
    ),
    pytest.param(
        {"author": {"name": "bar", "url": "x.com"}},
        "author.name",
        {"author": {"url": "x.com"}},
        id="nested",
    ),
    pytest.param(
        {"a": {"b": {"c": 1, "d": 2}}}, "a.b.c", {"a": {"b": {"d": 2}}}, id="deep"
    ),
    pytest.param(
        {"author": "bar", "title": "foo"},
        "AUTHOR",
        {"title": "foo"},
        id="root-case-insensitive",
    ),
    pytest.param(
        {"a": {"b": {"c": 1, "d": 2}}},
        "A.B.C",
        {"a": {"b": {"d": 2}}},
        id="deep-case-insensitive",
    ),
    pytest.param({"author": "bar"}, "missing", {"author": "bar"}, id="missing-root"),
    pytest.param(
        {"author": {"name": "bar"}},
        "author.missing",
        {"author": {"name": "bar"}},
        id="missing-nested-key-noop",
    ),
    pytest.param(
        {"author": {"name": "bar"}},
        "missing.name",
        {"author": {"name": "bar"}},
        id="missing-intermediate-noop",
    ),
    pytest.param({"": 1, "a": 2}, "", {"a": 2}, id="empty-key"),
    pytest.param({"a.b": 1, "a": {"b": 2}}, "a.b", {"a": {"b": 2}}, id="literal"),
    pytest.param({"a": 1}, "a.b", {"a": 1}, id="through-scalar-noop"),
    pytest.param(
        {"o": {"a.b": 1, "c": 2}}, "o.a.b", {"o": {"c": 2}}, id="nested-literal"
    ),
]


DOTDICT_CONTAINS = [
    pytest.param("author.url", False, id="dotted-absent"),
    pytest.param({"subkey": "title"}, False, id="subkey-mapping"),
    pytest.param("AUTHOR.NAME", True, id="dotted-case-insensitive"),
]


DOTDICT_EQUALITY = [
    pytest.param(DotDict({"Straße": 1}), {"STRASSE": 1}, True, id="caseless"),
    pytest.param(DotDict({"1": 2}), {1: 2}, False, id="non-str-key"),
    pytest.param({1: 2}, DotDict({"1": 2}), False, id="non-str-key-reflected"),
]


MATCH_KEYS = [
    pytest.param(DotDict, "TITLE", "Title", id="dotdict"),
    pytest.param(dict, "Title", "Title", id="exact"),
    pytest.param(dict, "author", None, id="missing"),
]


# Each row: a list-index write and the rows it leaves.
LIST_INDEX_WRITES = [
    pytest.param(
        methodcaller("set", "rows.0.name", "C"),
        [{"name": "C"}, {"name": "B"}],
        id="set",
    ),
    pytest.param(
        methodcaller("delete", "rows.0.name"), [{}, {"name": "B"}], id="delete"
    ),
    pytest.param(
        methodcaller("delete", "rows.0"), [{"name": "B"}], id="delete-element"
    ),
]


NESTED_WRITES = [
    pytest.param(methodcaller("set", "a.b.c", 2), id="set"),
    pytest.param(methodcaller("set", "a.b.d", 3), id="set-new"),
    pytest.param(methodcaller("delete", "A.B.C"), id="delete"),
]


EMPTY_KEY_READS = [
    pytest.param(itemgetter(""), 1, id="getitem"),
    pytest.param(methodcaller("get", ""), 1, id="get"),
    pytest.param(dict, {"": 1}, id="dict"),
    pytest.param(repr, "{'': 1}", id="repr"),
]


# Each row: source data, path, expected read (MISSING when absent).
DOTDICT_PATH_READS = [
    pytest.param({"a.b": 1, "a": {"b": 2}}, "a.b", 1, id="literal-key-first"),
    pytest.param({"a": {"0": "x"}}, "a.0", "x", id="digit-key-on-mapping"),
    pytest.param({"a": ["x", "y"]}, "a.1", "y", id="digit-index-on-list"),
    pytest.param({"a": [{"b": 1}, {"b": 2}]}, "a.0", {"b": 1}, id="index-mapping-list"),
    pytest.param({"a": [{"b": 1}, {"B": 2}]}, "a.b", [1, 2], id="projection"),
    pytest.param({"a": [{"b": 1}, 5]}, "a.b", MISSING, id="projection-non-mapping"),
    pytest.param({"a": [[{"b": 1}]]}, "a.b", MISSING, id="projection-nested-list"),
    pytest.param(
        {"a": [{"name": 1}, {"NAME": 2}]}, "a.name", [1, 2], id="projection-long-key"
    ),
    pytest.param({"a": ["x", "y"]}, "a.-1", MISSING, id="negative-index"),
    pytest.param({"a": ["x"]}, "a.3", MISSING, id="index-out-of-range"),
    pytest.param({"a": {"": 1}}, "a.", 1, id="trailing-dot"),
    pytest.param({"a": 1}, "a.", MISSING, id="trailing-dot-on-scalar"),
    pytest.param({"": {"": 1}}, ".", 1, id="dot-only-path"),
    pytest.param({"o": {"a.b": 1}}, "o.a.b", 1, id="nested-literal-key-first"),
    pytest.param({"o": {"9" * 5000: 1}}, "o." + "9" * 5000, 1, id="long-digit-key"),
    pytest.param({"o": ["x"]}, "o." + "9" * 5000, MISSING, id="long-digit-index"),
    pytest.param({"2020": "x"}, "2020", "x", id="numeric-string-key-literal"),
    pytest.param({"Straße": 1}, "STRASSE", 1, id="caseless-key"),
    pytest.param({"a": {"b": 1}}, "a.b.z", MISSING, id="no-read-through-nested-scalar"),
    pytest.param({"a": 1}, "a.b", MISSING, id="no-read-through-scalar"),
]


# Each row: source data, path, value, expected ``asdict()``.
DOTDICT_SETS = [
    pytest.param(
        {"a.b": 1, "a": {"b": 2}}, "a.b", 3, {"a.b": 3, "a": {"b": 2}}, id="literal"
    ),
    pytest.param({"a": 1}, "a.b", 2, {"a": {"b": 2}}, id="replaces-scalar"),
    pytest.param(
        {"A": {"Name": "x"}}, "a.NAME", "y", {"A": {"Name": "y"}}, id="reuses-spelling"
    ),
    pytest.param({"Title": 1}, "TITLE", 2, {"Title": 2}, id="reuses-top-spelling"),
    pytest.param({}, "a.b.c", 1, {"a": {"b": {"c": 1}}}, id="creates-levels"),
    pytest.param({"o": {"a.b": 1}}, "o.a.b", 2, {"o": {"a.b": 2}}, id="nested-literal"),
    pytest.param(
        {"rows": ["a", "b"]}, "rows.0", "c", {"rows": ["c", "b"]}, id="list-leaf"
    ),
    pytest.param({"rows": ["a"]}, "rows.3", "c", {"rows": ["a"]}, id="list-range"),
    pytest.param(
        {"rows": [{"b": 1}]}, "rows.b", 2, {"rows": [{"b": 1}]}, id="list-projection"
    ),
]


DOTDICT_LITERAL_WRITES = [
    pytest.param(lambda d: d.update({"x.y": 1}) or d, id="update"),
    pytest.param(lambda d: d.__setitem__("x.y", 1) or d, id="setitem"),
    pytest.param(lambda d: d | {"x.y": 1}, id="or"),
]


class TestDotDict:
    @pytest.mark.parametrize(("key", "expected"), DOTDICT_CONTAINS)
    def test_contains(self, key, expected):
        d = DotDict({"Title": "foo", "author": {"name": "bar"}})
        assert (key in d) is expected

    @pytest.mark.parametrize(("make", "key", "expected"), MATCH_KEYS)
    def test_match_key_returns_the_stored_spelling(self, make, key, expected):
        assert match_key(make({"Title": 1}), key) == expected

    @pytest.mark.parametrize(("read", "expected"), EMPTY_KEY_READS)
    def test_empty_key_reads_literally(self, read, expected):
        assert read(DotDict({"": 1})) == expected

    def test_empty_key_set(self):
        d = DotDict({"a": 1})
        d[""] = 2
        assert d.asdict() == {"a": 1, "": 2}

    @pytest.mark.parametrize(("source", "key", "expected"), DOTDICT_DELETES)
    def test_delete(self, source, key, expected):
        d = DotDict(source)
        d.delete(key)
        assert d.asdict() == expected

    @pytest.mark.parametrize("nest", [dict, DotDict], ids=["dict", "dotdict"])
    @pytest.mark.parametrize("write", NESTED_WRITES)
    def test_nested_write_leaves_the_source_untouched(self, write, nest):
        typed = {"type": "text", "value": "hi"}
        source = {"a": nest({"b": {"c": 1}}), "v": typed}
        d = DotDict(source)
        write(d)
        assert source == {"a": {"b": {"c": 1}}, "v": {"type": "text", "value": "hi"}}
        assert d["v"] is typed

    @pytest.mark.parametrize(("source", "path", "expected"), DOTDICT_PATH_READS)
    def test_path_read_agrees_across_get_getitem_and_contains(
        self, source, path, expected
    ):
        d = DotDict(source)
        assert d.get(path, MISSING) == expected
        assert (path in d) is (expected is not MISSING)

        if expected is not MISSING:
            assert d[path] == expected
        else:
            with pytest.raises(KeyError):
                d[path]

    @pytest.mark.parametrize(("source", "path", "value", "expected"), DOTDICT_SETS)
    def test_set(self, source, path, value, expected):
        d = DotDict(source)
        d.set(path, value)
        assert d.asdict() == expected

    @pytest.mark.parametrize("write", DOTDICT_LITERAL_WRITES)
    def test_literal_writes_keep_dotted_keys(self, write):
        assert write(DotDict({"a": 1})).asdict() == {"a": 1, "x.y": 1}

    def test_constructor_keeps_dotted_keys(self):
        assert list(DotDict({"x.y": 1}, **{"z.w": 2})) == ["x.y", "z.w"]

    def test_update_reads_a_keys_object_like_dict_update(self):
        class Keyed:
            def keys(self):
                return ["A"]

            def __getitem__(self, key):
                return 1

        d = DotDict()
        d.update(Keyed())
        assert d.asdict() == {"A": 1}

    def test_pop_never_follows_a_path(self):
        d = DotDict({"a": {"b": 1}, "c.d": 2})
        assert (d.pop("a.b", None), d.pop("C.D")) == (None, 2)

        with pytest.raises(KeyError):
            d.pop("a.b")

    def test_asdict_converts_nested_dotdicts_and_keeps_spelling(self):
        d = DotDict({"Rows": [DotDict({"Name": 1})]})
        assert d.asdict() == {"Rows": [{"Name": 1}]}

    @pytest.mark.parametrize(("left", "right", "expected"), DOTDICT_EQUALITY)
    def test_eq_folds_only_string_keys(self, left, right, expected):
        assert (left == right) is expected

    def test_nested_read_returns_the_stored_object(self):
        nested = {"b": 1}
        assert DotDict({"a": nested})["a"] is nested

    def test_set_leaves_aliases_untouched(self):
        nested = {"b": 1}
        d: DotDict[object] = DotDict({"a": nested})
        alias = d.copy()
        d.set("a.b", 2)
        assert (nested, alias["a"], d["a"]) == ({"b": 1}, {"b": 1}, {"b": 2})

    @pytest.mark.parametrize("make", [list, tuple])
    @pytest.mark.parametrize(("write", "expected"), LIST_INDEX_WRITES)
    def test_list_index_write_copies_the_sequence(self, write, expected, make):
        rows = make([{"name": "A"}, {"name": "B"}])
        d: DotDict[object] = DotDict({"rows": rows})
        write(d)
        assert (rows, d["rows"]) == (
            make([{"name": "A"}, {"name": "B"}]),
            make(expected),
        )

    def test_a_projection_write_warns(self, caplog):
        DotDict[object]({"rows": [{"b": 1}]}).set("rows.b", 2)
        assert [r.message for r in caplog.records] == [
            "Left a sequence of 1 unchanged: 'b' is not an index in range"
        ]

    def test_typed_value_shaped_business_data_reads_literally(self):
        detail = {"type": "text/html", "value": "<b>hi</b>"}
        assert DotDict({"summary_detail": detail}).asdict() == {
            "summary_detail": detail
        }

    def test_dot_only_key_keeps_the_empty_key(self):
        assert DotDict({"": 1, ".": 2}).asdict() == {"": 1, ".": 2}

    def test_del_missing_key_raises(self):
        with pytest.raises(KeyError):
            del DotDict({"a": {"b": 1}})["a.b"]


GET_SKIPS = [
    pytest.param({"field": "content"}, SKIP_ITEM, False, id="field-present"),
    pytest.param({"field": "content"}, {}, True, id="field-missing"),
    pytest.param(
        {"field": "content"},
        {"content": "none available"},
        False,
        id="field-follows-presence-not-text",
    ),
    pytest.param({"field": "content", "include": True}, SKIP_ITEM, True, id="include"),
    pytest.param({"field": "content", "text": None}, SKIP_ITEM, False, id="null-text"),
    pytest.param({"field": "content", "text": 0}, SKIP_ITEM, False, id="zero-text"),
    pytest.param({"field": "content", "text": ""}, SKIP_ITEM, True, id="empty-text"),
    pytest.param(
        {"field": "content", "text": "other"}, SKIP_ITEM, False, id="no-match"
    ),
    pytest.param(
        {"field": "content", "text": "other", "include": True},
        SKIP_ITEM,
        True,
        id="include-no-match",
    ),
]


class TestGetSkip:
    @pytest.mark.parametrize(("skip_if", "item", "expected"), GET_SKIPS)
    def test_get_skip(self, skip_if, item, expected):
        assert get_skip(item, skip_if) is expected


# Each row: item, conf, terminal stream contents by name, expected output.
RESOLVED_CONFS = [
    pytest.param(
        None,
        {"part": _TERMINAL_REF},
        {"rep": ["x", "y"]},
        {"part": "x"},
        id="terminal-ref-supplied",
    ),
    pytest.param(
        None, _TERMINAL_REF, {"rep": ["x", "y"]}, "x", id="top-level-terminal-ref"
    ),
    pytest.param(
        None,
        {"part": _TERMINAL_REF},
        {"rep": []},
        {"part": None},
        id="terminal-ref-exhausted",
    ),
    pytest.param(
        None,
        {"part": {"Terminal": "rep", "TYPE": "text"}},
        {"other": ["x"]},
        {"part": {"terminal": "rep", "type": "text"}},
        id="terminal-ref-unsupplied",
    ),
    pytest.param(
        None,
        {"rule": [{"find": "a", "replace": _TERMINAL_REF}]},
        {"rep": ["x"]},
        {"rule": [{"find": "a", "replace": "x"}]},
        id="terminal-ref-in-rule-list",
    ),
    pytest.param(
        DotDict(_IMG_ITEM),
        {"src": _IMG_SUBKEY},
        {},
        {"src": "a.png"},
        id="dotted-subkey-dotdict-item",
    ),
    pytest.param(
        _IMG_ITEM,
        {"src": _IMG_SUBKEY},
        {},
        {"src": "a.png"},
        id="dotted-subkey-dict-item",
    ),
    pytest.param(
        None,
        {"A": {"B": {"C": 1}}},
        {},
        {"a": {"b": {"c": 1}}},
        id="keys-lowercased-when-nested",
    ),
    pytest.param(
        None,
        {"c": make_dataclass("Conf", [("Field", str)])("x")},
        {},
        {"c": {"field": "x"}},
        id="nested-dataclass-conf",
    ),
    pytest.param(
        None, {"type": "module", "value": 5}, {}, 5, id="module-value-passes-through"
    ),
    pytest.param(
        {"summary": {"type": "text/html", "value": "<b>"}},
        {"s": {"subkey": "summary", "type": "text"}},
        {},
        {"s": {"type": "text/html", "value": "<b>"}},
        id="subkey-typed-shaped-item",
    ),
    pytest.param(
        {"title": "T"}, {"x": {"SUBKEY": "title"}}, {}, {"x": "T"}, id="upper-subkey"
    ),
    pytest.param(
        None,
        {"x": {"Type": "text", "Value": "v"}},
        {},
        {"x": "v"},
        id="mixed-type-value",
    ),
    pytest.param(
        None,
        {"x": {"TERMINAL": "rep", "Type": "text"}},
        {"rep": ["r"]},
        {"x": "r"},
        id="mixed-terminal-ref",
    ),
    pytest.param(None, {"a": {1: "x"}}, {}, {"a": {"1": "x"}}, id="non-string-key"),
]


EMPTY_SUBKEY_CONFS = [
    pytest.param({"type": "text", "subkey": "", "value": "x"}, id="empty-subkey"),
    pytest.param({"s": {"type": "text", "subkey": ""}}, id="nested-empty-subkey"),
]

_EPOCH = gmtime(0)
_Pair = namedtuple("_Pair", "left right")
NORMALIZED_CONFS = [
    pytest.param(
        {"Type": "module", "Value": [{"Key": 1}]},
        {"type": "module", "value": [{"Key": 1}]},
        id="typed-value-kept-as-given",
    ),
    pytest.param({"a": (1, {"B": 2})}, {"a": [1, {"b": 2}]}, id="tuple-becomes-list"),
    pytest.param({"Title": 1, "TITLE": 2}, {"title": 2}, id="later-key-wins"),
    pytest.param({"d": _EPOCH}, {"d": _EPOCH}, id="struct-time-kept"),
    pytest.param(
        {"p": _Pair({"A": 1}, 2)}, {"p": [{"a": 1}, 2]}, id="named-tuple-becomes-list"
    ),
]


class TestResolveConf:
    @pytest.mark.parametrize(("item", "conf", "streams", "expected"), RESOLVED_CONFS)
    def test_resolves_conf(self, item, conf, streams, expected):
        terminals = map_values(iter, streams)
        parsed = resolve_conf(item, conf=normalize_conf(conf), **terminals)
        assert parsed == expected

    @pytest.mark.parametrize(("conf", "expected"), NORMALIZED_CONFS)
    def test_normalizes_conf_idempotently(self, conf, expected):
        normalized = normalize_conf(conf)
        assert normalized == expected
        assert normalize_conf(normalized) == normalized

    @pytest.mark.parametrize("conf", EMPTY_SUBKEY_CONFS)
    def test_an_empty_subkey_is_static(self, conf):
        normalized = normalize_conf(conf)
        assert not conf_is_dynamic(normalized)
        static = resolve_conf(None, conf=normalized)
        assert resolve_conf({"": "y"}, conf=normalized) == static

    def test_an_uppercase_subkey_is_dynamic(self):
        assert conf_is_dynamic(normalize_conf({"x": {"SUBKEY": "title"}}))

    def test_each_call_parses_afresh(self):
        conf = {"field": {"type": "text", "value": "x"}}
        normalized = normalize_conf(conf)
        first = resolve_conf(None, conf=normalized)
        second = resolve_conf(None, conf=normalized)
        assert first == second
        assert first is not second

    def test_a_location_value_is_left_uncast(self):
        conf = {"type": "location", "value": "isle of wight, uk"}
        assert resolve_conf(None, conf=normalize_conf(conf)) == "isle of wight, uk"

    def test_typed_value_holding_a_mapping_raises(self):
        conf = {"type": "text", "value": {"a": 1}}

        with pytest.raises(InvalidPipelineError, match="unresolved input reference"):
            resolve_conf(None, conf=normalize_conf(conf))

    def test_terminal_ref_to_a_non_stream_raises(self):
        with pytest.raises(InvalidPipelineError, match="terminal 'rep'"):
            resolve_conf(None, conf=normalize_conf({"part": _TERMINAL_REF}), rep="text")


ANY2DICT_LISTS = [
    pytest.param([{"a": 1}, None, {"b": 0}], None, None, id="list-skips-null"),
    pytest.param('[{"a": 1}, null, {"b": 0}]', "json", None, id="json-array"),
    pytest.param('{"x": [{"a": 1}, {"b": 0}]}', "json", "x", id="json-path"),
    pytest.param(
        BytesIO(b'\xef\xbb\xbf[{"a": 1}, {"b": 0}]'), "json", None, id="json-bom"
    ),
    pytest.param(
        BytesIO('[{"a": 1}, {"b": 0}]'.encode("utf-16")), "json", None, id="utf-16"
    ),
]

STREAMED_JSON_DOCUMENTS = [
    pytest.param(STREAMED_JSON_RECORDS, "", id="array"),
    pytest.param({"x": STREAMED_JSON_RECORDS}, "x", id="array-at-path"),
    pytest.param({"x": {"records": STREAMED_JSON_RECORDS}}, "x", id="mapping-at-path"),
    pytest.param({"X": STREAMED_JSON_RECORDS}, "x", id="case-insensitive-path"),
]

JSON_WITHOUT_RECORDS = [
    pytest.param("5", None, "document is the scalar 5", id="number"),
    pytest.param("true", None, "document is the scalar true", id="boolean"),
    pytest.param(
        '{"x": null}', "x", "value at 'x' is the scalar null", id="null-at-path"
    ),
    pytest.param('{"x": 1}', "y", "no value at 'y'", id="missing-path"),
    pytest.param('{"x": [1]}', "x.item", "no value at 'x.item'", id="item-path"),
    pytest.param('[{"x": 1}]', "x", "no value at 'x'", id="path-into-list"),
    pytest.param("{", None, "ERROR", id="malformed"),
]

JSON_READERS = [
    pytest.param(str, id="str"),
    pytest.param(StringIO, id="file"),
    pytest.param(
        lambda text: BytesIO(text.encode()), id="streamed", marks=pytest.mark.perf
    ),
]

STREAMED_JSON_SOURCES = [
    pytest.param(lambda url: Fetch(url, binary=True), True, id="fetched-file"),
    pytest.param(lambda url: Fetch(url, binary=False), False, id="fetched-text"),
    pytest.param(lambda url: HTTPResponse(body=BytesIO(b"[]")), True, id="http-body"),
    pytest.param(lambda url: StringIO("[]"), False, id="text"),
]

CASE_DUPLICATE_READERS = [
    pytest.param(str, [{"a": 2}], id="in-memory-takes-the-last"),
    pytest.param(lambda text: BytesIO(text.encode()), [{"a": 1}], id="streamed-first"),
]


class TestAny2dict:
    def test_any2dict_strips_xhtml_namespace_from_keys(self):
        url = get_path("capnorth.xml")

        with Fetch(url, binary=True) as f:
            result = next(any2dict(f))
            assert sorted(result) == [
                "code",
                "identifier",
                "info",
                "msgType",
                "scope",
                "sender",
                "sent",
                "status",
            ]

            assert sorted(cast("dict", result.get("info"))) == [
                "area",
                "category",
                "certainty",
                "description",
                "expires",
                "headline",
                "parameter",
                "severity",
                "urgency",
            ]

    @pytest.mark.parametrize(("content", "ext", "path"), ANY2DICT_LISTS)
    def test_any2dict_yields_list_entries(self, content, ext, path):
        result = list(any2dict(content, ext=ext, path=path))
        assert result == [{"a": 1}, {"b": 0}]

    @pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16"])
    def test_json_without_jiter_parses_with_the_standard_library(
        self, monkeypatch, encoding
    ):
        monkeypatch.setattr(documents, "jiter", None)
        content = BytesIO('[{"a": 1}, {"b": 0}]'.encode(encoding))
        assert list(any2dict(content, ext="json")) == [{"a": 1}, {"b": 0}]

    @pytest.mark.perf
    @pytest.mark.parametrize("source", [BytesIO, ForwardOnly])
    @pytest.mark.parametrize(("document", "path"), STREAMED_JSON_DOCUMENTS)
    def test_json_at_the_threshold_streams_the_same_records(
        self, monkeypatch, source, document, path
    ):
        text = dumps(document)
        monkeypatch.setattr(documents, "STREAMING_THRESHOLD_BYTES", len(text))
        streamed = list(any2dict(source(text.encode()), ext="json", path=path))
        assert streamed == list(any2dict(text, ext="json", path=path))

    @pytest.mark.parametrize("read", JSON_READERS)
    @pytest.mark.parametrize(("content", "path", "match"), JSON_WITHOUT_RECORDS)
    def test_any2dict_warns_on_json_without_records(
        self, streamed_json, riko_warnings, read, content, path, match
    ):
        assert list(any2dict(read(content), ext="json", path=path)) == []

        assert match in riko_warnings.text

    @pytest.mark.parametrize(("build", "streams"), STREAMED_JSON_SOURCES)
    def test_only_binary_sources_stream_json(self, streamed_json, build, streams):
        with build(get_path("gigs.json")) as source:
            assert (documents._get_ijson_source(source) is not None) is streams

    def test_a_small_seekable_source_is_parsed_in_memory(self):
        with Fetch(get_path("gigs.json"), binary=True) as f:
            assert documents._get_ijson_source(f) is None

    @pytest.mark.parametrize(("read", "expected"), CASE_DUPLICATE_READERS)
    def test_case_duplicate_keys_pick_a_branch_specific_value(
        self, streamed_json, read, expected
    ):
        records = any2dict(read(CASE_DUPLICATE_JSON), ext="json", path="x")
        assert list(records) == expected

    def test_any2dict_wraps_leaf_xml_root(self):
        assert list(any2dict(StringIO("<a>hi</a>"), ext="xml")) == [{"content": "hi"}]

    def test_any2dict_yields_a_dotdict_as_a_plain_dict(self):
        result = list(any2dict(DotDict({"a": {"b": 1}})))
        assert result == [{"a": {"b": 1}}]
        assert type(result[0]) is dict


class TestXmlParser:
    def test_xml_parser_does_not_resolve_entities(self):
        """
        Prevent ``XML_PARSER`` from expanding defined entities.

        With ``resolve_entities=False``, the XXE guard leaves ``&xxe;``
        unresolved instead of substituting its declared value.
        """
        etree = pytest.importorskip("lxml.etree")
        payload = b'<!DOCTYPE root [<!ENTITY xxe "SECRET">]><root>&xxe;</root>'
        tree = etree.parse(BytesIO(payload), XML_PARSER)
        assert tree.getroot().text != "SECRET"
