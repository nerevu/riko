"""
Tests simplify_scan.py, the thin-helper and paired-lookup leads.

Run after editing the tidy scripts:

    uv run --active --no-sync pytest .claude/skills/tidy/test_simplify_scan.py
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import simplify_scan

_BASE = "class Base:\n    def __init__(self, x): ...\n"
_PASS = (
    f"{_BASE}class _Sub(Base):\n    def __init__(self):\n        super().__init__(1)\n"
)
# source, whether its one private definition is an inline lead
MODULES = [
    pytest.param("def _a(x):\n    return x + 1\n\ny = _a(2)\n", True, id="thin-call"),
    pytest.param(
        "def _a(x):\n    return x + 1\n\nf = map(_a, [])\n", False, id="value"
    ),
    pytest.param("def _a(x):\n    return x\n\n_a(1)\n_a(2)\n", False, id="used-twice"),
    pytest.param("def _a():\n    yield 1\n\nlist(_a())\n", False, id="generator"),
    pytest.param(
        "def _a(x):\n    if x:\n        return 1\n\n_a(1)\n", False, id="block"
    ),
    pytest.param(
        "def _a(x) -> TypeIs[int]:\n    return x\n\n_a(1)\n", False, id="guard"
    ),
    pytest.param(f"{_PASS}\ny = _Sub()\n", True, id="pass-through-class"),
]
# comprehension, whether it filters by one lookup on two objects
COMPREHENSIONS = [
    pytest.param("[k for k in ks if g(a, k) != g(b, k)]", True, id="call"),
    pytest.param(
        "[k for k in ks if getattr(a, k, None) != getattr(b, k, None)]",
        True,
        id="getattr",
    ),
    pytest.param("[k for k in ks if f(a[k]) != f(b[k])]", True, id="wrapped-subscript"),
    pytest.param("[k for k in ks if a[k] is not b[k]]", True, id="subscript"),
    pytest.param(
        "[m for m in ms if len(m.x) != len(set(m.x))]", False, id="not-a-lookup"
    ),
]


@pytest.mark.parametrize(("source", "expected"), MODULES)
def test_gen_inline_leads_reports_a_thin_helper_used_once(
    tmp_path, monkeypatch, source, expected
):
    module = tmp_path / "riko" / "mod.py"
    module.parent.mkdir()
    module.write_text(source)
    monkeypatch.setattr(simplify_scan, "ROOT", tmp_path)
    trees = {module: ast.parse(source)}

    leads = [lead for _, _, lead in simplify_scan.gen_inline_leads(trees, "")]
    assert bool(leads) is expected


@pytest.mark.parametrize(("source", "expected"), COMPREHENSIONS)
def test_is_paired_lookup_finds_one_lookup_on_two_objects(source, expected):
    node = ast.parse(source, mode="eval").body
    target = ast.unparse(node.generators[0].target)
    filters = node.generators[0].ifs
    assert (
        any(simplify_scan._is_paired_lookup(cond, target) for cond in filters)
        is expected
    )


def test_main_reports_only_leads_on_added_lines(tmp_path, monkeypatch, capsys):
    module = tmp_path / "riko" / "mod.py"
    module.parent.mkdir()
    module.write_text("def _old(x):\n    return x\n\n\ny = _old(1)\n")
    monkeypatch.setattr(simplify_scan, "ROOT", tmp_path)
    monkeypatch.setattr(simplify_scan, "changed_lines", lambda _: {module: {5}})
    monkeypatch.setattr(simplify_scan, "load_diff", lambda _: "")

    assert simplify_scan.main(["--diff-file", "-"]) == 0
    assert capsys.readouterr().out.startswith("riko/mod.py:1: inline _old:")

    monkeypatch.setattr(simplify_scan, "changed_lines", lambda _: {module: {3}})
    assert simplify_scan.main(["--diff-file", "-"]) == 0
    assert capsys.readouterr().out == ""
