"""
Smoke-tests wrap_subs.py on a throwaway file.

Run after editing wrap_subs.py:

    uv run --active --no-sync pytest .claude/skills/wrapup/test_wrap_subs.py --no-cov
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import wrap_subs

TEXT = "The old slice\nwaits on the old\n  slice too.\n"


def write_spec(tmp_path: Path, count: int) -> Path:
    """Writes a spec renaming ``old slice`` with an expected ``count``."""
    spec = tmp_path / "spec.py"
    spec.write_text(f"SUBS = [('old slice', 'new slice', {count})]\n")
    return spec


def test_a_match_across_a_line_wrap_is_written(tmp_path: Path, capsys) -> None:
    path = tmp_path / "doc.md"
    path.write_text(TEXT)

    assert wrap_subs.main([str(path), str(write_spec(tmp_path, 2))]) == 0
    assert path.read_text() == "The new slice\nwaits on the new slice too.\n"
    assert capsys.readouterr().out == f"ok {path}\n"


def test_a_count_mismatch_writes_nothing(tmp_path: Path, capsys) -> None:
    path = tmp_path / "doc.md"
    path.write_text(TEXT)

    assert wrap_subs.main([str(path), str(write_spec(tmp_path, 1))]) == 1
    assert path.read_text() == TEXT
    assert capsys.readouterr().out == "MISMATCH 2!=1: 'old slice'\n"
