# vim: sw=4:ts=4:expandtab

"""
Checks the type-check cases for their expected-error markers.

The ``typing`` test folder holds type-check cases pyright reads and pytest never
collects: ``typing/valid`` cases carry no ignore, and each ``check_*`` case in
``typing/invalid`` marks its rejected lines with a rule-scoped
``# pyright: ignore[rule]``, so the check fails once a rejection stops. No case may
hide its errors in the type-check baseline.
"""

from __future__ import annotations

import ast
import json
import re
from typing import TYPE_CHECKING, Final

from riko.base._guards import is_mapping
from riko.base._iterutils import gen_instances

from ._import_graph import FUNCTION_NODES
from ._lint_tests import LayoutIssue

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

_SCOPED_IGNORE: Final = re.compile(r"#\s*pyright:\s*ignore\[[^\]]+\]")
_ANY_IGNORE: Final = re.compile(r"#\s*(type|pyright):\s*ignore")
TYPING_DIR: Final = "typing"


def _gen_marker_issues(path: Path, valid: bool) -> Iterator[LayoutIssue]:
    """Finds the wrong expected-error markers in one type-check case file."""
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()

    for lineno, line in enumerate(lines, 1):
        if _ANY_IGNORE.search(line):
            if not _SCOPED_IGNORE.search(line):
                message = "ignore names no rule; write # pyright: ignore[rule]"
                yield LayoutIssue(path, lineno, message)

            if valid:
                message = (
                    "an accepted case carries an ignore; move it to typing/invalid"
                )
                yield LayoutIssue(path, lineno, message)

    cases = () if valid else gen_instances(ast.parse(text).body, FUNCTION_NODES)

    for node in (case for case in cases if case.name.startswith("check_")):
        body = lines[node.lineno - 1 : node.end_lineno]

        if not any(map(_SCOPED_IGNORE.search, body)):
            message = (
                f"{node.name} rejects nothing; "
                "mark each rejected line with a rule-scoped pyright ignore"
            )
            yield LayoutIssue(path, node.lineno, message)


def gen_typing_issues(tests_dir: Path) -> Iterator[LayoutIssue]:
    """
    Finds the type-check cases that carry the wrong expected-error markers.

    Markers are read from the source lines, so a marker inside a string literal
    counts.

    Args:
        tests_dir: The suite's root folder (``tests``).

    Yields:
        One failing finding per ``check_*`` function in ``typing/invalid`` with no
        rule-scoped ignore, per ignore in ``typing/valid``, and per ignore that names
        no rule.

    """
    for folder in ("valid", "invalid"):
        for path in sorted((tests_dir / TYPING_DIR / folder).glob("*.py")):
            yield from _gen_marker_issues(path, folder == "valid")


def gen_baseline_issues(text: str, baseline: Path) -> Iterator[LayoutIssue]:
    """
    Finds the type-check cases whose errors the type-check baseline hides.

    Args:
        text: The contents of the basedpyright baseline.
        baseline: The file ``text`` came from, named in each finding.

    Yields:
        One failing finding per baselined file under ``tests/typing``.

    """
    data: object = json.loads(text)
    files: object = data.get("files", {}) if is_mapping(data) else {}
    keys = gen_instances(files, str) if is_mapping(files) else ()

    for key in (key for key in keys if f"tests/{TYPING_DIR}/" in key):
        message = f"{key} is baselined; fix the case instead of hiding its error"
        yield LayoutIssue(baseline, 1, message)
