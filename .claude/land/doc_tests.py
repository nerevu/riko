"""
Runs the doctests of the documentation files changed since the doctests gate passed.

Usage:
    python .claude/land/doc_tests.py

The full suite never reads ``docs/`` or ``README.rst``, so editing them leaves its
pass standing; this gate reads only those files and reruns just their doctests. It
asks ``gates.py scope doctests`` for the base the gate last passed on, lists the
``docs/*.rst`` files and ``README.rst`` that changed since then (untracked ones
included), keeps those that hold a ``>>>`` prompt, and runs pytest on them. With no
recorded base, or without ``gates.py``, it runs every documentation file that holds a
doctest. A change to riko code reruns the full suite, which collects these files too.

Exit status is pytest's, or 0 when no changed file holds a doctest.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_GATES = Path.home() / ".claude/skills/land/gates.py"
_BASE_RE = re.compile(r"^base: (\S+)$", re.MULTILINE)
_DOC_PATHS = ("docs", "README.rst")
_PROMPT = ">>> "
_UNTRACKED = ("ls-files", "--others", "--exclude-standard", "--")
GIT = shutil.which("git") or "git"


def _git(*args: str) -> list[str]:
    """Gets the output lines of a git command."""
    result = subprocess.run(
        [GIT, "-C", str(_ROOT), *args], capture_output=True, text=True, check=True
    )
    return result.stdout.splitlines()


def _is_doc(name: str) -> bool:
    """Whether ``name`` is a documentation file the doctests gate owns."""
    return name == "README.rst" or (name.startswith("docs/") and name.endswith(".rst"))


def load_base() -> str | None:
    """Loads the base the doctests gate last passed on, or None when unknown."""
    base = None

    if _GATES.exists():
        args = [sys.executable, str(_GATES), "scope", "doctests"]
        result = subprocess.run(
            args, capture_output=True, text=True, check=False, cwd=_ROOT
        )

        if (match := _BASE_RE.search(result.stdout)) is not None:
            base = match.group(1)

    return base


def load_changed(base: str | None) -> list[str]:
    """Loads the documentation files changed since ``base``, or all of them."""
    if base is None:
        names = _git("ls-files", "--cached", *_UNTRACKED[1:], *_DOC_PATHS)
    else:
        tracked = _git("diff", "--name-only", base, "--", *_DOC_PATHS)
        untracked = _git(*_UNTRACKED, *_DOC_PATHS)
        names = [*tracked, *untracked]

    return sorted({name for name in names if _is_doc(name) and (_ROOT / name).exists()})


def main() -> int:
    """Runs the changed documentation files' doctests; returns the exit status."""
    changed = load_changed(load_base())
    files = [name for name in changed if _PROMPT in (_ROOT / name).read_text()]

    if files:
        print(f"doctests: {' '.join(files)}")
        args = ["-m", "pytest", "-q", "--no-cov", "-p", "no:cacheprovider", *files]
        code = subprocess.run(
            [sys.executable, *args], check=False, cwd=_ROOT
        ).returncode
    else:
        print("doctests: no changed documentation file holds a doctest")
        code = 0

    return code


if __name__ == "__main__":
    sys.exit(main())
