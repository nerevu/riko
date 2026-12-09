"""
Lists private helpers used above their own definition, on the lines a diff added.

Usage:
    python .claude/skills/tidy/helper_order.py --diff-file .claude/tidy-scope.diff

The code-style ruling puts a helper (a private module function, or a private method of
the same class) above the code that uses it. This reports each use of a private helper
defined further down its module or class, as ``path:line: owner uses name (defined N)``,
but only for uses on lines the diff added, so code that predates the change stays out.
A call cycle (``a`` uses ``b`` uses ``a``) always reports one edge; that one is
unavoidable. It always exits 0: the sites are leads for tidy to judge.

Promoted from ``drafts/helper_order.py`` on 2026-12-09 (R7.fan-in C4 review, where
``Driver._start`` called ``_drive`` defined below it).
"""

from __future__ import annotations

import argparse
import ast
import sys
from typing import TYPE_CHECKING

from mistake_scan import changed_lines, load_diff

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

DESCRIPTION = "List private helpers used above their own definition."
_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)


def _gen_method_uses(node: ast.ClassDef) -> Iterator[tuple[int, str, str, int]]:
    """Yields each ``self._name`` use of a method defined below its user."""
    methods = {
        item.name: item.lineno for item in node.body if isinstance(item, _FUNCTIONS)
    }

    for method in (item for item in node.body if isinstance(item, _FUNCTIONS)):
        for sub in ast.walk(method):
            is_self = isinstance(sub, ast.Attribute) and isinstance(sub.value, ast.Name)

            if is_self and sub.value.id == "self" and sub.attr.startswith("_"):
                defined = methods.get(sub.attr, 0)

                if defined > method.lineno:
                    owner = f"{node.name}.{method.name}"
                    yield sub.lineno, owner, sub.attr, defined


def _gen_function_uses(tree: ast.Module) -> Iterator[tuple[int, str, str, int]]:
    """Yields each use of a private module function defined below its user."""
    functions = {
        item.name: item.lineno for item in tree.body if isinstance(item, _FUNCTIONS)
    }

    for function in (item for item in tree.body if isinstance(item, _FUNCTIONS)):
        for sub in ast.walk(function):
            if isinstance(sub, ast.Name) and sub.id.startswith("_"):
                defined = functions.get(sub.id, 0)

                if defined > function.lineno:
                    yield sub.lineno, function.name, sub.id, defined


def gen_back_references(path: Path, source: str) -> Iterator[tuple[int, str]]:
    """
    Yields each private helper use that sits above the helper's definition.

    Examples:
        >>> from pathlib import Path
        >>>
        >>> source = "def run():\\n    _a()\\ndef _a(): ..."
        >>> list(gen_back_references(Path("mod.py"), source))
        [(2, 'mod.py:2: run uses _a (defined 3)')]

    """
    tree = ast.parse(source)
    classes = (node for node in ast.walk(tree) if isinstance(node, ast.ClassDef))
    method_uses = (use for node in classes for use in _gen_method_uses(node))
    seen: set[tuple[int, str]] = set()

    for line, owner, name, defined in (*method_uses, *_gen_function_uses(tree)):
        site = (line, f"{path}:{line}: {owner} uses {name} (defined {defined})")

        if site not in seen:
            seen.add(site)
            yield site


def main(argv: list[str] | None = None) -> int:
    """Prints each back-reference on a line the diff added."""
    parser = argparse.ArgumentParser(description=DESCRIPTION)
    parser.add_argument("--diff-file", required=True, help="a unified diff, or -")
    args = parser.parse_args(argv)
    added = changed_lines(load_diff(args.diff_file))
    sources = sorted(path for path in added if path.suffix == ".py" and path.exists())

    for path in sources:
        for line, site in gen_back_references(path, path.read_text()):
            if line in added[path]:
                print(site)

    return 0


if __name__ == "__main__":
    sys.exit(main())
