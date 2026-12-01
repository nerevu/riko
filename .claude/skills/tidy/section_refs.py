"""
List surviving references to a renumbered section of a Markdown doc.

Inputs: FILE (the doc whose heading was renumbered), OLD and NEW section numbers
(for example ``3.6`` ``3.7``); run from the repo root.
Outputs: ``path:line: text`` for every ``§OLD`` reference in FILE itself and every
``FILE … §OLD`` / ``FILE) §OLD`` reference across ``_docs``, ``.claude`` and ``docs``
(``_docs/archive`` excluded), so each can be checked against NEW by hand.
Origin: 2026-12-01 /land tidy of performance.md (§3.6 Open decisions → §3.7), where
the agent ran this sweep by hand; promoted from drafts the same day.
"""

import re
import shutil
import subprocess
from argparse import ArgumentParser
from pathlib import Path

GIT = shutil.which("git") or "git"
ROOTS = ("_docs", ".claude", "docs", ":(exclude)_docs/archive")


def main(argv: list[str] | None = None) -> int:
    parser = ArgumentParser(description="List references to a renumbered section.")
    parser.add_argument("path", help="the Markdown doc whose heading was renumbered")
    parser.add_argument("old", help="the section's old number, such as 3.6")
    parser.add_argument("new", help="the section's new number, such as 3.7")
    args = parser.parse_args(argv)
    path, old, new = args.path, args.old, args.new
    name = Path(path).name
    own = re.compile(rf"§{re.escape(old)}(?!\.?\d)")
    cross = re.compile(rf"{re.escape(name)}\)?[^§\n]{{0,40}}§{re.escape(old)}(?!\.?\d)")
    hits = []

    for number, line in enumerate(Path(path).read_text().splitlines(), 1):
        if own.search(line):
            hits.append(f"{path}:{number}: {line.strip()}")

    grep = [GIT, "grep", "-n", "-I", "-e", f"§{old}", "--", *ROOTS]
    found = subprocess.run(grep, capture_output=True, text=True, check=False).stdout

    for row in found.splitlines():
        where, _, text = row.split(":", 2)
        if Path(where).resolve() != Path(path).resolve() and cross.search(text):
            hits.append(row)

    print("\n".join(hits) or f"no §{old} references (new number §{new})")
    return 1 if hits else 0


if __name__ == "__main__":
    raise SystemExit(main())
