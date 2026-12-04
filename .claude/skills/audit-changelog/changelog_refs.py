"""
Lists old names an unreleased rename or removal cites that no released section names.

Purpose: every renamed or removed shipped name needs a released reference point, an
entry in an earlier release that named it. For each old name in the unreleased
section's "Renamed (old → new)" items and Removed items, this checks whether any
released section names it in a ``literal``, and for each one that none does, scans
the version tags oldest-first for the first release whose ``riko/`` code contains it
(the release to backfill) and checks whether the newest tag still does.

Inputs: ``--all`` (also print exempt names with their reason); ``--cited`` (instead
check every supported name, ``STABLE | EXTENSION | TYPES``, that any Changes or Removed
item cites anywhere and the newest tag's public ``__all__`` lists, read the way
``surface_diff.py`` reads it: the "instead of X" citations the default scan misses; a
word the tag has only in prose, a parameter, or a type alias does not count; run it
under the project environment). Reads
``docs/CHANGES.rst`` from the repository root and the repository's ``v*`` tags,
caching each tag's answers in ``.git/changelog-refs-qw.json`` (a release tag never
changes, and a recut tag gets a new object id). Old names are the ``literal`` spans
left of ``→`` in an item, or, with no arrow, before its first ``:``/``.``;
parenthesized asides are skipped. A name is matched by its last dotted component, call
arguments dropped.

Exempt by user ruling (2026-11-10), printed only with ``--all``: a name the first
``riko/`` tag already had and the newest tag still has (``pre-v0.28``); a parameter,
option, or key of an owner the item names (``param``: ```owner``'s ``name```); and the
accepted names in ``_ACCEPTED``.

Outputs: one line per lead: ``NAME  first=TAG  :: item text``; ``TAG`` is ``-`` when no
tag's code has the word, and ``newest=absent`` follows a found ``TAG`` when the newest
tag's code lacks the word (a name removed before the latest release). Leads still need
reading: a generic word can match unrelated code. Exit 1 on any lead. Exit 0 is not
proof: a dotted name whose last part is a common word (``resolve``, ``parse``) counts
as named by any released literal holding it.

Origin: rebuilt 2026-12-01 for the audit-changelog skill from the disposed
``changelog_refs.py`` draft (2026-11-10 /audit after the ``reset_registry`` gap), which
took a hand list of names instead of reading them from the changelog.
"""

from __future__ import annotations

import argparse
import importlib
import json
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path(__file__).parents[1] / "wrapup"))

import changelog_stats
import surface_diff

_ROOT = changelog_stats._ROOT
_CACHE = "changelog-refs-qw.json"
_ACCEPTED = frozenset({"pprint2", "topsort", "multi", "subtypes"})
_LITERAL = re.compile(r"``([^`]+)``")
_NAME = re.compile(r"^[A-Za-z_][\w.]*$")
_TAG = re.compile(r"^v\d+\.\d+\.\d+$")
_VERSION = re.compile(r"^v\d+\.\d+\.\d+ \(", re.MULTILINE)
_STOP = re.compile(r":|\. ")
_ARROW = "→"
_RENAMED = "Renamed"
_REMOVED = "Removed"
_PREFIXES = ("riko.ext.", "riko.types.", "riko.io.", "riko.")


def _get_leaf(name: str) -> str:
    """Gets a dotted name's last component."""
    return name.rsplit(".", maxsplit=1)[-1]


def get_items(section: changelog_stats.Section, group: str = "") -> list[str]:
    """Gets each nested item under the groups starting with ``group``, one line each."""
    items: list[str] = []
    inside = False

    for line in section.lines:
        if changelog_stats._TOP.match(line):
            inside = line[2:].startswith(group)
        elif inside and changelog_stats._SUB.match(line):
            items.append(line.strip()[2:])
        elif inside and items and line.startswith("    ") and line.strip():
            items[-1] += " " + line.strip()

    return items


def get_old_names(item: str) -> list[str]:
    """Gets the old names an item cites: before its arrow, else before ``:``/``.``."""
    head = item.split(_ARROW, maxsplit=1)[0] if _ARROW in item else _STOP.split(item)[0]
    head = re.sub(r"\([^)]*\)", "", head)
    names = [re.sub(r"\(.*$|=$", "", span) for span in _LITERAL.findall(head)]
    return [name for name in names if _NAME.match(name)]


def get_cited_names(item: str, supported: frozenset[str]) -> list[str]:
    """Gets every supported name an item's literals cite, prefix and call dropped."""
    names: list[str] = []

    for span in _LITERAL.findall(item):
        for prefix in _PREFIXES:
            span = span.removeprefix(prefix)

        head = re.split(r"[.(\[ =…]", span)[0]

        if head in supported:
            names.append(head)

    return names


def load_supported() -> frozenset[str]:
    """Loads the supported surface from ``riko/base/_api_surface.py``."""
    sys.path.insert(0, str(_ROOT))
    surface = importlib.import_module("riko.base._api_surface")
    return frozenset(surface.STABLE | surface.EXTENSION | surface.TYPES)


def load_public(ref: str) -> frozenset[str]:
    """Loads the names the public packages' ``__all__`` lists at ``ref``."""
    names: set[str] = set()

    for package in surface_diff._PACKAGES:
        names |= surface_diff._read_all(package, ref) or set()

    return frozenset(names)


def is_named(name: str, released: str) -> bool:
    """Checks whether a released ``literal`` holds the name's last component."""
    word = re.escape(_get_leaf(name))
    return re.search(rf"``[^`\n]*\b{word}\b[^`\n]*``", released) is not None


def _git(*args: str) -> str:
    """Runs a git command at the repository root and returns its output."""
    command = ["git", *args]
    return subprocess.run(
        command, check=True, cwd=_ROOT, capture_output=True, text=True
    ).stdout


def load_tags() -> dict[str, str]:
    """Loads each release tag's object id, oldest version first."""
    refs = _git(
        "for-each-ref",
        "--sort=v:refname",
        "--format=%(refname:short) %(objectname)",
        "refs/tags/v*",
    )
    pairs = (line.split() for line in refs.splitlines())
    return {tag: sha for tag, sha in pairs if _TAG.match(tag)}


def _has_word(sha: str, word: str, known: dict[str, bool]) -> bool:
    """Checks whether ``sha``'s ``riko/`` code has ``word``, caching each answer."""
    key = f"{sha}:{word}"

    if key not in known:
        command = ["git", "grep", "-qw", word, sha, "--", "riko"]
        result = subprocess.run(command, check=False, cwd=_ROOT, capture_output=True)
        known[key] = result.returncode == 0

    return known[key]


def load_first_tag(word: str, tags: dict[str, str], known: dict[str, bool]) -> str:
    """Loads the oldest tag whose code has ``word``, or ``-`` when none does."""
    found = (tag for tag, sha in tags.items() if _has_word(sha, word, known))
    return next(found, "-")


def get_exemption(name: str, item: str, first: str, oldest: str, newest: bool) -> str:
    """Gets why a name needs no released reference point, or ``""``."""
    if _get_leaf(name) in _ACCEPTED:
        reason = "accepted"
    elif f"'s ``{name}``" in item:
        reason = "param"
    elif first == oldest and newest:
        reason = "pre-v0.28"
    else:
        reason = ""

    return reason


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--cited", action="store_true")
    args = parser.parse_args()
    text = changelog_stats.load_text(None)
    starts = [m.start() for m in _VERSION.finditer(text)]
    released = text[starts[1] :] if len(starts) > 1 else ""
    sections = {s.name: s for s in changelog_stats._gen_sections(text)}
    changes, removed = sections.get("Changes"), sections.get(_REMOVED)
    items = get_items(changes, "" if args.cited else _RENAMED) if changes else []
    items += get_items(removed) if removed else []
    seen: set[str] = set()
    tags = load_tags()
    newest = tags[list(tags)[-1]]
    supported = load_supported() & load_public(newest) if args.cited else frozenset()
    cache = _ROOT / _git("rev-parse", "--git-common-dir").strip() / _CACHE
    known = json.loads(cache.read_text()) if cache.exists() else {}
    oldest = load_first_tag("riko", tags, known)
    leads = 0

    for item in items:
        names = get_cited_names(item, supported) if args.cited else get_old_names(item)

        for name in names:
            leaf = _get_leaf(name)

            if args.cited and name in seen:
                continue

            seen.add(name)
            first = (
                "" if is_named(name, released) else load_first_tag(leaf, tags, known)
            )
            removed = first not in {"", "-"} and not _has_word(newest, leaf, known)

            if first:
                reason = get_exemption(name, item, first, oldest, not removed)
            else:
                reason = "named"

            absent = "  newest=absent" if removed else ""

            if not reason:
                leads += 1
                print(f"{name}  first={first}{absent}  :: {item[:90]}")
            elif args.all and reason != "named":
                print(f"{name}  exempt={reason}  :: {item[:90]}")

    cache.write_text(json.dumps(known, indent=0, sort_keys=True))
    return 1 if leads else 0


if __name__ == "__main__":
    sys.exit(main())
