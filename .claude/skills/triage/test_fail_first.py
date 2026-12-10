"""
Smoke-tests fail_first.py's choice of test files to overlay.

Run after editing fail_first.py:

    uv run --active --no-sync pytest .claude/skills/triage/test_fail_first.py
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import fail_first


def _git(cwd, *args):
    config = ("-c", "user.name=t", "-c", "user.email=t@t")
    command = (fail_first.GIT, *config, *args)
    run = subprocess.run(command, cwd=cwd, check=True, text=True, capture_output=True)
    return run.stdout


def _set_identity(monkeypatch):
    for role in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{role}_NAME", "t")
        monkeypatch.setenv(f"GIT_{role}_EMAIL", "t@t")


def test_changed_tests_include_skill_tests(tmp_path, monkeypatch):
    def write(name, text="x = 1\n"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)

    names = ["tests/test_a.py", ".claude/skills/land/test_b.py", ".claude/skills/x.py"]
    _git(tmp_path, "init", "-q")

    for name in names:
        write(name)

    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "--no-verify", "-m", "base")

    for name in names:
        write(name, "x = 2\n")

    write(".claude/skills/triage/conftest.py")
    monkeypatch.setattr(fail_first, "ROOT_DIR", tmp_path)
    expected = [*sorted(names[:2]), ".claude/skills/triage/conftest.py"]
    assert fail_first.get_changed_tests("HEAD") == sorted(expected)


def test_snapshot_swaps_old_copies_into_the_working_tree(tmp_path, monkeypatch):
    _git(tmp_path, "init", "-q")
    (tmp_path / "fix.py").write_text("old\n")
    (tmp_path / "test_fix.py").write_text("t = 1\n")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "--no-verify", "-m", "base")
    (tmp_path / "fix.py").write_text("new\n")
    (tmp_path / "test_fix.py").write_text("t = 2\n")
    monkeypatch.setattr(fail_first, "ROOT_DIR", tmp_path)
    _set_identity(monkeypatch)
    sha = fail_first.build_snapshot("HEAD", ["fix.py=HEAD:fix.py"])

    assert _git(tmp_path, "show", f"{sha}:fix.py") == "old\n"
    assert _git(tmp_path, "show", f"{sha}:test_fix.py") == "t = 2\n"
    assert _git(tmp_path, "status", "--short") == " M fix.py\n M test_fix.py\n"


def test_build_old_tree_keeps_swapped_test_files(tmp_path, monkeypatch):
    names = ["tests/test_a.py", "tests/test_b.py"]
    _git(tmp_path, "init", "-q")
    (tmp_path / "tests").mkdir()

    for name in names:
        (tmp_path / name).write_text("old\n")

    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "--no-verify", "-m", "base")

    for name in names:
        (tmp_path / name).write_text("new\n")

    monkeypatch.setattr(fail_first, "ROOT_DIR", tmp_path)
    _set_identity(monkeypatch)
    sha = fail_first.build_snapshot("HEAD", ["tests/test_a.py=HEAD:tests/test_a.py"])
    folder = fail_first.build_old_tree(sha, ["tests/test_a.py"])

    assert (folder / "tests/test_a.py").read_text() == "old\n"
    assert (folder / "tests/test_b.py").read_text() == "new\n"


TEARDOWN_TEST = """
import pytest


@pytest.fixture
def broken():
    yield
    raise RuntimeError("teardown")


def test_passes(broken):
    assert True
"""


def test_teardown_error_counts_as_caught(tmp_path):
    (tmp_path / "test_teardown.py").write_text(TEARDOWN_TEST)
    command = [sys.executable, "-m", "pytest", *fail_first.PYTEST_FLAGS]
    command += ["-o", "addopts=", "-rfE", "test_teardown.py"]
    run = subprocess.run(
        command, cwd=tmp_path, check=False, capture_output=True, text=True
    )
    lines = [line for line in run.stdout.splitlines() if fail_first.is_summary(line)]

    assert lines[0].startswith("ERROR")
    assert fail_first.is_caught(run.returncode, lines[-1])
    assert not fail_first.is_caught(1, "1 failed, 2 passed, 1 error in 0.1s")


def test_reasons_count_each_distinct_error_line():
    output = (
        "E   AssertionError: assert 1 == 2\n"
        "tests/test_x.py:3: AssertionError: assert 1 == 2\n"
        "E   AssertionError: assert 1 == 2\n"
        "E   ImportError: cannot import name 'x'\n"
    )

    assert fail_first.count_reasons(output) == {
        "AssertionError: assert 1 == 2": 2,
        "ImportError: cannot import name 'x'": 1,
    }


def test_probe_reports_a_script_whose_exit_status_differs(tmp_path, monkeypatch):
    package = tmp_path / "riko"
    package.mkdir()
    (package / "__init__.py").write_text("FIXED = False\n")
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "--no-verify", "-m", "base")
    (package / "__init__.py").write_text("FIXED = True\n")
    script = tmp_path / "probe.py"
    script.write_text("import riko\n\nraise SystemExit(int(riko.FIXED))\n")
    monkeypatch.setattr(fail_first, "ROOT_DIR", tmp_path)

    assert fail_first.probe("HEAD", script) == 0
    assert fail_first.probe("HEAD", tmp_path / "missing.py") == 1


def test_error_text_keeps_the_last_lines():
    output = "\n".join(f"line {n}" for n in range(30)) + "\n\n"
    assert fail_first.get_error_text(output, count=2) == ["line 28", "line 29"]
