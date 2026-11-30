"""
Flags Markdown headings a working-tree change added, removed, or re-levelled.

Purpose: after `rumdl fmt`, a reflowed `#NN` at a line start becomes a heading and
MD001 then demotes every later heading in the file. This lists each heading the diff
touches so a cascade shows up before the docs lint trips over a truncated section.

Inputs: optional git base (default `HEAD`) and optional paths (default every changed
`*.md` file).
A renamed file is compared with its old path, so a pure rename lists nothing.
Outputs: `path: -old` / `path: +new` lines per touched heading, `relevelled` for a
heading whose text survives at another level; exit 1 when any heading was
relevelled or a new heading looks like a wrapped issue number (`## 60:`).

Headings come from each file's parsed GitHub Markdown at the base and in the tree.

Origin: 2026-11-05 gameplan audit triage, where `rumdl fmt` demoted 18 headings in
implementation-sequence.md and the restore was done by hand.
"""

import argparse
import re
import shutil
import subprocess
import sys
from collections import Counter
from pathlib import Path

import wenmode
from wenmode.ast import plain_text
from wenmode.headings import iter_headings
from wenmode.plugins import frontmatter
from wenmode.presets import github

GIT = shutil.which("git") or "git"
_ISSUE_LIKE = re.compile(r"^\d+:")
DESCRIPTION = "Flag Markdown headings a working-tree change added, removed, or moved."
PARSER = wenmode.Wenmode(rules=github(), plugins=[frontmatter])


def _git(*args: str) -> str:
    """Runs git and returns its output, or ``""`` when it fails."""
    result = subprocess.run([GIT, *args], capture_output=True, text=True, check=False)
    return result.stdout if result.returncode == 0 else ""


def _count_headings(text: str) -> Counter[tuple[int, str]]:
    """Counts each (level, rendered text) heading in a Markdown document."""
    headings = iter_headings(PARSER.parse(text))
    return Counter((heading.depth, plain_text(heading)) for heading in headings)


def _gen_heading_changes(base: str, paths: list[str]):
    """Yields (path, sign, level, text) for each removed, then added, heading."""
    pathspec = paths or ["*.md"]
    changed = _git("diff", "--name-status", "-M", "--relative", base, "--", *pathspec)

    for line in changed.splitlines():
        _, old, *new = line.split("\t")
        path = new[0] if new else old
        before = _count_headings(_git("show", f"{base}:./{old}"))
        after = _count_headings(Path(path).read_text() if Path(path).exists() else "")
        yield from ((path, "-", *key) for key in (before - after).elements())
        yield from ((path, "+", *key) for key in (after - before).elements())


def main(argv: list[str] | None = None) -> int:
    """Prints touched headings and returns 1 on a relevel or issue-like heading."""
    parser = argparse.ArgumentParser(description=DESCRIPTION)
    parser.add_argument(
        "args",
        nargs="*",
        metavar="BASE|PATH",
        help="an optional git base (default HEAD), then Markdown paths (default all)",
    )
    args = parser.parse_args(argv).args
    base = args.pop(0) if args and not args[0].endswith(".md") else "HEAD"
    changes = list(_gen_heading_changes(base, args))
    removed = {
        (path, text): level for path, sign, level, text in changes if sign == "-"
    }
    bad = 0

    for path, sign, level, text in changes:
        old = removed.get((path, text)) if sign == "+" else None
        tag = "relevelled" if old is not None and old != level else ""
        issue = sign == "+" and _ISSUE_LIKE.match(text)
        bad += bool(tag or issue)
        print(
            f"{path}: {sign}{'#' * level} {text}  {tag}{' issue-like' if issue else ''}"
        )

    return int(bad > 0)


if __name__ == "__main__":
    sys.exit(main())
