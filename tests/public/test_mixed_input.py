# vim: sw=4:ts=4:expandtab
"""Provides public tests that mixed and wrong-shape inputs give defined results."""

from __future__ import annotations

from decimal import Decimal
from io import StringIO
from typing import TYPE_CHECKING

import pytest

from riko.base._exceptions import InvalidPipelineError
from riko.base._guards import is_subclass
from riko.definitions._settings import ExecutionSettings
from riko.modules import filter as filter_module
from riko.modules import (
    itembuilder,
    refind,
    regex,
    rename,
    sort,
    strfind,
    strreplace,
    strtransform,
    urlbuilder,
    write,
)
from riko.runtime._export import export
from riko.types._enums import SortableCastType
from riko.types.modules import SortConf, SortConfRule
from tests import TRANSACTIONS, as_dicts, async_test, strict_xfail

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Mapping
    from pathlib import Path
    from types import ModuleType

    from riko.types._streams import Item

_CONF_PENDING = (
    "rejecting a wrongly typed conf value on a direct pipe call is not yet implemented"
)

_CSV_FLATTEN_PENDING = (
    "flattening nested mappings into dotted csv columns is not yet implemented"
)

_ITEM = {"a": "x y", "b": 1}
_DIFFERING = [{"a": 1}, {"b": 2}]
_INTS_AND_BOOLS = [{"n": 2}, {"n": True}, {"n": 0}, {"n": False}]
_INT_AND_WORD = [{"n": 1}, {"n": "a"}, {"n": 2}]
_DIFFERING_JSON = '[{"a": 1}, {"b": 2}]'
_DIFFERING_JSONL = '{"a": 1}\n{"b": 2}\n'
_NESTED = [{"n": {"a": 1}}, {"n": [1]}, {"n": "b"}]
_PAIR_MODULES = {"rename": rename, "strreplace": strreplace, "regex": regex}

_GEOJSON_EMPTY = (
    '{"type": "FeatureCollection", "features": [], "crs": {"type": "name", '
    '"properties": {"name": "urn:ogc:def:crs:OGC:1.3:CRS84"}}}'
)

_PASSTHROUGH = [{**_ITEM}]
_STRREPLACE_EMPTY = [{**_ITEM, "strreplace": ""}]

_WRONG_SHAPES = {
    "string": "a",
    "int": 1,
    "pair-list": ["a", "b"],
    "int-in-list": [1],
    "str-in-list": ["a"],
    "nested-list": [["a", "b"]],
}

_RULE_MODULES = {
    "rename": rename,
    "strreplace": strreplace,
    "filter": filter_module,
    "sort": sort,
    "strtransform": strtransform,
    "urlbuilder": urlbuilder,
    "refind": refind,
    "strfind": strfind,
}

_TYPE_ERROR_SHAPES = {"string", "pair-list", "str-in-list"}


def _build_sort_conf(typ: str | None) -> SortConf:
    kind = None if typ is None else SortableCastType(typ)
    return SortConf(rule=SortConfRule(field="n", type=kind))


def _read(output: StringIO | Iterable[str]) -> str:
    return output.getvalue() if isinstance(output, StringIO) else "".join(output)


def _build_pair_call(name: str, value: object) -> tuple[ModuleType, list, dict]:
    if name == "itembuilder":
        result = (itembuilder, [{}], {"attrs": value})
    else:
        result = (_PAIR_MODULES[name], [{**_ITEM}], {"rule": value})

    return result


# Each row: the items, the rule ``type``, and the sorted items or ``TypeError``.
SORT_INPUTS = [
    pytest.param(
        [{"n": 10}, {"n": "9"}],
        None,
        [{"n": "9"}, {"n": 10}],
        id="untyped-int-and-numeric-str",
    ),
    pytest.param(_INT_AND_WORD, None, TypeError, id="untyped-int-and-word"),
    pytest.param(
        [{"n": 2}, {"n": None}, {"x": 1}, {"n": 1}],
        None,
        [{"n": None}, {"x": 1}, {"n": 1}, {"n": 2}],
        id="untyped-none-and-missing",
    ),
    pytest.param(
        _INTS_AND_BOOLS,
        None,
        [{"n": 0}, {"n": False}, {"n": True}, {"n": 2}],
        id="untyped-bool-and-int",
    ),
    pytest.param(
        [{"n": Decimal("1.5")}, {"n": 0.5}, {"n": 1}],
        None,
        [{"n": 0.5}, {"n": 1}, {"n": Decimal("1.5")}],
        id="untyped-decimal-and-float",
    ),
    pytest.param(_NESTED, None, _NESTED, id="untyped-nested-keeps-order"),
    pytest.param(
        _INT_AND_WORD, "text", [{"n": 1}, {"n": 2}, {"n": "a"}], id="text-int-and-word"
    ),
    pytest.param(
        _INTS_AND_BOOLS,
        "text",
        [{"n": 0}, {"n": 2}, {"n": False}, {"n": True}],
        id="text-bool-and-int",
    ),
    pytest.param(
        _NESTED, "text", [{"n": [1]}, {"n": "b"}, {"n": {"a": 1}}], id="text-nested"
    ),
    pytest.param(
        _INT_AND_WORD,
        "int",
        [{"n": "a"}, {"n": 1}, {"n": 2}],
        id="int-word-is-a-filler",
    ),
    pytest.param(
        _INTS_AND_BOOLS,
        "decimal",
        [{"n": 0}, {"n": False}, {"n": True}, {"n": 2}],
        id="decimal-bool-and-int",
    ),
    pytest.param(
        [{"n": Decimal("1.5")}, {"n": 0.5}, {"n": 1}],
        "float",
        [{"n": 0.5}, {"n": 1}, {"n": Decimal("1.5")}],
        id="float-decimal-and-float",
    ),
    pytest.param(
        [{"n": 2}, {"n": None}, {"x": 1}, {"n": 1}],
        "date",
        [{"n": None}, {"x": 1}, {"n": 2}, {"n": 1}],
        id="date-same-day-numbers-tie",
    ),
    pytest.param(
        [{"n": 172800}, {"n": 0}, {"n": 86400}],
        "date",
        [{"n": 0}, {"n": 86400}, {"n": 172800}],
        id="date-numbers-a-day-apart",
    ),
    pytest.param(
        _INTS_AND_BOOLS,
        "bool",
        [{"n": 0}, {"n": False}, {"n": 2}, {"n": True}],
        id="bool-and-int",
    ),
    pytest.param(
        [{"n": {"a": 1}}, {"n": {}}],
        "bool",
        [{"n": {}}, {"n": {"a": 1}}],
        id="bool-nested",
    ),
    pytest.param(
        [{"n": [1]}, {"n": []}], "bool", [{"n": []}, {"n": [1]}], id="bool-list"
    ),
    pytest.param([], None, [], id="untyped-empty"),
    pytest.param([], "text", [], id="text-empty"),
]

# Each row: the records, the format, and the serialized text or the error raised.
EXPORT_INPUTS = [
    pytest.param([], "csv", "", id="csv-empty"),
    pytest.param([], "json", "[]", id="json-empty"),
    pytest.param([], "jsonl", "", id="jsonl-empty"),
    pytest.param([], "geojson", _GEOJSON_EMPTY, id="geojson-empty"),
    pytest.param(_DIFFERING, "json", _DIFFERING_JSON, id="json-differing-keys"),
    pytest.param(_DIFFERING, "jsonl", _DIFFERING_JSONL, id="jsonl-differing-keys"),
    pytest.param([{1: "a", "b": 2}], "csv", "1,b\r\na,2\r\n", id="csv-non-str-key"),
    pytest.param([{1: "a", "b": 2}], "json", TypeError, id="json-non-str-key"),
    pytest.param([{1: "a", "b": 2}], "jsonl", TypeError, id="jsonl-non-str-key"),
    pytest.param(_DIFFERING, "csv", ValueError, id="csv-differing-keys"),
    pytest.param(
        [{"a": {"b": 1}}],
        "csv",
        "a.b\r\n1\r\n",
        id="csv-nested",
        marks=pytest.mark.xfail(
            strict=True, raises=AssertionError, reason=_CSV_FLATTEN_PENDING
        ),
    ),
    pytest.param(
        [{"a": {"b": 1}, "c": [1, 2]}],
        "json",
        '[{"a": {"b": 1}, "c": [1, 2]}]',
        id="json-nested",
    ),
    pytest.param(
        [{"a": {"b": 1}, "c": [1, 2]}],
        "jsonl",
        '{"a": {"b": 1}, "c": [1, 2]}\n',
        id="jsonl-nested",
    ),
    pytest.param([{"a": None}], "csv", 'a\r\n""\r\n', id="csv-none-value"),
    pytest.param([{"a": None}], "json", '[{"a": null}]', id="json-none-value"),
    pytest.param([{"a": None}], "jsonl", '{"a": null}\n', id="jsonl-none-value"),
    *(
        pytest.param(items, typ, TypeError, id=f"{typ}-{name}")
        for typ in ("csv", "json", "jsonl", "geojson")
        for name, items in (("non-mapping", [1, 2]), ("none-item", [None]))
    ),
    *(
        pytest.param(items, "geojson", TypeError, id=f"geojson-{name}")
        for name, items in (
            ("no-geometry", [{"a": 1}]),
            ("differing-keys", _DIFFERING),
            ("nested", [{"a": {"b": 1}}]),
            ("none-value", [{"a": None}]),
        )
    ),
    *(
        pytest.param(
            items, typ, TypeError, id=f"{typ}-{name}", marks=pytest.mark.finance
        )
        for typ, name, items in (
            ("ofx", "no-transaction", [{"a": 1}]),
            ("ofx", "none-value", [{"a": None}]),
            ("qif", "no-transaction", [{"a": 1}]),
        )
    ),
]

# Each row: a valid first record and the format; the source then raises ``KeyError``.
UPSTREAM_INPUTS = [
    pytest.param({"type": "Point", "lat": 1, "lon": 2}, "geojson", id="geojson"),
    pytest.param({"a": 1}, "json", id="json"),
    pytest.param(TRANSACTIONS[0], "ofx", id="ofx", marks=pytest.mark.finance),
]

# Each row: the items the write module writes, the format, and the file's text or the
# error raised.
WRITE_INPUTS = [
    pytest.param([], "csv", "", id="csv-empty"),
    pytest.param([], "json", "[]", id="json-empty"),
    pytest.param([], "jsonl", "", id="jsonl-empty"),
    pytest.param(_DIFFERING, "json", _DIFFERING_JSON, id="json-differing-keys"),
    pytest.param(_DIFFERING, "jsonl", _DIFFERING_JSONL, id="jsonl-differing-keys"),
    pytest.param(_DIFFERING, "csv", ValueError, id="csv-differing-keys"),
    pytest.param(
        [{"a": {"b": 1}}],
        "csv",
        "a.b\n1\n",
        id="csv-nested",
        marks=pytest.mark.xfail(
            strict=True, raises=AssertionError, reason=_CSV_FLATTEN_PENDING
        ),
    ),
    pytest.param([{"a": {"b": 1}}], "json", '[{"a": {"b": 1}}]', id="json-nested"),
    pytest.param([{"a": {"b": 1}}], "jsonl", '{"a": {"b": 1}}\n', id="jsonl-nested"),
    pytest.param([{"a": None}], "csv", 'a\n""\n', id="csv-none-value"),
    pytest.param([{"a": None}], "json", '[{"a": null}]', id="json-none-value"),
    pytest.param([{"a": None}], "jsonl", '{"a": null}\n', id="jsonl-none-value"),
    pytest.param([1], "csv", "content\n1\n", id="csv-non-mapping"),
    pytest.param([1], "json", '[{"content": 1}]', id="json-non-mapping"),
    pytest.param([1], "jsonl", '{"content": 1}\n', id="jsonl-non-mapping"),
    *(
        pytest.param([{1: "a"}], typ, TypeError, id=f"{typ}-non-str-key")
        for typ in ("csv", "json", "jsonl")
    ),
]

# Each row: the module, its rule (or ``attrs``) value, and the items or ``TypeError``.
PAIR_INPUTS = [
    *(
        pytest.param(name, value, expected, id=f"{name}-{value_id}")
        for value_id, value in (("empty", []), ("none", None))
        for name, expected in (
            ("rename", _PASSTHROUGH),
            ("strreplace", _STRREPLACE_EMPTY),
            ("regex", _PASSTHROUGH),
            ("itembuilder", [{}]),
        )
    ),
    *(
        pytest.param(name, value, TypeError, id=f"{name}-{value_id}")
        for name in ("regex", "itembuilder")
        for value_id, value in _WRONG_SHAPES.items()
    ),
    pytest.param("regex", {}, TypeError, id="regex-missing-key"),
    pytest.param("rename", {}, TypeError, id="rename-missing-key"),
    pytest.param("itembuilder", {}, TypeError, id="itembuilder-missing-key"),
    pytest.param("strreplace", {}, TypeError, id="strreplace-missing-key"),
]


def _build_rule_call(name: str, value: object) -> tuple[ModuleType, dict]:
    if name == "urlbuilder":
        conf = {"base": "http://example.com", "param": value}
    else:
        conf = {"rule": value}

    return _RULE_MODULES[name], conf


# Each row: the module and a rule of the wrong shape, which a direct call should reject.
RULE_SHAPE_INPUTS = [
    pytest.param(
        name,
        value,
        id=f"{name}-{value_id}",
        marks=strict_xfail(AttributeError, _CONF_PENDING),
    )
    for name in _RULE_MODULES
    for value_id, value in _WRONG_SHAPES.items()
    if name not in {"refind", "strfind"} or value_id not in _TYPE_ERROR_SHAPES
]

# Each row: the execution ``overrides`` and the frozen overrides or ``TypeError``.
OVERRIDE_INPUTS = [
    pytest.param({}, {}, id="empty"),
    pytest.param({"branch_buffer": None}, {}, id="none-value-removes"),
    pytest.param({"branch_buffer": "x"}, TypeError, id="wrong-value-type"),
    pytest.param([("branch_buffer", 1)], TypeError, id="pair-list"),
    pytest.param("branch_buffer", TypeError, id="string"),
    pytest.param(1, TypeError, id="int"),
    pytest.param([1], TypeError, id="unindexable-pairs"),
]


class TestMixedInput:
    @pytest.mark.parametrize(("items", "typ", "expected"), SORT_INPUTS)
    def test_sort_gives_a_defined_order_or_a_type_error(self, items, typ, expected):
        conf = _build_sort_conf(typ)

        if expected is TypeError:
            with pytest.raises(TypeError):
                list(sort.pipe(items, conf=conf))
        else:
            assert as_dicts(sort.pipe(items, conf=conf)) == expected

    @pytest.mark.parametrize(("items", "typ", "expected"), EXPORT_INPUTS)
    def test_export_gives_defined_text_or_an_error(self, items, typ, expected):
        if is_subclass(expected, Exception):
            with pytest.raises(expected):
                _read(export(items, typ))
        else:
            assert _read(export(items, typ)) == expected

    @pytest.mark.parametrize(("items", "typ", "expected"), WRITE_INPUTS)
    def test_write_module_gives_a_defined_file_or_an_error(
        self, tmp_path: Path, items, typ, expected
    ):
        dest = tmp_path / f"out.{typ}"

        if is_subclass(expected, Exception):
            with pytest.raises(expected):
                list(write.pipe(items, conf={"dest": dest}))
        else:
            list(write.pipe(items, conf={"dest": dest}))
            assert dest.read_text() == expected

    @pytest.mark.parametrize(("name", "value", "expected"), PAIR_INPUTS)
    def test_pair_rules_give_defined_items_or_a_type_error(self, name, value, expected):
        module, items, conf = _build_pair_call(name, value)

        if expected is TypeError:
            with pytest.raises(TypeError):
                list(module.pipe(items, conf=conf))
        else:
            assert as_dicts(module.pipe(items, conf=conf)) == expected

    @pytest.mark.parametrize(("overrides", "expected"), OVERRIDE_INPUTS)
    def test_execution_overrides_freeze_or_raise_a_type_error(
        self, overrides: Mapping[str, object], expected
    ):
        if expected is TypeError:
            with pytest.raises(TypeError):
                ExecutionSettings(overrides=overrides)
        else:
            assert ExecutionSettings(overrides=overrides).overrides == expected

    @pytest.mark.parametrize(("first", "typ"), UPSTREAM_INPUTS)
    def test_export_keeps_its_source_error(self, first, typ):
        error = KeyError("upstream")

        def gen_items() -> Iterator[Item]:
            yield first
            raise error

        with pytest.raises(KeyError) as raised:
            _read(export(gen_items(), typ))

        assert raised.value is error

    @pytest.mark.parametrize(("name", "value"), RULE_SHAPE_INPUTS)
    def test_wrong_rule_shapes_are_rejected(self, name, value):
        module, conf = _build_rule_call(name, value)

        with pytest.raises(InvalidPipelineError):
            list(module.pipe([{**_ITEM}], conf=conf))


class TestAsyncMixedInput:
    @pytest.mark.parametrize(("items", "typ", "expected"), SORT_INPUTS)
    @async_test
    async def test_sort_gives_a_defined_order_or_a_type_error(
        self, items, typ, expected
    ):
        conf = _build_sort_conf(typ)

        if expected is TypeError:
            with pytest.raises(TypeError):
                _ = [item async for item in sort.async_pipe(items, conf=conf)]
        else:
            sorted_items = [item async for item in sort.async_pipe(items, conf=conf)]
            assert as_dicts(sorted_items) == expected

    @pytest.mark.parametrize(("items", "typ", "expected"), WRITE_INPUTS)
    @async_test
    async def test_write_module_gives_a_defined_file_or_an_error(
        self, tmp_path: Path, items, typ, expected
    ):
        dest = tmp_path / f"out.{typ}"

        if is_subclass(expected, Exception):
            with pytest.raises(expected):
                _ = [
                    item async for item in write.async_pipe(items, conf={"dest": dest})
                ]
        else:
            _ = [item async for item in write.async_pipe(items, conf={"dest": dest})]
            assert dest.read_text() == expected

    @pytest.mark.parametrize(("name", "value", "expected"), PAIR_INPUTS)
    @async_test
    async def test_pair_rules_give_defined_items_or_a_type_error(
        self, name, value, expected
    ):
        module, items, conf = _build_pair_call(name, value)

        if expected is TypeError:
            with pytest.raises(TypeError):
                _ = [item async for item in module.async_pipe(items, conf=conf)]
        else:
            built = [item async for item in module.async_pipe(items, conf=conf)]
            assert as_dicts(built) == expected

    @pytest.mark.parametrize(("name", "value"), RULE_SHAPE_INPUTS)
    @async_test
    async def test_wrong_rule_shapes_are_rejected(self, name, value):
        module, conf = _build_rule_call(name, value)

        with pytest.raises(InvalidPipelineError):
            _ = [item async for item in module.async_pipe([{**_ITEM}], conf=conf)]
