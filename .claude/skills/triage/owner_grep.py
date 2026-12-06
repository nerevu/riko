"""
Search every owner source for a finding's vocabulary in one call.

The /triage search agent's step 2 ("Find the owner") greps the gameplans, the
roadmap, the tracker, and the planning TOMLs for the module, concept, and
failure terms of each finding. Done one grep per turn, that is the costliest
part of a triage run; this script does the whole search at once and prints only
the matching paragraphs, each labeled with where it sits.

Inputs: one or more search terms (case-insensitive regular expressions; plain
words work as-is), ``--max`` (paragraphs to print, default 40), and ``--lines``
(lines kept per paragraph, default 8).

Outputs: a per-term count of hits by file, then the matching paragraphs ranked
by how many distinct terms each one matches and then by authority order
(``implementation-sequence.md``, topical gameplans, ``ROADMAP.md``,
``PHASE_CHECKLISTS.md``, ``gameplans/*.toml``). Each paragraph is headed by
``path:line``, its section heading, its bold lead-in (``**R7.add: ...**`` or a
slice's ``**<id>: <title>.**``), and the terms it matched. A TOML hit prints
its ``[[slices]]`` block and points at the slice's prose lead-in when the
same-named gameplan has one. Read anything more with one ``sed -n 'A,Bp'`` call.

Origin: 2026-12-05 token review, where triage search agents averaged about 36
turns, most of them single grep/sed reads of these same five sources.
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

_HEADING = re.compile(r"^#{1,6}\s+(.*)")
_LEAD_IN = re.compile(r"^\*\*(.+?)\*\*")
_SLICE_ID = re.compile(r'^id\s*=\s*"([^"]+)"')
_TABLE = re.compile(r"^\[\[?[^\]]+\]\]?\s*$")


@dataclass
class Paragraph:
    path: Path
    line: int
    lines: list[str]
    heading: str = ""
    lead_in: str = ""
    rank: int = 0
    terms: set[str] = field(default_factory=set)


def get_sources(root: Path) -> list[tuple[int, Path]]:
    """Gets the owner sources under ``root`` paired with their authority rank."""
    docs = root / "_docs"
    plans = docs / "gameplans"
    sequence = plans / "implementation-sequence.md"
    topical = sorted(p for p in plans.glob("*.md") if p != sequence)
    ranked = [
        (0, [sequence]),
        (1, topical),
        (2, [docs / "ROADMAP.md"]),
        (3, [docs / "PHASE_CHECKLISTS.md"]),
        (4, sorted(plans.glob("*.toml"))),
    ]
    return [(rank, p) for rank, paths in ranked for p in paths if p.is_file()]


def gen_markdown_paragraphs(path: Path, rank: int):
    """Yields ``path``'s blank-line-separated paragraphs with their section context."""
    heading = lead_in = ""
    block: list[str] = []
    start = 0
    for number, text in enumerate([*path.read_text().splitlines(), ""], 1):
        if text.strip():
            if not block:
                start = number
                lead = _LEAD_IN.match(text)
                lead_in = lead.group(1) if lead else lead_in

            if match := _HEADING.match(text):
                heading, lead_in = match.group(1), ""

            block.append(text)
        elif block:
            yield Paragraph(path, start, block, heading, lead_in, rank)
            block = []


def gen_toml_paragraphs(path: Path, rank: int):
    """Yields ``path``'s tables (one per ``[[slices]]`` block) labeled by id."""
    block: list[str] = []
    start = 1
    for number, text in enumerate([*path.read_text().splitlines(), "[[end]]"], 1):
        if _TABLE.match(text) and block:
            ids = [m.group(1) for line in block if (m := _SLICE_ID.match(line))]
            label = ids[0] if ids else block[0]
            yield Paragraph(path, start, block, label, "", rank)
            block, start = [], number

        block.append(text)


def find_prose(root: Path, toml: Path, slice_id: str) -> str:
    """Gets ``path:line`` of a slice's ``**<id>: ...**`` lead-in, or ``""``."""
    prose = toml.with_suffix(".md")
    found = ""
    if prose.is_file():
        marker = f"**{slice_id}: "
        for number, text in enumerate(prose.read_text().splitlines(), 1):
            if text.startswith(marker):
                found = f"{prose.relative_to(root)}:{number}"
                break

    return found


def search(root: Path, terms: list[str]) -> tuple[list[Paragraph], dict]:
    """Gets every paragraph matching a term, plus per-term hit counts by file."""
    patterns = {term: re.compile(term, re.IGNORECASE) for term in terms}
    counts: dict[str, dict[str, int]] = {term: {} for term in terms}
    hits = []
    for rank, path in get_sources(root):
        toml = path.suffix == ".toml"
        gen = gen_toml_paragraphs if toml else gen_markdown_paragraphs
        name = str(path.relative_to(root))
        for paragraph in gen(path, rank):
            text = "\n".join(paragraph.lines)
            for term, pattern in patterns.items():
                if found := len(pattern.findall(text)):
                    paragraph.terms.add(term)
                    counts[term][name] = counts[term].get(name, 0) + found

            if paragraph.terms:
                hits.append(paragraph)

    hits.sort(key=lambda p: (-len(p.terms), p.rank, str(p.path), p.line))
    return hits, counts


def format_report(root: Path, terms, hits, counts, limit: int, lines: int) -> str:
    """Builds the printed report: counts first, then the ranked paragraphs."""
    out = ["== hits per term (file: count)"]
    for term in terms:
        files = sorted(counts[term].items(), key=lambda kv: -kv[1])
        listed = ", ".join(f"{Path(name).name}: {n}" for name, n in files[:8])
        more = f", +{len(files) - 8} files" if len(files) > 8 else ""
        out.append(f"{term!r}: {listed or 'no hits'}{more}")

    shown = hits[:limit]
    out.append(f"\n== {len(shown)} of {len(hits)} matching paragraphs")
    for p in shown:
        where = f"{p.path.relative_to(root)}:{p.line}"
        context = " > ".join(filter(None, [p.heading, p.lead_in]))
        if p.path.suffix == ".toml":
            prose = find_prose(root, p.path, p.heading)
            context = f"slice {p.heading}" + (f" (prose: {prose})" if prose else "")

        out.append(f"\n-- {where}  [{context}]  terms: {', '.join(sorted(p.terms))}")
        out.extend(p.lines[:lines])
        if len(p.lines) > lines:
            end = p.line + len(p.lines) - 1
            out.append(f"   ... ({len(p.lines) - lines} more lines, to line {end})")

    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0].strip())
    parser.add_argument("terms", nargs="+", help="case-insensitive regexes")
    parser.add_argument("--max", type=int, default=40, help="paragraphs to print")
    parser.add_argument("--lines", type=int, default=8, help="lines per paragraph")
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="repo root")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    hits, counts = search(root, args.terms)
    print(format_report(root, args.terms, hits, counts, args.max, args.lines))
    return 0 if hits else 1


if __name__ == "__main__":
    sys.exit(main())
