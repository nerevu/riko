"""
Loads riko sources and builds the helper index for reuse_scan.py.

See reuse_scan.py's docstring for scopes, outputs and gaps.
"""

from __future__ import annotations

import ast
import re
import sys
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Literal, NamedTuple

from riko.cli._lint_import_architecture import load_import_layers

sys.path.insert(0, str(Path(__file__).parent))

from mistake_scan import GENERATED, ROOT, changed_lines, git, load_diff
from reuse_forms import gen_specialized

if TYPE_CHECKING:
    import argparse
    from collections.abc import Iterator

type Node = ast.expr | ast.stmt
type Tier = Literal["exact", "idiom"]

_OK = re.compile(r"#\s*reuse-ok\b(?::\s*([\w, ]+))?")
SKIP_FIELDS = frozenset({"ctx", "type_comment", "kind"})
MAX_STATEMENTS = 4
MIN_SIZE = 5
SITE_ROOTS = ("riko",)
TEST_ROOTS = ("tests", "examples")
CONTRACT_NAMES = frozenset({"parser", "async_parser"})
PIPE_DECORATORS = frozenset({"processor", "operator", "splitter"})
STUB_DECORATORS = frozenset({"overload", "abstractmethod"})


class Source(NamedTuple):
    """One parsed file: its path, module name, tree, lines, and name origins."""

    path: Path
    module: str
    tree: ast.Module
    lines: list[str]
    origins: dict[str, str]


class Helper(NamedTuple):
    """One indexed helper: where it is defined and the pattern its body forms."""

    name: str
    source: Source
    node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef
    params: tuple[str, ...]
    bound: frozenset[str]
    pattern: tuple[Node, ...]
    is_expr: bool
    tier: Tier = "exact"
    note: str = ""
    sees: frozenset[tuple[str, str]] = frozenset()

    @property
    def where(self) -> str:
        path = self.source.path

        if path.is_relative_to(ROOT):
            found = f"{path.relative_to(ROOT)}:{self.node.lineno}"
        else:
            found = self.qualname

        return found

    @property
    def qualname(self) -> str:
        return f"{self.source.module}.{self.name}"

    @property
    def span(self) -> range:
        return range(self.node.lineno, (self.node.end_lineno or 0) + 1)

    @property
    def is_async(self) -> bool:
        return isinstance(self.node, ast.AsyncFunctionDef)

    @property
    def is_literal(self) -> bool:
        names = (n for root in self.pattern for n in ast.walk(root))
        return not self.params and not any(isinstance(n, ast.Name) for n in names)


def get_module(path: Path) -> str:
    parts = path.relative_to(ROOT).with_suffix("").parts
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def resolve_relative(module: str, path: Path, level: int, name: str | None) -> str:
    package = module if path.name == "__init__.py" else module.rpartition(".")[0]

    for _ in range(level - 1):
        package = package.rpartition(".")[0]

    base = package if level else ""
    return ".".join(part for part in (base, name or "") if part)


def gen_import_origins(
    tree: ast.Module, module: str, path: Path
) -> Iterator[tuple[str, str]]:
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            source = resolve_relative(module, path, node.level, node.module)
            yield from ((a.asname or a.name, f"{source}.{a.name}") for a in node.names)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                key = alias.asname or alias.name.partition(".")[0]
                yield key, alias.name if alias.asname else key


def gen_defined_names(stmt: ast.stmt) -> Iterator[str]:
    match stmt:
        case ast.FunctionDef(name=name) | ast.AsyncFunctionDef(name=name):
            yield name
        case ast.ClassDef(name=name):
            yield name
        case ast.Assign(targets=targets):
            yield from (
                n.id for t in targets for n in ast.walk(t) if isinstance(n, ast.Name)
            )
        case (
            ast.AnnAssign(target=ast.Name(id=name))
            | ast.TypeAlias(name=ast.Name(id=name))
        ):
            yield name


def build_origins(tree: ast.Module, module: str, path: Path) -> dict[str, str]:
    origins = dict(gen_import_origins(tree, module, path))
    origins.update(
        (name, f"{module}.{name}")
        for stmt in tree.body
        for name in gen_defined_names(stmt)
    )
    return origins


def build_source(rel: str, text: str) -> Source:
    """Builds a source from a repo-relative path and its text."""
    path = ROOT / rel
    module = get_module(path)
    tree = ast.parse(text)
    origins = build_origins(tree, module, path)
    return Source(path, module, tree, text.splitlines(), origins)


def load_source(path: Path) -> Source | None:
    try:
        found = build_source(str(path.relative_to(ROOT)), path.read_text())
    except SyntaxError:
        found = None

    return found


def gen_paths(*roots: str) -> Iterator[Path]:
    for root in roots:
        for path in sorted((ROOT / root).rglob("*.py")):
            if path.name not in GENERATED and "__pycache__" not in path.parts:
                yield path


@cache
def get_layer(module: str) -> str | None:
    return load_import_layers().get_layer(module)


def can_import(site: Source, helper: Helper) -> bool:
    reachable = load_import_layers().reachable
    site_layer = get_layer(site.module)
    helper_layer = get_layer(helper.source.module)
    return (
        site_layer is None
        or helper_layer is None
        or helper_layer in reachable.get(site_layer, frozenset())
    )


def is_reachable(site: Source, helper: Helper) -> bool:
    is_test = helper.source.module.partition(".")[0] == "tests"
    return can_import(site, helper) and (
        not is_test or site.module.partition(".")[0] in TEST_ROOTS
    )


def get_body(func: ast.FunctionDef | ast.AsyncFunctionDef) -> list[ast.stmt]:
    body = func.body
    first = body[0] if body else None
    has_doc = (
        isinstance(first, ast.Expr)
        and isinstance(first.value, ast.Constant)
        and isinstance(first.value.value, str)
    )
    return body[1:] if has_doc else body


def get_params(func: ast.FunctionDef | ast.AsyncFunctionDef) -> tuple[str, ...]:
    args = func.args
    named = [*args.posonlyargs, *args.args, *args.kwonlyargs]
    rest = [arg for arg in (args.vararg, args.kwarg) if arg is not None]
    return tuple(arg.arg for arg in (*named, *rest))


def get_bound(body: list[ast.stmt] | list[ast.expr]) -> frozenset[str]:
    names = set()

    for node in (child for stmt in body for child in ast.walk(stmt)):
        if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            names.add(node.id)
        elif isinstance(node, ast.arg):
            names.add(node.arg)

    return frozenset(names)


def gen_decorator_names(func: ast.FunctionDef | ast.AsyncFunctionDef):
    for node in func.decorator_list:
        match node.func if isinstance(node, ast.Call) else node:
            case ast.Name(id=name) | ast.Attribute(attr=name):
                yield name


def is_stub(func: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    return not STUB_DECORATORS.isdisjoint(gen_decorator_names(func))


def is_test_only(func: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    return func.name.startswith("test_") or "fixture" in set(gen_decorator_names(func))


def is_contract(func: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    return func.name in CONTRACT_NAMES or not PIPE_DECORATORS.isdisjoint(
        gen_decorator_names(func)
    )


def is_passthrough(body: list[ast.stmt]) -> bool:
    match body:
        case [
            ast.For(
                target=ast.Name(id=target),
                body=[ast.Expr(value=ast.Yield(value=ast.Name(id=value)))],
                orelse=[],
            )
            | ast.AsyncFor(
                target=ast.Name(id=target),
                body=[ast.Expr(value=ast.Yield(value=ast.Name(id=value)))],
                orelse=[],
            )
        ]:
            found = target == value
        case _:
            found = False

    return found


def has_return(body: list[ast.stmt]) -> bool:
    nested = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)
    pending: list[ast.AST] = list(body)
    found = False

    while pending and not found:
        node = pending.pop()
        found = isinstance(node, ast.Return)

        if not isinstance(node, nested):
            pending.extend(ast.iter_child_nodes(node))

    return found


def get_size(nodes: tuple[Node, ...], params: tuple[str, ...]) -> int:
    return sum(
        not isinstance(node, (ast.expr_context, ast.operator, ast.cmpop))
        and not (isinstance(node, ast.Name) and node.id in params)
        for root in nodes
        for node in ast.walk(root)
    )


def is_forwarding(node: ast.AST, params: tuple[str, ...]) -> bool:
    def is_leaf(arg: ast.AST) -> bool:
        inner = arg.value if isinstance(arg, ast.Starred) else arg
        return isinstance(inner, ast.Constant) or (
            isinstance(inner, ast.Name) and inner.id in params
        )

    match node:
        case ast.Await(value=inner):
            found = is_forwarding(inner, params)
        case ast.Call(func=func, args=args, keywords=keywords):
            callee = {n.id for n in ast.walk(func) if isinstance(n, ast.Name)}
            found = not callee & set(params) and all(
                map(is_leaf, [*args, *(kw.value for kw in keywords)])
            )
        case _:
            found = False

    return found


def build_helper(
    source: Source,
    func: ast.FunctionDef | ast.AsyncFunctionDef,
    body: list[ast.stmt],
    min_size: int,
    note: str = "",
) -> Helper | None:
    """Builds the helper one body of ``func`` forms, or ``None`` if not indexed."""
    params = get_params(func)
    match body:
        case [ast.Return(value=ast.expr() as value)]:
            is_expr, setup = True, []
        case [*setup, ast.Return(value=ast.Name(id=name))] if (
            name in get_bound(setup) or name in params
        ) and not has_return(setup):
            is_expr, value = False, None
        case [*setup, ast.Return(value=ast.Tuple(elts=[_, *_] as elts))] if all(
            isinstance(elt, ast.Name) and elt.id in get_bound(setup) for elt in elts
        ) and not has_return(setup):
            is_expr, value = False, None
        case _:
            is_expr, value, setup = False, None, body

    is_stmts = 0 < len(setup) <= MAX_STATEMENTS and not has_return(setup)
    pattern: tuple[Node, ...] = ()

    if value is not None:
        pattern = () if is_forwarding(value, params) else (value,)
    elif is_stmts and not all(isinstance(s, (ast.Pass, ast.Expr)) for s in setup):
        pattern = tuple(setup)

    indexed = (
        pattern
        and not is_passthrough(body)
        and not (len(pattern) == 1 and isinstance(pattern[0], ast.Name))
        and get_size(pattern, params) >= min_size
    )
    bound = get_bound(body)
    return (
        Helper(func.name, source, func, params, bound, pattern, is_expr, note=note)
        if indexed
        else None
    )


def gen_built_helpers(
    source: Source, func: ast.FunctionDef | ast.AsyncFunctionDef, min_size: int
) -> Iterator[Helper]:
    """Generates the helpers ``func``'s raw body and specialized bodies form."""
    skipped = is_stub(func) or is_contract(func) or is_test_only(func)
    bodies = () if skipped else ((get_body(func), ""), *gen_specialized(func))
    seen: set[str] = set()

    for body, note in bodies:
        helper = build_helper(source, func, body, min_size, note)
        key = "" if helper is None else "\n".join(map(ast.dump, helper.pattern))

        if helper is not None and key not in seen:
            seen.add(key)
            yield helper


def gen_helpers(
    sources: list[Source], min_size: int, include_tests: bool = False
) -> Iterator[Helper]:
    roots = ("riko", "tests") if include_tests else ("riko",)

    for source in sources:
        if source.module.partition(".")[0] in roots:
            for stmt in source.tree.body:
                if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    yield from gen_built_helpers(source, stmt, min_size)


def get_ok_names(source: Source, start: int, end: int) -> set[str] | None:
    names: set[str] | None = None

    for text in source.lines[start - 1 : end]:
        found = _OK.search(text)

        if found is not None:
            listed = {n.strip() for n in (found.group(1) or "").split(",") if n.strip()}
            names = (names or set()) | (listed or {"*"})

    return names


def get_roots(args: argparse.Namespace) -> tuple[str, ...]:
    return tuple(args.roots) or (*SITE_ROOTS, *(TEST_ROOTS if args.tests else ()))


def resolve_diff(args: argparse.Namespace) -> dict[Path, set[int]]:
    if args.diff_file is not None:
        lines = changed_lines(load_diff(args.diff_file))
    elif args.staged:
        lines = changed_lines(git("diff", "--cached", "-U0"))
    else:
        diff = git("diff", "-U0", f"{args.since}...HEAD") if args.since else ""
        lines = changed_lines(diff + git("diff", "-U0", "HEAD"))

        for name in git("ls-files", "--others", "--exclude-standard").splitlines():
            lines[ROOT / name] = set(range(1, 1_000_000))

    return lines
