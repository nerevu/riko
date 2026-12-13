"""Builds a static import graph without importing Riko modules."""

from __future__ import annotations

import ast
from dataclasses import dataclass
from functools import cache
from itertools import chain
from tokenize import open as open_python
from typing import TYPE_CHECKING, Final, Literal

from riko.base._exceptions import RikoError

if TYPE_CHECKING:
    from pathlib import Path

type FunctionNode = ast.FunctionDef | ast.AsyncFunctionDef

FUNCTION_NODES: Final = (ast.FunctionDef, ast.AsyncFunctionDef)


class ImportLintError(RikoError): ...


class ImportAnalysisError(ImportLintError): ...


def _bound_names(node: ast.AST) -> tuple[str, ...]:
    names: list[str] = []

    if isinstance(node, ast.Name):
        names.append(node.id)
    elif isinstance(node, (ast.Tuple, ast.List)):
        for child in node.elts:
            names.extend(_bound_names(child))

    return tuple(names)


def resolve_from_module(current: ModuleInfo, module: str | None, level: int) -> str:
    """Resolves the absolute module a ``from`` import names."""
    if level == 0:
        name = module or ""
    else:
        parts = current.package.split(".") if current.package else []
        keep = max(0, len(parts) - level + 1)
        base = parts[:keep]

        if module:
            base.extend(module.split("."))

        name = ".".join(base)

    return name


@dataclass(frozen=True, slots=True)
class ModuleInfo:
    name: str
    path: Path
    is_package: bool
    tree: ast.Module

    @property
    def package(self) -> str:
        """The dotted name of the package that contains this module."""
        return self.name if self.is_package else self.name.rpartition(".")[0]

    @property
    def symbol_sources(self) -> dict[str, tuple[str, str]]:
        """
        The ``(module, name)`` each top-level name was imported from at run time.

        A later ``import``, definition, or assignment of the same name drops it.
        """
        sources: dict[str, tuple[str, str]] = {}

        for node in self.tree.body:
            if isinstance(node, ast.ImportFrom):
                imported = resolve_from_module(self, node.module, node.level)

                for alias in (a for a in node.names if a.name != "*"):
                    bound = alias.asname or alias.name
                    sources[bound] = (imported, alias.name)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    bound = alias.asname or alias.name.split(".", 1)[0]
                    sources.pop(bound, None)
            elif isinstance(node, (*FUNCTION_NODES, ast.ClassDef)):
                sources.pop(node.name, None)
            elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)):
                targets = (
                    node.targets if isinstance(node, ast.Assign) else [node.target]
                )

                for name in chain.from_iterable(map(_bound_names, targets)):
                    sources.pop(name, None)

        return sources


@dataclass(frozen=True, slots=True)
class _ImportRef:
    imported: str
    names: tuple[tuple[str, str | None], ...]
    path: Path
    line: int
    form: Literal["import", "from"]
    level: int


@cache
def load_modules(root: Path) -> tuple[ModuleInfo, ...]:
    """Loads and parses every Python module under ``root`` without importing it."""
    modules: list[ModuleInfo] = []
    package = root.name

    for path in sorted(root.rglob("*.py")):
        try:
            with open_python(path) as stream:
                source = stream.read()

            tree = ast.parse(source, filename=str(path))
        except (OSError, SyntaxError, UnicodeError) as exc:
            raise ImportAnalysisError(f"{path}: {exc}") from exc

        relative = path.relative_to(root)
        parts = list(relative.with_suffix("").parts)

        if is_package := parts[-1] == "__init__":
            parts.pop()

        name = ".".join([package, *parts])
        module = ModuleInfo(name=name, path=path, is_package=is_package, tree=tree)
        modules.append(module)

    return tuple(modules)


def load_ast(path: Path) -> ast.Module:
    """Loads and parses the Python source at ``path``."""
    return ast.parse(path.read_text(encoding="utf-8"))


def is_type_checking(test: ast.expr) -> bool:
    """Tells whether a test is exactly ``TYPE_CHECKING`` or ``typing.TYPE_CHECKING``."""
    match test:
        case ast.Name(id="TYPE_CHECKING"):
            is_flag = True
        case ast.Attribute(value=ast.Name(id="typing"), attr="TYPE_CHECKING"):
            is_flag = True
        case _:
            is_flag = False

    return is_flag


def is_not_type_checking(test: ast.expr) -> bool:
    """Tells whether a test is exactly ``not TYPE_CHECKING``."""
    match test:
        case ast.UnaryOp(op=ast.Not(), operand=operand):
            is_negated = is_type_checking(operand)
        case _:
            is_negated = False

    return is_negated


class _ImportVisitor(ast.NodeVisitor):
    def __init__(self, module: ModuleInfo) -> None:
        self.module = module
        self.refs: list[_ImportRef] = []

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            self.refs.append(
                _ImportRef(
                    imported=alias.name,
                    names=((alias.name.rsplit(".", 1)[-1], alias.asname),),
                    path=self.module.path,
                    line=node.lineno,
                    form="import",
                    level=0,
                )
            )

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        imported = resolve_from_module(self.module, node.module, node.level)
        self.refs.append(
            _ImportRef(
                imported=imported,
                names=tuple((alias.name, alias.asname) for alias in node.names),
                path=self.module.path,
                line=node.lineno,
                form="from",
                level=node.level,
            )
        )


@cache
def collect_imports(module: ModuleInfo) -> tuple[_ImportRef, ...]:
    visitor = _ImportVisitor(module)
    visitor.visit(module.tree)
    return tuple(visitor.refs)
