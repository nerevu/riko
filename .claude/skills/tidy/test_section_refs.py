"""
Smoke-tests section_refs.py on a throwaway git repository.

Run after editing the tidy scripts:

    uv run --active --no-sync pytest .claude/skills/tidy/test_section_refs.py
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import section_refs

PLAN = "## 3.6 Compare mode\n\nSee §3.6 and §3.61 and §3.6.1.\n"
OTHER = "Read [plan.md](plan.md) §3.6 first.\nUnrelated §3.6 here.\n"


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Builds a repository holding a plan doc and a doc that links to it."""
    docs = tmp_path / "_docs"
    docs.mkdir()
    (docs / "plan.md").write_text(PLAN)
    (docs / "other.md").write_text(OTHER)
    subprocess.run([section_refs.GIT, "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run([section_refs.GIT, "add", "."], cwd=tmp_path, check=True)
    monkeypatch.chdir(tmp_path)
    return tmp_path


@pytest.mark.usefixtures("repo")
def test_lists_own_and_cross_doc_references(capsys: pytest.CaptureFixture[str]) -> None:
    """Finds the exact number in the doc and the linked mention, nothing else."""
    code = section_refs.main(["_docs/plan.md", "3.6", "3.7"])
    lines = capsys.readouterr().out.splitlines()
    assert code == 1
    assert lines == [
        "_docs/plan.md:3: See §3.6 and §3.61 and §3.6.1.",
        "_docs/other.md:1:Read [plan.md](plan.md) §3.6 first.",
    ]


@pytest.mark.usefixtures("repo")
def test_exits_zero_without_references(capsys: pytest.CaptureFixture[str]) -> None:
    """Reports no references and exits 0 for an unused number."""
    code = section_refs.main(["_docs/plan.md", "4.1", "4.2"])
    assert code == 0
    assert capsys.readouterr().out == "no §4.1 references (new number §4.2)\n"


def test_missing_arguments_print_usage(capsys: pytest.CaptureFixture[str]) -> None:
    """Exits with argparse's usage error instead of a traceback."""
    with pytest.raises(SystemExit) as raised:
        section_refs.main(["_docs/plan.md"])
    assert raised.value.code == 2
    assert "usage:" in capsys.readouterr().err
