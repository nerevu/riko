"""
Run a change's regression tests against the code before the change.

Proves each new or changed test fails without the fix (the /triage and /diagnose
"fails on the old code" step) without stashing, checking out, or touching the
user's tree. It exports ``--ref`` with ``git archive`` into a fresh temp folder,
overlays the test files that differ between ``--ref`` and the working tree
(``tests/``, helpers included, plus the skill scripts'
``test_*.py``/``conftest.py`` under ``.claude/skills/``), and runs pytest there.

Inputs: ``--ref`` (default ``HEAD``) and pytest selectors after ``--`` (test files,
node ids, or ``-k EXPR``). When the fix is uncommitted, ``--old PATH=SOURCE``
(repeatable) builds the old code instead: the working tree with each ``PATH`` swapped
for ``SOURCE`` (a file on disk, or ``REF:PATH``), committed through a private index on
top of ``--ref`` and reachable from no branch.

Outputs: pytest's ``FAILED`` and ``ERROR`` lines and summary from the old code, then a
verdict, then ``reasons:`` with each distinct error line and its count, so a test that
fails for the wrong reason (an ImportError, a helper the old code lacks) shows. When
pytest itself fails (exit 2 or more: a collection, usage, or plugin-load error), the
tail of its output prints under ``error:`` instead. Exits 0 when every selected test
fails or errors at ``--ref`` (the tests catch the bug; a test whose body passes but
whose teardown errors counts as caught) and 1 when any passes there (it guards
something else, or does not probe the bug).

``--probe SCRIPT`` is for an old ref whose tree cannot import today's tests. It runs a
plain Python script that imports only ``riko``, once against ``--ref`` (``riko``
alone, exported by ``git archive``) and once against the working tree, each from a
fresh folder outside the repository with that tree first on ``PYTHONPATH``. The
contract is the exit status: the script exits 0 when the behavior is as the old code
had it and nonzero when it is fixed (an uncaught raise does that). It reports caught,
and exits 0, when the two exit statuses differ, and prints each side's status and last
output line so a wrong-reason difference (an ImportError on the old tree) shows.

Origin: 2026-10-30 audit-triage session, where the same export, copy, and run was
done by hand. The temp folder is left in place (never deleted).
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from collections import Counter
from io import BytesIO
from pathlib import Path
from typing import TYPE_CHECKING

from riko.base._paths import ROOT_DIR

if TYPE_CHECKING:
    from collections.abc import Iterable

GIT = shutil.which("git") or "git"
PYTEST_FLAGS = (
    "-q",
    "--color=no",
    "-p",
    "no:randomly",
    "-p",
    "no:cacheprovider",
    "--no-cov",
    "--tb=line",
)
REASON_PREFIX = "E   "
SUMMARY_COUNT = re.compile(r"(\d+) (passed|failed|error)")
SUMMARY_WORDS = (" passed", " failed", " error")
TEST_PATHS = (
    "tests",
    ":(glob).claude/skills/**/test_*.py",
    ":(glob).claude/skills/**/conftest.py",
)


def get_changed_tests(ref: str) -> list[str]:
    """Gets the test files that differ from ``ref``, untracked ones included."""
    diff = [GIT, "diff", "--name-only", ref, "--", *TEST_PATHS]
    untracked = [GIT, "ls-files", "--others", "--exclude-standard", "--", *TEST_PATHS]
    names = (
        subprocess.check_output(cmd, cwd=ROOT_DIR, text=True)
        for cmd in (diff, untracked)
    )
    return sorted({name for output in names for name in output.split()})


def _git_bytes(
    *args: str, env: dict[str, str] | None = None, data: bytes | None = None
) -> bytes:
    run = subprocess.run(
        [GIT, *args], cwd=ROOT_DIR, env=env, input=data, check=True, capture_output=True
    )
    return run.stdout


def _git(
    *args: str, env: dict[str, str] | None = None, data: bytes | None = None
) -> str:
    return _git_bytes(*args, env=env, data=data).decode().strip()


def _read_source(source: str) -> bytes:
    path = Path(source)
    exists = path.exists()
    return path.read_bytes() if exists else _git_bytes("show", source)


def build_snapshot(parent: str, swaps: Iterable[str]) -> str:
    """Builds a commit of the working tree with each ``PATH=SOURCE`` swapped in."""
    index = Path(tempfile.mkdtemp(prefix="fail-first-index-")) / "index"
    env = {**os.environ, "GIT_INDEX_FILE": str(index)}
    _git("read-tree", parent, env=env)
    _git("add", "-A", env=env)

    for swap in swaps:
        path, source = swap.split("=", 1)
        blob = _git("hash-object", "-w", "--stdin", data=_read_source(source))
        _git("update-index", "--cacheinfo", f"100644,{blob},{path}", env=env)

    tree = _git("write-tree", env=env)
    return _git("commit-tree", tree, "-p", parent, "-m", "fail-first snapshot")


def build_old_tree(ref: str, swapped: Iterable[str] = ()) -> Path:
    """
    Builds ``ref``'s tree with the working tree's changed test files on top.

    A test file ``--old`` swapped keeps the snapshot's version, so a swap under
    ``tests/`` is not undone by the overlay.
    """
    folder = Path(tempfile.mkdtemp(prefix="fail-first-"))
    archive = subprocess.run(
        [GIT, "archive", ref], cwd=ROOT_DIR, check=True, capture_output=True
    )

    with tarfile.open(fileobj=BytesIO(archive.stdout)) as tar:
        tar.extractall(folder, filter="data")

    kept = set(swapped)

    for name in get_changed_tests(ref):
        if name not in kept and (ROOT_DIR / name).exists():
            (folder / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT_DIR / name, folder / name)

    return folder


def build_package_tree(ref: str) -> Path:
    """Builds a folder holding only ``ref``'s ``riko`` package."""
    folder = Path(tempfile.mkdtemp(prefix="fail-first-probe-"))
    archive = subprocess.run(
        [GIT, "archive", ref, "riko"], cwd=ROOT_DIR, check=True, capture_output=True
    )

    with tarfile.open(fileobj=BytesIO(archive.stdout)) as tar:
        tar.extractall(folder, filter="data")

    return folder


def run_script(script: Path, tree: Path) -> subprocess.CompletedProcess[str]:
    """
    Runs ``script`` from a fresh folder with ``tree`` first on ``PYTHONPATH``.

    ``-P`` keeps the script's own folder off ``sys.path``, so a script saved beside a
    ``riko`` package cannot import that one instead.
    """
    env = {**os.environ, "PYTHONPATH": str(tree)}
    return subprocess.run(
        [sys.executable, "-P", str(script.resolve())],
        cwd=tempfile.mkdtemp(prefix="fail-first-cwd-"),
        check=False,
        capture_output=True,
        text=True,
        env=env,
        timeout=300,
    )


def get_last_line(run: subprocess.CompletedProcess[str]) -> str:
    """Gets the last non-empty line a run printed, stderr first."""
    lines = [line for line in (run.stderr or run.stdout).splitlines() if line.strip()]
    return lines[-1] if lines else ""


def get_error_text(output: str, count: int = 20) -> list[str]:
    """Gets the last ``count`` non-empty lines of a failed pytest run's output."""
    lines = [line for line in output.splitlines() if line.strip()]
    return lines[-count:]


def probe(ref: str, script: Path) -> int:
    """Runs ``script`` against ``ref`` and the working tree; 0 when they differ."""
    old_tree = build_package_tree(ref)
    runs = {"old": run_script(script, old_tree), "new": run_script(script, ROOT_DIR)}
    caught = runs["old"].returncode != runs["new"].returncode
    verdict = (
        "the script's outcome differs" if caught else "the script's outcome is the same"
    )
    print(f"old code at {ref} in {old_tree}")

    for side, run in runs.items():
        print(f"{side}: exit {run.returncode}: {get_last_line(run)}")

    print(f"verdict: {verdict}")
    return 0 if caught else 1


def is_summary(line: str) -> bool:
    """Checks whether ``line`` is a pytest failure, error, or summary line."""
    is_report = line.startswith(("FAILED", "ERROR"))
    return is_report or any(word in line for word in SUMMARY_WORDS)


def count_reasons(output: str) -> Counter[str]:
    """Counts each distinct error line pytest printed for a failure."""
    lines = output.splitlines()
    return Counter(
        line.removeprefix(REASON_PREFIX).strip()
        for line in lines
        if line.startswith(REASON_PREFIX)
    )


def is_caught(returncode: int, summary: str) -> bool:
    """
    Checks whether pytest's exit code and summary line say every selected test failed.

    A test whose body passes but whose teardown errors is reported as both a pass and
    an error, so each pass must be matched by an error.
    """
    counts = {word: int(count) for count, word in SUMMARY_COUNT.findall(summary)}
    passed, errors = counts.get("passed", 0), counts.get("error", 0)
    return returncode == 1 and passed <= errors


def check_tests(ref: str, swapped: list[str], selectors: list[str]) -> int:
    """Runs the selected tests on ``ref``'s code; 0 when every one fails there."""
    folder = build_old_tree(ref, swapped)
    command = [sys.executable, "-m", "pytest", *PYTEST_FLAGS, "-o", "addopts=", "-rfE"]
    env = {**os.environ, "PYTHONPATH": str(folder)}
    run = subprocess.run(
        [*command, *selectors],
        cwd=folder,
        check=False,
        capture_output=True,
        text=True,
        env=env,
    )
    lines = [
        line.replace(f"{folder}/", "")
        for line in run.stdout.splitlines()
        if is_summary(line)
    ]
    summary = lines[-1] if lines else ""
    caught = is_caught(run.returncode, summary)

    if run.returncode not in {0, 1}:
        verdict = f"no test ran or pytest failed (exit {run.returncode})"
    elif caught:
        verdict = "every selected test fails on the old code"
    else:
        verdict = "some test passes on the old code"

    reasons = count_reasons(run.stdout.replace(f"{folder}/", ""))
    print(f"old code at {ref} in {folder}", *lines, sep="\n")
    print(f"verdict: {verdict}")

    if run.returncode in {0, 1}:
        print("reasons:", *(f"  {n}x {r}" for r, n in reasons.most_common()), sep="\n")
    else:
        output = f"{run.stdout}\n{run.stderr}".replace(f"{folder}/", "")
        print("error:", *(f"  {line}" for line in get_error_text(output)), sep="\n")
    return 0 if caught else 1


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(__doc__ or "").strip().splitlines()[0]
    )
    parser.add_argument("--ref", default="HEAD")
    parser.add_argument("--old", action="append", default=[], metavar="PATH=SOURCE")
    parser.add_argument("--probe", type=Path, metavar="SCRIPT")
    parser.add_argument("pytest_args", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    selectors = [arg for arg in args.pytest_args if arg != "--"]
    ref = build_snapshot(args.ref, args.old) if args.old else args.ref
    swapped = [swap.split("=", 1)[0] for swap in args.old]
    probed = args.probe is not None
    return probe(ref, args.probe) if probed else check_tests(ref, swapped, selectors)


if __name__ == "__main__":
    raise SystemExit(main())
