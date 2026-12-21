# vim: sw=4:ts=4:expandtab
"""Provides internal tests for the manage commands, lint checks, and workflow input."""

from __future__ import annotations

import io
import json
import sys
import tomllib
from base64 import b64encode
from contextlib import nullcontext
from datetime import UTC, date, datetime, timedelta
from importlib import import_module
from logging import DEBUG, ERROR, INFO, WARNING, getLogger
from pathlib import Path
from subprocess import CalledProcessError
from textwrap import indent
from types import ModuleType
from typing import TYPE_CHECKING

import pytest
import requests
from click.testing import CliRunner
from packaging.version import Version

from riko.base._exceptions import InvalidPipelineError
from riko.base._funcutils import map_keys
from riko.base._paths import PYPROJECT
from riko.cli import (
    _codegen,
    _document,
    _import_commands,
    _lint,
    _lint_bounds,
    _lint_external,
    _release,
    _test,
    _upgrade,
)
from riko.cli._document import read_document, require_workflow
from riko.cli._lint_basenames import BasenameIssue, gen_basename_issues
from riko.cli._lint_bounds import (
    UNREACHABLE_WARNING,
    BoundIssue,
    DeclaredBounds,
    load_bound_issues,
    load_newest_release,
)
from riko.cli._lint_canonical_imports import _iter_issues as canonical_issues
from riko.cli._lint_deps import (
    gen_hook_pin_issues,
    gen_import_issues,
    gen_runtime_imports,
    get_locked_version,
)
from riko.cli._lint_external import (
    OFFLINE_WARNING,
    TripwireReport,
    load_bundled_version,
    load_tripwire_reports,
)
from riko.cli._lint_helpers import ChainReport
from riko.cli._lint_import_architecture import ImportLayers
from riko.cli._lint_ownership import ADD_MESSAGE, gen_ownership_lines
from riko.cli._lint_relative_imports import _iter_issues as relative_issues
from riko.cli._logging import exception_hook, resolve_log_level
from riko.cli._planning import PlanningData, Wait, Watch
from riko.cli._ratchet import (
    build_ceiling_text,
    ratchet_ceiling,
    ratchet_longest,
    report_warning,
)
from riko.cli._upgrade import _pin_hooks
from riko.cli.manage import manager
from riko.cli.runpipe import run_target
from riko.definitions._workflow_definition import Workflow
from riko.runtime._compile import compile_workflow
from tests._workflows import DAG, DOCUMENT, PIPE_DEF

if TYPE_CHECKING:
    from collections.abc import Callable

    from riko.types._wrappers import Func

_HELPERS = "[tool.riko.helpers]\n"
_TODAY = date(2026, 10, 27)
_WINDOW = "\n[tool.riko.ratchet]\nstale-days = 7\n"
_FRESH = f"chains = 9\nchains-lowered = 2026-10-25\n{_WINDOW}"
_STALE = f"chains = 9\nchains-lowered = 2026-10-19\n{_WINDOW}"
_STALE_ZERO = f"chains = 0\nchains-lowered = 2026-10-19\n{_WINDOW}"
_DATED = "chains = 8\nchains-lowered = 2026-10-27\n"
_LOWERED = f"{_DATED}{_WINDOW}"
_DATETIME = "chains = 8\nchains-lowered = 2026-10-01T10:00:00\n"
_UNWINDOWED = "chains = 9\nchains-lowered = 2026-01-01\n"
_STALE_FLOOR = f"chains = 5\nchains-lowered = 2026-10-19\n{_WINDOW}"
_FLOORED = f"chains = 5\nchains-lowered = 2026-10-27\n{_WINDOW}"
_HOLDS = "9 uses hold the ceiling of 9."
_HOLDS_ZERO = "0 uses hold the ceiling of 0."
_HOLDS_FLOOR = "3 uses hold the ceiling of 5."
_RECORDED_FLOOR = "3 uses; recorded the ceiling as 5 on 2026-10-27."
_HELD = "9 uses; the ceiling of 9 has held since 2026-10-19, over 7 days; lower it."
_RECORDED = "8 uses; recorded the ceiling as 8 on 2026-10-27."
_ABOVE = "10 uses exceed the recorded ceiling of 9."
_HELD_ABOVE = (
    "10 uses; the ceiling of 9 has held since 2026-10-19, over 7 days; lower it."
)

_DISCARDED = (
    " CI discards this change; run the ratchet locally and commit pyproject.toml."
)

_CI_DISCARDS = f"::warning::{_RECORDED}{_DISCARDED}"
_SHARED = "basename is shared; rename one or allowlist the pair"
_STALE_BASENAME = "allowlisted basename is no longer duplicated; remove it"
_SAME_LAYER = "from layered.types.b import thing\n"
_GUARDED = "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    " + _SAME_LAYER

_NEGATED = (
    "from typing import TYPE_CHECKING\nif not TYPE_CHECKING:\n    pass\nelse:\n    "
)

_LOCAL = "def load():\n    " + _SAME_LAYER + "\n    return thing\n"
_CHAIN = "def run():\n    _a()\ndef _a():\n    _b()\ndef _b(): ...\n"
_TWO = "def two():\n    _c()\ndef _c():\n    _b()\n"

_STEPS = (
    "class A:\n"
    "    def run(self):\n        self._step()\n"
    "    def _step(self):\n        self._go()\n"
    "    def _go(self): ...\n"
    "class B:\n"
    "    def other(self):\n        self._step()\n"
    "    def _step(self): ...\n"
)

_STRAY_ADD = "def f(run, s):\n    run.add(s)\n"
_UPGRADE_ALL = ["uv", "lock", "--upgrade"]

_ALL_LINTS = [
    "ruff",
    "rumdl",
    "rst",
    "docs",
    "docstrings",
    "terms",
    "literals",
    "deps",
    "bindings",
    "tests",
    "basenames",
    "qualified-any",
    "helpers",
    "escapes",
    "ownership",
    "pylint",
    "module-lines",
    "actions",
    "yaml",
    "imports",
]

_PATCHED_LINTS = (
    ("_lint_python", "ruff"),
    ("_lint_markdown", "rumdl"),
    ("lint_rst", "rst"),
    ("lint_docs", "docs"),
    ("_lint_docstrings", "docstrings"),
    ("_lint_terms", "terms"),
    ("_lint_literals", "literals"),
    ("_lint_deps", "deps"),
    ("_lint_bounds", "bounds"),
    ("_lint_external", "external"),
    ("_lint_bindings", "bindings"),
    ("_lint_tests", "tests"),
    ("_lint_actions", "actions"),
    ("_lint_yaml", "yaml"),
    ("run_import_checks", "imports"),
    ("_lint_basenames", "basenames"),
    ("_lint_qualified_any", "qualified-any"),
    ("_lint_helpers", "helpers"),
    ("_lint_escapes", "escapes"),
    ("_lint_ownership", "ownership"),
    ("_lint_pylint", "pylint"),
    ("_lint_module_lines", "module-lines"),
    ("_lint_types", "types"),
    ("_verify_types", "verify-types"),
    ("twine_check", "dist"),
    ("_lint_python_strict", "strict"),
)

_CUTOFF = datetime(2026, 11, 1, tzinfo=UTC)
_EARLY = {"upload_time_iso_8601": "2026-10-01T00:00:00+00:00"}
_LATE = {"upload_time_iso_8601": "2026-11-15T00:00:00+00:00"}
_YANKED = {**_EARLY, "yanked": True}

_NOW = datetime(2026, 12, 10, tzinfo=UTC)
_BUNDLED = "1.1.414"
_ISSUE = Wait("o/r", 1)
_REPO = Wait("o/new")
_WATCH = Watch("o/down", "o/up", "package.json", 30)
_WATCH_TABLE = {
    "repo": "o/down",
    "tracks": "o/up",
    "version_file": "a.json",
    "days": 30,
}
_OPEN = {"state": "open"}
_COMPLETED = {"state": "closed", "state_reason": "completed"}
_NOT_PLANNED = {"state": "closed", "state_reason": "not_planned"}
_ONE_WAIT = {"waits_for": [{"issue": "o/r#1"}]}
_WAITING_SLICES = [{"id": "a", **_ONE_WAIT}, {"id": "b", **_ONE_WAIT}]
_SETTLED_SLICES = [
    {"id": "c", "landed": date(2026, 12, 1), "waits_for": [{"repo": "o/done"}]},
    {"id": "d", "deferred": True, "waits_for": [{"repo": "o/later"}]},
]

_REPEATED_EXTRA = (
    '[project.optional-dependencies]\na = ["attrs>=26.1.0"]\nb = ["attrs>=25.1.0"]\n'
)

SYNC = ["uv", "sync", "--active", "--locked", "--group", "dev", "--all-extras"]
UPSTREAM = [sys.executable, "-m", "riko.cli.manage", "upstream"]
SCRIPTS: dict[str, str] = tomllib.loads(PYPROJECT.read_text())["project"]["scripts"]

DISTRIBUTIONS = {
    "dateutil": ["python-dateutil"],
    "requests": ["requests"],
    "lxml": ["lxml"],
}

PYPROJECT_TOML = """
[project]
dependencies = ["python-dateutil>=2", "requests"]

[project.optional-dependencies]
xml = ["lxml>=5", "requests"]

[dependency-groups]
lint = ["types-requests"]
"""

DATA_ONLY_TOML = f"""{PYPROJECT_TOML}
[tool.deptry.per_rule_ignores]
DEP002 = ["Python.Dateutil"]
"""

ABSOLUTE = "import a.b\nfrom c import d\nfrom . import e\n"
TRY = "try:\n    import a\nexcept ImportError:\n    pass\n"
REQUESTS = "import requests\n"

ONLY = (
    "'python-dateutil' is a [project] dependency that nothing imports at run time; "
    "import it outside TYPE_CHECKING or move it to a dependency group"
)

LXML = "import lxml\n"

LOCK = """
[[package]]
name = "actionlint-py"
version = "1.7.12.25"

[[package]]
name = "ruff"
version = "0.16.10"

[[package]]
name = "rumdl"
version = "0.3.2"

[[package]]
name = "shellcheck-py"
version = "0.11.0.1"

[[package]]
name = "zizmor"
version = "1.33.1"
"""

HOOKS = """
repos:
  - repo: local
    hooks:
      - id: ruff-check
        additional_dependencies: [ruff==0.16.10]
      - id: ruff-format
        additional_dependencies: [ruff==0.16.9]
      - id: rumdl-check
        additional_dependencies: [rumdl==0.3.2]
      - id: actionlint
        additional_dependencies: [actionlint-py==1.7.12.25, shellcheck-py==0.11.0.1]
      - id: zizmor
        additional_dependencies: [zizmor==1.33.1]
"""

TC, NOT_TC = "TYPE_CHECKING", "not TYPE_CHECKING"


def _if(test: str, body: str = "import a", orelse: str = "") -> str:
    tail = f"else:\n    {orelse}\n" if orelse else ""
    return f"if {test}:\n    {body}\n{tail}"


LOCAL = "def f():\n" + indent(_if(TC) + "import b\n", "    ")
ELIF = _if(TC, "pass") + "elif flag:\n    import a\n"

BOUNDS_TOML = """
[project]
requires-python = ">=3.12"
dependencies = ["{requirement}"]
"""


def write(root: Path, path: str, text: str) -> None:
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text)


def _record(calls: list[str], name: str, code: int = 0) -> Func[int]:
    def runner(*_: object, **_kw: object) -> int:
        calls.append(name)
        return code

    return runner


CODEGEN_SELECTORS = [
    pytest.param([], ["config"], id="default"),
    pytest.param(["--names", "--api"], ["names", "api"], id="names-api"),
    pytest.param(["--tests", "--verbs"], ["tests", "verbs"], id="tests-verbs"),
    pytest.param(["--user-agents"], ["user-agents"], id="user-agents"),
    pytest.param(["--planning"], ["planning"], id="planning"),
    pytest.param(["--progress"], ["progress"], id="progress"),
    pytest.param(
        ["--all"],
        ["config", "names", "api", "tests", "verbs", "user-agents", "planning"],
        id="all",
    ),
]


class TestCodegenCommand:
    """The ``manage codegen`` selectors."""

    @pytest.mark.parametrize(("args", "expected"), CODEGEN_SELECTORS)
    def test_codegen_selectors(
        self, monkeypatch: pytest.MonkeyPatch, args: list[str], expected: list[str]
    ) -> None:
        calls: list[str] = []
        monkeypatch.setattr(
            _codegen,
            "_CODEGEN",
            {
                name: (_record(calls, name), name, f"{name} failed", name)
                for name in _codegen._CODEGEN
            },
        )

        result = CliRunner().invoke(_codegen.CODEGEN_COMMAND, args)
        assert result.exit_code == 0
        assert calls == expected


def _record_upgrade(
    monkeypatch: pytest.MonkeyPatch,
    stamp: Path,
    lock_code: int = 0,
    upstream_code: int = 0,
) -> list[list[str]]:
    calls: list[list[str]] = []
    monkeypatch.setattr(_upgrade, "_UPGRADE_STAMP", stamp)

    def call(args: list[str]) -> int:
        calls.append(args)
        if args == UPSTREAM:
            code = upstream_code
        else:
            code = lock_code if args[1] == "lock" else 0

        return code

    monkeypatch.setattr(_upgrade, "_uv", "uv")
    monkeypatch.setattr(_upgrade, "call", call)
    monkeypatch.setattr(_upgrade, "load_bound_issues", lambda *_: [])
    return calls


UPGRADE_RUNS = [
    pytest.param([], [_UPGRADE_ALL, SYNC, UPSTREAM], id="default"),
    pytest.param(
        ["-p", "ruff", "--package", "pyright"],
        [
            ["uv", "lock", "--upgrade-package=ruff", "--upgrade-package=pyright"],
            SYNC,
            UPSTREAM,
        ],
        id="packages",
    ),
    pytest.param(["--no-sync"], [_UPGRADE_ALL], id="no-sync"),
]


class TestUpgradeCommand:
    """The ``manage upgrade`` lock, sync, and daily stamp."""

    @pytest.mark.parametrize(("args", "expected"), UPGRADE_RUNS)
    def test_upgrade_locks_then_syncs(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        args: list[str],
        expected: list[list[str]],
    ) -> None:
        calls = _record_upgrade(monkeypatch, tmp_path / "stamp")
        result = CliRunner().invoke(manager, ["upgrade", *args])
        assert result.exit_code == 0
        assert calls == expected

    def test_upgrade_skips_sync_when_lock_fails(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        stamp = tmp_path / "stamp"
        calls = _record_upgrade(monkeypatch, stamp, lock_code=1)
        result = CliRunner().invoke(manager, ["upgrade"])
        assert result.exit_code == 1
        assert calls == [["uv", "lock", "--upgrade"]]
        assert not stamp.exists()

    def test_upgrade_daily_runs_once_per_day(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        stamp = tmp_path / "cache" / "stamp"
        stamp.parent.mkdir()
        stamp.write_text((date.today() - timedelta(days=1)).isoformat())
        calls = _record_upgrade(monkeypatch, stamp)

        first = CliRunner().invoke(manager, ["upgrade", "--daily"])
        second = CliRunner().invoke(manager, ["upgrade", "--daily"])

        assert (first.exit_code, second.exit_code) == (0, 0)
        assert calls == [["uv", "lock", "--upgrade"], SYNC, UPSTREAM]
        assert "already upgraded today" in second.output

    @pytest.mark.parametrize("args", [["-p", "ruff"], ["--no-sync"]])
    def test_partial_upgrade_does_not_count_as_daily(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, args: list[str]
    ) -> None:
        stamp = tmp_path / "stamp"
        _record_upgrade(monkeypatch, stamp)
        result = CliRunner().invoke(manager, ["upgrade", *args])
        assert result.exit_code == 0
        assert not stamp.exists()

    def test_upgrade_warns_about_bounds_without_failing(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """A contradicted bound after an upgrade is a warning, not a failure."""
        _record_upgrade(monkeypatch, tmp_path / "stamp")
        issues = [BoundIssue("cap", "ruff", "<0.17", "excludes 0.17.6")]
        monkeypatch.setattr(_upgrade, "load_bound_issues", lambda *_: issues)
        result = CliRunner().invoke(manager, ["upgrade"])
        assert result.exit_code == 0
        assert f"Warning: {issues[0]}" in result.output

    def test_upgrade_warns_about_a_fixed_dependency_defect_without_failing(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        _record_upgrade(monkeypatch, tmp_path / "stamp", upstream_code=1)
        result = CliRunner().invoke(manager, ["upgrade"])
        assert result.exit_code == 0
        assert "dependency defect check is fixed or failing" in result.output


def _record_path(calls: list[str], name: str, code: int = 0) -> Callable[[Path], int]:
    def runner(_: Path) -> int:
        calls.append(name)
        return code

    return runner


IMPORT_SELECTORS = [
    pytest.param([], (), ["canonical"], 0, id="default"),
    pytest.param(
        ["--relative", "--architecture"],
        (),
        ["relative", "architecture"],
        0,
        id="additive",
    ),
    pytest.param(
        ["--all"],
        ("canonical",),
        ["canonical", "relative", "architecture"],
        1,
        id="all-continues-past-a-failure",
    ),
    pytest.param(
        ["--architecture", "--root", "riko/io"], (), [], 2, id="root-with-architecture"
    ),
]


class TestImportsCommand:
    """The ``manage lint imports`` selectors."""

    @pytest.mark.parametrize(
        ("args", "failing", "expected", "exit_code"), IMPORT_SELECTORS
    )
    def test_import_selectors(
        self,
        monkeypatch: pytest.MonkeyPatch,
        args: list[str],
        failing: tuple[str, ...],
        expected: list[str],
        exit_code: int,
    ) -> None:
        calls: list[str] = []
        names = ("canonical", "relative", "architecture")
        checks = {
            name: _record_path(calls, name, int(name in failing)) for name in names
        }
        monkeypatch.setattr(_import_commands, "IMPORT_CHECKS", checks)

        result = CliRunner().invoke(_import_commands.IMPORTS_COMMAND, args)
        assert result.exit_code == exit_code
        assert calls == expected

    def test_imports_is_nested_under_lint(self) -> None:
        runner = CliRunner()
        nested = runner.invoke(manager, ["lint", "imports", "--help"])
        top_level = runner.invoke(manager, ["imports", "--help"])

        assert nested.exit_code == 0
        assert "--architecture" in nested.output
        assert top_level.exit_code == 2


def _patch_lints(monkeypatch: pytest.MonkeyPatch, calls: list[str]) -> None:
    for name, tag in _PATCHED_LINTS:
        monkeypatch.setattr(_lint, name, _record(calls, tag))


LINT_SELECTORS = [
    pytest.param([], ["ruff", "rumdl"], id="default"),
    pytest.param(["--rst", "--yaml"], ["rst", "yaml"], id="rst-yaml"),
    pytest.param(["--all"], _ALL_LINTS, id="all"),
    pytest.param(
        ["--terms", "--literals", "--deps", "--bindings", "--tests"],
        ["terms", "literals", "deps", "bindings", "tests"],
        id="text-and-code-checks",
    ),
    pytest.param(["--check-types", "--strict"], ["types", "strict"], id="types-strict"),
    pytest.param(["--helpers"], ["helpers"], id="helpers"),
    pytest.param(["--escapes"], ["escapes"], id="escapes"),
    pytest.param(["--qualified-any"], ["qualified-any"], id="qualified-any"),
    pytest.param(["--ownership"], ["ownership"], id="ownership"),
    pytest.param(["--pylint"], ["pylint"], id="pylint"),
    pytest.param(["--module-lines"], ["module-lines"], id="module-lines"),
    pytest.param(["--bounds"], ["bounds"], id="bounds"),
    pytest.param(["--external"], ["external"], id="external"),
]
SPACED_WHERE = [
    pytest.param([], ("_ruff", "_rumdl"), id="ruff"),
    pytest.param(["--check-types"], ("_basedpyright",), id="check-types"),
    pytest.param(["--verify-types"], ("_basedpyright",), id="verify-types"),
]


class TestLintCommand:
    """The ``manage lint`` selectors."""

    def test_staged_check_lints_python_with_ruff_and_markdown_with_rumdl(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls: list[list[str]] = []
        staged = "a.py\nREADME.md\nsetup.cfg\n"
        monkeypatch.setattr(_lint, "_ruff", "ruff")
        monkeypatch.setattr(_lint, "_rumdl", "rumdl")
        monkeypatch.setattr(_lint, "check_output", lambda *_, **_kw: staged)
        monkeypatch.setattr(_lint, "call", lambda args: calls.append(args) or 0)

        assert _lint._lint_staged() == 0
        assert calls == [
            ["ruff", "check", "a.py"],
            ["ruff", "format", "--check", "a.py"],
            ["rumdl", "check", "README.md"],
        ]

    @pytest.mark.parametrize(("args", "expected"), LINT_SELECTORS)
    def test_lint_selectors(
        self, monkeypatch: pytest.MonkeyPatch, args: list[str], expected: list[str]
    ) -> None:
        calls: list[str] = []
        _patch_lints(monkeypatch, calls)

        result = CliRunner().invoke(_lint.LINT_COMMAND, args)

        assert result.exit_code == 0
        assert calls == expected

    @pytest.mark.parametrize(("args", "tools"), SPACED_WHERE)
    def test_a_where_path_with_spaces_reaches_the_tool_whole(
        self, monkeypatch: pytest.MonkeyPatch, args: list[str], tools: tuple[str, ...]
    ) -> None:
        calls: list[list[str]] = []
        path = "examples/customer data.py"

        for tool in tools:
            monkeypatch.setattr(_lint, tool, tool)

        monkeypatch.setattr(_lint, "call", lambda argv: calls.append(argv) or 0)
        result = CliRunner().invoke(manager, ["lint", "--where", path, *args])

        assert result.exit_code == 0
        assert calls
        assert all(path in argv for argv in calls)


QUALIFIED_ANY_CASES = [
    pytest.param("import typing\nx: typing.Any\n", [2], id="typing-any"),
    pytest.param("import typing as t\nx: t.Any\n", [2], id="aliased-module"),
    pytest.param("import typing_extensions\nx: typing_extensions.Any\n", [2], id="ext"),
    pytest.param("import typing\nx: 'list[\"typing.Any\"]'\n", [2], id="quoted"),
    pytest.param("from typing import Any\nx: Any\n", [], id="bare-any"),
    pytest.param("import foo\nx: foo.Any\n", [], id="foreign-module"),
    pytest.param("import typing\n'''typing.Any'''\n", [], id="docstring"),
]


class TestQualifiedAnyLint:
    """The qualified-``Any`` lint check."""

    @pytest.mark.parametrize(("source", "linenos"), QUALIFIED_ANY_CASES)
    def test_only_a_qualified_any_is_flagged(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        source: str,
        linenos: list[int],
    ) -> None:
        package = tmp_path / "pkg"
        package.mkdir()
        (package / "mod.py").write_text(source, encoding="utf-8")
        monkeypatch.setattr(_lint, "PACKAGE_DIR", package)
        lines = [f"pkg/mod.py:{n}: qualified Any; use a precise type" for n in linenos]

        assert _lint._lint_qualified_any() == (1 if linenos else 0)
        assert capsys.readouterr().out.splitlines() == lines


def _coverage_report(root: Path, uncovered: int) -> Path:
    report = root / "coverage.json"
    report.write_text(json.dumps({"totals": {"missing_lines": uncovered}}))
    return report


COVERAGE_RATCHETS = [
    pytest.param(1249, 1240, 0, "uncovered = 1240", id="gain-lowers"),
    pytest.param(1249, 1249, 0, "uncovered = 1249", id="equal-holds"),
    pytest.param(1249, 1250, 1, "uncovered = 1249", id="loss-fails"),
    pytest.param(None, 1250, 0, "uncovered = 1250", id="first-run-records"),
]
COVERAGE_OPTIONS = [
    pytest.param(["-q"], "--cov=riko", "--cov-report", id="default"),
    pytest.param(["-q", "--no-cov"], "--no-cov", "--cov-report", id="no-cov"),
    pytest.param(["-q", "--ratchet"], "--cov-report=json:", "", id="ratchet"),
]
PARTIAL_RATCHET_CASES = [
    pytest.param(["tests/public"], id="paths"),
    pytest.param(["--tox"], id="tox"),
    pytest.param(["--failed"], id="failed"),
]


class TestCoverageRatchet:
    """The ``manage test --ratchet`` uncovered-line ceiling."""

    @pytest.mark.parametrize(
        ("recorded", "uncovered", "code", "ceiling"), COVERAGE_RATCHETS
    )
    def test_ratchet_holds_or_lowers_the_ceiling(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        recorded: int | None,
        uncovered: int,
        code: int,
        ceiling: str,
    ) -> None:
        pyproject = tmp_path / "pyproject.toml"

        if recorded is None:
            table = ""
        else:
            table = f"[tool.riko.coverage]\nuncovered = {recorded}\n"

        pyproject.write_text(f"[project]\nname = 'x'\n{table}")
        monkeypatch.setattr(_test, "PYPROJECT", pyproject)

        assert _test._ratchet_coverage(_coverage_report(tmp_path, uncovered)) == code
        assert ceiling in pyproject.read_text()

    @pytest.mark.parametrize(("args", "present", "absent"), COVERAGE_OPTIONS)
    def test_command_passes_coverage_options_to_pytest(
        self,
        monkeypatch: pytest.MonkeyPatch,
        args: list[str],
        present: str,
        absent: str,
    ) -> None:
        calls: list[tuple[list[str], dict[str, str] | None]] = []
        monkeypatch.setattr(_test, "_pytest", "pytest")
        monkeypatch.setattr(
            _test, "check_call", lambda cmd, env=None: calls.append((cmd, env))
        )
        monkeypatch.setattr(_test, "_ratchet_coverage", lambda _: 0)

        result = CliRunner().invoke(_test.TEST_COMMAND, args)
        cmd, env = calls[0]
        command = " ".join(cmd)
        report = command.partition("--cov-report=json:")[2].partition(" ")[0]
        data_file = None if env is None else env["COVERAGE_FILE"]
        expected = str(Path(report).with_name(".coverage")) if report else None
        assert result.exit_code == 0
        assert present in command
        assert not absent or absent not in command
        assert data_file == expected

    def test_command_passes_a_where_path_with_spaces_whole(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls: list[list[str]] = []
        monkeypatch.setattr(_test, "_pytest", "pytest")
        monkeypatch.setattr(_test, "check_call", lambda cmd, **_: calls.append(cmd))

        result = CliRunner().invoke(manager, ["test", "-q", "--where", "a b.py"])

        assert result.exit_code == 0
        assert "a b.py" in calls[0]

    @pytest.mark.parametrize("args", PARTIAL_RATCHET_CASES)
    def test_ratchet_refuses_a_partial_run(
        self, monkeypatch: pytest.MonkeyPatch, args: list[str]
    ) -> None:
        folders: list[str] = []
        monkeypatch.setattr(
            _test, "get_temp_path", lambda *_: folders.append("made") or nullcontext()
        )

        result = CliRunner().invoke(_test.TEST_COMMAND, ["--ratchet", *args])
        assert result.exit_code == 2
        assert "measures the whole suite" in result.output
        assert folders == []


CEILING_TEXT_CASES = [
    pytest.param("x = 1\n", f"x = 1\n\n{_HELPERS}chains = 4\n", id="no-table"),
    pytest.param(
        f"{_HELPERS}chains-lowered = 2026-11-30\n",
        f"{_HELPERS}chains = 4\nchains-lowered = 2026-11-30\n",
        id="no-key",
    ),
    pytest.param(
        f"{_HELPERS}chains = 9  # note\n",
        f"{_HELPERS}chains = 4  # note\n",
        id="inline-comment",
    ),
    pytest.param(
        f"[tool.riko.coverage]\nchains = 1\n\n{_HELPERS}chains = 9\n",
        f"[tool.riko.coverage]\nchains = 1\n\n{_HELPERS}chains = 4\n",
        id="other-table-kept",
    ),
]


STALE_CASES = [
    pytest.param(_FRESH, 9, 0, False, _FRESH, _HOLDS, id="fresh"),
    pytest.param(_STALE, 9, 0, False, _STALE, f"Warning: {_HELD}", id="stale"),
    pytest.param(_STALE, 9, 0, True, _STALE, f"::warning::{_HELD}", id="stale-ci"),
    pytest.param(_STALE_ZERO, 0, 0, False, _STALE_ZERO, _HOLDS_ZERO, id="at-zero"),
    pytest.param(_STALE, 3, 5, False, _FLOORED, _RECORDED_FLOOR, id="lowers-to-floor"),
    pytest.param(_STALE_FLOOR, 3, 5, False, _STALE_FLOOR, _HOLDS_FLOOR, id="at-floor"),
    pytest.param(_STALE, 8, 0, False, _LOWERED, _RECORDED, id="lowering-resets"),
    pytest.param(_STALE, 8, 0, True, _LOWERED, _CI_DISCARDS, id="ci-discards"),
    pytest.param("chains = 8\n", 8, 0, False, _DATED, _RECORDED, id="undated-clock"),
    pytest.param(_DATETIME, 8, 0, False, _DATED, _RECORDED, id="datetime-clock"),
    pytest.param(_UNWINDOWED, 9, 0, False, _UNWINDOWED, _HOLDS, id="no-window"),
]
WARNING_CASES = [
    pytest.param(False, "Warning: long\n", id="local"),
    pytest.param(True, "::warning::long\n", id="ci"),
]
RISE_CASES = [
    pytest.param(_FRESH, _ABOVE, id="fresh"),
    pytest.param(_STALE, f"Warning: {_HELD_ABOVE}", id="stale"),
]
LONGEST_CASES = [
    pytest.param({}, 0, "lines = 5\n", id="empty-records-floor"),
    pytest.param({"a.py": 3, "b.py": 7}, 0, "lines = 7\n", id="longest-sets-ceiling"),
    pytest.param({"a.py": 9}, 1, "lines = 8\n", id="longer-fails"),
]


class TestCeilingRatchet:
    """The shared ``pyproject.toml`` ceiling a ratchet records."""

    @pytest.fixture(autouse=True)
    def _local(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("GITHUB_ACTIONS", raising=False)

    @pytest.mark.parametrize(("ci", "expected"), WARNING_CASES)
    def test_warnings_become_annotations_on_ci(
        self,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        ci: bool,
        expected: str,
    ) -> None:
        if ci:
            monkeypatch.setenv("GITHUB_ACTIONS", "true")

        report_warning("long")
        assert capsys.readouterr().out == expected

    @pytest.mark.parametrize(("text", "expected"), CEILING_TEXT_CASES)
    def test_ceiling_text_sets_only_the_named_key(
        self, text: str, expected: str
    ) -> None:
        assert build_ceiling_text(text, "helpers", "chains", 4) == expected

    @pytest.mark.parametrize(
        ("text", "count", "floor", "ci", "expected", "report"), STALE_CASES
    )
    def test_ratchet_reports_ceiling_age(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        text: str,
        count: int,
        floor: int,
        ci: bool,
        expected: str,
        report: str,
    ) -> None:
        pyproject = tmp_path / "pyproject.toml"
        pyproject.write_text(f"{_HELPERS}{text}")
        if ci:
            monkeypatch.setenv("GITHUB_ACTIONS", "true")

        code = ratchet_ceiling(
            pyproject, "helpers", "chains", count, "uses", floor=floor, today=_TODAY
        )
        assert code == 0
        assert pyproject.read_text() == f"{_HELPERS}{expected}"
        assert capsys.readouterr().out == f"{report}\n"

    @pytest.mark.parametrize(("text", "report"), RISE_CASES)
    def test_non_strict_rise_reports_without_recording(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], text: str, report: str
    ) -> None:
        pyproject = tmp_path / "pyproject.toml"
        pyproject.write_text(f"{_HELPERS}{text}")
        args = (pyproject, "helpers", "chains", 10, "uses")
        assert ratchet_ceiling(*args, today=_TODAY, strict=False) == 0
        assert pyproject.read_text() == f"{_HELPERS}{text}"
        assert capsys.readouterr().out == f"{report}\n"

    @pytest.mark.parametrize(("counts", "code", "expected"), LONGEST_CASES)
    def test_longest_file_sets_the_lines_ceiling(
        self, tmp_path: Path, counts: dict[str, int], code: int, expected: str
    ) -> None:
        pyproject = tmp_path / "pyproject.toml"
        recorded = "lines = 8\n" if code else ""
        pyproject.write_text(f"[tool.riko.files]\n{recorded}")
        lengths = {tmp_path / name: count for name, count in counts.items()}
        args = (pyproject, "files", lengths, "lines")
        assert ratchet_longest(*args, floor=5, today=_TODAY) == code
        assert pyproject.read_text().startswith(f"[tool.riko.files]\n{expected}")


class TestConsoleScripts:
    """Every console script names an importable callable."""

    @pytest.mark.parametrize(("script", "target"), sorted(SCRIPTS.items()))
    def test_console_script_target_resolves(self, script: str, target: str) -> None:
        """
        Checks every console script names an importable callable.

        A script pointing at a renamed module installs fine but fails with
        ``ModuleNotFoundError`` when run.

        """
        module_name, attr = target.split(":")

        assert callable(getattr(import_module(module_name), attr)), script


BASENAME_CASES = [
    pytest.param(("a/x.py", "b/y.py"), frozenset(), [], id="clean"),
    pytest.param(
        ("a/x.py", "b/x.py"),
        frozenset(),
        [("x.py", ("pkg/a/x.py", "pkg/b/x.py"), _SHARED)],
        id="duplicate",
    ),
    pytest.param(("a/x.py", "b/x.py"), frozenset({"x.py"}), [], id="allowlisted"),
    pytest.param(
        ("a/x.py",),
        frozenset({"x.py"}),
        [("x.py", ("pkg/a/x.py",), _STALE_BASENAME)],
        id="stale",
    ),
    pytest.param(("a/__init__.py", "b/__init__.py"), frozenset(), [], id="init"),
]


class TestBasenameLint:
    """The duplicate module-basename lint check."""

    @pytest.mark.parametrize(("names", "allowed", "expected"), BASENAME_CASES)
    def test_shared_basenames_and_stale_allowlist_entries_are_flagged(
        self,
        tmp_path: Path,
        names: tuple[str, ...],
        allowed: frozenset[str],
        expected: list[tuple[str, tuple[str, ...], str]],
    ) -> None:
        package = tmp_path / "pkg"

        for name in names:
            (package / name).parent.mkdir(parents=True, exist_ok=True)
            (package / name).write_text("", encoding="utf-8")

        issues = gen_basename_issues(package, allowed=allowed)
        found = [(i.basename, tuple(map(str, i.paths)), i.message) for i in issues]
        assert found == expected

    def test_findings_print_and_fail_the_check(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        issue = BasenameIssue("x.py", (Path("a/x.py"), Path("b/x.py")), "bad")
        monkeypatch.setattr(_lint, "gen_basename_issues", lambda _: [issue])
        line = "x.py: bad (a/x.py, b/x.py)"

        assert str(issue) == line
        assert _lint._lint_basenames() == 1
        assert line in capsys.readouterr().out


HELPER_CASES = [
    pytest.param({"a.py": _CHAIN + _TWO}, (), 0, id="shared-callee"),
    pytest.param({"a.py": _STEPS}, (), 1, id="same-named-methods"),
    pytest.param({"a.py": _CHAIN, "b.py": "a._b()\n"}, (), 1, id="foreign-attribute"),
    pytest.param({"a.py": _CHAIN, "b.py": "X = '_b'\n"}, (), 1, id="foreign-string"),
    pytest.param({"a.py": _CHAIN}, (("a.py", "_a"),), 0, id="kept"),
    pytest.param(
        {"a.py": _CHAIN.replace("def _b(): ...", "def _b():\n    _b()")},
        (),
        0,
        id="recursive-callee",
    ),
    pytest.param(
        {"a.py": _CHAIN.replace("    _b()\n", "    _b()\n    _a()\n")},
        (),
        0,
        id="recursive-helper",
    ),
    pytest.param(
        {"a.py": _STEPS, "b.py": "import a\nclass C(a.A):\n    def _go(self): ...\n"},
        (),
        0,
        id="foreign-override",
    ),
    pytest.param(
        {
            "a.py": _STEPS,
            "b.py": "import a\nclass C(a.A):\n    def f(self, x):\n        x._step()\n",
        },
        (),
        0,
        id="subclass-module-attribute",
    ),
    pytest.param(
        {"a.py": _STEPS, "b.py": "class C:\n    def _go(self): ...\n"},
        (),
        1,
        id="foreign-unrelated-method",
    ),
]

HELPER_CHECK_CASES = [
    pytest.param(0, (), 1, True, id="above-ceiling"),
    pytest.param(1, (), 0, False, id="at-ceiling"),
    pytest.param(1, (("pkg/mod.py", "_b"),), 1, False, id="stale-keep"),
]


class TestHelperLint:
    """The single-use helper ceiling lint check."""

    @pytest.mark.parametrize(("sources", "keep", "count"), HELPER_CASES)
    def test_single_use_helpers_are_counted_per_function(
        self, sources: dict[str, str], keep: tuple[tuple[str, str], ...], count: int
    ) -> None:
        paths = map_keys(Path, sources)
        kept = frozenset((Path(path), name) for path, name in keep)
        assert ChainReport.from_sources(paths, keep=kept).helper_count == count

    @pytest.mark.parametrize(("ceiling", "keep", "code", "printed"), HELPER_CHECK_CASES)
    def test_check_prints_chains_only_above_the_ceiling(
        self,
        ceiling: int,
        keep: tuple[tuple[str, str], ...],
        code: int,
        printed: bool,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        package = tmp_path / "pkg"
        package.mkdir()
        (package / "mod.py").write_text(_CHAIN, encoding="utf-8")
        pyproject = tmp_path / "pyproject.toml"
        pyproject.write_text(f"[tool.riko.helpers]\nchains = {ceiling}\n")
        monkeypatch.setattr(_lint, "PYPROJECT", pyproject)
        monkeypatch.setattr(_lint, "PACKAGE_DIR", package)
        monkeypatch.setattr(_lint, "KEPT_HELPERS", keep)
        [chain] = ChainReport.from_sources({package / "mod.py": _CHAIN}).issues
        stale = [f"{tmp_path / path}: {name}" for path, name in keep]

        assert _lint._lint_helpers() == code
        out = capsys.readouterr().out
        assert (chain in out) is printed
        assert all(line in out for line in stale)


OWNERSHIP_CASES = [
    pytest.param("def f(s):\n    amap(str, s)\n", [2], id="dropped"),
    pytest.param("def f(s):\n    return amap(str, s)\n", [], id="returned"),
    pytest.param("def f(s):\n    yield from gen_values(s)\n", [], id="delegated"),
    pytest.param("def f(s):\n    return list(gen_values(s))\n", [2], id="listed"),
    pytest.param(
        "def f(s):\n    with closing(gen_values(s)) as v:\n        return list(v)\n",
        [],
        id="drained",
    ),
    pytest.param(
        "def f(self, run, s):\n    x = self._to_async(run, gen_values(s))\n"
        "    return self._resolve_node_inputs(x, e.map_inputs(b, amap(g, s)))\n",
        [],
        id="execution-adapters",
    ),
    pytest.param(
        "def f(s):\n    return aauto_close(amap(g, async_iter(s)))\n",
        [],
        id="nested-owners",
    ),
    pytest.param(
        "def f(self, s):\n    v = as_async(s)\n    args = (1, v)\n"
        "    return self._abuild_envelope_stream(*args)\n",
        [],
        id="splatted-to-builder",
    ),
    pytest.param(
        "def f(s):\n    v = as_async(s)\n    args = (1, v)\n    return g(*args)\n",
        [2],
        id="splatted-elsewhere",
    ),
    pytest.param(
        "def f(s):\n    x = to_async(w, s)\n    return x\n", [], id="bound-returned"
    ),
    pytest.param(
        "def f(s):\n    x = to_async(w, s)\n    print(x)\n", [2], id="bound-dropped"
    ),
    pytest.param(
        "async def f(s):\n    async for v in agen_result_envelopes(s):\n        pass\n",
        [2],
        id="bare-async-for",
    ),
    pytest.param(
        "async def f(s):\n"
        "    async with aclosing(agen_result_envelopes(s)) as e:\n"
        "        pass\n",
        [],
        id="aclosing",
    ),
    pytest.param(
        "def _register_port(run, s):\n    xs = [to_async(w, t) for t in s]\n"
        "    run.add(*xs)\n",
        [],
        id="registrar-add",
    ),
    pytest.param(
        "def _build_splitter_ports(run, t):\n    run.add(t)\n", [], id="splitter-add"
    ),
    pytest.param(_STRAY_ADD, [2], id="stray-add"),
    pytest.param(
        "class _RunStream:\n    def m(self, s):\n        self.add(to_async(w, s))\n",
        [],
        id="run-stream-add",
    ),
    pytest.param("def f(self, s):\n    self.seen.add(s)\n", [], id="set-add"),
    pytest.param(
        "from x import _Owned as Owned\ndef f(c):\n    return map(Owned, c)\n",
        [1, 3],
        id="owned-wrapper",
    ),
]


class TestOwnershipLint:
    """The execution-stream ownership lint check."""

    @pytest.mark.parametrize(("source", "expected"), OWNERSHIP_CASES)
    def test_streams_outside_the_ownership_rules_are_flagged(
        self, source: str, expected: list[int]
    ) -> None:
        assert [line for line, _ in gen_ownership_lines(source)] == expected

    def test_a_stray_add_names_the_registrar_rule(self) -> None:
        assert list(gen_ownership_lines(_STRAY_ADD)) == [(2, ADD_MESSAGE)]

    def test_check_exits_by_whether_issues_were_found(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        clean, flagged = tmp_path / "clean.py", tmp_path / "flagged.py"
        clean.write_text("def f(s):\n    return amap(g, s)\n", encoding="utf-8")
        flagged.write_text("def f(s):\n    amap(g, s)\n", encoding="utf-8")

        assert _lint._lint_ownership(str(clean)) == 0
        assert _lint._lint_ownership(str(flagged)) == 1
        assert "flagged.py:2 `amap`" in capsys.readouterr().out


def _issues(
    tmp_path: Path, source: str, toml: str = PYPROJECT_TOML
) -> tuple[list[str], list[int]]:
    package = tmp_path / "pkg"
    package.mkdir(exist_ok=True)
    (package / "mod.py").write_text(source, encoding="utf-8")
    config = tmp_path / "pyproject.toml"
    config.write_text(toml, encoding="utf-8")
    issues = list(gen_import_issues(package, config, DISTRIBUTIONS))
    required = [issue.message for issue in issues if issue.where == str(config)]
    lines = [int(i.where.rsplit(":", 1)[1]) for i in issues if i.where != str(config)]
    return required, lines


RUNTIME_NAME_CASES = [
    pytest.param(ABSOLUTE, ["a", "c"], id="absolute-only"),
    pytest.param(_if(TC) + "import b\n", ["b"], id="type-checking-body"),
    pytest.param(_if("typing.TYPE_CHECKING"), [], id="typing-attribute"),
    pytest.param(_if(TC, "pass", "import a"), ["a"], id="type-checking-else"),
    pytest.param(_if(NOT_TC), ["a"], id="not-type-checking-body"),
    pytest.param(_if(NOT_TC, "pass", "import a"), [], id="not-type-checking-else"),
    pytest.param(_if(f"{TC} and flag"), ["a"], id="compound-test"),
    pytest.param(ELIF, ["a"], id="elif-branch"),
    pytest.param(LOCAL, ["b"], id="function-local"),
    pytest.param(TRY, ["a"], id="try-block"),
]

REQUIREMENT_CASES = [
    pytest.param(f"{REQUESTS}import dateutil\n", [], id="both-used"),
    pytest.param(REQUESTS + _if(TC, "import dateutil"), [ONLY], id="typing-only"),
    pytest.param(REQUESTS + _if(NOT_TC, "import dateutil"), [], id="not-type-checking"),
]


def _try(body: str, caught: str = "ImportError", handler: str = "pass") -> str:
    return f"try:\n    {body}\nexcept {caught}:\n    {handler}\n"


OPTIONAL_CASES = [
    pytest.param(LXML, [1], id="unguarded"),
    pytest.param(_try("import lxml"), [], id="import-error"),
    pytest.param(_try("import lxml", "ModuleNotFoundError"), [], id="not-found"),
    pytest.param(_try("import lxml", "(ValueError, ImportError)"), [], id="tuple"),
    pytest.param(_try("import lxml", "ValueError"), [2], id="wrong-handler"),
    pytest.param(_try("pass", handler="import lxml"), [4], id="in-handler"),
    pytest.param(_try("import a") + "else:\n    import lxml\n", [6], id="try-else"),
    pytest.param(
        _try("import lxml.etree") + "else:\n    import lxml.html\n",
        [],
        id="try-else-same-module",
    ),
    pytest.param(_if(TC, "import lxml"), [], id="typing-only"),
    pytest.param("def f():\n    import lxml\n", [2], id="function-local"),
    pytest.param(REQUESTS, [], id="also-required"),
]


class TestDepsLint:
    """The run-time requirement lint check."""

    @pytest.mark.parametrize(("source", "expected"), RUNTIME_NAME_CASES)
    def test_runtime_names_skip_only_typing_only_branches(
        self, source: str, expected: list[str]
    ) -> None:
        assert [runtime.name for runtime in gen_runtime_imports(source)] == expected

    @pytest.mark.parametrize(("source", "expected"), REQUIREMENT_CASES)
    def test_required_dependencies_must_be_imported_at_run_time(
        self, tmp_path: Path, source: str, expected: list[str]
    ) -> None:
        assert _issues(tmp_path, source)[0] == expected

    def test_data_only_dependencies_need_no_import(self, tmp_path: Path) -> None:
        assert _issues(tmp_path, REQUESTS, DATA_ONLY_TOML)[0] == []

    @pytest.mark.parametrize(("source", "expected"), OPTIONAL_CASES)
    def test_optional_extras_must_be_imported_under_a_guard(
        self, tmp_path: Path, source: str, expected: list[int]
    ) -> None:
        assert _issues(tmp_path, source)[1] == expected

    def test_dependency_check_exits_by_whether_issues_were_found(
        self, monkeypatch: pytest.MonkeyPatch, capsys
    ) -> None:
        codes = {"deptry": 0}
        monkeypatch.setattr(_lint, "_deptry", "deptry")
        monkeypatch.setattr(_lint, "call", lambda args, **_: codes[args[0]])
        monkeypatch.setattr(_lint, "gen_import_issues", lambda *_: [])
        monkeypatch.setattr(_lint, "gen_hook_pin_issues", lambda *_: [])
        assert _lint._lint_deps() == 0

        codes["deptry"] = 1
        assert _lint._lint_deps() == 1

        codes["deptry"] = 0
        monkeypatch.setattr(_lint, "gen_hook_pin_issues", lambda *_: ["stale pin"])
        assert _lint._lint_deps() == 1
        assert "stale pin" in capsys.readouterr().out


def _pin_issues(tmp_path: Path, hooks: str) -> list[tuple[str, str]]:
    config = tmp_path / ".pre-commit-config.yaml"
    config.write_text(hooks, encoding="utf-8")
    lockfile = tmp_path / "uv.lock"
    lockfile.write_text(LOCK, encoding="utf-8")
    issues = gen_hook_pin_issues(config, lockfile)
    return [(issue.where.rsplit(":", 1)[-1], issue.message) for issue in issues]


class TestUpgradeHookPins:
    """Pre-commit hook pins checked against uv.lock."""

    def test_hook_pin_must_match_the_lock(self, tmp_path: Path) -> None:
        """A hook that pins another ruff than uv.lock is reported at its line."""
        expected = [("8", "hook pins ruff==0.16.9 but uv.lock has 0.16.10")]
        assert _pin_issues(tmp_path, HOOKS) == expected

    def test_hooks_must_pin_each_locked_tool(self, tmp_path: Path) -> None:
        """A configuration that never pins a pinned tool is reported."""
        hooks = "repos: []\n"
        found = [message for _, message in _pin_issues(tmp_path, hooks)]
        assert found == [
            "no hook pins 'actionlint-py'; pin it as actionlint-py==1.7.12.25",
            "no hook pins 'ruff'; pin it as ruff==0.16.10",
            "no hook pins 'rumdl'; pin it as rumdl==0.3.2",
            "no hook pins 'shellcheck-py'; pin it as shellcheck-py==0.11.0.1",
            "no hook pins 'zizmor'; pin it as zizmor==1.33.1",
        ]

    def test_upgrade_rewrites_hook_pins_to_the_lock(self, tmp_path: Path) -> None:
        """After an upgrade, every hook pin names the locked version."""
        config = tmp_path / ".pre-commit-config.yaml"
        config.write_text(HOOKS, encoding="utf-8")
        lockfile = tmp_path / "uv.lock"
        lockfile.write_text(LOCK, encoding="utf-8")
        _pin_hooks(config, lockfile)
        assert list(gen_hook_pin_issues(config, lockfile)) == []
        assert config.read_text(encoding="utf-8").count("ruff==0.16.10") == 2

    def test_locked_version_lookup_names_a_missing_package(
        self, tmp_path: Path
    ) -> None:
        """Asking the lock for a package it lacks raises instead of guessing."""
        lockfile = tmp_path / "uv.lock"
        lockfile.write_text(LOCK, encoding="utf-8")
        assert get_locked_version(lockfile, "Ruff") == "0.16.10"

        with pytest.raises(LookupError, match="'pyright' is not in"):
            get_locked_version(lockfile, "pyright")


BOUND_CASES = [
    pytest.param("python-dateutil>=2.8.1,<3", "4.0.0", "2.8.1", ["cap"], id="cap"),
    pytest.param(
        "pygogo>=0.12.0", "1.3.0", "0.13.2", ["unreachable-floor"], id="lifted-floor"
    ),
    pytest.param("babel>=2.8.0,<3", "2.19.0", "2.8.0", [], id="cap-admits-newest"),
]
NEWEST_RELEASE_CASES = [
    pytest.param([_LATE, _EARLY], "2.0.0", id="later-file-by-cutoff"),
    pytest.param([_YANKED, _EARLY], "2.0.0", id="later-file-unyanked"),
    pytest.param([_LATE, _LATE], "1.0.0", id="every-file-after-cutoff"),
]


def _bound_kinds(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    requirement: str,
    newest: str,
    picked: str,
) -> list[str]:
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text(BOUNDS_TOML.format(requirement=requirement), encoding="utf-8")
    name = requirement.split(">", maxsplit=1)[0]
    monkeypatch.setattr(_lint_bounds, "has_pypi_access", lambda: True)
    monkeypatch.setattr(_lint_bounds, "load_newest_release", lambda *_: Version(newest))
    monkeypatch.setattr(_lint_bounds, "load_lowest_pins", lambda *_: {name: picked})
    monkeypatch.setattr(_lint_bounds, "gen_install_issues", lambda *_: iter(()))
    return [issue.kind for issue in load_bound_issues(pyproject)]


class TestBoundsLint:
    """The dependency bounds lint check against PyPI and the resolver."""

    @pytest.mark.parametrize(
        ("requirement", "newest", "picked", "expected"), BOUND_CASES
    )
    def test_bounds_are_held_to_the_newest_release_and_the_floor_pick(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        requirement: str,
        newest: str,
        picked: str,
        expected: list[str],
    ) -> None:
        kinds = _bound_kinds(monkeypatch, tmp_path, requirement, newest, picked)
        assert kinds == expected

    @pytest.mark.parametrize("reachable", [False, True], ids=["offline", "erroring"])
    def test_unanswered_pypi_warns_and_passes(
        self, monkeypatch: pytest.MonkeyPatch, capsys, reachable: bool
    ) -> None:
        """Without PyPI answers, the check warns instead of failing."""

        def load_newest_release(*_: object) -> Version:
            raise TimeoutError

        monkeypatch.setattr(_lint_bounds, "has_pypi_access", lambda: reachable)
        monkeypatch.setattr(_lint_bounds, "load_newest_release", load_newest_release)
        assert _lint._lint_bounds() == 0
        assert UNREACHABLE_WARNING in capsys.readouterr().out

    def test_only_identical_repeated_requirements_collapse(
        self, tmp_path: Path
    ) -> None:
        pyproject = tmp_path / "pyproject.toml"
        text = BOUNDS_TOML.format(requirement="attrs>=25.1.0")
        pyproject.write_text(f"{text}{_REPEATED_EXTRA}", encoding="utf-8")
        bounds = DeclaredBounds.from_pyproject(pyproject)
        assert list(map(str, bounds.runtime)) == ["attrs>=25.1.0", "attrs>=26.1.0"]

    @pytest.mark.parametrize(("files", "expected"), NEWEST_RELEASE_CASES)
    def test_any_unyanked_file_by_the_cutoff_makes_a_release_eligible(
        self,
        monkeypatch: pytest.MonkeyPatch,
        files: list[dict[str, object]],
        expected: str,
    ) -> None:
        releases = {"1.0.0": [_EARLY], "2.0.0": files}
        payload = json.dumps({"releases": releases}).encode()
        monkeypatch.setattr(
            _lint_bounds, "urlopen", lambda *_, **__: io.BytesIO(payload)
        )
        assert load_newest_release("attrs", _CUTOFF) == Version(expected)

    def test_an_unreadable_window_raises(self, tmp_path: Path) -> None:
        pyproject = tmp_path / "pyproject.toml"
        text = BOUNDS_TOML.format(requirement="attrs>=26.1.0")
        pyproject.write_text(f'{text}[tool.uv]\nexclude-newer = "2026-11-01"\n')

        with pytest.raises(ValueError, match="'2026-11-01'"):
            DeclaredBounds.from_pyproject(pyproject)


def _github_release(
    tag: str, days: int, draft: bool = False, prerelease: bool = False
) -> dict[str, object]:
    published = (_NOW - timedelta(days=days)).isoformat()
    return {
        "tag_name": tag,
        "published_at": published,
        "draft": draft,
        "prerelease": prerelease,
    }


def _contents(text: str) -> dict[str, object]:
    return {"content": b64encode(text.encode()).decode()}


def _tripwire_plan(*slices: dict[str, object], **lane: object) -> PlanningData:
    tools = {"owner": "user", "slices": list(slices), **lane}
    return PlanningData.from_documents(
        {"plan": {"lanes": {"tools": tools}}}, {"plan.md": ""}
    )


WAIT_CASES = [
    pytest.param(_ISSUE, _OPEN, "waiting", "open", id="open-issue"),
    pytest.param(_ISSUE, _COMPLETED, "tripped", "closed as completed", id="completed"),
    pytest.param(
        _ISSUE, _NOT_PLANNED, "dropped", "closed as not_planned", id="dropped"
    ),
    pytest.param(_ISSUE, None, "unknown", "no such issue", id="missing-issue"),
    pytest.param(_REPO, None, "waiting", "no such repository", id="missing-repo"),
    pytest.param(_REPO, {"id": 1}, "tripped", "exists", id="repo-exists"),
]
WATCH_CASES = [
    pytest.param("v2", _BUNDLED, [(_BUNDLED, 60)], "waiting", id="current"),
    pytest.param(
        "v2", _BUNDLED, [("1.1.415", 12), (_BUNDLED, 60)], "waiting", id="under-days"
    ),
    pytest.param(
        "v2", _BUNDLED, [("1.1.415", 30), (_BUNDLED, 60)], "tripped", id="at-days"
    ),
    pytest.param(
        "v2",
        _BUNDLED,
        [("1.1.416", 5), ("1.1.415", 40), (_BUNDLED, 60)],
        "tripped",
        id="oldest-newer-release-counts",
    ),
    pytest.param(
        "v2",
        _BUNDLED,
        [("1.1.416", 40, True), ("1.1.415", 40, False, True), (_BUNDLED, 60)],
        "waiting",
        id="drafts-and-prereleases-skipped",
    ),
    pytest.param("v2", _BUNDLED, [(f"v{_BUNDLED}", 60)], "waiting", id="v-tag"),
    pytest.param(None, _BUNDLED, [(_BUNDLED, 60)], "unknown", id="no-tag"),
    pytest.param("v2", None, [(_BUNDLED, 60)], "unknown", id="no-bundled"),
    pytest.param("v2", _BUNDLED, [("1.1.415", 3)], "unknown", id="off-page"),
]
BUNDLED_CASES = [
    pytest.param(_contents('{"version": "1.1.414"}'), "1.1.414", id="version"),
    pytest.param(None, None, id="missing-file"),
    pytest.param(_contents("not json"), None, id="not-json"),
    pytest.param(_contents('{"name": "pyright"}'), None, id="no-version"),
]


class TestExternalLint:
    """The external tripwire lint check against GitHub."""

    @pytest.mark.parametrize(("wait", "payload", "state", "evidence"), WAIT_CASES)
    def test_a_wait_state_follows_the_issue_or_repository(
        self, wait: Wait, payload: dict[str, object] | None, state: str, evidence: str
    ) -> None:
        report = TripwireReport.from_wait(wait, "tools.a", payload)
        assert (report.state, report.evidence) == (state, evidence)

    @pytest.mark.parametrize(("tag", "bundled", "releases", "state"), WATCH_CASES)
    def test_a_watch_trips_once_the_oldest_newer_release_is_old_enough(
        self,
        tag: str | None,
        bundled: str | None,
        releases: list[tuple[str, int, *tuple[bool, ...]]],
        state: str,
    ) -> None:
        listed = [_github_release(*release) for release in releases]
        args = (tag, bundled, listed, _NOW)
        report = TripwireReport.from_watch("tools", _WATCH, *args)
        assert report.state == state

    @pytest.mark.parametrize(("payload", "expected"), BUNDLED_CASES)
    def test_the_bundled_version_is_the_version_file_version(
        self,
        monkeypatch: pytest.MonkeyPatch,
        payload: dict[str, object] | None,
        expected: str | None,
    ) -> None:
        monkeypatch.setattr(_lint_external, "load_api", lambda _: payload)
        assert load_bundled_version(_WATCH, "v2") == expected

    def test_each_open_wait_is_queried_once(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        paths: list[str] = []
        data = _tripwire_plan(*_WAITING_SLICES, *_SETTLED_SLICES)
        monkeypatch.setattr(_lint_external, "has_gh_access", lambda: True)
        monkeypatch.setattr(
            _lint_external, "load_api", lambda path: paths.append(path) or _OPEN
        )
        reports = load_tripwire_reports(data)
        assert paths == ["repos/o/r/issues/1"]
        assert [report.blocks for report in reports] == ["tools.a", "tools.b"]

    def test_a_watch_reads_the_downstream_release_and_the_upstream_page(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        responses = {
            "repos/o/down/releases/latest": {"tag_name": "v2"},
            "repos/o/down/contents/a.json?ref=v2": _contents('{"version": "1.0"}'),
            "repos/o/up/releases?per_page=100": [
                _github_release("1.1", 40),
                _github_release("1.0", 90),
            ],
        }
        data = _tripwire_plan(watch=_WATCH_TABLE)
        monkeypatch.setattr(_lint_external, "has_gh_access", lambda: True)
        monkeypatch.setattr(_lint_external, "load_api", responses.get)
        reports = load_tripwire_reports(data, now=_NOW)
        tripwire = "o/up in o/down"
        evidence = "1.1 out 40 days; v2 bundles 1.0"
        assert reports == [TripwireReport("tripped", tripwire, "tools", evidence)]

    @pytest.mark.parametrize("reachable", [False, True], ids=["offline", "erroring"])
    def test_unanswered_github_warns_and_passes(
        self, monkeypatch: pytest.MonkeyPatch, capsys, reachable: bool
    ) -> None:
        """Without GitHub answers, the check warns instead of failing."""

        def load_api(path: str) -> object:
            raise CalledProcessError(1, ["gh", "api", path])

        data = _tripwire_plan(*_WAITING_SLICES)
        monkeypatch.setattr(_lint, "load_planning", lambda: data)
        monkeypatch.setattr(_lint_external, "has_gh_access", lambda: reachable)
        monkeypatch.setattr(_lint_external, "load_api", load_api)
        assert _lint._lint_external() == 0
        assert OFFLINE_WARNING in capsys.readouterr().out

    def test_a_tripped_wait_fails_the_check(
        self, monkeypatch: pytest.MonkeyPatch, capsys
    ) -> None:
        data = _tripwire_plan(*_WAITING_SLICES)
        monkeypatch.setattr(_lint, "load_planning", lambda: data)
        monkeypatch.setattr(_lint_external, "has_gh_access", lambda: True)
        monkeypatch.setattr(_lint_external, "load_api", lambda _: _COMPLETED)
        assert _lint._lint_external() == 1
        assert "tripped" in capsys.readouterr().out


class TestGenPypiTags:
    """The release tags read from PyPI."""

    def test_a_failed_response_raises_its_status(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        response = requests.Response()
        response.status_code = 503
        monkeypatch.setattr(_release.requests, "get", lambda *_, **__: response)

        with pytest.raises(requests.HTTPError, match="503"):
            list(_release._gen_pypi_tags())


class TestCanonicalImportLint:
    """The canonical-import lint check."""

    def test_canonical(self, tmp_path: Path) -> None:
        root = tmp_path / "riko"
        write(root, "__init__.py", "from .core import Thing\n")
        write(root, "core.py", "class Thing: pass\n")
        write(root, "use.py", "from riko import Thing\n")
        issues = canonical_issues(root)
        assert len(issues) == 1
        assert issues[0].canonical_module == "riko.core"


class TestRelativeImportLint:
    """The relative-import lint check."""

    def test_relative(self, tmp_path: Path) -> None:
        root = tmp_path / "riko"
        write(root, "__init__.py", "")
        write(root, "pkg/__init__.py", "")
        write(root, "pkg/a.py", "from riko.pkg.b import thing\n")
        write(root, "pkg/b.py", "thing = 1\n")
        issues = relative_issues(root)
        assert len(issues) == 1
        assert issues[0].suggestion == "from .b import thing"


ARCHITECTURE_IMPORTS = [
    pytest.param(_SAME_LAYER, 1, id="public-same-layer"),
    pytest.param(_GUARDED, 0, id="type-checking-is-exempt"),
    pytest.param(_NEGATED + _SAME_LAYER, 1, id="negated-type-checking-else-counts"),
    pytest.param(_LOCAL, 1, id="function-local-fails"),
    pytest.param("from layered.types._c import thing\n", 0, id="private-is-exempt"),
]


class TestImportArchitectureLint:
    """The same-layer rule's import-linter contract."""

    @pytest.mark.parametrize(("source", "count"), ARCHITECTURE_IMPORTS)
    def test_same_layer_imports(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, source, count
    ) -> None:
        pytest.importorskip("importlinter")
        grimp = pytest.importorskip("grimp")
        root = tmp_path / "layered"
        write(root, "__init__.py", "")
        write(root, "types/__init__.py", "from .b import thing\n")
        write(root, "types/a.py", source)
        write(root, "types/b.py", "thing = 1\n")
        write(root, "types/_c.py", "thing = 1\n")
        monkeypatch.syspath_prepend(tmp_path)
        graph = grimp.build_graph(
            "layered", exclude_type_checking_imports=True, cache_dir=None
        )
        layers = ImportLayers(((("layered.types",),),))
        module = import_module("riko.cli._lint_import_architecture")
        monkeypatch.setattr(module, "load_import_layers", lambda: layers)
        check = module.SameLayerContract("same layer", {}, {}).check(graph, False)
        assert len(check.metadata["issues"]) == count


LEGACY = [pytest.param(DAG, id="dag"), pytest.param(PIPE_DEF, id="v1")]


class TestRequireWorkflow:
    """Workflow documents accepted by the console scripts."""

    def test_require_workflow_accepts_a_workflow_document(self):
        assert require_workflow(DOCUMENT) == Workflow.parse(DAG)

    @pytest.mark.parametrize("document", LEGACY)
    def test_require_workflow_points_at_the_converter(self, document):
        with pytest.raises(InvalidPipelineError, match="build-workflow"):
            require_workflow(document)

    def test_require_workflow_rejects_a_non_mapping(self):
        with pytest.raises(InvalidPipelineError, match="must be a mapping"):
            require_workflow([])


class TestRunTarget:
    """Running the targets run-pipe resolves."""

    def test_workflow_module_honors_test(self, capsys, monkeypatch):
        """A workflow module's input node uses its default under test, not a prompt."""
        conf = {"name": "fmt", "prompt": "enter", "default": "%Y"}
        flow = Workflow.parse({"modules": [{"name": "input", "conf": conf}]})
        module = ModuleType("generated")
        exec(compile_workflow(flow), module.__dict__)
        monkeypatch.setattr("sys.stdin", io.StringIO(""))

        run_target(module, test=True)

        assert capsys.readouterr().out == "%Y\n"


def _record_warnings(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    warnings: list[str] = []
    warning = lambda msg, *args: warnings.append(msg % args)
    monkeypatch.setattr(_document.logger, "warning", warning)
    return warnings


MALFORMED_JSON = [
    pytest.param("{bad json", id="syntax"),
    pytest.param('{"nodes": {"a": {}, "a": {}}}', id="duplicate-key"),
]


class TestReadDocument:
    """Reading JSON inputs from paths and stdin."""

    def test_read_document_reports_a_missing_path(self, monkeypatch):
        warnings = _record_warnings(monkeypatch)
        assert read_document("no-such-flow.json") == (None, "no-such-flow")
        assert any("Unable to read input file" in warning for warning in warnings)

    @pytest.mark.parametrize("text", MALFORMED_JSON)
    def test_read_document_reports_malformed_json(self, text, tmp_path, monkeypatch):
        warnings = _record_warnings(monkeypatch)
        malformed = tmp_path / "malformed.json"
        malformed.write_text(text, encoding="utf-8")
        assert read_document(str(malformed)) == (None, "malformed")
        assert any("Unable to parse input" in warning for warning in warnings)

    def test_read_document_reports_malformed_stdin(self, monkeypatch):
        warnings = _record_warnings(monkeypatch)
        monkeypatch.setattr("sys.stdin", io.StringIO("{bad json"))
        assert read_document("-") == (None, "anonymous")
        assert any("Unable to parse input" in warning for warning in warnings)


LOG_LEVELS = [
    pytest.param(0, False, WARNING, id="default"),
    pytest.param(1, False, INFO, id="verbose"),
    pytest.param(2, False, DEBUG, id="very-verbose"),
    pytest.param(3, False, DEBUG, id="capped"),
    pytest.param(0, True, ERROR, id="quiet"),
    pytest.param(2, True, ERROR, id="quiet-wins"),
]
MANAGER_LEVELS = [
    pytest.param(["-vv"], DEBUG, id="verbose"),
    pytest.param(["-q"], ERROR, id="quiet"),
]


class TestResolveLogLevel:
    """The manage flags select the level every riko logger inherits."""

    @pytest.mark.parametrize(("verbose", "quiet", "level"), LOG_LEVELS)
    def test_resolve_log_level(self, verbose, quiet, level):
        assert resolve_log_level(verbose, quiet) == level

    @pytest.mark.usefixtures("riko_level")
    @pytest.mark.parametrize(("args", "level"), MANAGER_LEVELS)
    def test_manager_sets_the_riko_level(self, args, level):
        result = CliRunner().invoke(manager, [*args, "clean", "--help"])
        assert result.exit_code == 0
        assert getLogger("riko").level == level

    def test_exception_hook_logs_the_error(self, caplog):
        error = ValueError("bad value")

        with caplog.at_level(ERROR, logger="riko"):
            exception_hook(ValueError, error, None)

        assert any(
            record.levelno == ERROR and "bad value" in record.getMessage()
            for record in caplog.records
        )
