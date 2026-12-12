# vim: sw=4:ts=4:expandtab
"""Provides public tests that a present ``0``, ``False``, or ``""`` is never missing."""

from __future__ import annotations

from collections.abc import AsyncIterable, Iterable
from datetime import datetime
from importlib import import_module
from inspect import isawaitable
from typing import TYPE_CHECKING, Literal

import pytest

from riko.bado.itertools import alist
from riko.base._guards import is_mapping
from riko.base._paths import get_path
from riko.definitions._resource_definition import Resource
from riko.modules._decorators import processor
from riko.runtime._pipeline import Pipeline
from tests import async_test, strict_xfail

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping

    from riko.types._streams import Item

_CSV = get_path("spreadsheet.csv")
_BBC = get_path("bbc.html")
_QUOTE = get_path("quote.json")
_URL = "http://x.com"
_X0 = [{"x": 0}]
_X10 = [{"x": 1}, {"x": 0}]
_X12 = [{"x": 1}, {"x": 2}]
_XN01 = [{"x": -1}, {"x": 0}, {"x": 1}]
_X1_X_XN = [{"x": 1}, {}, {"x": -1}]
_TF = [{"x": True}, {"x": False}]
_AEM = [{"x": "a"}, {"x": ""}, {}]
_BEA = [{"x": "b"}, {"x": ""}, {}, {"x": "a"}]
_SORTED_BEA = [{}, {"x": ""}, {"x": "a"}, {"x": "b"}]
_FALSY_X = [{"x": 0}, {"x": 1}, {"x": ""}, {}]
_INT_X = {"rule": {"field": "x", "type": "int", "default": 0}}
_ABA = [{"": "a"}, {"": "b"}, {"": "a"}]
_E1_E2 = [{"": 1}, {"": 2}]
_G_FALSY = [{"g": 0}, {"g": ""}, {"g": 0}]
_AB_V = [{"": "a", "v": 1}, {"": "b", "v": 2}]
_FALSY_GV = [{"g": 0, "v": 1}, {"g": "", "v": 2}, {"g": 0, "v": 3}]
_EMPTY_KEYED = [{"": "a", "i": 0}]
_EMPTY_OTHERS = [{"": "a", "c": 1}, {"": "b", "c": 2}]
_EMPTY_JOINED = [{"": "a", "i": 0, "c": 1}]
_BY_EMPTY = {"conf": {"join_key": ""}, "other": _EMPTY_OTHERS}
_BY_OTHER = {"conf": {"other_join_key": ""}, "other": _EMPTY_OTHERS}
_MISMATCH = {"conf": {"join_key": ""}, "other": [{"": "b"}]}
_XA = [{"x": "a"}]
_BESIDE_OUT = [{"x": "a", "": "a", "c": 1}]
_SEEN = [{"x": 0, "seen": True}]
_FIELD_X = {"field": "x"}
_BY_G = {"count_key": "g"}
_NO_KEY = {"token_key": None}
_CONTENT_AB = [{"content": "a"}, {"content": "b"}]
_A_0 = {"content": "a,0"}
_CONTENT_A0 = [{"content": "a"}, {"content": "0"}]
_TIMES_0 = {"other": 0, "op": "multiply"}
_PLUS_3 = {"other": 3, "op": "add"}
_PRODUCT = [{"content": 5, "simplemath": 0}]
_TOTAL = [{"content": 0, "simplemath": 3}]
_NO_SEP = {"separator": ""}
_CONCATENATED = [{"a": 0, "b": False, "c": "", "strconcat": "0False!"}]
_REPLACED = [{"content": "a0b", "strreplace": "ab"}]
_HI = {"content": "hi"}
_EMPTY_KEY_ATTR = {"attrs": {"key": "", "value": 1}}
_URL_ITEM = {"content": _URL}
_EMPTY_NORMALIZE = {"normalize_key": ""}
_TEXT = {"type": "text"}
_DOLLARS = [{"content": 0, "currencyformat": "$0.00"}]
_YEAR = {"format": "%Y"}
_RATED = [{"content": "GBP", "exchangerate": 1}]
_FALSY_KI = [{"k": 0, "i": 1}, {"k": "", "i": 2}]
_BY_K = {"conf": {"join_key": "k"}, "other": [{"k": 0, "c": 1}, {"k": "", "c": 2}]}
_FALSY_KIC = [{"k": 0, "i": 1, "c": 1}, {"k": "", "i": 2, "c": 2}]
_A_B = {"content": "a,b"}
_EMPTY_AB = [{"": "a"}, {"": "b"}]
_EMPTY_XY = [{"": "x"}, {"": "y"}]
_XY_LEAVES = {"a": {"b": ["x", "y"]}}
_LEAVES = {"a": [{"b": 0}, {"b": False}, {"b": ""}]}
_AB_PATH = {"path": "a.b"}
_AB_PATH_EMPTY = {"path": "a.b", "token_key": ""}
_C0 = {"content": 0}
_C5 = {"content": 5}
_D0 = {"date": 0}
_AB = {"content": "a b"}
_A0B = {"content": "a0b"}
_GBP = {"content": "GBP"}
_FALLBACK = {"content": "fallback"}
_REPLACE_0 = {"rule": {"find": "0", "replace": ""}}
_AFTER_0 = {"rule": {"find": "0", "location": "after"}}
_TITLE = {"rule": {"transform": "title"}}
_EMPTY_FIELD_RULE = {"rule": {"field": "", "match": "a", "replace": "b"}}
_PRECISION_0 = {"url": _QUOTE, "precision": 0}
_TEXT_PARTS = {"part": [{"type": "text", "value": v} for v in ("", "0", "a")]}
_SUBKEYS = {"part": [*({"subkey": k} for k in "abc"), "!"]}
_ABC = {"a": 0, "b": False, "c": ""}
_DOUBLED = [{"aa": 0, "bb": False, "cc": ""}]
_RENAMES = {"a": 0, "b": "", "c": False}
_RENAMED = [{"aa": 0, "bb": "", "cc": False}]
_DOUBLE_RULES = {"rule": [{"field": f, "newval": f * 2} for f in "abc"]}
_SUBKEY_ATTRS = {"attrs": [{"key": k * 2, "value": {"subkey": k}} for k in "abc"]}
_EMPTY_TITLE = {"title": "", "pubDate": "x"}
_TITLED = [{"y:title": "", "pubDate": "x"}]
_T0_D = {"t": 0, "d": ""}
_TD = {"title": {"subkey": "t"}, "pubDate": {"subkey": "d"}}
_T0_D_OUT = [{"y:title": 0, "pubDate": ""}]
_SLUGGED_X10 = [{"x": 1, "slugify": "1"}, {"x": 0, "slugify": "0"}]
_MIXED_FALSY = [0, False, "", 1, True, 1.0]
_FALSY = _MIXED_FALSY[:3]
_FALSY_K = [{"k": k} for k in _MIXED_FALSY]
_FALSY_CONTENT = [{"content": v} for v in _FALSY]
_TYPECAST_OUT = [{"content": v, "typecast": str(v)} for v in _FALSY]
_FALSY_PAIRS = [
    {"key": k, "value": v} for k, v in zip("abc", _MIXED_FALSY, strict=False)
]
_URL_CONF = {"base": _URL, "path": "0", "param": _FALSY_PAIRS}
_FALSY_ATTRS = {"attrs": _FALSY_PAIRS}
_BUILT_URL = [f"{_URL}/0?a=0&b=False&c="]
_PARTS = ("scheme", "http"), ("netloc", "x.com"), ("path", ""), ("params", "")
_URL_PARTS = [*_PARTS, ("query", ""), ("fragment", "")]
_PARTED = [{"component": part, "": value} for part, value in _URL_PARTS]

_BESIDE = {
    "conf": {"join_key": "x", "other_join_key": ""},
    "other": [{"": "a", "c": 1}, {"x": "a", "c": 2}],
}

_TYPED_SUBKEY_PENDING = (
    "casting a typed value beside an empty subkey, as a typed value without one is "
    "cast, is not yet implemented"
)

_TYPED_START: dict[str, object] = {
    "conf": {"start": {"type": "int", "subkey": "", "value": 1}}
}
_HELLO = {"content": "hello"}
_ELLO = [{"content": "hello", "substr": "ello"}]


def _regex(text: object, match: str, replace: str, **conf: object) -> tuple:
    rule = {"field": "content", "match": match, "replace": replace}
    return {"content": text}, {"rule": [rule], **conf}


def _is(value: object, op: str = "is", field: str = "x") -> dict[str, object]:
    return {"rule": {"field": field, "op": op, "value": value}}


def _rename(field: str, newval: str) -> dict[str, object]:
    return {"rule": {"field": field, "newval": newval}}


def _sum(group_key: str) -> dict[str, object]:
    return {"sum_key": "v", "group_key": group_key}


def _sort(field: str, **rule: object) -> dict[str, object]:
    return {"rule": {"field": field, **rule}}


def _out(item: Mapping[str, object], **fields: object) -> list[dict[str, object]]:
    return [{**item, **fields}]


class _FalsyRows:
    """An iterable of rows whose truth value is ``False``."""

    def __iter__(self) -> Iterator[Item]:
        return iter(_X10)

    def __bool__(self) -> bool:
        return False


class _FalsyFunc:
    """A ``udf`` function whose truth value is ``False``."""

    def __len__(self) -> int:
        return 0

    def __call__(self, item: Item) -> dict[str, object]:
        return {**item, "seen": True}


class _FalsyCount:
    """An ``aggregate`` function whose truth value is ``False``."""

    def __len__(self) -> int:
        return 0

    def __call__(self, stream: Iterable[Item]) -> list[dict[str, int]]:
        return [{"n": len(list(stream))}]


class _Client:
    """A resource value that logs its own close and any cleanup run on it."""

    def __init__(self) -> None:
        self.log: list[str] = []

    def close(self) -> None:
        self.log.append("close")


class _FalsyCleanup:
    """A cleanup callable whose truth value is ``False``."""

    def __bool__(self) -> bool:
        return False

    def __call__(self, value: _Client) -> None:
        value.log.append("cleanup")


def _mark(item: Item, *_: object, **__: object) -> str:
    return "seen"


async def _amark(item: Item, *_: object, **__: object) -> str:
    return "seen"


def _keep(item: Item, **_: object) -> Item:
    return item


def _get_none(item: Item, *_: object, **__: object) -> None:
    return None


async def _aget_none(item: Item, *_: object, **__: object) -> None:
    return None


def _plain(value: object) -> object:
    if is_mapping(value):
        result = dict(value)
    elif isinstance(value, Iterable) and not isinstance(value, (str, bytes)):
        result = [_plain(each) for each in value]
    else:
        result = value

    return result


def _run(name: str, items: object, kwargs: dict[str, object]) -> object:
    args = () if items is None else (items,)
    return _plain(import_module(f"riko.modules.{name}").pipe(*args, **kwargs))


async def _arun(name: str, items: object, kwargs: dict[str, object]) -> object:
    args = () if items is None else (items,)
    result = import_module(f"riko.modules.{name}").async_pipe(*args, **kwargs)
    values = await alist(await result if isawaitable(result) else result)
    branches = [await alist(v) if isinstance(v, AsyncIterable) else v for v in values]
    return _plain(branches)


def _get_first(values: object) -> Mapping[str, object]:
    assert isinstance(values, list)
    first = values[0]
    assert is_mapping(first)
    return first


def _build_cleanup_pipeline(
    client: _Client, cleanup: Callable[[_Client], None] | Literal[False]
) -> Pipeline:
    resource = Resource.from_factory(lambda: client, cleanup=cleanup)
    return Pipeline().map(_keep, resources=["db"]).with_resource("db", resource)


# Each row: the module, its input, its conf, and its output.
CONF_INPUTS = [
    pytest.param(
        "count", _ABA, {"count_key": ""}, [{"a": 2}, {"b": 1}], id="count-empty-key"
    ),
    pytest.param(
        "count", _G_FALSY, _BY_G, [{"0": 2}, {"": 1}], id="count-falsy-groups"
    ),
    pytest.param("sum", _E1_E2, {"sum_key": ""}, [{"sum": 3}], id="sum-key"),
    pytest.param(
        "sum", _AB_V, _sum(""), [{"a": 1}, {"b": 2}], id="sum-empty-group-key"
    ),
    pytest.param(
        "sum", _FALSY_GV, _sum("g"), [{"0": 4}, {"": 2}], id="sum-falsy-groups"
    ),
    pytest.param(
        "uniq", [*_E1_E2[:1], *_E1_E2], {"uniq_key": ""}, _E1_E2, id="uniq-empty-key"
    ),
    pytest.param("uniq", _FALSY_K, {"uniq_key": "k"}, _FALSY_K, id="uniq-falsy-values"),
    pytest.param("sort", _E1_E2[::-1], _sort(""), _E1_E2, id="sort-empty-field"),
    pytest.param(
        "sort", _BEA, _sort("x", type="text"), _SORTED_BEA, id="sort-empty-string"
    ),
    pytest.param("sort", _X1_X_XN, _INT_X, _X1_X_XN[::-1], id="sort-zero-default"),
    pytest.param("filter", _FALSY_X, _is(0), [{"x": 0}], id="filter-is-zero"),
    pytest.param("filter", _FALSY_X, _is(""), [{"x": ""}], id="filter-is-empty"),
    pytest.param("filter", _TF, _is(False), _TF[1:], id="filter-is-false"),
    pytest.param(
        "filter", _XN01, _is(0, "greater"), _XN01[2:], id="filter-greater-than-zero"
    ),
    pytest.param(
        "filter", _AEM, _is("", "contains"), _AEM[:2], id="filter-contains-empty"
    ),
    pytest.param(
        "filter", _E1_E2, _is(1, field=""), _E1_E2[:1], id="filter-empty-field"
    ),
    pytest.param(
        "filter", _X12, {**_is(1), "permit": False}, _X12[1:], id="filter-permit-false"
    ),
    pytest.param(
        "sort", _FalsyRows(), _sort("x"), _X10[::-1], id="operator-falsy-input"
    ),
    pytest.param(
        "split", _FalsyRows(), {"splits": 1}, [_X10], id="splitter-falsy-input"
    ),
    pytest.param(
        "tokenizer", _A_B, {"token_key": ""}, _EMPTY_AB, id="tokenizer-empty-key"
    ),
    pytest.param(
        "tokenizer", _A_B, _NO_KEY, _CONTENT_AB, id="tokenizer-null-key-defaults"
    ),
    pytest.param(
        "subelement", _XY_LEAVES, _AB_PATH_EMPTY, _EMPTY_XY, id="subelement-empty-key"
    ),
    pytest.param(
        "subelement", _LEAVES, _AB_PATH, _FALSY_CONTENT, id="subelement-falsy-leaves"
    ),
    pytest.param("truncate", _X0, {"count": 0}, [], id="truncate-zero"),
    pytest.param("tail", _X0, {"count": 0}, [], id="tail-zero"),
    pytest.param("split", _X0, {"splits": 0}, [], id="split-zero"),
    pytest.param("simplemath", _C5, _TIMES_0, _PRODUCT, id="simplemath-zero-other"),
    pytest.param("simplemath", _C0, _PLUS_3, _TOTAL, id="simplemath-zero-content"),
    pytest.param(
        "slugify", _AB, _NO_SEP, _out(_AB, slugify="ab"), id="slugify-empty-separator"
    ),
    pytest.param(
        "strconcat", {}, _TEXT_PARTS, [{"strconcat": "0a"}], id="strconcat-falsy-parts"
    ),
    pytest.param(
        "strconcat", _ABC, _SUBKEYS, _CONCATENATED, id="strconcat-falsy-subkeys"
    ),
    pytest.param(
        "strreplace", _A0B, _REPLACE_0, _REPLACED, id="strreplace-empty-replace"
    ),
    pytest.param("strfind", _A0B, _AFTER_0, _out(_A0B, strfind="b"), id="strfind-zero"),
    pytest.param("refind", _A0B, _AFTER_0, _out(_A0B, refind="b"), id="refind-zero"),
    pytest.param(
        "strtransform", _C0, _TITLE, _out(_C0, strtransform="0"), id="strtransform-zero"
    ),
    pytest.param("regex", *_regex(0, "0", "z"), [{"content": "z"}], id="regex-zero"),
    pytest.param("regex", *_regex("", "^$", "X"), [{"content": "X"}], id="regex-whole"),
    pytest.param("regex", *_regex("", "^", "!"), [{"content": "!"}], id="regex-caret"),
    pytest.param(
        "regex",
        *_regex("", "^$", "X", default=_FALLBACK),
        [{"content": "X"}],
        id="regex-default-unused-when-empty-text-matches",
    ),
    pytest.param(
        "regex", {"": "a"}, _EMPTY_FIELD_RULE, [{"": "b"}], id="regex-empty-field"
    ),
    pytest.param("rename", _RENAMES, _DOUBLE_RULES, _RENAMED, id="rename-falsy-values"),
    pytest.param(
        "rename", _HI, _rename("content", ""), [{"": "hi"}], id="rename-empty-newval"
    ),
    pytest.param(
        "rename", {"": 1}, _rename("", "a"), [{"a": 1}], id="rename-empty-field"
    ),
    pytest.param(
        "itembuilder", {}, _FALSY_ATTRS, [_ABC], id="itembuilder-falsy-values"
    ),
    pytest.param(
        "itembuilder", _ABC, _SUBKEY_ATTRS, _DOUBLED, id="itembuilder-falsy-subkeys"
    ),
    pytest.param(
        "itembuilder", {}, _EMPTY_KEY_ATTR, [{"": 1}], id="itembuilder-empty-key"
    ),
    pytest.param(
        "rssitembuilder", {}, _EMPTY_TITLE, _TITLED, id="rssitembuilder-empty-title"
    ),
    pytest.param(
        "rssitembuilder", _T0_D, _TD, _T0_D_OUT, id="rssitembuilder-falsy-subkeys"
    ),
    pytest.param(
        "urlbuilder", {}, _URL_CONF, _BUILT_URL, id="urlbuilder-falsy-path-and-params"
    ),
    pytest.param(
        "urlparse", _URL_ITEM, _EMPTY_NORMALIZE, _PARTED, id="urlparse-empty-key"
    ),
    pytest.param(
        "typecast", _FALSY_CONTENT, _TEXT, _TYPECAST_OUT, id="typecast-falsy-values"
    ),
    pytest.param(
        "dateformat", _D0, _YEAR, _out(_D0, dateformat="1970"), id="dateformat-zero"
    ),
    pytest.param(
        "exchangerate", _GBP, _PRECISION_0, _RATED, id="exchangerate-zero-precision"
    ),
]

# Each row: the module, its input, keyword arguments beyond ``conf``, and its output.
CALL_INPUTS = [
    pytest.param("tokenizer", _A_0, {}, _CONTENT_A0, id="tokenizer-zero-token"),
    pytest.param("tokenizer", {"content": ""}, {}, [], id="tokenizer-empty-text"),
    pytest.param("currencyformat", _C0, {}, _DOLLARS, id="currencyformat-zero"),
    pytest.param("join", _EMPTY_KEYED, _BY_EMPTY, _EMPTY_JOINED, id="join-empty-key"),
    pytest.param(
        "join", _EMPTY_KEYED, _BY_OTHER, _EMPTY_JOINED, id="join-empty-other-key"
    ),
    pytest.param("join", [{"": "a"}], _MISMATCH, [], id="join-empty-key-mismatch"),
    pytest.param(
        "join", _XA, _BESIDE, _BESIDE_OUT, id="join-empty-other-key-beside-join-key"
    ),
    pytest.param("join", _FALSY_KI, _BY_K, _FALSY_KIC, id="join-falsy-values"),
    pytest.param("join", _X0, {"other": []}, [], id="join-empty-other"),
    pytest.param("udf", _X0, {"func": _FalsyFunc()}, _SEEN, id="udf-falsy-func"),
    pytest.param(
        "aggregate", _X0, {"func": _FalsyCount()}, [{"n": 1}], id="aggregate-falsy-func"
    ),
    pytest.param(
        "slugify", _FalsyRows(), _FIELD_X, _SLUGGED_X10, id="processor-falsy-input"
    ),
    pytest.param(
        "slugify", _AB, {"assign": ""}, [{**_AB, "": "a-b"}], id="empty-assign"
    ),
    pytest.param(
        "slugify",
        {"": "a b", "content": "c"},
        {"field": ""},
        [{"": "a b", "content": "c", "slugify": "a-b"}],
        id="empty-field",
    ),
]

MODULE_INPUTS = [
    *(
        pytest.param(name, items, {"conf": conf}, out, id=row.id, marks=row.marks)
        for row in CONF_INPUTS
        for name, items, conf, out in [row.values]
    ),
    *CALL_INPUTS,
]

# Each row: the source module, its conf, a field of its first item, and that value.
SOURCE_INPUTS = [
    pytest.param(
        "csv", {"url": _CSV, "has_header": False}, "column_1", "Member", id="csv"
    ),
    pytest.param(
        "fetchtable",
        {"url": _CSV, "sanitize": False},
        "Member",
        "Joyce",
        id="fetchtable",
    ),
    pytest.param(
        "feedautodiscovery",
        {"url": _BBC, "strict": False},
        "href",
        "greenhughes.xml",
        id="feedautodiscovery",
    ),
]

# Each row: a documented ``0`` sentinel's module, its input, its conf, and the output.
SENTINEL_INPUTS = [
    pytest.param(
        "substr",
        _HELLO,
        {"start": 1, "length": 0},
        _ELLO,
        id="substr-zero-length-is-the-remainder",
    ),
    pytest.param(
        "timeout", _X0, {"seconds": 0}, _X0, id="timeout-zero-never-times-out"
    ),
    pytest.param(
        "tokenizer",
        {"content": "a,,b, ,c"},
        {},
        [{"content": "a"}, {"content": "b"}, {"content": "c"}],
        id="tokenizer-blank-tokens-are-dropped",
    ),
]

# Each row: the ``skip_if`` rule, the item, and whether the processor skips it.
SKIP_INPUTS = [
    pytest.param({"field": "x"}, {"x": 0}, False, id="zero-is-present"),
    pytest.param({"field": "x"}, {"x": False}, False, id="false-is-present"),
    pytest.param({"field": "x"}, {"x": ""}, False, id="empty-is-present"),
    pytest.param({"field": "x"}, {"x": None}, True, id="none-is-missing"),
    pytest.param(
        {"field": "x", "include": True}, {"x": ""}, True, id="include-empty-is-present"
    ),
    pytest.param({"field": ""}, {"x": 1}, True, id="empty-field-missing"),
    pytest.param({"field": ""}, {"": 0}, False, id="empty-field-present"),
    pytest.param(
        {"field": "", "text": "some"},
        {"": "Some content"},
        True,
        id="empty-field-text-match",
    ),
]

# Each row: the resource's ``cleanup`` and what the run's cleanup does to its value.
CLEANUPS = [
    pytest.param(False, [], id="false-opts-out"),
    pytest.param(_FalsyCleanup(), ["cleanup"], id="falsy-callable-runs"),
]

NONE_PUBDATES = [pytest.param({"d": None}, id="none"), pytest.param({}, id="missing")]
ASSIGNS = [pytest.param("y", id="field"), pytest.param("", id="empty")]


class TestTruthiness:
    """
    A present ``0``, ``False``, or ``""`` is kept, never read as missing.

    Covers every module's optional conf fields that a falsy value changes, item fields
    keyed by grouping, sorting, joining, filtering, and splitting modules, ``skip_if``,
    ``assign``, empty subkeys, falsy callables and inputs, and resource cleanup.
    """

    @pytest.mark.parametrize(("name", "items", "kwargs", "expected"), MODULE_INPUTS)
    def test_a_falsy_value_is_kept(self, caplog, name, items, kwargs, expected):
        assert _run(name, items, kwargs) == expected
        assert caplog.messages == []

    @pytest.mark.parametrize(("name", "conf", "field", "expected"), SOURCE_INPUTS)
    def test_a_false_source_option_is_kept(self, name, conf, field, expected):
        assert _get_first(_run(name, None, {"conf": conf}))[field] == expected

    @pytest.mark.parametrize(("name", "items", "conf", "expected"), SENTINEL_INPUTS)
    def test_a_documented_exception_holds(self, name, items, conf, expected):
        assert _run(name, items, {"conf": conf}) == expected

    @pytest.mark.parametrize(("skip_if", "item", "skipped"), SKIP_INPUTS)
    def test_skip_if_reads_a_falsy_field_as_present(self, skip_if, item, skipped):
        [result] = processor(skip_if=skip_if)(_mark)(item, assign="seen")
        assert ("seen" not in result) is skipped

    @pytest.mark.parametrize("assign", ASSIGNS)
    def test_a_none_result_is_assigned(self, assign):
        assert list(processor(assign=assign)(_get_none)({"x": 1})) == [
            {"x": 1, assign: None}
        ]

    @strict_xfail(AssertionError, _TYPED_SUBKEY_PENDING)
    def test_a_typed_value_beside_an_empty_subkey_is_cast(self):
        assert _run("substr", _HELLO, _TYPED_START) == _ELLO

    def test_an_empty_subkey_reads_no_field(self):
        conf = {"attrs": {"key": "a", "value": {"subkey": ""}}}
        assert _run("itembuilder", {"": "y"}, {"conf": conf}) == _run(
            "itembuilder", {}, {"conf": conf}
        )

    @pytest.mark.parametrize("item", NONE_PUBDATES)
    def test_a_none_pubdate_is_dated_now(self, item):
        conf = {"title": "x", "pubDate": {"subkey": "d"}}
        built = _get_first(_run("rssitembuilder", item, {"conf": conf}))
        assert datetime.fromisoformat(str(built["pubDate"])).tzinfo is not None

    @pytest.mark.parametrize(("cleanup", "log"), CLEANUPS)
    def test_only_false_opts_out_of_cleanup(self, cleanup, log):
        client = _Client()
        assert list(_build_cleanup_pipeline(client, cleanup)(_X0))
        assert client.log == log


class TestAsyncTruthiness:
    @pytest.mark.parametrize(("name", "items", "kwargs", "expected"), MODULE_INPUTS)
    @async_test
    async def test_a_falsy_value_is_kept(self, caplog, name, items, kwargs, expected):
        assert await _arun(name, items, kwargs) == expected
        assert caplog.messages == []

    @strict_xfail(AssertionError, _TYPED_SUBKEY_PENDING)
    @async_test
    async def test_a_typed_value_beside_an_empty_subkey_is_cast(self):
        assert await _arun("substr", _HELLO, _TYPED_START) == _ELLO

    @pytest.mark.parametrize(("name", "conf", "field", "expected"), SOURCE_INPUTS)
    @async_test
    async def test_a_false_source_option_is_kept(self, name, conf, field, expected):
        first = _get_first(await _arun(name, None, {"conf": conf}))
        assert first[field] == expected

    @pytest.mark.parametrize(("name", "items", "conf", "expected"), SENTINEL_INPUTS)
    @async_test
    async def test_a_documented_exception_holds(self, name, items, conf, expected):
        assert await _arun(name, items, {"conf": conf}) == expected

    @pytest.mark.parametrize(("skip_if", "item", "skipped"), SKIP_INPUTS)
    @async_test
    async def test_skip_if_reads_a_falsy_field_as_present(self, skip_if, item, skipped):
        pipe = processor(is_async=True, skip_if=skip_if)(_amark)
        [result] = [each async for each in pipe(item, assign="seen")]
        assert ("seen" not in result) is skipped

    @pytest.mark.parametrize("assign", ASSIGNS)
    @async_test
    async def test_a_none_result_is_assigned(self, assign):
        pipe = processor(is_async=True, assign=assign)(_aget_none)
        assert [item async for item in pipe({"x": 1})] == [{"x": 1, assign: None}]

    @async_test
    async def test_an_empty_subkey_reads_no_field(self):
        conf = {"attrs": {"key": "a", "value": {"subkey": ""}}}
        assert await _arun("itembuilder", {"": "y"}, {"conf": conf}) == await _arun(
            "itembuilder", {}, {"conf": conf}
        )

    @pytest.mark.parametrize("item", NONE_PUBDATES)
    @async_test
    async def test_a_none_pubdate_is_dated_now(self, item):
        conf = {"title": "x", "pubDate": {"subkey": "d"}}
        built = _get_first(await _arun("rssitembuilder", item, {"conf": conf}))
        assert datetime.fromisoformat(str(built["pubDate"])).tzinfo is not None

    @pytest.mark.parametrize(("cleanup", "log"), CLEANUPS)
    @async_test
    async def test_only_false_opts_out_of_cleanup(self, cleanup, log):
        client = _Client()
        assert await alist(_build_cleanup_pipeline(client, cleanup)(_X0))
        assert client.log == log
