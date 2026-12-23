"""
Tests reuse_ab.py's lead diffing.

Run after editing the tidy scripts:

    uv run --active --no-sync pytest .claude/tidy/test_reuse_ab.py --no-cov
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import reuse_ab

HEAD_OUT = "a.py:1: could use f(?0=x) [exact] | y = g(x)\n## f (b.py:2): 1 matches\n"
NEW_OUT = "a.py:1: could use f(?0=x) [exact] | y = g(x)\n"


def test_gen_leads_strips_the_tier_on_both_sides():
    head = reuse_ab.gen_leads(HEAD_OUT, reuse_ab.TIER, reuse_ab._strip_tier)
    new = reuse_ab.gen_leads(NEW_OUT, reuse_ab.TIER, reuse_ab._strip_tier)
    assert head == new == {"a.py:1: could use f(?0=x) | y = g(x)"}


def test_gen_leads_keeps_a_note_past_the_tier():
    text = "a.py:1: could use f(?0=x) [idiom; library call] | y\n"
    leads = reuse_ab.gen_leads(text, reuse_ab.TIER, reuse_ab._strip_tier)
    assert leads == {"a.py:1: could use f(?0=x) [library call] | y"}


def _fake_git(*args: str) -> str:
    """Serves the tidy folder on disk as HEAD, so the tests need no repository."""
    files = sorted(reuse_ab.TIDY_DIR.glob("*.py"))
    listing = "\n".join(str(p.relative_to(reuse_ab.ROOT)) for p in files)
    shown = args[-1].removeprefix("HEAD:")
    return listing if args[0] == "ls-tree" else (reuse_ab.ROOT / shown).read_text()


def _fake_moved_git(*args: str) -> str:
    """Serves the tidy folder as HEAD under the folder it had before the move."""
    moved = Path(".claude/skills/tidy")
    files = sorted(reuse_ab.TIDY_DIR.glob("*.py"))
    specs = [arg for arg in args[1:] if not arg.startswith("-")][1:]
    listing = [f"{moved / p.name}" for p in files] + ["riko/reuse_scan_notes.py"]
    shown = [p for p in listing if not specs or p.startswith(tuple(specs))]
    name = Path(args[-1]).name
    return (
        "\n".join(shown)
        if args[0] == "ls-tree"
        else (reuse_ab.TIDY_DIR / name).read_text()
    )


def test_build_head_copy_finds_the_moved_reuse_modules(monkeypatch):
    monkeypatch.setattr(reuse_ab, "git", _fake_moved_git)
    names = {p.name for p in reuse_ab.TIDY_DIR.glob("reuse_*.py")} - {"reuse_ab.py"}
    assert {p.name for p in reuse_ab.build_head_copy().iterdir()} == names


def test_build_head_copy_names_a_head_without_reuse_scan(monkeypatch):
    monkeypatch.setattr(reuse_ab, "git", lambda *_: "riko/a.py\n")

    with pytest.raises(SystemExit, match=r"HEAD tracks no reuse_scan\.py"):
        reuse_ab.build_head_copy()


@pytest.fixture
def head_copy(monkeypatch) -> Path:
    monkeypatch.setattr(reuse_ab, "git", _fake_git)
    return reuse_ab.build_head_copy()


def test_build_head_copy_holds_every_tracked_reuse_module(head_copy):
    names = {p.name for p in reuse_ab.TIDY_DIR.glob("reuse_*.py")} - {"reuse_ab.py"}
    assert "reuse_library.py" in names
    assert {p.name for p in head_copy.iterdir()} == names


def test_head_scanner_imports_reuse_modules_from_the_copy(head_copy):
    probe = head_copy / "probe.py"
    names = ("reuse_library", "reuse_shapes")
    probe.write_text(
        "import reuse_scan, sys\n"
        f"print(*(sys.modules[n].__file__ for n in {names!r}), sep='\\n')\n"
    )
    env = {**os.environ, "PYTHONPATH": str(reuse_ab.TIDY_DIR)}
    found = subprocess.run(
        [sys.executable, str(probe)],
        cwd=reuse_ab.ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    parents = {Path(line).resolve().parent for line in found.stdout.splitlines()}
    assert parents == {head_copy.resolve()}


@pytest.mark.parametrize(
    ("code", "stderr", "fails"),
    [
        pytest.param(0, "boom", False, id="no-leads"),
        pytest.param(1, "boom: 3 leads", False, id="leads"),
        pytest.param(
            1,
            "Traceback (most recent call last):\nValueError: boom",
            True,
            id="uncaught-error",
        ),
        pytest.param(2, "boom", True, id="usage-error"),
        pytest.param(-11, "boom", True, id="crash"),
    ],
)
def test_run_scan_fails_on_a_crashed_scanner(monkeypatch, code, stderr, fails):
    done = subprocess.CompletedProcess([], code, stdout="out", stderr=stderr)
    monkeypatch.setattr(reuse_ab.subprocess, "run", lambda *_, **__: done)

    if fails:
        with pytest.raises(SystemExit, match="boom"):
            reuse_ab.run_scan(Path("reuse_scan.py"), [])
    else:
        assert reuse_ab.run_scan(Path("reuse_scan.py"), [])[1] == "out"
