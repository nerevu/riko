"""
Prints the GitHub issues riko's planning data tracks, as the land issue provider.

Purpose: each GitHub issue the plan tracks is recorded once, as an ``issues`` list on
the slice or phase that owns it, and the strict-xfail tripwires that slice turns into
passing tests are its ``flips``. ``/sync-issues`` and ``/land`` read both through
this adapter, named by ``[issues] provider`` in ``.claude/land/land.toml``.
Inputs: ``--root TREE``, the tree whose ``_docs/gameplans/*.toml`` to load (the
working tree, or a commit-plan step's parent tree written to a temp folder).
Outputs: one JSON object on stdout: ``owners`` maps every slice and phase ref to
``{"landed": BOOL}`` (its derived status is complete), and ``issues`` maps each
listed issue number to its owning refs and their ``flips`` as ``tests``. Exits 2 when
the planning data does not load.

``--root TREE record OWNER N`` adds issue N to the ``issues`` list of the slice or
phase ``OWNER`` in the TOML file that defines it, in sorted order and leaving the
rest of the file's text as it was, then reloads the plans to confirm. It prints one
line and exits 0, also when N is already listed (the file is then untouched), or 2
for an unknown owner, a phase that lists slices, or a failed edit, after rewriting
the file's original text.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tomllib
from bisect import bisect
from collections import defaultdict
from pathlib import Path
from typing import TYPE_CHECKING

import tomlkit
from tomlkit.exceptions import TOMLKitError

from riko.cli._planning import Lane, Node, PlanningError, load_planning

if TYPE_CHECKING:
    from tomlkit.container import Container as TomlContainer
    from tomlkit.items import InlineTable, Table

    from riko.cli._planning import Container, PlanningData, Slice

GAMEPLANS = Path("_docs/gameplans")
_SPACED_CLOSE = re.compile(r"\s\}(,?)\s*$")
_TIGHT_CLOSE = re.compile(r"(\S)\}(,?)(\s*)$")


class RecordError(Exception):
    """An issue number that cannot be recorded on its owner."""


def build_issues(data: PlanningData) -> dict[str, dict]:
    """
    Builds the provider output from planning data.

    Args:
        data: The planning data to report.

    Returns:
        The ``owners`` and ``issues`` tables, issue numbers as string keys.

    Examples:
        >>> from datetime import date
        >>>
        >>> from riko.cli._planning import PlanningData
        >>>
        >>> slices = [{"id": "a", "landed": date(2026, 1, 1), "issues": [4]}]
        >>> plan = {"phases": {"X1": {"slices": slices}}}
        >>> built = build_issues(PlanningData.from_documents({"plan": plan}, {}))
        >>> built["owners"]
        {'X1': {'landed': True}, 'X1.a': {'landed': True}}
        >>> built["issues"]
        {'4': {'owners': ['X1.a'], 'tests': []}}

    """
    phases = (node.id for plan in data.plans for node in plan.phases)
    refs = sorted({*phases, *data.slices})
    owners = {ref: {"landed": data.get_status(ref) == "complete"} for ref in refs}
    issues: dict[int, dict[str, list[str]]] = defaultdict(
        lambda: {"owners": [], "tests": []}
    )

    for ref, item in data.slices.items():
        for number in item.issues:
            issues[number]["owners"].append(ref)
            tests = issues[number]["tests"]
            tests.extend(flip for flip in item.flips if flip not in tests)

    return {
        "owners": owners,
        "issues": {str(number): issues[number] for number in sorted(issues)},
    }


def find_owner(data: PlanningData, owner: str) -> tuple[str, Container, Slice]:
    """
    Finds the plan file, container, and slice that define an owner ref.

    Args:
        data: The loaded planning data.
        owner: A slice ref, or the id of a phase or lane with no listed slices.

    Returns:
        The defining file's stem, the slice's container, and the slice.

    Raises:
        RecordError: If no slice has the ref; for a container that lists slices,
            the message says to name one of them.

    """
    found = None

    for plan in data.plans:
        containers = (*plan.phases, *plan.lanes, *([plan] if plan.slices else []))

        for container in containers:
            for item in container.slices:
                if found is None and item.ref == owner:
                    found = (plan.id, container, item)

    if found is None and owner in data.containers:
        msg = f"{owner} lists slices; record the issue on one of them"
        raise RecordError(msg)
    elif found is None:
        raise RecordError(f"unknown owner {owner}")

    return found


def _get_entry(
    document: TomlContainer, container: Container, item: Slice
) -> Table | InlineTable | TomlContainer:
    """Gets the TOML table or inline table holding a slice's keys."""
    if isinstance(container, Node):
        table = document["phases"][container.id]
    elif isinstance(container, Lane):
        table = document["lanes"][container.id]
    else:
        table = document

    if item.id is None:
        entry = table
    else:
        entry = next(row for row in table["slices"] if row["id"] == item.id)

    return entry


def splice_change(text: str, before: str, after: str) -> str:
    """
    Splices the lines an edit changed into the original text.

    tomlkit drops the space before an inline table's closing brace in some rows, so
    its whole-file output is not the original text. Only the changed window of lines
    is taken from ``after``; a closing brace on the window's last line keeps the
    original's spacing.

    Args:
        text: The file's original text.
        before: tomlkit's rendering of the unedited file.
        after: tomlkit's rendering of the edited file.

    Returns:
        The original text with only the changed lines replaced.

    Raises:
        RecordError: If tomlkit's rendering changed the file's line count.

    Examples:
        >>> text = "a = { x = 1979-05-27 }\\nb = 1\\n"
        >>> before = "a = { x = 1979-05-27}\\nb = 1\\n"
        >>> after = "a = { x = 1979-05-27, y = [2]}\\nb = 1\\n"
        >>> splice_change(text, before, after)
        'a = { x = 1979-05-27, y = [2] }\\nb = 1\\n'

    """
    lines = text.splitlines(keepends=True)
    old = before.splitlines(keepends=True)
    new = after.splitlines(keepends=True)

    if len(lines) != len(old):
        raise RecordError("tomlkit changed the file's line count")

    head = 0

    while head < min(len(old), len(new)) and old[head] == new[head]:
        head += 1

    tail = 0

    while tail < min(len(old), len(new)) - head and old[-1 - tail] == new[-1 - tail]:
        tail += 1

    replaced = lines[head : len(lines) - tail]
    middle = new[head : len(new) - tail]

    if replaced and middle and _SPACED_CLOSE.search(replaced[-1]):
        middle[-1] = _TIGHT_CLOSE.sub(r"\1 }\2\3", middle[-1])

    return "".join([*lines[:head], *middle, *lines[len(lines) - tail :]])


def record_issue(root: Path, owner: str, number: int) -> str:
    """
    Records an issue number on its owner in the planning TOML that defines it.

    Args:
        root: The tree whose ``_docs/gameplans`` to edit.
        owner: The owning slice or phase ref.
        number: The GitHub issue number.

    Returns:
        A one-line message saying what changed.

    Raises:
        RecordError: If the owner is unknown, or the edited plans do not load or lack
            the number; the file's original text is written back first.
        PlanningError: If the plans do not load before the edit.

    """
    plans = root / GAMEPLANS
    data = load_planning(plans)
    stem, container, item = find_owner(data, owner)
    path = plans / f"{stem}.toml"

    if number in item.issues:
        message = f"#{number} is already on {owner} in {path.name}"
    else:
        text = path.read_text()
        document = tomlkit.parse(text)
        before = document.as_string()
        entry = _get_entry(document, container, item)
        issues = entry.get("issues")

        # tomlkit keeps a multi-line array's layout on insert, but a single-line
        # array loses the space after a new first element, so that one is rebuilt.
        if issues is not None and "\n" in issues.as_string():
            issues.insert(bisect(list(issues), number), number)
        else:
            entry["issues"] = sorted([*(issues or ()), number])

        after = document.as_string()
        edited = splice_change(text, before, after)

        if tomllib.loads(edited) != tomllib.loads(after):
            raise RecordError(f"splicing #{number} into {path.name} lost data")

        path.write_text(edited)

        try:
            reloaded = load_planning(plans).slices.get(owner)
        except PlanningError as error:
            path.write_text(text)
            raise RecordError(f"{path.name} no longer loads: {error}") from error

        if reloaded is None or number not in reloaded.issues:
            path.write_text(text)
            raise RecordError(f"#{number} did not land on {owner} in {path.name}")

        message = f"recorded #{number} on {owner} in {path.name}"

    return message


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--root", type=Path, default=Path(), help="the tree to read")
    verbs = parser.add_subparsers(dest="verb")
    recorder = verbs.add_parser("record", help="add an issue to an owner's issues")
    recorder.add_argument("owner", help="the owning slice or phase ref")
    recorder.add_argument("number", type=int, help="the GitHub issue number")
    args = parser.parse_args(argv)

    try:
        if args.verb == "record":
            output = record_issue(args.root, args.owner, args.number)
        else:
            output = json.dumps(build_issues(load_planning(args.root / GAMEPLANS)))
    except (OSError, PlanningError, RecordError, TOMLKitError) as error:
        print(f"issue_provider: {error}", file=sys.stderr)
        code = 2
    else:
        print(output)
        code = 0

    return code


if __name__ == "__main__":
    sys.exit(main())
