"""
Lists simplification leads: thin helpers, paired lookups, repeated shapes.

Usage:
    python .claude/skills/tidy/simplify_scan.py --diff-file .claude/tidy-scope.diff
    python .claude/skills/tidy/simplify_scan.py --all [--shapes]

Sections (each lead is ``path:line: section name: detail``):

    inline   a private module-level function under ``riko/`` whose body, past its
             docstring, is one simple statement (no block), used exactly once anywhere
             (``riko/``, ``tests/``, ``examples/``, ``docs/``), and that use a direct
             call: inline it there. Skipped: decorated functions, generators, type
             guards (a ``TypeGuard``/``TypeIs`` return), and functions used as a value
             (a callback, ``partial`` target, attrs validator/converter/factory, table
             entry, pickle hook). Also a private class whose body is one ``__init__``
             ending in ``super().__init__(...)``, used once in ``riko/``: build its
             base class there (test and doc uses are counted for repointing).
    lookup   a comprehension that filters keys by the same lookup on two objects
             (``k for k in keys if get(a, k) != get(b, k)``): use ``gen_mismatches``.
    shapes   (``--shapes``) three or more filtered comprehensions under ``riko/`` and
             ``tests/`` with one skeleton (names, attributes, and constants
             abstracted): a shared helper may fit. Judgment, not mechanical.

With ``--diff-file`` (tidy's scope), an ``inline`` lead prints only when the helper or
its one use is on an added line, and a ``lookup`` lead only on an added line. ``--all``
(the architect sweep) prints every lead in the tree. ``KEPT`` lists the thin helpers a
ruling keeps. It always exits 0: the leads are for tidy or the architect pass to judge.

Promoted from the 2026-12-13 helper sweep (R7.fan-in C5), which removed 13 thin
helpers and folded five paired-lookup comprehensions into ``gen_mismatches``.
"""

from __future__ import annotations

import argparse
import ast
import re
import sys
from collections import defaultdict
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

from mistake_scan import changed_lines, load_diff

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping

type Definition = ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef

DESCRIPTION = "List thin helpers to inline and repeated comprehensions."
ROOT = Path.cwd()
GENERATED = frozenset({"_configs.py", "_names.py", "_module_ids.py", "_user_agents.py"})
USE_ROOTS = ("riko", "tests", "examples")
SHAPE_ROOTS = ("riko", "tests")
MIN_CLUSTER = 3
MIN_SHAPE_NODES = 12
GUARDS = re.compile(r"\b(TypeGuard|TypeIs)\b")
FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
COMPREHENSIONS = (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)
COMPARES = (ast.Eq, ast.NotEq, ast.Is, ast.IsNot)
COMPOUND = (
    ast.If,
    ast.Try,
    ast.For,
    ast.AsyncFor,
    ast.While,
    ast.With,
    ast.AsyncWith,
    ast.Match,
)
_LOOKUP = "filters keys by one lookup on two objects; use gen_mismatches"

# (path, name): the ruling that keeps it
KEPT: dict[tuple[str, str], str] = {
    ("riko/base/_config.py", "_env_str"): "member of the _env_* reader family",
    ("riko/base/_canonical.py", "_canon_struct_time"): "member of the _canon_* family",
    ("riko/cli/_gen_verbs.py", "_render_md"): "twin of _render_rst",
    ("riko/coercion/cast.py", "_cast_decimal"): "narrows cast_decimal for CAST_SWITCH",
    ("riko/runtime/_export.py", "_has_byte_order"): "export is already at C90 9",
}


class Use(NamedTuple):
    path: Path
    line: int
    direct: bool


def _gen_files(*roots: str, suffix: str = ".py") -> Iterator[Path]:
    for root in roots:
        for path in sorted((ROOT / root).rglob(f"*{suffix}")):
            if path.name not in GENERATED:
                yield path


def _parse(path: Path) -> ast.Module | None:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (SyntaxError, UnicodeDecodeError):
        tree = None

    return tree


def _is_private(name: str) -> bool:
    return name.startswith("_") and not name.startswith("__")


def _get_body(node: Definition) -> list[ast.stmt]:
    first = node.body[0] if node.body else None
    docstring = isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant)
    return node.body[1:] if docstring else node.body


def _is_thin_function(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    returns = "" if node.returns is None else ast.unparse(node.returns)
    yields = (ast.Yield, ast.YieldFrom)
    generator = any(isinstance(child, yields) for child in ast.walk(node))
    plain = not (node.decorator_list or generator or GUARDS.search(returns))
    body = _get_body(node)
    return plain and len(body) == 1 and not isinstance(body[0], COMPOUND)


def _is_passthrough_class(node: ast.ClassDef) -> bool:
    body = _get_body(node)
    init = body[0] if len(body) == 1 else None
    last = init.body[-1] if isinstance(init, ast.FunctionDef) and init.body else None
    call = last.value if isinstance(last, ast.Expr) else None
    func = call.func if isinstance(call, ast.Call) else None
    owner = func.value if isinstance(func, ast.Attribute) else None
    named = isinstance(init, ast.FunctionDef) and init.name == "__init__"
    supers = isinstance(owner, ast.Call) and ast.unparse(owner.func) == "super"
    calls_init = isinstance(func, ast.Attribute) and func.attr == "__init__"
    return bool(node.bases) and named and supers and calls_init


def gen_candidates(
    trees: Mapping[Path, ast.Module],
) -> Iterator[tuple[Path, Definition]]:
    """Generates each private thin function or pass-through class under ``riko/``."""
    for path, tree in trees.items():
        if path.is_relative_to(ROOT / "riko"):
            for node in tree.body:
                thin = isinstance(node, FUNCTIONS) and _is_thin_function(node)
                passes = isinstance(node, ast.ClassDef) and _is_passthrough_class(node)

                if (thin or passes) and _is_private(node.name):
                    yield path, node


def build_use_index(trees: Mapping[Path, ast.Module]) -> dict[str, list[Use]]:
    """Builds each private name's uses (a name, attribute, or import) in one pass."""
    index: dict[str, list[Use]] = defaultdict(list)

    for path, tree in trees.items():
        calls = {
            id(node.func)
            for node in ast.walk(tree)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
        }

        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and _is_private(node.id):
                index[node.id].append(Use(path, node.lineno, id(node) in calls))
            elif isinstance(node, ast.Attribute) and _is_private(node.attr):
                index[node.attr].append(Use(path, node.lineno, False))
            elif isinstance(node, ast.alias):
                for name in filter(None, (node.name.split(".")[-1], node.asname)):
                    index[name].append(Use(path, node.lineno, False))

    return index


def _describe(node: Definition, others: int) -> str:
    if isinstance(node, ast.ClassDef):
        detail = f"pass-through {ast.unparse(node.bases[0])} subclass"
        detail += f" ({others} test/doc uses to repoint)" if others else ""
    else:
        body = " ".join(ast.unparse(_get_body(node)[0]).split())
        detail = f"one-statement helper: {body[:80]}"

    return detail


def gen_inline_leads(
    trees: Mapping[Path, ast.Module], docs: str
) -> Iterator[tuple[Use, Use, str]]:
    """Generates ``(definition, use, lead)`` for each thin helper used once."""
    index = build_use_index(trees)

    for path, node in gen_candidates(trees):
        rel = path.relative_to(ROOT)
        uses = index.get(node.name, [])
        riko = [use for use in uses if use.path.is_relative_to(ROOT / "riko")]
        doc_uses = len(re.findall(rf"(?<!\w){re.escape(node.name)}\b", docs))
        is_class = isinstance(node, ast.ClassDef)
        counted = riko if is_class else uses
        others = len(uses) - len(riko) + doc_uses if is_class else doc_uses
        kept = (str(rel), node.name) in KEPT
        single = len(counted) == 1 and counted[0].direct and (is_class or not others)

        if single and not kept:
            use = counted[0]
            where = f"{use.path.relative_to(ROOT)}:{use.line}"
            lead = f"{rel}:{node.lineno}: inline {node.name}: "
            lead += f"{_describe(node, others)}; used once at {where}"
            yield Use(path, node.lineno, True), use, lead


def _build_skeleton(node: ast.expr) -> str:
    copy = ast.parse(ast.unparse(node), mode="eval").body
    names: dict[str, str] = {}

    for sub in ast.walk(copy):
        if isinstance(sub, ast.Name):
            sub.id = names.setdefault(sub.id, f"v{len(names)}")
        elif isinstance(sub, ast.Constant):
            sub.value = "C"
        elif isinstance(sub, ast.Attribute):
            sub.attr = "a"

    return ast.dump(copy, annotate_fields=False)


def _is_lookup_pair(left: ast.expr, right: ast.expr, target: str) -> bool:
    """Checks whether two expressions look ``target`` up the same way on two objects."""
    texts = [ast.unparse(arg) for arg in (left, right)]
    result = False

    if isinstance(left, ast.Subscript) and isinstance(right, ast.Subscript):
        keys = ast.unparse(left.slice) == ast.unparse(right.slice) == target
        result = keys and texts[0] != texts[1]
    elif isinstance(left, ast.Call) and isinstance(right, ast.Call):
        same = ast.unparse(left.func) == ast.unparse(right.func)
        pairs = list(zip(left.args, right.args, strict=False))
        sized = same and len(left.args) == len(right.args) and not left.keywords

        if sized and len(pairs) == 1:
            result = _is_lookup_pair(*pairs[0], target)
        elif sized and len(pairs) > 1:
            args = [(ast.unparse(a), ast.unparse(b)) for a, b in pairs]
            keyed = (target, target) in args
            result = keyed and sum(a != b for a, b in args) == 1

    return result


def _is_paired_lookup(node: ast.expr, target: str) -> bool:
    one = isinstance(node, ast.Compare) and len(node.ops) == 1
    compares = one and isinstance(node.ops[0], COMPARES)
    return compares and _is_lookup_pair(node.left, node.comparators[0], target)


def gen_comprehensions(
    trees: Mapping[Path, ast.Module],
) -> Iterator[tuple[Use, str, bool]]:
    """Generates each filtered comprehension, its skeleton, and if it pairs lookups."""
    for path, tree in trees.items():
        if any(path.is_relative_to(ROOT / root) for root in SHAPE_ROOTS):
            for node in ast.walk(tree):
                if isinstance(node, COMPREHENSIONS):
                    filters = [cond for gen in node.generators for cond in gen.ifs]
                    target = ast.unparse(node.generators[0].target)
                    paired = any(_is_paired_lookup(cond, target) for cond in filters)
                    size = sum(1 for _ in ast.walk(node))

                    if filters and size >= MIN_SHAPE_NODES:
                        site = Use(path, node.lineno, False)
                        yield site, _build_skeleton(node), paired


def gen_leads(*, is_added: Callable[[Use], bool], shapes: bool) -> Iterator[str]:
    """Generates every lead whose site ``is_added`` accepts."""
    paths = _gen_files(*USE_ROOTS)
    trees = {path: tree for path in paths if (tree := _parse(path)) is not None}
    rst = _gen_files("docs", suffix=".rst")
    docs = "\n".join(path.read_text(encoding="utf-8") for path in rst)
    clusters: dict[str, list[Use]] = defaultdict(list)

    for definition, use, lead in gen_inline_leads(trees, docs):
        if is_added(definition) or is_added(use):
            yield lead

    for site, skeleton, paired in gen_comprehensions(trees):
        clusters[skeleton].append(site)
        rel = site.path.relative_to(ROOT)

        if paired and is_added(site):
            yield f"{rel}:{site.line}: lookup: {_LOOKUP}"

    for members in clusters.values() if shapes else ():
        if len(members) >= MIN_CLUSTER and any(map(is_added, members)):
            first, *rest = (f"{m.path.relative_to(ROOT)}:{m.line}" for m in members)
            shared = f"{len(members)} comprehensions share one skeleton"
            yield f"{first}: shapes: {shared}; also {', '.join(rest)}"


def main(argv: list[str] | None = None) -> int:
    """Prints the simplification leads for the tree or a diff's added lines."""
    parser = argparse.ArgumentParser(description=DESCRIPTION)
    scope = parser.add_mutually_exclusive_group(required=True)
    scope.add_argument("--all", action="store_true", help="scan the whole tree")
    scope.add_argument("--diff-file", help="a unified diff, or -")
    parser.add_argument("--shapes", action="store_true", help="add shape clusters")
    args = parser.parse_args(argv)
    added = None if args.all else changed_lines(load_diff(args.diff_file))

    def is_added(site: Use) -> bool:
        return added is None or site.line in added.get(site.path, set())

    for lead in gen_leads(is_added=is_added, shapes=args.shapes):
        print(lead)

    return 0


if __name__ == "__main__":
    sys.exit(main())
