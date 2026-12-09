"""
Tests helper_order.py, the helpers-above-callers lead.

Run after editing the tidy scripts:

    uv run --active --no-sync pytest .claude/skills/tidy/test_helper_order.py
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import helper_order

SOURCES = [
    pytest.param(
        "def run():\n    _a()\ndef _a(): ...\n",
        ["mod.py:2: run uses _a (defined 3)"],
        id="function-below-its-user",
    ),
    pytest.param("def _a(): ...\ndef run():\n    _a()\n", [], id="function-above"),
    pytest.param(
        "class C:\n    def run(self):\n        self._a()\n    def _a(self): ...\n",
        ["mod.py:3: C.run uses _a (defined 4)"],
        id="method-below-its-user",
    ),
    pytest.param(
        "class C:\n    def _a(self): ...\n    def run(self):\n        self._a()\n",
        [],
        id="method-above",
    ),
]


@pytest.mark.parametrize(("source", "expected"), SOURCES)
def test_gen_back_references_reports_helpers_below_their_users(source, expected):
    sites = helper_order.gen_back_references(Path("mod.py"), source)
    assert [site for _, site in sites] == expected


def test_main_reports_only_back_references_on_added_lines(tmp_path, capsys):
    module = tmp_path / "mod.py"
    module.write_text("def old():\n    _a()\ndef new():\n    _a()\ndef _a(): ...\n")
    diff = tmp_path / "scope.diff"
    added = "@@ -0,0 +3,2 @@\n+def new():\n+    _a()\n"
    diff.write_text(f"--- a/mod.py\n+++ b/{module}\n{added}")

    assert helper_order.main(["--diff-file", str(diff)]) == 0
    assert capsys.readouterr().out == f"{module}:4: new uses _a (defined 5)\n"
