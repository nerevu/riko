"""
Applies exact-text replacements that tolerate Markdown line wraps, with expected counts.

Purpose: bulk id or term renames across wrapped prose (a doc or memory file), where a
plain Edit misses an old phrase that a line wrap splits. Each replacement's words
match across any run of whitespace, line breaks included, and nothing is written when
any replacement's match count differs from the one expected. The new text goes in as
given, so a rewrap is left to prettify.

Inputs: FILE and SPEC.py, where SPEC defines ``SUBS = [(old, new, count), ...]``.

Outputs: the rewritten FILE and ``ok FILE``; or one ``MISMATCH found!=count: 'old'``
line per replacement whose count differs, no write, and exit status 1.

Origin: 2026-11-27, from the slice-rename triage agent's hand-run script; promoted
2026-12-12.

Run:

    python .claude/skills/wrapup/wrap_subs.py FILE SPEC.py
"""

from __future__ import annotations

import argparse
import re
import runpy
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable

type Sub = tuple[str, str, int]


def build_pattern(old: str) -> re.Pattern[str]:
    """Builds a pattern matching ``old``'s words across any whitespace."""
    return re.compile(r"\s+".join(re.escape(word) for word in old.split()))


def apply_subs(text: str, subs: Iterable[Sub]) -> tuple[str, list[str]]:
    """
    Applies each replacement in turn, noting each count that differs.

    Args:
        text: The text to rewrite.
        subs: The ``(old, new, count)`` replacements, applied in order.

    Returns:
        The rewritten text and one ``MISMATCH`` line per replacement whose match
        count differs from its expected count.

    Examples:
        >>> apply_subs("the old\\n  name", [("old name", "new name", 1)])
        ('the new name', [])
        >>> apply_subs("old name", [("old name", "new", 2)])[1]
        ["MISMATCH 1!=2: 'old name'"]

    """
    mismatches: list[str] = []

    for old, new, count in subs:
        text, found = build_pattern(old).subn(lambda _, new=new: new, text)

        if found != count:
            mismatches.append(f"MISMATCH {found}!={count}: {old!r}")

    return text, mismatches


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(__doc__ or "").strip().split("\n\n")[0],
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("file", type=Path, help="the file to rewrite")
    parser.add_argument("spec", type=Path, help="a Python file defining SUBS")
    args = parser.parse_args(argv)
    subs = runpy.run_path(str(args.spec))["SUBS"]
    text, mismatches = apply_subs(args.file.read_text(), subs)

    if not mismatches:
        args.file.write_text(text)

    for line in mismatches or [f"ok {args.file}"]:
        print(line)

    return int(bool(mismatches))


if __name__ == "__main__":
    sys.exit(main())
