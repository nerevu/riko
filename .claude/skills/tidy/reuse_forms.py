"""
Builds specialized helper bodies for reuse_scan.py: defaults folded, splats dropped.

A helper with option flags branches on them, so its raw body never matches a site
that inlines one branch. ``gen_specialized`` yields the body once per flag preset:

- Foldable parameters: the first two whose default is a constant ``bool`` or ``None``
  (positional or keyword-only). Each takes its default, and each ``bool`` also its
  opposite; the presets are the cartesian product (at most four). A parameter the
  body rebinds (an assignment, a nested def or lambda parameter) is not foldable.
- Each load of a foldable name becomes its constant, then constants fold to a fixed
  point: ``if``/``IfExp`` on a constant test, ``not C``, ``and``/``or`` whose leading
  constant decides the result (in a test, constants that cannot decide it drop too),
  and ``is``/``is not``/``==``/``!=`` between two constants. A test involving a
  non-constant is never rewritten: ``x is None`` and ``not x`` stay distinct.
- ``*args``/``**kwargs`` splats are dropped from every call, even with no flags.
- A trailing ``name = E`` / ``return name`` (``name`` unused elsewhere) collapses
  to ``return E``.

A variant whose folding empties a required statement list (any ``body``, handler
bodies included, or the ``finally`` of a ``try`` with no handlers) is skipped rather
than yielded as invalid Python; an emptied ``else`` just drops.

Known gaps: constants fold only at the top of a test's ``and``/``or``, and flags past
the first two stay names.

Origin: 2026-12-14 functionality-based reuse sweep.

Run after editing:

    uv run --active --no-sync pytest .claude/skills/tidy/test_reuse_forms.py --no-cov
"""

from __future__ import annotations

import ast
import copy
import itertools
import operator
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

type Preset = bool | None

_MAX_FOLDED = 2
_COMPARE: dict[type[ast.cmpop], Callable[[object, object], bool]] = {
    ast.Is: operator.is_,
    ast.IsNot: operator.is_not,
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
}


class _Specializer(ast.NodeTransformer):
    def __init__(self, values: dict[str, Preset], splats: set[str]) -> None:
        self.values = values
        self.splats = splats
        self.emptied = False

    def generic_visit(self, node: ast.AST) -> ast.AST:
        had_body = bool(getattr(node, "body", None))
        result = super().generic_visit(node)
        is_bare_try = isinstance(node, ast.Try | ast.TryStar) and not (
            node.handlers or node.finalbody
        )
        self.emptied = (
            self.emptied
            or (had_body and not getattr(node, "body", None))
            or is_bare_try
        )
        return result

    def _is_splat(self, node: ast.expr) -> bool:
        return isinstance(node, ast.Name) and node.id in self.splats

    def _fold_test(self, test: ast.expr) -> ast.expr:
        if isinstance(test, ast.BoolOp):
            keep = isinstance(test.op, ast.Or)
            kept = [
                value
                for value in test.values
                if not (isinstance(value, ast.Constant) and bool(value.value) != keep)
            ]
            kept = kept or test.values[-1:]
            test.values = kept
            result = kept[0] if len(kept) == 1 else test
        else:
            result = test

        return result

    def visit_Name(self, node: ast.Name) -> ast.expr:
        if isinstance(node.ctx, ast.Load) and node.id in self.values:
            result = ast.copy_location(ast.Constant(self.values[node.id]), node)
        else:
            result = node

        return result

    def visit_Call(self, node: ast.Call) -> ast.Call:
        self.generic_visit(node)
        node.args = [
            arg
            for arg in node.args
            if not (isinstance(arg, ast.Starred) and self._is_splat(arg.value))
        ]
        node.keywords = [
            kw
            for kw in node.keywords
            if not (kw.arg is None and self._is_splat(kw.value))
        ]
        return node

    def _fold_node[N: ast.If | ast.IfExp | ast.While | ast.Assert](self, node: N) -> N:
        self.generic_visit(node)
        node.test = self._fold_test(node.test)
        return node

    def visit_If(self, node: ast.If) -> ast.stmt | list[ast.stmt]:
        test = self._fold_node(node).test
        is_constant = isinstance(test, ast.Constant)
        return (node.body if test.value else node.orelse) if is_constant else node

    def visit_IfExp(self, node: ast.IfExp) -> ast.expr:
        test = self._fold_node(node).test
        is_constant = isinstance(test, ast.Constant)
        return (node.body if test.value else node.orelse) if is_constant else node

    def visit_While(self, node: ast.While) -> ast.While:
        return self._fold_node(node)

    def visit_Assert(self, node: ast.Assert) -> ast.Assert:
        return self._fold_node(node)

    def visit_comprehension(self, node: ast.comprehension) -> ast.comprehension:
        self.generic_visit(node)
        node.ifs = [
            folded
            for folded in map(self._fold_test, node.ifs)
            if not (isinstance(folded, ast.Constant) and folded.value)
        ]
        return node

    def visit_UnaryOp(self, node: ast.UnaryOp) -> ast.expr:
        self.generic_visit(node)

        if isinstance(node.op, ast.Not) and isinstance(node.operand, ast.Constant):
            result = ast.copy_location(ast.Constant(not node.operand.value), node)
        else:
            result = node

        return result

    def visit_BoolOp(self, node: ast.BoolOp) -> ast.expr:
        self.generic_visit(node)
        passes = isinstance(node.op, ast.And)
        values = list(node.values)

        while (
            len(values) > 1
            and isinstance(values[0], ast.Constant)
            and bool(values[0].value) == passes
        ):
            values.pop(0)

        first = values[0]

        if len(values) == 1 or isinstance(first, ast.Constant):
            result = ast.copy_location(copy.copy(first), node)
        else:
            node.values = values
            result = node

        return result

    def visit_Compare(self, node: ast.Compare) -> ast.expr:
        self.generic_visit(node)
        operands = [node.left, *node.comparators]
        constants = [op.value for op in operands if isinstance(op, ast.Constant)]

        if len(constants) == len(operands) and all(
            type(op) in _COMPARE for op in node.ops
        ):
            pairs = zip(node.ops, constants, constants[1:], strict=False)
            folded = all(_COMPARE[type(op)](left, right) for op, left, right in pairs)
            result = ast.copy_location(ast.Constant(folded), node)
        else:
            result = node

        return result


def is_rebound(name: str, body: list[ast.stmt]) -> bool:
    """Checks whether ``body`` binds ``name`` anywhere, nested scopes included."""
    return any(
        (
            isinstance(node, ast.Name)
            and node.id == name
            and not isinstance(node.ctx, ast.Load)
        )
        or (isinstance(node, ast.arg) and node.arg == name)
        or (isinstance(node, ast.alias) and (node.asname or node.name) == name)
        or (
            isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
            and node.name == name
        )
        or (
            isinstance(node, ast.ExceptHandler | ast.MatchAs | ast.MatchStar)
            and node.name == name
        )
        for stmt in body
        for node in ast.walk(stmt)
    )


def get_foldable(
    func: ast.FunctionDef | ast.AsyncFunctionDef, body: list[ast.stmt]
) -> list[tuple[str, Preset]]:
    """Gets the first foldable parameters of ``func`` with their defaults."""
    args = func.args
    positional = [*args.posonlyargs, *args.args]
    paired = [
        *zip(
            positional[len(positional) - len(args.defaults) :],
            args.defaults,
            strict=True,
        ),
        *zip(args.kwonlyargs, args.kw_defaults, strict=True),
    ]
    foldable = [
        (arg.arg, default.value)
        for arg, default in paired
        if isinstance(default, ast.Constant)
        and (isinstance(default.value, bool) or default.value is None)
        and not is_rebound(arg.arg, body)
    ]
    return foldable[:_MAX_FOLDED]


def normalize_scaffold(body: list[ast.stmt]) -> list[ast.stmt]:
    """Normalizes a trailing ``name = E`` / ``return name`` into ``return E``."""
    match body[-2:]:
        case [
            ast.Assign(targets=[ast.Name(id=name)], value=value) as assign,
            ast.Return(value=ast.Name(id=returned)),
        ] if (
            name == returned
            and sum(
                isinstance(node, ast.Name) and node.id == name
                for stmt in body
                for node in ast.walk(stmt)
            )
            == 2
        ):
            result = [*body[:-2], ast.copy_location(ast.Return(value=value), assign)]
        case _:
            result = body

    return result


def gen_specialized(
    func: ast.FunctionDef | ast.AsyncFunctionDef,
) -> Iterator[tuple[list[ast.stmt], str]]:
    """Generates each specialized body of ``func`` with its preset note."""
    func = copy.deepcopy(func)
    docstring = ast.get_docstring(func, clean=False)
    body = func.body if docstring is None else func.body[1:]
    foldable = get_foldable(func, body)
    splats = {arg.arg for arg in (func.args.vararg, func.args.kwarg) if arg is not None}
    choices = [
        [default, not default] if isinstance(default, bool) else [default]
        for _, default in foldable
    ]
    presets = itertools.product(*choices) if foldable or splats else iter(())
    seen = {ast.dump(ast.Module(body=body, type_ignores=[]))}

    for preset in presets:
        values = {
            name: value for (name, _), value in zip(foldable, preset, strict=True)
        }
        module = ast.Module(body=copy.deepcopy(body), type_ignores=[])
        specializer = _Specializer(values, splats)
        before = ""

        while (dumped := ast.dump(module)) != before:
            before = dumped
            _ = specializer.generic_visit(module)

        specialized = normalize_scaffold(ast.fix_missing_locations(module).body)
        key = ast.dump(ast.Module(body=specialized, type_ignores=[]))
        note = ", ".join(
            f"{name}={value!r}"
            for (name, default), value in zip(foldable, preset, strict=True)
            if value is not default
        )

        if specialized and not specializer.emptied and key not in seen:
            seen.add(key)
            yield specialized, note
