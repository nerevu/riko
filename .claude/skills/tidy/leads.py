"""
Runs tidy's opening checks over a saved scope diff, side by side.

Usage:
    python ~/.claude/skills/land/gates.py scope tidy --leads
    python .claude/skills/tidy/leads.py --diff-file .claude/tidy-scope.diff
        --base BASE [--manage CMD] TOUCHED...

``gates.py scope tidy --leads`` calls it after the scope, from the repository root, with
the saved diff, the scope's base, and the touched paths (as configured by the tidy
gate's ``leads`` in ``.claude/land/land.toml``). It runs the tidy lint selectors
(``--manage`` plus ``lint --terms --literals --docstrings --bindings --tests
--helpers``), ``neighborhood.py --context 2``, ``mistake_scan.py``, ``helper_order.py``,
``reuse_scan.py --tests`` (as ``reuse_scan``, whose leads each carry an ``exact`` or
``idiom`` tier, then again with ``--shapes`` as ``reuse_shapes``),
``precedent_scan.py``, and ``simplify_scan.py`` over that diff, plus
``heading_drift.py`` when a ``*.md`` file is touched, ``changelog_widows.py`` when
``docs/CHANGES.rst`` is, and ``overlap_scan.py --files`` over each touched
``tests/<tier>/test_*.py``. Each prints whole on stdout
under its own ``--- <name>`` header (with its exit code when non-zero), in that order.
It always exits 0; the scope owns the exit code.
"""

from __future__ import annotations

import argparse
import re
import shlex
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping

DESCRIPTION = "Run tidy's opening checks over a saved scope diff."
MANAGE = "uv run --active --no-sync python -m riko.cli.manage"
TIDY_DIR = Path(__file__).resolve().parent
TIDY_LINT = (
    "lint",
    "--terms",
    "--literals",
    "--docstrings",
    "--bindings",
    "--tests",
    "--helpers",
)
TEST_FILE = re.compile(r"^tests/[^/]+/test_[^/]*\.py$")
CHANGELOG = "docs/CHANGES.rst"
LEAD_NAMES = (
    "lint",
    "neighborhood",
    "mistake_scan",
    "helper_order",
    "reuse_scan",
    "reuse_shapes",
    "precedent_scan",
    "simplify_scan",
    "heading_drift",
    "changelog_widows",
    "overlap_scan",
)


def build_lead_prefixes(manage: list[str]) -> dict[str, list[str]]:
    """Builds the default command prefix of each ``--leads`` check."""
    python = [sys.executable]
    return {
        "lint": manage,
        "neighborhood": python,
        "mistake_scan": ["uv", "run", "--active", "--no-sync", "python"],
        "helper_order": python,
        "reuse_scan": python,
        "reuse_shapes": python,
        "precedent_scan": python,
        "simplify_scan": python,
        "heading_drift": python,
        "changelog_widows": python,
        "overlap_scan": python,
    }


def build_lead_commands(
    prefixes: Mapping[str, list[str]], diff_file: Path, base: str, touched: list[str]
) -> dict[str, list[str]]:
    """Builds the command of each lead that applies to the ``touched`` paths."""
    tests = [name for name in touched if TEST_FILE.match(name)]
    script = {name: str(TIDY_DIR / f"{name}.py") for name in LEAD_NAMES}
    script["reuse_shapes"] = script["reuse_scan"]
    commands = {
        "lint": [*prefixes["lint"], *TIDY_LINT],
        "neighborhood": [
            *prefixes["neighborhood"],
            script["neighborhood"],
            "--diff-file",
            str(diff_file),
            "--context",
            "2",
        ],
        "mistake_scan": [
            *prefixes["mistake_scan"],
            script["mistake_scan"],
            "--diff-file",
            str(diff_file),
        ],
        "helper_order": [
            *prefixes["helper_order"],
            script["helper_order"],
            "--diff-file",
            str(diff_file),
        ],
        "reuse_scan": [
            *prefixes["reuse_scan"],
            script["reuse_scan"],
            "--diff-file",
            str(diff_file),
            "--tests",
        ],
        "reuse_shapes": [
            *prefixes["reuse_shapes"],
            script["reuse_shapes"],
            "--diff-file",
            str(diff_file),
            "--tests",
            "--shapes",
        ],
        "precedent_scan": [
            *prefixes["precedent_scan"],
            script["precedent_scan"],
            "--diff-file",
            str(diff_file),
        ],
        "simplify_scan": [
            *prefixes["simplify_scan"],
            script["simplify_scan"],
            "--diff-file",
            str(diff_file),
        ],
    }

    if any(name.endswith(".md") for name in touched):
        commands["heading_drift"] = [
            *prefixes["heading_drift"],
            script["heading_drift"],
            base,
        ]

    if CHANGELOG in touched:
        commands["changelog_widows"] = [
            *prefixes["changelog_widows"],
            script["changelog_widows"],
        ]

    if tests:
        commands["overlap_scan"] = [
            *prefixes["overlap_scan"],
            script["overlap_scan"],
            "--files",
            *tests,
        ]

    return commands


def _run_captured(command: list[str]) -> tuple[int, str]:
    found = subprocess.run(
        command, capture_output=True, text=True, errors="replace", check=False
    )
    return found.returncode, found.stdout + found.stderr


def run_leads(commands: Mapping[str, list[str]]) -> None:
    """Runs the lead ``commands`` side by side, printing each whole in table order."""
    with ThreadPoolExecutor(max(len(commands), 1)) as pool:
        futures = {
            name: pool.submit(_run_captured, command)
            for name, command in commands.items()
        }

    for name in LEAD_NAMES:
        if name in futures:
            code, output = futures[name].result()
            status = f" (exit {code})" if code else ""
            text = output.rstrip("\n") or "(no output)"
            print(f"--- {name}{status}\n{text}", flush=True)


def main(argv: list[str] | None = None) -> int:
    """Parses the command line and prints each applicable lead's output."""
    parser = argparse.ArgumentParser(description=DESCRIPTION)
    parser.add_argument("--diff-file", type=Path, required=True)
    parser.add_argument("--base", required=True)
    parser.add_argument(
        "--manage",
        default=MANAGE,
        help=f"the manage command the lint lead runs (default: {MANAGE})",
    )
    parser.add_argument("touched", nargs="*", help="the paths the scope touched")
    args = parser.parse_args(argv)
    prefixes = build_lead_prefixes(shlex.split(args.manage))
    run_leads(build_lead_commands(prefixes, args.diff_file, args.base, args.touched))
    return 0


if __name__ == "__main__":
    sys.exit(main())
