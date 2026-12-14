"""
Smoke-tests reuse_forms.py on in-memory helper functions.

Run after editing the tidy scripts:

    uv run --active --no-sync pytest .claude/skills/tidy/test_reuse_forms.py --no-cov
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import reuse_forms

MAP_VALUES = """\
def map_values(func, item, non_null: bool = False, **kwargs):
    \"\"\"Maps values.\"\"\"
    if non_null:
        result = {
            key: func(value, **kwargs)
            for key, value in item.items()
            if value is not None
        }
    else:
        result = {key: func(value, **kwargs) for key, value in item.items()}
    return result
"""
MAP_KEYS_AND_VALUES = """\
def map_keys_and_values(key_func, value_func, item, non_null=False):
    if non_null:
        result = {key_func(k): value_func(v) for k, v in item.items() if v is not None}
    else:
        result = {key_func(k): value_func(v) for k, v in item.items()}
    return result
"""
KWARGS_ONLY = """\
def call_it(func, value, **kwargs):
    return func(value, **kwargs)
"""
PLAIN = """\
def double(value):
    return value * 2
"""
THREE_FLAGS = """\
def pick(value, a=False, b=False, c=False):
    return (value if a else None, value if b else None, value if c else None)
"""
REBOUND = """\
def rebind(value, flag=False):
    flag = not flag
    return value if flag else None
"""
STRICT = """\
def f(value, strict=False):
    if (value is None) or (strict and not value):
        raise TypeError("x")
    return value
"""
KEEP = """\
def g(items, keep=None):
    return [x for x in items if x is not keep]
"""
UNUSED_SPLAT = """\
def count(*args):
    return len(args)
"""
GUARD_ONLY = """\
def check(value, strict=False):
    if strict:
        raise TypeError(value)
"""
FILTER_FLAG = """\
def keep_present(items, non_null=False):
    return [x for x in items if not non_null or x is not None]
"""
WARN_ALL = """\
def warn_all(values, quiet=False):
    for value in values:
        if not quiet:
            warn(value)
"""
ELIF_GUARD = """\
def check(value, strict=False):
    if value is None:
        raise TypeError(value)
    elif strict and not value:
        raise ValueError(value)
    return value
"""
MAP_FALSE = "return {key: func(value) for key, value in item.items()}"
MAP_TRUE = (
    "return {key: func(value) for key, value in item.items() if value is not None}"
)
KV_FALSE = "return {key_func(k): value_func(v) for k, v in item.items()}"
KV_TRUE = (
    "return {key_func(k): value_func(v) for k, v in item.items() if v is not None}"
)


def get_func(source: str) -> ast.FunctionDef:
    node = ast.parse(source).body[0]
    assert isinstance(node, ast.FunctionDef)
    return node


def gen_unparsed(source: str) -> list[tuple[str, str]]:
    return [
        (note, ast.unparse(ast.Module(body=body, type_ignores=[])))
        for body, note in reuse_forms.gen_specialized(get_func(source))
    ]


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param(
            MAP_VALUES, [("", MAP_FALSE), ("non_null=True", MAP_TRUE)], id="map-values"
        ),
        pytest.param(
            MAP_KEYS_AND_VALUES,
            [("", KV_FALSE), ("non_null=True", KV_TRUE)],
            id="map-keys-and-values",
        ),
        pytest.param(KWARGS_ONLY, [("", "return func(value)")], id="kwargs-only"),
        pytest.param(PLAIN, [], id="no-flags-no-splats"),
        pytest.param(REBOUND, [], id="rebound-flag"),
        pytest.param(UNUSED_SPLAT, [], id="unchanged-body"),
        pytest.param(
            GUARD_ONLY, [("strict=True", "raise TypeError(value)")], id="empty-body"
        ),
        pytest.param(
            FILTER_FLAG,
            [
                ("", "return [x for x in items]"),
                ("non_null=True", "return [x for x in items if x is not None]"),
            ],
            id="comprehension-filter",
        ),
        pytest.param(
            KEEP,
            [("", "return [x for x in items if x is not None]")],
            id="none-default",
        ),
        pytest.param(
            WARN_ALL,
            [("", "for value in values:\n    warn(value)")],
            id="emptied-nested-body-skipped",
        ),
        pytest.param(
            ELIF_GUARD,
            [
                ("", "if value is None:\n    raise TypeError(value)\nreturn value"),
                (
                    "strict=True",
                    (
                        "if value is None:\n    raise TypeError(value)\n"
                        "elif not value:\n    raise ValueError(value)\nreturn value"
                    ),
                ),
            ],
            id="emptied-else-dropped",
        ),
    ],
)
def test_gen_specialized(source: str, expected: list[tuple[str, str]]) -> None:
    assert gen_unparsed(source) == expected


def test_only_first_two_flags_fold() -> None:
    variants = gen_unparsed(THREE_FLAGS)
    notes = [note for note, _ in variants]
    assert notes == ["", "b=True", "a=True", "a=True, b=True"]
    assert all("value if c else None" in text for _, text in variants)


def test_truthiness_tests_stay_distinct() -> None:
    variants = dict(gen_unparsed(STRICT))
    default = ast.parse(variants[""]).body[0]
    strict = ast.parse(variants["strict=True"]).body[0]
    assert isinstance(default, ast.If)
    assert isinstance(strict, ast.If)
    assert ast.unparse(default.test) == "value is None"
    assert ast.unparse(strict.test) == "value is None or not value"
    assert all(text.startswith("if value is None") for text in variants.values())


def test_none_default_never_becomes_truthiness() -> None:
    [(_, text)] = gen_unparsed(KEEP)
    assert "if x]" not in text
    assert "if not x" not in text


@pytest.mark.parametrize("source", [MAP_VALUES, THREE_FLAGS, STRICT, KWARGS_ONLY])
def test_locations_within_function(source: str) -> None:
    func = get_func(source)
    end = func.end_lineno or func.lineno

    for body, _ in reuse_forms.gen_specialized(func):
        for stmt in body:
            assert func.lineno <= stmt.lineno <= end
            assert stmt.end_lineno is not None
            assert func.lineno <= stmt.end_lineno <= end
