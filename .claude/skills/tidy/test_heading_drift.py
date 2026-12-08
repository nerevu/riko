"""
Smoke-tests heading_drift.py.

Run after editing the tidy scripts:

    uv run --active --no-sync pytest .claude/skills/tidy/test_heading_drift.py
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import heading_drift

DRIFTS = [
    pytest.param(
        "## A\n", "### A\n", ["-## A", "+### A  relevelled"], "doc.md", id="relevel"
    ),
    pytest.param(
        "# T\n", "# T\n\n```sh\n# not a heading\n```\n", [], "doc.md", id="fenced-hash"
    ),
    pytest.param(
        "Title\n=====\n",
        "Title\n-----\n",
        ["-# Title", "+## Title  relevelled"],
        "doc.md",
        id="setext-relevel",
    ),
    pytest.param("# T\n\n## A\n", "# T\n\n## A\n", [], "new.md", id="pure-rename"),
    pytest.param(
        "# T\n\n## A\n\n" + "Body text that keeps the rename similar.\n" * 4,
        "# T\n\n### A\n\n" + "Body text that keeps the rename similar.\n" * 4,
        ["-## A", "+### A  relevelled"],
        "new.md",
        id="rename-relevel",
    ),
]


def test_help_prints_usage_instead_of_diffing(capsys):
    with pytest.raises(SystemExit, match="0"):
        heading_drift.main(["--help"])

    assert "BASE|PATH" in capsys.readouterr().out


@pytest.mark.parametrize(("before", "after", "expected", "name"), DRIFTS)
def test_each_touched_heading_is_listed_by_level_and_text(
    capsys, monkeypatch, tmp_path, before, after, expected, name
):
    git = [heading_drift.GIT, "-c", "user.name=t", "-c", "user.email=t@t"]
    doc = tmp_path / "doc.md"
    doc.write_text(before)
    subprocess.run([*git, "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run([*git, "add", "doc.md"], cwd=tmp_path, check=True)
    subprocess.run([*git, "commit", "-qm", "base"], cwd=tmp_path, check=True)
    if name != doc.name:
        subprocess.run([*git, "mv", doc.name, name], cwd=tmp_path, check=True)
    (tmp_path / name).write_text(after)
    monkeypatch.chdir(tmp_path)
    code = heading_drift.main([])
    lines = [
        line.removeprefix(f"{name}: ").rstrip()
        for line in capsys.readouterr().out.splitlines()
    ]
    assert (lines, code) == (expected, int(any("relevelled" in x for x in expected)))
