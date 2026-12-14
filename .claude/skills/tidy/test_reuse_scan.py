"""
Smoke-tests reuse_scan.py on in-memory helper and site modules.

Run after editing the tidy scripts:

    uv run --active --no-sync pytest .claude/skills/tidy/test_reuse_scan.py --no-cov
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import reuse_index
import reuse_scan

_MAP_VALUES = [("map_values", "exact", "")]

ALIST = """\
def as_async(source):
    return source


async def alist(source):
    return [item async for item in as_async(source)]
"""

INDENT = """\
def get_indent(line):
    return len(line) - len(line.lstrip())
"""

RELAY = """\
async def relay(stream):
    async for item in stream:
        yield item
"""

PARSER = """\
def parser(content, objconf):
    return cast_value(content, objconf.type) if objconf.type else content
"""

PIPE_WRAPPER = """\
from typing import cast


def _pipe_wrapper(**attrs):
    wrapper = cast("SyncModuleWrapper", lambda source, **_: source)

    for key, value in attrs.items():
        setattr(wrapper, key, value)

    return wrapper
"""

ACME_DEFINITION = """\
from typing import cast


def _acme_definition(**attrs: object) -> ModuleDefinition:
    pipe = cast("SyncModuleWrapper", lambda source, **_: source)

    for key, value in attrs.items():
        setattr(pipe, key, value)

    return ModuleDefinition(name=_ACME, sync_pipe=pipe)
"""

TEST_ONLY = """\
import pytest


@pytest.fixture(scope="module")
def doubled_lengths(lines):
    return [len(line) * 2 for line in lines]


def test_doubled_lengths(lines):
    return [len(line) * 2 for line in lines]
"""

TWINS = """\
def gen_doubled(items):
    for item in items:
        yield item * 2


async def agen_doubled(items):
    for item in items:
        yield item * 2
"""

LITERAL = """\
async def awaitable_source():
    return [{"x": 1}, {"x": 2}]
"""

GUARD = """\
def require_instance(value, cls):
    if not isinstance(value, cls):
        raise TypeError(f"expected {cls}")

    return value
"""

GUARD_SITE = """\
def f(item):
    if not isinstance(item, dict):
        raise TypeError(f"expected {dict}")

    return item
"""

PARTITION = """\
def partition(pred, values):
    kept, dropped = [], []

    for value in values:
        (kept if pred(value) else dropped).append(value)

    return kept, dropped
"""

PARTITION_SITE = """\
def f(rows):
    good, bad = [], []

    for row in rows:
        (good if is_ok(row) else bad).append(row)

    return {"good": good, "bad": bad}
"""

MAP_VALUES = """\
def map_values(func, item):
    return {key: func(value) for key, value in item.items()}
"""

CLOSING = """\
def drain(src):
    it = iter(src)

    try:
        ...
    finally:
        it.close()
"""

CLOSING_SITE = """\
def f(rows):
    stream = iter(rows)

    try:
        log("start")
        log("end")
    finally:
        stream.close()
"""

FUNCUTILS = """\
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping


def map_values[K, V, R](
    func: Callable[[V], R],
    item: Mapping[K, V],
    non_null: bool = False,
    **kwargs: object,
) -> dict[K, R]:
    \"\"\"Applies a function to each mapping value.\"\"\"
    if non_null:
        result = {
            key: func(value, **kwargs)
            for key, value in item.items()
            if value is not None
        }
    else:
        result = {key: func(value, **kwargs) for key, value in item.items()}

    return result


def map_keys_and_values[K, V, RK, RV](
    key_func: Callable[[K], RK],
    value_func: Callable[[V], RV],
    item: Mapping[K, V],
    non_null: bool = False,
) -> dict[RK, RV]:
    \"\"\"Applies one function to each key of a mapping and another to each value.\"\"\"
    if non_null:
        result = {key_func(k): value_func(v) for k, v in item.items() if v is not None}
    else:
        result = {key_func(key): value_func(value) for key, value in item.items()}

    return result
"""

_FUNCUTILS = ("riko/base/_funcutils.py", FUNCUTILS)

REQUIRE_ARG = """\
def require_arg(value, name, module, strict=False):
    if (value is None) or (strict and not value):
        raise TypeError(f"x {name}")
    return value
"""

FORWARD_KWARGS = "def call(a, b, **kwargs):\n    return f(a, b, **kwargs)\n"
NON_NULL = "def nn(xs):\n    return (x for x in xs if x is not None)\n"
KEEP = "def keep(pred, values):\n    return [x for x in values if pred]\n"
DOUBLE = "def f(rows):\n    return [len(row) * 2 for row in rows]\n"
IMPORT_ALIST = "from riko.bado.itertools import alist, as_async\n"
COLLECT = "async def f(items):\n    return [x async for x in as_async(items)]\n"

STORES_SITE = """\
class MappingStore:
    def __init__(self, modules):
        self._modules = {k: ResolvedWorkflow(v) for k, v in modules.items()}
"""

CALLERS_SITE = """\
def f(callers):
    frozen = {key: frozenset(keys) for key, keys in callers.items()}
"""

FOUND_SITE = """\
def f(found):
    return {pair: frozenset(paths) for pair, paths in found.items()}
"""

OBJECTIFY_SITE = """\
def f(data):
    _data = {k.lower(): v for k, v in data.items()}
"""

NORMALIZE_SITE = """\
def f(outputs):
    result = {
        str(name): _normalize_endpoint(endpoint, "out")
        for name, endpoint in outputs.items()
    }
"""

EXECUTION_SITE = """\
def f(available, binding):
    return {slot: available[name] for slot, name in binding.items()}
"""

SYNC_EXECUTION_SITE = """\
class SyncExecution:
    def f(self, binding):
        pairs = self._require_bindings(binding).items()
        return ResourceView({slot: self.acquire(resource) for slot, resource in pairs})
"""

GRAPH_SITE = """\
def f(items):
    return MappingProxyType({k: frozenset(v) for k, v in items})
"""

NON_NULL_SITE = """\
def g(m, f):
    return {k: f(v) for k, v in m.items() if v is not None}
"""

TRUTHINESS_SITE = """\
def f(value, name):
    if not value:
        raise TypeError(f"x {name}")
"""

CASES = [
    pytest.param(
        ("riko/bado/itertools.py", ALIST),
        ("riko/runtime/_write.py", IMPORT_ALIST + COLLECT),
        [("alist", ("?0=items",))],
        id="restated-alist",
    ),
    pytest.param(
        ("riko/bado/itertools.py", ALIST),
        ("riko/runtime/_write.py", IMPORT_ALIST + COLLECT.rstrip() + "  # reuse-ok\n"),
        [],
        id="reuse-ok",
    ),
    pytest.param(
        ("riko/bado/itertools.py", ALIST),
        ("riko/runtime/_write.py", "def as_async(s):\n    return s\n\n\n" + COLLECT),
        [],
        id="other-origin",
    ),
    pytest.param(
        ("riko/runtime/_strutils.py", INDENT),
        (
            "riko/base/_text.py",
            "def f(raw):\n    return len(raw) - len(raw.lstrip())\n",
        ),
        [],
        id="upward-layer",
    ),
    pytest.param(
        ("riko/base/_strutils.py", INDENT),
        ("riko/cli/_docs.py", "def f(raw):\n    return len(raw) - len(raw.lstrip())\n"),
        [("get_indent", ("?0=raw",))],
        id="downward-layer",
    ),
    pytest.param(
        ("riko/base/_strutils.py", INDENT),
        ("riko/cli/_docs.py", "def f(a, b):\n    return len(a) - len(b.lstrip())\n"),
        [],
        id="inconsistent-wildcard",
    ),
    pytest.param(
        ("riko/bado/_relay.py", RELAY),
        (
            "riko/runtime/_run.py",
            "async def f(s):\n    async for x in s:\n        yield x\n",
        ),
        [],
        id="passthrough-not-indexed",
    ),
    pytest.param(
        ("riko/modules/typecast.py", PARSER),
        (
            "riko/modules/input.py",
            "def f(v, c):\n    return cast_value(v, c.type) if c.type else v\n",
        ),
        [],
        id="pipe-contract-not-indexed",
    ),
    pytest.param(
        ("tests/internal/test_resolution.py", PIPE_WRAPPER),
        ("tests/public/test_modules.py", ACME_DEFINITION),
        [("_pipe_wrapper", ("?0=attrs",))],
        id="setup-then-return-test-helper",
    ),
    pytest.param(
        ("tests/internal/test_resolution.py", PIPE_WRAPPER),
        ("riko/modules/_definition.py", ACME_DEFINITION),
        [],
        id="test-helper-skips-riko-site",
    ),
    pytest.param(
        ("tests/internal/test_values.py", TEST_ONLY),
        ("tests/public/test_modules.py", DOUBLE),
        [],
        id="fixture-and-test-not-indexed",
    ),
    pytest.param(
        ("riko/base/_strutils.py", INDENT),
        (
            "tests/public/test_modules.py",
            "def f(raw):\n    return len(raw) - len(raw.lstrip())\n",
        ),
        [("get_indent", ("?0=raw",))],
        id="riko-helper-matches-test-site",
    ),
    pytest.param(
        ("riko/base/_guards.py", GUARD),
        ("riko/cli/_docs.py", GUARD_SITE),
        [("require_instance", ("?0=item", "?1=dict"))],
        id="guard-then-return-parameter",
    ),
    pytest.param(
        ("riko/base/_iterutils.py", PARTITION),
        ("riko/cli/_docs.py", PARTITION_SITE),
        [("partition", ("?0=is_ok", "?1=rows"))],
        id="setup-then-return-tuple",
    ),
    pytest.param(
        ("riko/base/_iterutils.py", MAP_VALUES),
        (
            "riko/cli/_docs.py",
            "def f(m, t):\n    return {k: t[k](v) for k, v in m.items()}\n",
        ),
        [],
        id="capture-mentions-loop-variable",
    ),
    pytest.param(
        ("riko/base/_iterutils.py", MAP_VALUES),
        (
            "riko/cli/_docs.py",
            "def f(m):\n    return {k: frozenset(v) for k, v in m.items()}\n",
        ),
        [("map_values", ("?0=frozenset", "?1=m"))],
        id="capture-free-of-loop-variable",
    ),
    pytest.param(
        ("riko/base/_iterutils.py", CLOSING),
        ("riko/cli/_docs.py", CLOSING_SITE),
        [("drain", ("?...=log('start'); log('end')", "?0=rows"))],
        id="block-hole-matches-any-body",
    ),
    pytest.param(
        ("riko/base/_iterutils.py", CLOSING),
        (
            "riko/cli/_docs.py",
            CLOSING_SITE.replace("close()", "close()\n        log(0)"),
        ),
        [],
        id="block-hole-keeps-the-rest-exact",
    ),
    pytest.param(
        ("riko/base/_iterutils.py", CLOSING),
        ("riko/cli/_docs.py", CLOSING_SITE.replace('"end"', "next(stream)")),
        [],
        id="block-hole-mentions-bound-name",
    ),
    pytest.param(
        (
            "riko/base/_iterutils.py",
            NON_NULL.replace("(x for", "[x for").replace("None)", "None]"),
        ),
        (
            "riko/cli/_docs.py",
            "def f(ys):\n    return (y for y in ys if y is not None)\n",
        ),
        [],
        id="list-helper-skips-generator-site",
    ),
]

SPECIALIZED_CASES = [
    pytest.param(
        _FUNCUTILS,
        ("riko/runtime/_workflow_stores.py", STORES_SITE),
        _MAP_VALUES,
        id="workflow-stores",
    ),
    pytest.param(
        _FUNCUTILS,
        ("riko/cli/_lint_helpers.py", CALLERS_SITE),
        _MAP_VALUES,
        id="lint-helpers-299",
    ),
    pytest.param(
        _FUNCUTILS,
        ("riko/cli/_lint_helpers.py", FOUND_SITE),
        _MAP_VALUES,
        id="lint-helpers-392",
    ),
    pytest.param(
        _FUNCUTILS,
        ("riko/coercion/_objectify.py", OBJECTIFY_SITE),
        [],
        id="objectify-key-method",
    ),
    pytest.param(
        _FUNCUTILS,
        ("riko/execution/_execution.py", EXECUTION_SITE),
        [],
        id="execution-subscript",
    ),
    pytest.param(
        _FUNCUTILS,
        ("riko/execution/_sync_execution.py", SYNC_EXECUTION_SITE),
        [],
        id="sync-execution-iterates-a-name",
    ),
    pytest.param(
        _FUNCUTILS, ("riko/base/_graph.py", GRAPH_SITE), [], id="graph-iterates-items"
    ),
    pytest.param(
        _FUNCUTILS,
        ("riko/cli/_docs.py", NON_NULL_SITE),
        [("map_values", "exact", "non_null=True")],
        id="non-null-variant",
    ),
    pytest.param(
        ("riko/base/_require_guards.py", REQUIRE_ARG),
        ("riko/cli/_docs.py", TRUTHINESS_SITE),
        [],
        id="truthiness-stays-distinct",
    ),
]


def _gen_found(
    helper_spec: tuple[str, str],
    site_spec: tuple[str, str],
    lines: set[int] | None = None,
):
    helper_source = reuse_index.build_source(*helper_spec)
    site = reuse_index.build_source(*site_spec)
    helpers = list(reuse_index.gen_helpers([helper_source], 4, include_tests=True))
    bodies = reuse_scan.get_whole_bodies(helpers)
    sites = [site, helper_source]
    scope = None if lines is None else {site.path: lines}

    for match in reuse_scan.gen_matches(helpers, sites, scope, bodies):
        yield match.helper.name, match.bindings


@pytest.mark.parametrize(("helper", "site", "expected"), CASES)
def test_gen_matches_flags_restated_helper_bodies(helper, site, expected):
    assert list(_gen_found(helper, site)) == expected


def test_gen_matches_reads_only_the_lines_in_scope():
    helper = ("riko/bado/itertools.py", ALIST)
    site = ("riko/runtime/_write.py", IMPORT_ALIST + COLLECT)
    assert list(_gen_found(helper, site, {3})) == [("alist", ("?0=items",))]
    assert not list(_gen_found(helper, site, {1}))


def test_check_site_tags_a_second_definition_of_a_body():
    source = reuse_index.build_source(
        "riko/base/_strutils.py",
        INDENT
        + "\n\ndef indent_of(text):\n    return len(text) - len(text.lstrip())\n",
    )
    helpers = list(reuse_index.gen_helpers([source], 4))
    bodies = reuse_scan.get_whole_bodies(helpers)
    found = {
        (m.helper.name, m.tags)
        for m in reuse_scan.gen_matches(helpers, [source], None, bodies)
    }
    assert found == {
        ("get_indent", ("duplicate helper indent_of",)),
        ("indent_of", ("duplicate helper get_indent",)),
    }


def _gen_tags(source: reuse_index.Source, *sites: reuse_index.Source):
    helpers = list(reuse_index.gen_helpers([source], 4))
    bodies = reuse_scan.get_whole_bodies(helpers)

    for match in reuse_scan.gen_matches(helpers, [source, *sites], None, bodies):
        yield match.helper.name, match.tags


def test_check_site_tags_a_sync_async_pair_as_color_twins():
    source = reuse_index.build_source("riko/base/_iterutils.py", TWINS)
    assert set(_gen_tags(source)) == {
        ("gen_doubled", ("color twin agen_doubled",)),
        ("agen_doubled", ("color twin gen_doubled",)),
    }


def test_check_site_tags_a_literal_only_helper_as_a_shared_literal():
    source = reuse_index.build_source("riko/base/_sources.py", LITERAL)
    site = reuse_index.build_source(
        "riko/cli/_docs.py", 'def f():\n    rows = [{"x": 1}, {"x": 2}]\n'
    )
    assert list(_gen_tags(source, site)) == [
        ("awaitable_source", ("shared literal: name a constant",))
    ]


def test_gen_helpers_skips_a_whole_block_hole():
    source = reuse_index.build_source(
        "riko/base/_iterutils.py", "def stub(src):\n    ...\n"
    )
    assert not list(reuse_index.gen_helpers([source], 0))


def test_check_site_lets_sees_pairs_mention_bound_names():
    source = reuse_index.build_source("riko/base/_iterutils.py", KEEP)
    site = reuse_index.build_source(
        "riko/cli/_docs.py", "def f(ys):\n    return [y for y in ys if y > 0]\n"
    )
    helper = next(reuse_index.gen_helpers([source], 4))
    seeing = helper._replace(sees=frozenset({("pred", "x")}))
    assert not list(reuse_scan.gen_matches([helper], [site], None, {}))
    assert [m.bindings for m in reuse_scan.gen_matches([seeing], [site], None, {})] == [
        ("?0=y > 0", "?1=ys")
    ]


def test_check_site_tags_a_generator_helper_matched_by_a_list():
    source = reuse_index.build_source("riko/base/_iterutils.py", NON_NULL)
    site = reuse_index.build_source(
        "riko/cli/_docs.py", "def f(ys):\n    return [y for y in ys if y is not None]\n"
    )
    assert list(_gen_tags(source, site)) == [("nn", ("as list(...)",))]


def test_report_prints_a_helper_matched_twice_on_one_line_once(capsys):
    helper = reuse_index.build_source("riko/bado/itertools.py", ALIST)
    site = reuse_index.build_source("riko/runtime/_write.py", IMPORT_ALIST + COLLECT)
    helpers = list(reuse_index.gen_helpers([helper], 4))
    match = next(reuse_scan.gen_matches(helpers, [site], None, {}))
    reuse_scan.report([match, match._replace(bindings=())], counts_only=False)
    assert capsys.readouterr().out.count("_write.py:") == 1


def test_report_keeps_the_strongest_tier_per_helper_and_line(capsys):
    helper = reuse_index.build_source("riko/bado/itertools.py", ALIST)
    site = reuse_index.build_source("riko/runtime/_write.py", IMPORT_ALIST + COLLECT)
    helpers = list(reuse_index.gen_helpers([helper], 4))
    exact = next(reuse_scan.gen_matches(helpers, [site], None, {}))
    idiom = exact._replace(helper=exact.helper._replace(tier="idiom"))
    noted = exact._replace(helper=exact.helper._replace(note="non_null=True"))
    reuse_scan.report([exact, idiom], counts_only=False)
    reuse_scan.report([idiom, exact], counts_only=False)
    reuse_scan.report([idiom], counts_only=False)
    reuse_scan.report([noted], counts_only=False)
    lines = [
        line for line in capsys.readouterr().out.splitlines() if "_write.py:" in line
    ]
    assert [line.split(") [")[1].split("]")[0] for line in lines] == [
        "exact",
        "exact",
        "idiom",
        "exact; non_null=True",
    ]


def test_check_site_tags_only_a_whole_body_as_a_duplicate():
    width = (
        "\n\ndef get_width(line):\n    return max(0, len(line) - len(line.lstrip()))\n"
    )
    source = reuse_index.build_source("riko/base/_strutils.py", INDENT + width)
    assert set(_gen_tags(source)) == {("get_indent", ())}


def _gen_noted(helper_spec: tuple[str, str], site_spec: tuple[str, str]):
    source = reuse_index.build_source(*helper_spec)
    site = reuse_index.build_source(*site_spec)
    helpers = list(reuse_index.gen_helpers([source], 4))
    bodies = reuse_scan.get_whole_bodies(helpers)

    for match in reuse_scan.gen_matches(helpers, [site, source], None, bodies):
        yield match.helper.name, match.helper.tier, match.helper.note


@pytest.mark.parametrize(("helper", "site", "expected"), SPECIALIZED_CASES)
def test_gen_matches_flags_restated_specialized_bodies(helper, site, expected):
    assert list(_gen_noted(helper, site)) == expected


def test_gen_matches_skips_extra_arguments_no_wildcard_captures():
    site = ("riko/definitions/_normalize.py", NORMALIZE_SITE)
    assert "map_values" not in {name for name, *_ in _gen_noted(_FUNCUTILS, site)}


def _get_func(source: reuse_index.Source, name: str):
    return next(
        stmt
        for stmt in source.tree.body
        if isinstance(stmt, ast.FunctionDef) and stmt.name == name
    )


def test_gen_built_helpers_adds_one_helper_per_variant():
    source = reuse_index.build_source(*_FUNCUTILS)
    func = _get_func(source, "map_values")
    helpers = list(reuse_index.gen_built_helpers(source, func, 4))
    assert [(h.note, h.is_expr) for h in helpers] == [
        ("", False),
        ("", True),
        ("non_null=True", True),
    ]
    assert all(h.node is func for h in helpers)


def test_gen_built_helpers_skips_a_variant_that_only_forwards():
    source = reuse_index.build_source("riko/base/_funcutils.py", FORWARD_KWARGS)
    func = _get_func(source, "call")
    raw = reuse_index.build_helper(source, func, reuse_index.get_body(func), 0)
    expected = [] if raw is None else [raw]
    assert list(reuse_index.gen_built_helpers(source, func, 0)) == expected


def test_check_site_skips_a_helper_and_its_own_variants():
    assert not list(_gen_tags(reuse_index.build_source(*_FUNCUTILS)))
