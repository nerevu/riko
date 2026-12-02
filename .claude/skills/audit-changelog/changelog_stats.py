"""
Counts the unreleased changelog section's size and shape, per section and group.

Purpose: give a changelog audit its baseline in one command: words, top-level groups,
sub-bullets, and lines over the line limit for each section (New, Changes, Removed,
Fixes, Dev) of the unreleased section of ``docs/CHANGES.rst``. With ``--rev`` it also
compares against that revision's copy: the word delta per section and every top-level
group that is new since then (the unreleased groups are fixed; a new line belongs
under an existing group).

Inputs: ``--rev REV`` (optional, e.g. ``HEAD`` for uncommitted edits; any revision whose
first section is the same unreleased release, never the release tag), ``--groups`` (also
print each group's word count). Reads ``docs/CHANGES.rst`` from the repository root; the
unreleased section runs from the first version heading (``vX.Y.Z (``) to the second.

Outputs: one line per section, a total line, then (with ``--rev``) ``NEW GROUP``
lines. Exit 1 when ``--rev`` finds a new top-level group, else 0.

Origin: 2026-12-01, when the audit-changelog skill was written; the per-section word
counter had been retyped by hand in the 2026-11-01 and 2026-11-11 audits.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    from collections.abc import Iterator

_ROOT = Path(__file__).resolve().parents[3]
_CHANGES = "docs/CHANGES.rst"
_LINE_LENGTH = 88
_VERSION = re.compile(r"^v\d+\.\d+\.\d+ \(")
_UNDERLINE = re.compile(r"^~+$")
_TOP = re.compile(r"^- ")
_SUB = re.compile(r"^\s+- ")


class Section(NamedTuple):
    """One section of the unreleased release, with its top-level groups."""

    name: str
    lines: list[str]

    @property
    def words(self) -> int:
        """The section's word count, heading excluded."""
        return sum(len(line.split()) for line in self.lines)

    @property
    def groups(self) -> dict[str, int]:
        """
        Each top-level bullet's label, mapped to its word count.

        The label is the bullet's first line up to its first colon, so a group whose
        inline list grows keeps its label.
        """
        groups: dict[str, int] = {}
        label = None

        for line in self.lines:
            if _TOP.match(line):
                label = line[2:].split(":", maxsplit=1)[0].strip()
                groups[label] = 0

            if label is not None:
                groups[label] += len(line.split())

        return groups

    @property
    def subs(self) -> int:
        """The number of nested bullets."""
        return sum(1 for line in self.lines if _SUB.match(line))

    @property
    def long_lines(self) -> int:
        """The number of lines over the line limit."""
        return sum(1 for line in self.lines if len(line) > _LINE_LENGTH)


def _gen_sections(text: str) -> Iterator[Section]:
    """Yields the sections of the first (unreleased) version in ``text``."""
    lines = text.splitlines()
    starts = [i for i, line in enumerate(lines) if _VERSION.match(line)]
    end = starts[1] if len(starts) > 1 else len(lines)
    body = lines[starts[0] + 2 : end] if starts else []
    heads = [i - 1 for i, line in enumerate(body) if i and _UNDERLINE.match(line)]

    for pos, head in enumerate(heads):
        stop = heads[pos + 1] if pos + 1 < len(heads) else len(body)
        yield Section(body[head], body[head + 2 : stop])


def load_text(rev: str | None) -> str:
    """Loads the changelog from the working tree, or from ``rev`` through git."""
    if rev is None:
        text = (_ROOT / _CHANGES).read_text()
    else:
        command = ["git", "show", f"{rev}:{_CHANGES}"]
        text = subprocess.run(
            command, cwd=_ROOT, capture_output=True, text=True, check=True
        ).stdout

    return text


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    parser.add_argument("--rev")
    parser.add_argument("--groups", action="store_true")
    args = parser.parse_args()
    sections = list(_gen_sections(load_text(None)))
    old = {s.name: s for s in _gen_sections(load_text(args.rev))} if args.rev else {}
    new_groups = []

    for section in sections:
        before = old.get(section.name)
        delta = "" if before is None else f" delta={section.words - before.words:+d}"
        groups = section.groups
        print(
            f"{section.name}: words={section.words} groups={len(groups)} "
            f"subs={section.subs} long={section.long_lines}{delta}"
        )

        if args.groups:
            for label, words in groups.items():
                print(f"  {words:5d}  {label}")

        if args.rev:
            known = set() if before is None else set(before.groups)
            new_groups += [(section.name, g) for g in groups if g not in known]

    total = sum(s.words for s in sections)
    old_total = sum(s.words for s in old.values())
    print(f"Total: words={total}" + (f" delta={total - old_total:+d}" if old else ""))

    for name, label in new_groups:
        print(f"NEW GROUP {name}: {label}")

    return 1 if new_groups else 0


if __name__ == "__main__":
    sys.exit(main())
