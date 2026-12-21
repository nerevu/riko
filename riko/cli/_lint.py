# vim: sw=4:ts=4:expandtab

"""Lint and formatting helpers for the manage CLI."""

from __future__ import annotations

import ast
import re
import shutil
import tomllib
from contextlib import suppress
from functools import partial
from glob import glob
from itertools import chain
from pathlib import Path
from subprocess import CalledProcessError, call, check_call, check_output
from sys import exit
from typing import TYPE_CHECKING, Protocol

import click

from riko.base._config import require_int
from riko.base._guards import require_mapping
from riko.base._iterutils import gen_instances
from riko.base._paths import PACKAGE_DIR, PYPROJECT, ROOT_DIR, TESTS_DIR

from ._build import twine_check
from ._docs import AS_BUILT_DOCS, lint_docs
from ._docstyle import gen_docstring_issues
from ._import_commands import IMPORT_CHECKS, IMPORTS_COMMAND, run_import_checks
from ._import_graph import load_ast
from ._lint_basenames import gen_basename_issues
from ._lint_bindings import gen_binding_issues
from ._lint_deps import gen_hook_pin_issues, gen_import_issues
from ._lint_external import load_tripwire_reports
from ._lint_helpers import KEPT_HELPERS, ChainReport
from ._lint_literals import gen_literal_issues
from ._lint_ownership import gen_ownership_issues
from ._lint_rst import lint_rst
from ._lint_terms import gen_phrase_issues, gen_term_issues
from ._lint_tests import (
    SPLIT_LINES,
    gen_global_bound_issues,
    gen_inline_tables,
    gen_layout_issues,
    gen_rows_without_id,
    gen_sized_files,
    get_backstop,
)
from ._lint_typing import gen_baseline_issues, gen_typing_issues
from ._planning import load_planning
from ._ratchet import load_line_counts, ratchet_ceiling, ratchet_longest, report_warning

try:
    from ._lint_bounds import load_bound_issues
except ImportError:
    load_bound_issues = None

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

_WORKFLOW_DIR = ROOT_DIR / ".github" / "workflows"
_BASELINE = ROOT_DIR / ".basedpyright" / "baseline.json"
_KEPT_CAST = re.compile(r"#\s*noqa:.*\bTID251\b")
_TYPING_MODULES = frozenset({"typing", "typing_extensions"})
_PYLINT_MESSAGES = ("overlapping-except", "consider-math-not-float")
_PYLINT_PLUGINS = (
    "pylint.extensions.overlapping_exceptions",
    "pylint.extensions.code_style",
)

_TEXT_ROOTS: tuple[str, ...] = (
    "riko",
    "tests",
    "examples",
    "docs",
    "README.rst",
    "CONTRIBUTING.rst",
)

_ruff: str | None = shutil.which("ruff")
_rumdl: str | None = shutil.which("rumdl")
_pylint: str | None = shutil.which("pylint")
_basedpyright: str | None = shutil.which("basedpyright")
_actionlint: str | None = shutil.which("actionlint")
_deptry: str | None = shutil.which("deptry")
_shellcheck: str | None = shutil.which("shellcheck")
_yamlfmt: str | None = shutil.which("yamlfmt")
_zizmor: str | None = shutil.which("zizmor")


def _lint_types(*where: str) -> int:
    """Checks type annotations with basedpyright."""
    if not _basedpyright:
        raise RuntimeError("basedpyright not found")

    return call([_basedpyright, "--threads", "-p", "pyproject.toml", *where])


def _verify_types(*where: str) -> int:
    """Verifies type completeness with basedpyright."""
    if not _basedpyright:
        raise RuntimeError("basedpyright not found")

    return call(
        [
            _basedpyright,
            "-p",
            "pyproject.toml",
            "--verifytypes",
            "riko",
            "--ignoreexternal",
            *where,
        ]
    )


def _lint_python_strict(parallel: bool = False) -> int:
    """Checks style with pylint."""
    if not _pylint:
        raise RuntimeError("pylint not found")

    args = [_pylint, "-rn", "-fparseable", "riko"]

    if parallel:
        args.extend(["-j", "0"])

    return call(args)


def _lint_pylint() -> int:
    """Checks the package with the pylint messages ruff and basedpyright lack."""
    if not _pylint:
        raise RuntimeError("pylint not found")

    args = [
        _pylint,
        "-rn",
        "-fparseable",
        "--score=n",
        "-j",
        "0",
        f"--load-plugins={','.join(_PYLINT_PLUGINS)}",
        "--disable=all",
        f"--enable={','.join(_PYLINT_MESSAGES)}",
        "riko",
    ]
    return call(args)


def _lint_module_lines() -> int:
    """Checks the longest package module against its ceiling, warning over pylint's."""
    pyproject: Mapping[str, object] = tomllib.loads(PYPROJECT.read_text())
    tool = require_mapping(pyproject.get("tool"), "[tool]", error=RuntimeError)
    pylint = require_mapping(tool.get("pylint"), "[tool.pylint]", error=RuntimeError)
    section = "[tool.pylint.format]"
    pylint_format = require_mapping(pylint.get("format"), section, error=RuntimeError)
    warn_at = require_int(pylint_format.get("max-module-lines"), "max-module-lines")
    lengths = load_line_counts(*sorted(PACKAGE_DIR.rglob("*.py")))

    for path, length in lengths.items():
        if length > warn_at:
            relative = path.relative_to(ROOT_DIR)
            report_warning(f"{relative}: {length} lines, over {warn_at}")

    noun = "lines in the longest module"
    return ratchet_longest(PYPROJECT, "modules", lengths, noun, floor=warn_at)


class _IssueWalker[I](Protocol):
    """Walks shipped-text roots for one lint's issues."""

    def __call__(self, *roots: Path) -> Iterable[I]: ...


def _report_text_lint[I](gen: _IssueWalker[I], *roots: Path) -> int:
    """Runs one text lint over ``roots`` and prints each issue it finds."""
    issues = list(gen(*roots))

    for issue in issues:
        print(issue)

    return 1 if issues else 0


def _run_text_lint[I](gen: _IssueWalker[I], *where: str) -> int:
    """Runs one shipped-text lint over ``where`` (or the text roots) and reports it."""
    names = where or _TEXT_ROOTS
    return _report_text_lint(gen, *(ROOT_DIR / name for name in names))


def _lint_docstrings(*where: str) -> int:
    """Checks docstring summaries and doctest examples against the docs standard."""
    roots = [Path(p) for p in where] if where else [Path("riko")]
    return _report_text_lint(gen_docstring_issues, *roots)


def _lint_terms(*where: str) -> int:
    """
    Checks shipped text and the as-built docs for banned wording.

    Shipped text is held to the banned phrases, phase codes, and removed paths; the
    as-built docs only to the banned phrases, since they cite phases by design.

    Args:
        where: Files or directories to check instead of the shipped-text roots. If set,
            ignores the as-built docs.

    Returns:
        ``1`` when any issue was found, else ``0``.

    """
    shipped = _run_text_lint(gen_term_issues, *where)
    internal = 0 if where else _report_text_lint(gen_phrase_issues, *AS_BUILT_DOCS)
    return max(shipped, internal)


_lint_literals = partial(_run_text_lint, gen_literal_issues)
_lint_bindings = partial(_run_text_lint, gen_binding_issues)


def _lint_tests() -> int:
    """Checks the test suite against its tier layout, generated indexes, and bounds."""
    text = PYPROJECT.read_text(encoding="utf-8")

    if (backstop := get_backstop(text)) is None:
        raise RuntimeError("pyproject.toml sets no [tool.pytest.ini_options] timeout")

    issues = [
        *gen_global_bound_issues(text, PYPROJECT),
        *gen_baseline_issues(_BASELINE.read_text(encoding="utf-8"), _BASELINE),
        *gen_layout_issues(TESTS_DIR, backstop),
        *gen_typing_issues(TESTS_DIR),
        *gen_inline_tables(TESTS_DIR),
        *gen_rows_without_id(TESTS_DIR),
    ]

    for issue in issues:
        print(issue)

    lengths = load_line_counts(*gen_sized_files(TESTS_DIR))
    noun = "lines in the longest test file"
    args = (PYPROJECT, "tests", lengths, noun)
    code = ratchet_longest(*args, floor=SPLIT_LINES)
    return 1 if any(issue.fatal for issue in issues) else code


def _lint_basenames() -> int:
    """Checks that no two package modules share a file name."""
    return _report_text_lint(gen_basename_issues, PACKAGE_DIR)


def _lint_qualified_any() -> int:
    """
    Checks the package for ``Any`` reached through a ``typing`` module.

    basedpyright's ``reportExplicitAny`` misses ``typing.Any``, ``t.Any``, and
    ``typing_extensions.Any``, quoted or not. Any string other than a docstring
    that parses as such an expression counts, so a quoted annotation cannot hide one.
    """
    found: list[tuple[Path, int]] = []

    for path in sorted(PACKAGE_DIR.rglob("*.py")):
        tree = load_ast(path)
        imports = gen_instances(ast.walk(tree), ast.Import)
        aliases = chain.from_iterable(node.names for node in imports)
        modules = {a.asname or a.name for a in aliases if a.name in _TYPING_MODULES}
        bare = {id(node.value) for node in gen_instances(ast.walk(tree), ast.Expr)}
        relative = path.relative_to(PACKAGE_DIR.parent)
        pending: list[tuple[ast.AST, int | None]] = [(tree, None)]

        while pending:
            root, quoted_at = pending.pop()
            exprs = gen_instances(ast.walk(root), (ast.Attribute, ast.Constant))

            for node in exprs:
                lineno = node.lineno if quoted_at is None else quoted_at

                if isinstance(node, ast.Attribute):
                    value = node.value
                    is_any = isinstance(value, ast.Name) and value.id in modules
                    is_any = is_any and node.attr == "Any"
                    found.extend([(relative, lineno)] if is_any else [])
                elif isinstance(node.value, str) and id(node) not in bare:
                    with suppress(SyntaxError, ValueError):
                        pending.append((ast.parse(node.value, mode="eval"), lineno))

    for relative, lineno in sorted(found):
        print(f"{relative}:{lineno}: qualified Any; use a precise type")

    return 1 if found else 0


def _lint_escapes() -> int:
    """Checks how long the baselined ``Any`` annotations and kept casts have held."""
    texts = (path.read_text(encoding="utf-8") for path in PACKAGE_DIR.rglob("*.py"))
    casts = sum(len(_KEPT_CAST.findall(text)) for text in texts)
    entries = _BASELINE.read_text(encoding="utf-8").count('"code":')
    any_count = ("any", entries, "baselined Any annotations")
    counts = (any_count, ("casts", casts, "kept casts"))
    codes = [
        ratchet_ceiling(PYPROJECT, "escapes", *count, strict=False) for count in counts
    ]
    return max(codes)


def _lint_helpers() -> int:
    """Checks the package's single-use helpers against their ceiling and keep-list."""
    keep = frozenset((PACKAGE_DIR.parent / path, name) for path, name in KEPT_HELPERS)
    report = ChainReport.from_roots(PACKAGE_DIR, keep=keep)
    noun = "single-use helpers"
    code = ratchet_ceiling(PYPROJECT, "helpers", "chains", report.helper_count, noun)

    if code:
        print("\n".join(report.issues))

    if report.stale:
        print("Kept helpers that are no longer single-use helpers:")
        print("\n".join(report.stale))

    return max(code, int(bool(report.stale)))


def _lint_ownership(*where: str) -> int:
    """Checks the execution layer for streams that nothing closes."""
    if where:
        roots = [Path(p) for p in where]
    else:
        roots = [PACKAGE_DIR / "execution"]

    return _report_text_lint(gen_ownership_issues, *roots)


def _lint_deps() -> int:
    """Checks imports with deptry, then the run-time, guard, and pin rules it leaves."""
    if not _deptry:
        raise RuntimeError("deptry not found")

    hooks = ROOT_DIR / ".pre-commit-config.yaml"
    deptry_code = call([_deptry, "."], cwd=ROOT_DIR)
    issues = [
        *gen_import_issues(PACKAGE_DIR, PYPROJECT),
        *gen_hook_pin_issues(hooks, ROOT_DIR / "uv.lock"),
    ]

    for issue in issues:
        print(issue)

    return max(deptry_code, 1 if issues else 0)


def _lint_bounds() -> int:
    """Checks dependency bounds against PyPI releases and the resolver's floor picks."""
    if load_bound_issues is None:
        raise RuntimeError("packaging not found")

    issues = load_bound_issues(PYPROJECT)

    for issue in issues:
        print(issue)

    return 1 if issues else 0


def _lint_external() -> int:
    """Checks the external tripwires planned work waits for against GitHub."""
    reports = load_tripwire_reports(load_planning())

    for report in reports:
        print(report)

    return 1 if any(report.state != "waiting" for report in reports) else 0


def _lint_python(*where: str, unsafe_fixes: bool = False) -> int:
    """Checks style and formatting with ruff."""
    if not _ruff:
        raise RuntimeError("ruff not found")

    args = [_ruff, "check"]

    if unsafe_fixes:
        args.append("--unsafe-fixes")

    return call([*args, *where]) or call([_ruff, "format", "--check", *where])


def _get_markdown_paths(*where: str) -> list[str]:
    """Gets the directories and Markdown files in ``where``, or the repository root."""
    paths = where or (".",)
    return [path for path in paths if Path(path).is_dir() or path.endswith(".md")]


def _lint_markdown(*where: str) -> int:
    """Checks Markdown style, formatting, and links with rumdl."""
    if not _rumdl:
        raise RuntimeError("rumdl not found")

    paths = _get_markdown_paths(*where)
    return call([_rumdl, "check", *paths]) if paths else 0


def _gen_yaml_files() -> Iterable[str]:
    """Collects tracked YAML files."""
    args = ["git", "ls-files", "*.yml", "*.yaml"]
    yield from check_output(args, text=True).splitlines()


def _lint_actions(*where: str) -> int:
    """Validates GitHub workflows (default: all of them) with actionlint and zizmor."""
    if not _actionlint:
        raise RuntimeError("actionlint not found")
    elif not _shellcheck:
        raise RuntimeError("shellcheck not found")
    elif not _zizmor:
        raise RuntimeError("zizmor not found")

    workflows = (glob(str(_WORKFLOW_DIR / f"*.{ext}")) for ext in ("yml", "yaml"))
    paths = where or tuple(chain.from_iterable(workflows))
    audit_paths = where or (str(_WORKFLOW_DIR.parent),)
    linted = call([_actionlint, *paths])
    audited = call([_zizmor, "--offline", "--persona", "pedantic", *audit_paths])
    return linted or audited


def _lint_yaml(*where: str) -> int:
    """Lints YAML files with yamlfmt."""
    if not _yamlfmt:
        raise RuntimeError("yamlfmt not found")

    paths = where or _gen_yaml_files()
    return call([_yamlfmt, "-lint", *paths])


def _lint_staged() -> int:
    """
    Lints staged Python files with ruff and staged Markdown files with rumdl.

    Only files that were added, copied, or modified are linted.
    """
    if not _ruff:
        raise RuntimeError("ruff not found")
    elif not _rumdl:
        raise RuntimeError("rumdl not found")

    args = ["git", "diff", "--cached", "--name-only", "--diff-filter=ACM"]
    staged = check_output(args, text=True).splitlines()
    files = [name for name in staged if name.endswith(".py")]
    documents = [name for name in staged if name.endswith(".md")]
    codes = [0]

    if files:
        check = call([_ruff, "check", *files])
        codes.append(check or call([_ruff, "format", "--check", *files]))

    if documents:
        codes.append(call([_rumdl, "check", *documents]))

    return max(codes)


def _format_yaml(*where: str) -> int:
    """Formats YAML files with yamlfmt."""
    if not _yamlfmt:
        raise RuntimeError("yamlfmt not found")

    paths = where or _gen_yaml_files()
    return call([_yamlfmt, *paths])


def _format_markdown(*where: str) -> int:
    """Formats Markdown files with rumdl."""
    if not _rumdl:
        raise RuntimeError("rumdl not found")

    paths = _get_markdown_paths(*where)
    return call([_rumdl, "fmt", *paths]) if paths else 0


@click.command(name="check")
def _check_command() -> None:
    """Lint staged Python changes with ruff and Markdown changes with rumdl."""
    exit(_lint_staged())


@click.group(name="lint", invoke_without_command=True)
@click.option("-w", "--where", help="Modules to check (repeatable)", multiple=True)
@click.option("-F", "--unsafe-fixes", help="View unsafe fixes", is_flag=True)
@click.option("-t", "--check-types", help="Check with basedpyright", is_flag=True)
@click.option("-T", "--verify-types", help="Verify with basedpyright", is_flag=True)
@click.option("-s", "--strict", help="Check with pylint", is_flag=True)
@click.option("-d", "--dist", help="Check built distributions with twine", is_flag=True)
@click.option(
    "-r",
    "--rst",
    help=(
        "Validate RST rendering, internal links, plain Python code-block markers, "
        "and nested inline literals"
    ),
    is_flag=True,
)
@click.option("--docs", help="Validate internal documentation policy", is_flag=True)
@click.option(
    "-a",
    "--actions",
    help="Validate GitHub Actions workflows with actionlint and audit them with zizmor",
    is_flag=True,
)
@click.option("-y", "--yaml", help="Validate YAML files", is_flag=True)
@click.option(
    "-D", "--docstrings", help="Check docstring summaries and examples", is_flag=True
)
@click.option("--terms", help="Check shipped text for replaced terms", is_flag=True)
@click.option(
    "--literals", help="Check shipped text for misquoted literals", is_flag=True
)
@click.option(
    "--deps",
    help="Check imports and hook pins against package dependencies",
    is_flag=True,
)
@click.option(
    "--bounds",
    help="Check dependency bounds against PyPI and the resolver (not in --all)",
    is_flag=True,
)
@click.option(
    "--external",
    help="Check external tripwires against GitHub (not in --all)",
    is_flag=True,
)
@click.option(
    "--bindings", help="Check Workflow values are bound as flow", is_flag=True
)
@click.option("--tests", help="Check the test suite's tier layout", is_flag=True)
@click.option(
    "--basenames", help="Check package modules for shared file names", is_flag=True
)
@click.option(
    "--qualified-any",
    help="Check the package for typing.Any that basedpyright misses",
    is_flag=True,
)
@click.option(
    "--helpers", help="Check single-use helpers against their ceiling", is_flag=True
)
@click.option(
    "--escapes",
    help="Warn when baselined Any annotations and kept casts stop shrinking",
    is_flag=True,
)
@click.option(
    "--ownership", help="Check execution streams reach an owner", is_flag=True
)
@click.option(
    "--pylint",
    "pylint_",
    help="Check with the pylint messages ruff and basedpyright lack",
    is_flag=True,
)
@click.option(
    "--module-lines", help="Check the longest module against its ceiling", is_flag=True
)
@click.option("--all", "all_", help="Run every standard lint check", is_flag=True)
@click.option(
    "-p",
    "--parallel",
    help="Run linter in parallel in multiple processes",
    is_flag=True,
)
@click.pass_context
def _lint_command(
    ctx: click.Context,
    where: tuple[str, ...] = (),
    unsafe_fixes: bool = False,
    strict: bool = False,
    check_types: bool = False,
    verify_types: bool = False,
    dist: bool = False,
    rst: bool = False,
    docs: bool = False,
    actions: bool = False,
    yaml: bool = False,
    docstrings: bool = False,
    terms: bool = False,
    literals: bool = False,
    deps: bool = False,
    bounds: bool = False,
    external: bool = False,
    bindings: bool = False,
    tests: bool = False,
    basenames: bool = False,
    qualified_any: bool = False,
    helpers: bool = False,
    escapes: bool = False,
    ownership: bool = False,
    pylint_: bool = False,
    module_lines: bool = False,
    all_: bool = False,
    parallel: bool = False,
) -> None:
    """Check style, documentation, and internal contracts."""
    if ctx.invoked_subcommand is None:
        has_selector = any(
            (
                strict,
                check_types,
                verify_types,
                dist,
                rst,
                docs,
                actions,
                yaml,
                docstrings,
                terms,
                literals,
                deps,
                bounds,
                external,
                bindings,
                tests,
                basenames,
                qualified_any,
                helpers,
                escapes,
                ownership,
                pylint_,
                module_lines,
                all_,
            )
        )
        lints_default = all_ or not has_selector
        checks = (
            (lints_default, partial(_lint_python, *where, unsafe_fixes=unsafe_fixes)),
            (lints_default, partial(_lint_markdown, *where)),
            (rst or all_, partial(lint_rst, *where)),
            (docs or all_, lint_docs),
            (docstrings or all_, partial(_lint_docstrings, *where)),
            (terms or all_, partial(_lint_terms, *where)),
            (literals or all_, partial(_lint_literals, *where)),
            (deps or all_, _lint_deps),
            (bindings or all_, partial(_lint_bindings, *where)),
            (tests or all_, _lint_tests),
            (basenames or all_, _lint_basenames),
            (qualified_any or all_, _lint_qualified_any),
            (helpers or all_, _lint_helpers),
            (escapes or all_, _lint_escapes),
            (ownership or all_, partial(_lint_ownership, *where)),
            (pylint_ or all_, _lint_pylint),
            (module_lines or all_, _lint_module_lines),
            (actions or all_, _lint_actions),
            (yaml or all_, partial(_lint_yaml, *where)),
            (all_, partial(run_import_checks, PACKAGE_DIR, *IMPORT_CHECKS)),
            (bounds, _lint_bounds),
            (external, _lint_external),
            (dist, twine_check),
            (check_types, partial(_lint_types, *where)),
            (verify_types, partial(_verify_types, *where)),
            (strict, partial(_lint_python_strict, parallel)),
        )
        return_codes = [check() for enabled, check in checks if enabled]
        exit(max(return_codes, default=0))


_lint_command.add_command(IMPORTS_COMMAND)


def _format_python(
    ruff: str, where: tuple[str, ...], sort: bool, unsafe_fixes: bool
) -> int:
    """Formats Python files with ruff, then sorts imports and applies fixes."""
    cmd = [ruff, "format"]

    if where:
        cmd.extend(where)

    try:
        check_call(cmd)
    except CalledProcessError as e:
        return_code = e.returncode
    else:
        return_code = 0

    if sort and not return_code:
        sort_cmd = [ruff, "check", "--select", "I", "--fix"]
        style_cmd = [ruff, "check", "--fix"]

        if unsafe_fixes:
            style_cmd.append("--unsafe-fixes")

        if where:
            sort_cmd.extend(where)
            style_cmd.extend(where)

        try:
            check_call(sort_cmd)
            check_call(style_cmd)
        except CalledProcessError as e:
            return_code = e.returncode
        else:
            return_code = 0

    return return_code


@click.command(name="prettify")
@click.option("-w", "--where", help="Modules to check", multiple=True)
@click.option("-s", "--sort/--no-sort", help="Sort module imports", default=True)
@click.option("-y", "--yaml", help="Format YAML files", is_flag=True)
@click.option("-F", "--unsafe-fixes", help="Applies unsafe fixes", is_flag=True)
def _prettify_command(
    where: tuple[str, ...] = (),
    sort: bool = True,
    yaml: bool = False,
    unsafe_fixes: bool = False,
) -> None:
    """Prettify code with ruff and Markdown with rumdl."""
    return_code = 0

    if yaml:
        return_code = _format_yaml(*where)
    elif _ruff:
        return_code = _format_python(_ruff, where, sort, unsafe_fixes)

        if not return_code:
            return_code = _format_markdown(*where)
    else:
        raise RuntimeError("ruff not found")

    exit(return_code)


CHECK_COMMAND = _check_command
LINT_COMMAND = _lint_command
PRETTIFY_COMMAND = _prettify_command
