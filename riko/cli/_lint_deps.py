# vim: sw=4:ts=4:expandtab
"""
Checks the dependency rules deptry leaves open: run-time use, guards, and hook pins.

deptry reports missing, unused, and misplaced dependencies (a ``types-*`` stub package
declared in ``[project]`` or an extra is unused, since nothing imports it). But it
counts an import under ``TYPE_CHECKING`` as a use, counts an optional extra as declared
wherever it is imported, and never reads hook configuration.

This module holds every required dependency to an import that runs (deptry's ``DEP002``
ignore list exempts data-only packages), every import of an optional extra to a ``try``
that catches its ``ImportError``, and every pre-commit tool pin to the version
``uv.lock`` resolves.
"""

from __future__ import annotations

import ast
import re
import tomllib
from importlib.metadata import packages_distributions
from itertools import chain
from operator import attrgetter
from typing import TYPE_CHECKING, NamedTuple

try:
    from packaging.requirements import Requirement
    from packaging.utils import canonicalize_name
except ImportError:
    Requirement = canonicalize_name = None

from riko.base._guards import require_listlike, require_mapping
from riko.base._require_guards import require_instances

from ._gen_blocks import load_pyproject
from ._import_graph import is_not_type_checking, is_type_checking

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence
    from pathlib import Path

type _ImportNode = ast.Import | ast.ImportFrom

_IMPORT_ERRORS = frozenset(
    {"ImportError", "ModuleNotFoundError", "Exception", "BaseException"}
)

HOOK_PINNED: tuple[str, ...] = (
    "actionlint-py",
    "ruff",
    "rumdl",
    "shellcheck-py",
    "zizmor",
)


class DependencyIssue(NamedTuple):
    """
    A mismatch between riko's imports or hook pins and its declared dependencies.

    Attributes:
        where: The ``path:line`` of the offending import or pin, or the offending file.
        message: What is wrong and what to declare, import, or pin.

    """

    where: str
    message: str

    def __str__(self) -> str:
        """Renders the issue as a ``where message`` line."""
        return f"{self.where} {self.message}"


def _catches_import_error(handler: ast.ExceptHandler) -> bool:
    """Tells whether an ``except`` clause catches a failed import."""
    match handler.type:
        case None:
            catches = True
        case ast.Name(id=name):
            catches = name in _IMPORT_ERRORS
        case ast.Tuple(elts=elts):
            names = (isinstance(e, ast.Name) and e.id in _IMPORT_ERRORS for e in elts)
            catches = any(names)
        case _:
            catches = False

    return catches


class RuntimeImport(NamedTuple):
    """
    A top-level module imported at run time.

    Attributes:
        name: The imported top-level module name.

        lineno: The import statement's line number.

        guarded: Whether a ``try`` catches its failed import, or it sits in the ``else``
            of a ``try`` whose guarded body already imported its module.

    """

    name: str
    lineno: int
    guarded: bool


def _gen_top_level_names(node: _ImportNode) -> Iterator[str]:
    """Walks an import statement for each absolute name's top-level module."""
    if isinstance(node, ast.Import):
        names = map(attrgetter("name"), node.names)
    else:
        names = [] if node.level or not node.module else [node.module]

    for name in names:
        yield name.split(".")[0]


def _gen_imports(
    node: ast.AST, typing_only: bool = False, guarded: bool = False
) -> Iterator[RuntimeImport]:
    """Walks a tree for the run-time imports outside typing-only branches."""
    if isinstance(node, (ast.Import, ast.ImportFrom)):
        if not typing_only:
            for name in _gen_top_level_names(node):
                yield RuntimeImport(name, node.lineno, guarded)
    elif isinstance(node, ast.If):
        body_only = typing_only or is_type_checking(node.test)
        orelse_only = typing_only or is_not_type_checking(node.test)

        for child in node.body:
            yield from _gen_imports(child, body_only, guarded)

        for child in node.orelse:
            yield from _gen_imports(child, orelse_only, guarded)
    elif isinstance(node, (ast.Try, ast.TryStar)):
        body_guarded = guarded or any(map(_catches_import_error, node.handlers))
        yield from _gen_try_imports(node, typing_only, guarded, body_guarded)
    else:
        for child in ast.iter_child_nodes(node):
            yield from _gen_imports(child, typing_only, guarded)


def _gen_try_imports(
    node: ast.Try | ast.TryStar, typing_only: bool, guarded: bool, body_guarded: bool
) -> Iterator[RuntimeImport]:
    """Walks a ``try`` statement for its run-time imports and marks guarded ones."""
    proven: set[str] = set()
    body = (_gen_imports(child, typing_only, body_guarded) for child in node.body)
    orelse = (_gen_imports(child, typing_only, guarded) for child in node.orelse)

    for runtime in chain.from_iterable(body):
        if runtime.guarded:
            proven.add(runtime.name)

        yield runtime

    for runtime in chain.from_iterable(orelse):
        yield runtime._replace(guarded=runtime.guarded or runtime.name in proven)

    for child in [*node.handlers, *node.finalbody]:
        yield from _gen_imports(child, typing_only, guarded)


def gen_runtime_imports(source: str) -> Iterator[RuntimeImport]:
    """
    Walks Python source for the top-level modules it imports at run time.

    An import is typing-only when it sits in the body of an ``if`` whose test is exactly
    ``TYPE_CHECKING`` or ``typing.TYPE_CHECKING``, or in the ``else`` of ``if not
    TYPE_CHECKING``. Every other absolute import runs. It is guarded when it sits in the
    body of a ``try`` whose ``except`` catches ``ImportError``, or in that ``try``'s
    ``else`` and imports a module the guarded body already imported. In the latter case,
    the ``else`` runs only once the body has proven the module importable.

    Args:
        source: The Python source text.

    Yields:
        Each absolute import's top-level module, in source order.

    Examples:
        >>> source = '''
        ... import a.b
        ... if TYPE_CHECKING:
        ...     import c
        ... try:
        ...     from d import e
        ... except ImportError:
        ...     pass
        ... '''
        >>> [(i.name, i.guarded) for i in gen_runtime_imports(source)]
        [('a', False), ('d', True)]

    """
    yield from _gen_imports(ast.parse(source))


def gen_import_issues(
    package_dir: Path,
    pyproject: Path,
    distributions: Mapping[str, Sequence[str]] | None = None,
) -> Iterator[DependencyIssue]:
    """
    Finds run-time imports that break the declared dependencies.

    An import of a distribution that only ``[project.optional-dependencies]``
    declares must be guarded, so riko still imports without the extra; and every
    ``[project]`` dependency must be imported somewhere outside ``TYPE_CHECKING``,
    unless deptry's ``DEP002`` ignore list names it (a package another library reads
    as data, e.g., ``tzdata``). A module no installed distribution provides is
    assumed to share its distribution's name.

    Args:
        package_dir: The package directory whose imports are checked.
        pyproject: The ``pyproject.toml`` declaring the dependencies.

    Keyword Args:
        distributions: Maps each top-level module name to the providing distributions
            (default: the installed environment's mapping).

    Yields:
        One :class:`DependencyIssue` per unguarded optional import, in path then
        line order, then one per required dependency nothing imports, in name order.

    Raises:
        RuntimeError: If ``packaging`` is not installed.
        ValueError: If a table or list ``pyproject`` declares has the wrong shape.

    """
    if Requirement is None or canonicalize_name is None:
        raise RuntimeError("packaging not found")

    provided = packages_distributions() if distributions is None else distributions
    document = load_pyproject(pyproject)
    project = require_mapping(document.get("project", {}), "project", error=ValueError)
    tool = require_mapping(document.get("tool", {}), "tool", error=ValueError)
    deptry = require_mapping(tool.get("deptry", {}), "deptry", error=ValueError)
    ignores = deptry.get("per_rule_ignores", {})
    rules = require_mapping(ignores, "per_rule_ignores", error=ValueError)
    dep002 = require_listlike(rules.get("DEP002", []), "DEP002", error=ValueError)
    ignored = require_instances(str, dep002, "DEP002", error=ValueError)
    data_only = set(map(canonicalize_name, ignored))
    deps = require_listlike(
        project.get("dependencies", []), "dependencies", error=ValueError
    )
    declared = require_instances(str, deps, "dependencies", error=ValueError)
    requirements = map(Requirement, declared)
    required = {canonicalize_name(r.name) for r in requirements}
    table = project.get("optional-dependencies", {})
    groups = require_mapping(table, "optional-dependencies", error=ValueError).values()
    lists = (require_listlike(g, "an extra", error=ValueError) for g in groups)
    listed = require_instances(
        str, chain.from_iterable(lists), "optional-dependencies", error=ValueError
    )
    optional = map(Requirement, listed)
    extras = {canonicalize_name(r.name) for r in optional}
    used: set[str] = set()

    for path in sorted(package_dir.rglob("*.py")):
        for runtime in gen_runtime_imports(path.read_text(encoding="utf-8")):
            names = provided.get(runtime.name) or (runtime.name,)
            dists = set(map(canonicalize_name, names))
            used |= dists

            if dists <= extras - required and not runtime.guarded:
                msg = f"{runtime.name!r} comes from an optional extra; import it in a "
                msg += "try block that catches ImportError"
                yield DependencyIssue(f"{path}:{runtime.lineno}", msg)

    for name in sorted(required - used - data_only):
        msg = (
            f"{name!r} is a [project] dependency that nothing imports at run time; "
            "import it outside TYPE_CHECKING or move it to a dependency group"
        )
        yield DependencyIssue(str(pyproject), msg)


def get_locked_version(lockfile: Path, name: str) -> str:
    """
    Reads the version ``uv.lock`` resolves a distribution to.

    Args:
        lockfile: The ``uv.lock`` file.
        name: The distribution name in any accepted spelling.

    Returns:
        The locked version string.

    Raises:
        LookupError: If the lock has no package of that name.
        RuntimeError: If ``packaging`` is not installed.

    """
    if canonicalize_name is None:
        raise RuntimeError("packaging not found")

    packages = tomllib.loads(lockfile.read_text(encoding="utf-8")).get("package", [])
    wanted = canonicalize_name(name)
    versions = [
        package["version"]
        for package in packages
        if canonicalize_name(package["name"]) == wanted
    ]

    if not versions:
        raise LookupError(f"{name!r} is not in {lockfile}")

    return versions[0]


def _get_pin_pattern(name: str) -> re.Pattern[str]:
    """Matches ``name==<version>`` as a whole requirement in hook configuration."""
    return re.compile(rf"(?<![\w.-])({re.escape(name)}==)([^\s,\]'\"]+)")


def build_pinned_config(text: str, versions: Mapping[str, str]) -> str:
    """
    Rewrites each ``name==<version>`` pin in hook configuration to a new version.

    Args:
        text: The pre-commit configuration text.
        versions: The version to pin each named distribution to.

    Returns:
        The configuration text with every matching pin replaced.

    Examples:
        >>> build_pinned_config("deps: [ruff==0.1.0]", {"ruff": "0.2.0"})
        'deps: [ruff==0.2.0]'

    """
    for name, version in versions.items():
        text = _get_pin_pattern(name).sub(rf"\g<1>{version}", text)

    return text


def gen_hook_pin_issues(config: Path, lockfile: Path) -> Iterator[DependencyIssue]:
    """
    Compares the tool pins in a pre-commit configuration against ``uv.lock``.

    Args:
        config: The ``.pre-commit-config.yaml`` file.
        lockfile: The ``uv.lock`` file.

    Yields:
        One :class:`DependencyIssue` per pin that differs from the locked version,
        and one per pinned tool the configuration never pins.

    """
    lines = config.read_text(encoding="utf-8").splitlines()

    for name in HOOK_PINNED:
        locked = get_locked_version(lockfile, name)
        pattern = _get_pin_pattern(name)
        pins = [
            (lineno, match.group(2))
            for lineno, line in enumerate(lines, 1)
            for match in pattern.finditer(line)
        ]

        if not pins:
            msg = f"no hook pins {name!r}; pin it as {name}=={locked}"
            yield DependencyIssue(str(config), msg)

        for lineno, version in pins:
            if version != locked:
                msg = f"hook pins {name}=={version} but uv.lock has {locked}"
                yield DependencyIssue(f"{config}:{lineno}", msg)


__all__ = [
    "HOOK_PINNED",
    "DependencyIssue",
    "RuntimeImport",
    "build_pinned_config",
    "gen_hook_pin_issues",
    "gen_import_issues",
    "gen_runtime_imports",
    "get_locked_version",
]
