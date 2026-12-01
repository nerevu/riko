"""
List feedback memories whose rule may be missing from the shared instruction files.

Purpose: lead generator for moving durable guidance out of agent-private memory and
into checked-in instructions (the "learn in the right place" principle). For every
`type: feedback` memory it pulls distinctive terms (backticked tokens and quoted user
phrases) and reports the memories where none or few of those terms appear in the
shared files. A hit does not prove the rule is stated there, and a miss does not
prove it is absent; every lead needs a manual read.

Inputs: optional `--memory DIR` (default: this project's Claude memory folder),
`--shared GLOB ...` (default: CLAUDE.md, CONTRIBUTING.rst, _docs/*.md,
tests/__init__.py, .claude/skills/*/SKILL.md, ~/.claude/skills/*/SKILL.md),
`--max-ratio` (default 0.34: report when at most this share of terms is found).

Outputs: one TSV line per lead on stdout: ratio, found/total, memory name,
the first missing terms.

Origin: 2026-11-30 audit of the agent workflow against an agentic-engineering
article.
"""

from __future__ import annotations

import argparse
import re
from pathlib import Path
from typing import TYPE_CHECKING

from memory_audit import DEFAULT_MEMORY

if TYPE_CHECKING:
    from collections.abc import Iterator

_HOME = Path.home()
_DEF_SHARED = (
    "CLAUDE.md",
    "CONTRIBUTING.rst",
    "_docs/*.md",
    "tests/__init__.py",
    ".claude/skills/*/SKILL.md",
    str(_HOME / ".claude/skills/*/SKILL.md"),
)
_TICKS = re.compile(r"`([^`\n]{3,60})`")
_QUOTES = re.compile(r"\"([^\"\n]{12,80})\"")


def gen_paths(patterns: tuple[str, ...]) -> Iterator[Path]:
    """Generates the files each pattern matches, absolute patterns from the root."""
    for pattern in patterns:
        root, glob = (
            (Path("/"), pattern[1:]) if pattern.startswith("/") else (Path(), pattern)
        )
        yield from root.glob(glob)


def get_terms(text: str) -> set[str]:
    """Gets a memory body's backticked tokens and quoted phrases."""
    return set(_TICKS.findall(text)) | set(_QUOTES.findall(text))


def main() -> None:
    """Prints one lead per feedback memory whose terms the shared files mostly lack."""
    parser = argparse.ArgumentParser(
        description="List memory rules missing from shared files."
    )
    parser.add_argument("--memory", type=Path, default=DEFAULT_MEMORY)
    parser.add_argument("--shared", nargs="+", default=_DEF_SHARED)
    parser.add_argument("--max-ratio", type=float, default=0.34)
    args = parser.parse_args()
    corpus = "\n".join(
        p.read_text(errors="ignore") for p in gen_paths(tuple(args.shared))
    )

    for path in sorted(args.memory.glob("*.md")):
        text = path.read_text()

        if "type: feedback" in text:
            body = text.split("---", 2)[-1]
            terms = get_terms(body)
            missing = sorted(t for t in terms if t not in corpus)
            found = len(terms) - len(missing)
            ratio = found / len(terms) if terms else 0.0

            if ratio <= args.max_ratio:
                leads = "; ".join(missing[:4])
                print(f"{ratio:.2f}\t{found}/{len(terms)}\t{path.stem}\t{leads}")


if __name__ == "__main__":
    main()
