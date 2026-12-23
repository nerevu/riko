"""
Compares reuse_scan's leads and runtime between HEAD and the working copy.

Usage:
    python .claude/tidy/reuse_ab.py --all --tests
    python .claude/tidy/reuse_ab.py --tests --diff-file .claude/tidy-scope.diff

Every argument passes through to ``reuse_scan.py``. It writes every ``reuse_*.py``
module tracked at HEAD into a fresh temp folder, so the HEAD scanner loads none of the
working copy's ``reuse_*`` modules. It runs that copy and the working copy back to back
on the same tree (the copy imports ``mistake_scan`` from this folder, so its ``ROOT``
stays the repository), and prints each side's runtime and the ratio. Then it diffs the
lead lines twice:

    brackets   the whole ``[tier; note; tags]`` bracket stripped: leads gained or lost
    tags       only the tier stripped, on both sides: note or tag changes on kept leads

It is the acceptance check for any change to a ``reuse_*.py`` module (memory
``reuse-scan-rulings``: measure against the HEAD scanner, rule every new lead). It
exits 0 once both scans finish, whether or not they found leads, and exits nonzero with
the scanner's stderr when either scan crashes.

Promoted 2026-12-14 from ``drafts/reuse_ab_diff.py``, whose second pass stripped tiers
on the new side only and reported every kept ``exact`` lead as lost and new.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from mistake_scan import ROOT, git

_SELF = Path(__file__).name
TIDY_DIR = Path(__file__).resolve().parent
SCAN_OK = frozenset({0, 1})
TRACEBACK = "Traceback (most recent call last)"
BRACKET = re.compile(r"\) \[[^\]]*\] \| ")
TIER = re.compile(r"\) \[(?:exact|idiom)(?:; )?([^\]]*)\] \| ")


def _strip_tier(found: re.Match[str]) -> str:
    rest = found.group(1)
    return f") [{rest}] | " if rest else ") | "


def gen_leads(text: str, pattern: re.Pattern[str], repl) -> set[str]:
    """Gets the lead lines of one run with ``pattern`` replaced."""
    return {
        pattern.sub(repl, line) for line in text.splitlines() if "could use" in line
    }


def load_head_modules() -> list[Path]:
    """
    Loads the ``reuse_*.py`` module paths tracked at HEAD, this script excluded.

    They are read from the folder HEAD tracks ``reuse_scan.py`` in, wherever it was.

    Raises:
        SystemExit: HEAD tracks no ``reuse_scan.py``.

    """
    paths = [
        Path(line) for line in git("ls-tree", "-r", "--name-only", "HEAD").splitlines()
    ]
    scanners = [p for p in paths if p.name == "reuse_scan.py"]

    if not scanners:
        msg = "HEAD tracks no reuse_scan.py"
        raise SystemExit(msg)

    folder = min(scanners, key=lambda p: p.parts[0] != ".claude").parent
    return [
        p
        for p in paths
        if p.parent == folder and p.match("reuse_*.py") and p.name != _SELF
    ]


def build_head_copy() -> Path:
    """Builds a temp folder holding every ``reuse_*.py`` module tracked at HEAD."""
    folder = Path(tempfile.mkdtemp())

    for rel in load_head_modules():
        (folder / rel.name).write_text(git("show", f"HEAD:{rel}"))

    return folder


def run_scan(script: Path, args: list[str]) -> tuple[float, str]:
    """
    Runs one reuse_scan copy, returning its runtime and stdout.

    Raises:
        SystemExit: The scan exited with a code other than 0 (no leads) or 1 (leads),
            or exited 1 with a traceback (an uncaught exception, not leads).

    """
    env = {**os.environ, "PYTHONPATH": str(TIDY_DIR)}
    start = time.perf_counter()
    found = subprocess.run(
        [sys.executable, str(script), *args],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    crashed = found.returncode == 1 and TRACEBACK in found.stderr

    if crashed or found.returncode not in SCAN_OK:
        msg = f"{script} exited {found.returncode}:\n{found.stderr}"
        raise SystemExit(msg)

    return time.perf_counter() - start, found.stdout


def report(label: str, head: set[str], new: set[str]) -> None:
    """Prints the leads ``new`` gained and lost against ``head``."""
    print(f"=== {label}: new {len(new - head)}, lost {len(head - new)}")
    print(*(f"NEW  {line}" for line in sorted(new - head)), sep="\n")
    print(*(f"LOST {line}" for line in sorted(head - new)), sep="\n")


def main(argv: list[str] | None = None) -> int:
    """Prints the runtime ratio and lead diffs of HEAD vs the working reuse_scan."""
    args = sys.argv[1:] if argv is None else argv
    head_time, head_out = run_scan(build_head_copy() / "reuse_scan.py", args)
    new_time, new_out = run_scan(TIDY_DIR / "reuse_scan.py", args)
    ratio = new_time / head_time if head_time else float("inf")
    print(f"HEAD {head_time:.2f} s, new {new_time:.2f} s ({ratio:.2f}x)")
    report("brackets", *(gen_leads(o, BRACKET, ") | ") for o in (head_out, new_out)))
    report("tags", *(gen_leads(o, TIER, _strip_tier) for o in (head_out, new_out)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
