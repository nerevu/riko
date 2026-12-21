# vim: sw=4:ts=4:expandtab
"""
Provides internal tests for the test-suite layout checks.

Covers the generated tier indexes, the ``manage lint --tests`` layout and bound
rules, and the suite's ``timeout`` backstop.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from conftest import ASYNC_IMPORT, RUN_CALL
from riko.cli import _lint
from riko.cli._gen_tier_index import GENERATED_HEADER, generate_tier_index
from riko.cli._lint_tests import (
    MERGE_LINES,
    SPLIT_LINES,
    LayoutIssue,
    gen_global_bound_issues,
    gen_inline_tables,
    gen_layout_issues,
    gen_rows_without_id,
    get_backstop,
)
from riko.cli._lint_typing import gen_baseline_issues, gen_typing_issues

_ALPHA = """
class TestAlpha:
    def test_one(self): ...


class TestAsyncAlpha:
    def test_one(self): ...


class TestBeta:
    def test_two(self): ...
"""

_BACKSTOP = 30
_BARE_PARAM = "from pytest import param\nV = [param(1)]"
_LADDER = "is not on the bound ladder: 1, 2, 3, 5, 8, 10, 15, 20, 30 s"
_MARK = "@pytest.mark.timeout(5)"

_ROW_MARK = (
    '@pytest.mark.parametrize("v", [pytest.param("x", marks=[pytest.mark.timeout(4)])])'
)

_DOC_READ = "tests never read tracked docs: {}; check it in manage lint --docs"
_STRICT = "pytest.mark.xfail(strict=True)"
_NO_RAISES = "strict xfail sets no raises=; name the exception it fails with today"

_ASYNC_EXTRA = (
    "imports {} directly; the async extra is optional, "
    "so import async primitives from riko.bado._backend"
)

_PARAMETRIZE = '@pytest.mark.parametrize("v", {})'

_BOUND_FRAGMENTS = (
    "bound ladder",
    "must stay below",
    "outlasts",
    "tracked docs",
    "sets no timeout",
    "equals the pyproject",
    "awaits nothing",
    "sets no raises=",
)

_OPTIONS = "[tool.pytest.ini_options]\n"
_SHORT_ALPHA = f"from riko.x import thing\n{_ALPHA}"
_GENERIC = "{lines} lines; consider merging it into a neighboring file"

_NAMED = (
    "{lines} lines; consider merging it into test_gamma.py "
    "({together} lines together; both import thing)"
)

_NO_RULE = "ignore names no rule; write # pyright: ignore[rule]"
_IN_VALID = "an accepted case carries an ignore; move it to typing/invalid"

_REJECTS = (
    "check_a rejects nothing; mark each rejected line with a rule-scoped pyright ignore"
)

_INVALID = "typing__invalid__x.py"
_SCOPED = "def check_a():\n    f(1)  # pyright: ignore[reportArgumentType]\n"
_FROZEN = "./tests/typing/invalid/frozen.py"

_TIMEOUT_SUITE = """
import time

import pytest


@pytest.mark.timeout(0.5, method="signal")
@pytest.mark.xfail(strict=True, reason="never ends")
def test_hangs():
    time.sleep(5)


@pytest.mark.xfail(strict=True, reason="known defect")
def test_fails():
    assert False
"""

ALPHA_ROW = "    test_alpha.py    Alpha, Beta\n"
LONG = "".join(f"class TestSubject{n:02}: ...\n" for n in range(12))

SUBJECTS = [
    ", ".join(f"Subject{n:02}" for n in range(start, start + 6)) for start in (0, 6)
]

LONG_ROWS = f"{ALPHA_ROW}    test_long.py     {SUBJECTS[0]},\n{' ' * 21}{SUBJECTS[1]}\n"
STALE = "the index is stale; run `manage codegen --tests`"


def _write_suite(root: Path, **files: str) -> Path:
    tests_dir = root / "tests"
    tier = tests_dir / "public"
    tier.mkdir(parents=True)
    init = tier / "__init__.py"
    (tier / "test_alpha.py").write_text(_ALPHA + "\n" * MERGE_LINES, encoding="utf-8")
    init.write_text(generate_tier_index(tier), encoding="utf-8")

    for name, text in files.items():
        path = tests_dir / name.replace("__", "/")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    return tests_dir


TIER_INDEX_CASES = [
    pytest.param(None, ALPHA_ROW, id="twin-collapses"),
    pytest.param(LONG, LONG_ROWS, id="wraps-under-column"),
    pytest.param(
        "class TestAsyncGamma: ...\n",
        f"{ALPHA_ROW}    test_long.py     AsyncGamma\n",
        id="lone-async-kept",
    ),
    pytest.param("def f(): ...\n", f"{ALPHA_ROW}    test_long.py\n", id="no-subjects"),
]


class TestGenerateTierIndex:
    """The generated test tier index."""

    @pytest.mark.parametrize(("source", "rows"), TIER_INDEX_CASES)
    def test_index_rows_come_from_subject_classes(
        self, tmp_path: Path, source: str | None, rows: str
    ) -> None:
        tier = _write_suite(tmp_path) / "public"

        if source is not None:
            (tier / "test_long.py").write_text(source, encoding="utf-8")

        generated = generate_tier_index(tier)
        assert generated.split("order):\n\n")[1] == f'{rows}"""\n'

    def test_the_file_starts_with_the_generated_header(self, tmp_path: Path) -> None:
        tier = _write_suite(tmp_path) / "public"
        assert generate_tier_index(tier).startswith(f'{GENERATED_HEADER}\n\n"""\n')

    def test_a_folder_outside_the_tiers_is_refused(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError, match="'other' is not a test tier"):
            generate_tier_index(tmp_path / "other")


INDEX_FORMS = [
    pytest.param(f"{GENERATED_HEADER}\n", "", [STALE], id="header-removed"),
    pytest.param("Alpha, Beta\n", "Alpha\n", [STALE], id="hand-edited"),
]


def _messages(tests_dir: Path) -> list[tuple[str, bool]]:
    issues = gen_layout_issues(tests_dir, _BACKSTOP)
    return [(issue.message, issue.fatal) for issue in issues]


def _case(body: str, marker: str = "", prefix: str = "", kind: str = "def") -> str:
    method = f"    {marker}\n    {kind} test_one(self):\n        {body}\n"
    return f"\n{prefix}\nclass TestGamma:\n{method}"


def _write_alpha(root: Path, addition: str) -> Path:
    tests_dir = _write_suite(root)
    path = tests_dir / "public" / "test_alpha.py"
    path.write_text(path.read_text(encoding="utf-8") + addition, encoding="utf-8")
    return tests_dir


MISPLACED_FILES = [
    pytest.param(
        {"public__test_gamma.py": "class TestGamma: ...\n"}, STALE, id="unindexed-file"
    ),
    pytest.param(
        {"public__test_gamma.py": "class TestBeta: ...\n"},
        "Beta is owned by both test_alpha.py and test_gamma.py",
        id="duplicate-subject",
    ),
    pytest.param(
        {"public__test_regressions.py": ""},
        "name the file for its subject, not its history",
        id="history-name",
    ),
    pytest.param(
        {"public__helpers.py": ""},
        "shared helpers belong in a tests/_*.py module",
        id="helper-in-tier",
    ),
    pytest.param(
        {"test_root.py": ""},
        "test files live in public, internal, functional",
        id="root-test-file",
    ),
    pytest.param(
        {"misc__test_x.py": ""},
        "unexpected folder; tests live in public, internal, functional",
        id="stray-folder",
    ),
    pytest.param(
        {"typing__probe.py": "def f():\n    import httpx\n"},
        _ASYNC_EXTRA.format("httpx"),
        id="fixture-async-extra-import",
    ),
]


BOUND_CASES = [
    pytest.param(
        _case("...", "@pytest.mark.timeout(4)"),
        f"timeout(4) {_LADDER}",
        id="off-ladder-marker",
    ),
    pytest.param(
        _case("with fail_after(0.5): ..."),
        f"fail_after(0.5) {_LADDER}",
        id="off-ladder-inner",
    ),
    pytest.param(
        _case("with fail_after(5): ...", _MARK),
        "fail_after(5) must stay below its timeout marker (5 s)",
        id="inner-at-marker",
    ),
    pytest.param(
        _case("with fail_after(30): ..."),
        "fail_after(30) must stay below its pyproject timeout (30 s)",
        id="inner-at-global",
    ),
    pytest.param(
        _case("event.wait(timeout=0.5)"), f"wait(timeout=0.5) {_LADDER}", id="keyword"
    ),
    pytest.param(_case("thread.join(0.5)"), f"join(0.5) {_LADDER}", id="positional"),
    pytest.param(_case("...", _ROW_MARK), f"timeout(4) {_LADDER}", id="row-marker"),
    pytest.param(
        _case("with fail_after(_BOUND): ...", prefix="_BOUND = 4"),
        f"fail_after(_BOUND) {_LADDER}",
        id="module-constant",
    ),
    pytest.param(
        _case("sleep(5)", _MARK),
        "sleep(5) outlasts its timeout marker (5 s); "
        "the test can end only by its backstop",
        id="own-path-sleep",
    ),
    pytest.param(
        _case('ROOT_DIR / "_docs" / "X.md"'),
        _DOC_READ.format("ROOT_DIR / '_docs' / 'X.md'"),
        id="docs-chain",
    ),
    pytest.param(
        _case('DOCS_DIR / "FAQ.rst"'),
        _DOC_READ.format("DOCS_DIR / 'FAQ.rst'"),
        id="docs-dir",
    ),
    pytest.param(
        _case('Path("README.rst")'),
        _DOC_READ.format("Path('README.rst')"),
        id="cwd-doc",
    ),
    pytest.param(
        "\nclass TestGamma:\n    def setup(self):\n        thread.join(0.5)\n",
        f"join(0.5) {_LADDER}",
        id="helper-method",
    ),
    pytest.param(
        "\ndef wait():\n    thread.join(30)\n",
        "join(30) must stay below its pyproject timeout (30 s)",
        id="top-level-helper",
    ),
    pytest.param(
        _case('subprocess.run(["x"])'),
        "subprocess.run() sets no timeout=",
        id="subprocess-without-timeout",
    ),
    pytest.param(
        _case('pytester.runpytest_subprocess("-q")'),
        "runpytest_subprocess() sets no timeout=",
        id="pytester-subprocess-without-timeout",
    ),
    pytest.param(
        _case('pytester.runpytest_subprocess("-q", timeout=4)'),
        f"runpytest_subprocess(timeout=4) {_LADDER}",
        id="pytester-subprocess-off-ladder",
    ),
    pytest.param(
        _case("...", "@pytest.mark.timeout(30)"),
        "timeout(30) equals the pyproject timeout; drop the marker",
        id="marker-at-backstop",
    ),
    pytest.param(
        _case("assert 1", kind="async def"),
        "test_one awaits nothing; make it a plain def",
        id="idle-async",
    ),
    pytest.param(_case("assert 0", f"@{_STRICT}"), _NO_RAISES, id="xfail-decorator"),
    pytest.param(
        _case(
            "...", _PARAMETRIZE.format(f'[pytest.param(1, marks={_STRICT}, id="a")]')
        ),
        _NO_RAISES,
        id="xfail-row-mark",
    ),
    pytest.param(
        _case("...", prefix=f"X_PENDING = {_STRICT}"), _NO_RAISES, id="xfail-constant"
    ),
]


IN_FILE_DEPARTURES = [
    pytest.param(
        "\ndef test_loose(): ...\n",
        "test_loose must live in a Test<Subject> class",
        id="top-level-test",
    ),
    pytest.param("\nclass TestGamma: ...\n", STALE, id="unindexed-class"),
    pytest.param(
        "\nfrom riko.x import _hidden\n",
        "public tests import supported names: _hidden",
        id="private-import",
    ),
    pytest.param(
        "\nif TYPE_CHECKING:\n    from anyio.abc import TaskGroup\n",
        _ASYNC_EXTRA.format("anyio.abc"),
        id="type-only-async-extra-import",
    ),
    *BOUND_CASES,
]


CLEAN_BOUND_CASES = [
    pytest.param(_case("async def f(): await async_sleep(3600)", _MARK), id="nested"),
    pytest.param(
        _case("class Fake:\n            def close(self): release.wait(0.5)"),
        id="fake-wait",
    ),
    pytest.param(
        _case("ExecutionSettings(shutdown_timeout=0.05)"), id="subject-timeout"
    ),
    pytest.param(_case("with fail_after(delay): ..."), id="non-literal"),
    pytest.param(_case("event.wait()"), id="no-argument"),
    pytest.param(_case("thread.join(x)"), id="non-literal-positional"),
    pytest.param(_case("...", "@pytest.mark.timeout(T)"), id="non-literal-marker"),
    pytest.param(_case("with fail_after(1): ...", _MARK), id="inner-below-marker"),
    pytest.param(_case('text = "@pytest.mark.timeout(0.5)"'), id="string-marker"),
    pytest.param(
        _case("def block(): sleep(_BLOCK)", _MARK, "_BLOCK = 10"),
        id="nested-constant-sleep",
    ),
    pytest.param(_case('tmp_path / "GUIDE.md"'), id="tmp-doc"),
    pytest.param(_case('subprocess.run(["x"], timeout=5)'), id="subprocess-timeout"),
    pytest.param(_case('subprocess.run(["x"], **options)'), id="subprocess-splat"),
    pytest.param(_case("...", "@pytest.mark.timeout(20)"), id="marker-below-backstop"),
    pytest.param(_case("[x async for x in agen()]", kind="async def"), id="async-for"),
    pytest.param(_case("async with lock: ...", kind="async def"), id="async-with"),
    pytest.param(
        _case("assert 0", "@pytest.mark.xfail(strict=True, raises=AssertionError)"),
        id="xfail-raises",
    ),
]


HELPER_BOUND_CASES = [
    pytest.param(
        "def wait():\n    t.join(timeout=0.5)\n",
        [f"join(timeout=0.5) {_LADDER}"],
        id="off-ladder",
    ),
    pytest.param("def wait():\n    t.join(timeout=1)\n", [], id="on-ladder"),
    pytest.param(
        'subprocess.run(["x"])\n',
        ["subprocess.run() sets no timeout="],
        id="subprocess",
    ),
    pytest.param(f"X_PENDING = {_STRICT}\n", [_NO_RAISES], id="xfail-constant"),
    pytest.param(
        "try:\n    import asyncer\nexcept ImportError:\n    asyncer = None\n",
        [_ASYNC_EXTRA.format("asyncer")],
        id="guarded-async-extra-import",
    ),
    pytest.param("from riko.bado._backend import fail_after\n", [], id="backend"),
]


SITE_CASES = [
    pytest.param(_case("...", _PARAMETRIZE.format("[\n1,\n]")), 1, 0, id="multi-line"),
    pytest.param(
        _case("...", _PARAMETRIZE.format('[1], ids=["a"]')), 0, 0, id="one-line-inline"
    ),
    pytest.param(
        _case("...", _PARAMETRIZE.format("V"), "V = [\n    1,\n]"),
        0,
        0,
        id="module-table",
    ),
    pytest.param(_case("...", prefix="V = [pytest.param(1)]"), 0, 1, id="without-id"),
    pytest.param(_case("...", "", 'V = [pytest.param(1, id="a")]'), 0, 0, id="with-id"),
    pytest.param(_case("...", prefix=_BARE_PARAM), 0, 1, id="bare-param-without-id"),
]


BACKSTOP_CASES = [
    pytest.param(f"{_OPTIONS}timeout = 30\n", 30, id="recorded"),
    pytest.param(f"{_OPTIONS}timeout = 30.0\n", 30.0, id="float"),
    pytest.param("", None, id="missing"),
]


GLOBAL_BOUND_CASES = [
    pytest.param("timeout = 30\nfaulthandler_timeout = 15\n", [], id="clean"),
    pytest.param(
        "timeout = 25\nfaulthandler_timeout = 15\n",
        [f"timeout = 25 {_LADDER}"],
        id="off-ladder",
    ),
    pytest.param(
        "timeout = 30\nfaulthandler_timeout = 30\n",
        ["faulthandler_timeout = 30 must stay below timeout (30 s)"],
        id="faulthandler-at-timeout",
    ),
]
FINDING_EXIT_CODES = [
    pytest.param(True, "a.py:3: error: bad", 1, id="error"),
    pytest.param(False, "a.py:3: advice: bad", 0, id="advice"),
]


SHORT_FILE_CASES = [
    pytest.param(None, "", _GENERIC, id="no-sibling"),
    pytest.param(1000, "thing", _NAMED, id="fitting-sibling"),
    pytest.param(1000, "other", _GENERIC, id="unshared-sibling"),
    pytest.param(SPLIT_LINES, "thing", _GENERIC, id="oversized-sibling"),
]


TYPING_CASES = [
    pytest.param(_INVALID, _SCOPED, [], id="marked-invalid"),
    pytest.param(
        _INVALID, "def check_a():\n    f(1)\n", [_REJECTS], id="unmarked-invalid"
    ),
    pytest.param("typing__valid__x.py", _SCOPED, [_IN_VALID], id="ignore-in-valid"),
    pytest.param(
        _INVALID,
        "def check_a():\n    f(1)  # type: ignore\n",
        [_NO_RULE, _REJECTS],
        id="unscoped-ignore",
    ),
]


BASELINE_CASES = [
    pytest.param(
        _FROZEN,
        [f"{_FROZEN} is baselined; fix the case instead of hiding its error"],
        id="typing-case",
    ),
    pytest.param("./riko/x.py", [], id="package-file"),
]


class TestTestsLint:
    """The tier test-layout lint check."""

    def test_an_indexed_suite_passes(self, tmp_path: Path) -> None:
        assert _messages(_write_suite(tmp_path)) == []

    @pytest.mark.parametrize(("files", "message"), MISPLACED_FILES)
    def test_misplaced_files_fail(
        self, tmp_path: Path, files: dict[str, str], message: str
    ) -> None:
        assert (message, True) in _messages(_write_suite(tmp_path, **files))

    @pytest.mark.parametrize(("addition", "message"), IN_FILE_DEPARTURES)
    def test_in_file_departures_fail(
        self, tmp_path: Path, addition: str, message: str
    ) -> None:
        assert (message, True) in _messages(_write_alpha(tmp_path, addition))

    @pytest.mark.parametrize("addition", CLEAN_BOUND_CASES)
    def test_bounds_and_doc_reads_outside_the_rules_pass(
        self, tmp_path: Path, addition: str
    ) -> None:
        messages = [
            message for message, _ in _messages(_write_alpha(tmp_path, addition))
        ]
        assert not [m for m in messages if any(f in m for f in _BOUND_FRAGMENTS)]

    @pytest.mark.parametrize(("source", "expected"), HELPER_BOUND_CASES)
    def test_shared_helper_modules_keep_the_bound_rules(
        self, tmp_path: Path, source: str, expected: list[str]
    ) -> None:
        tests_dir = _write_suite(tmp_path, **{"_helper.py": source})
        assert [message for message, _ in _messages(tests_dir)] == expected

    @pytest.mark.parametrize(("addition", "tables", "rows"), SITE_CASES)
    def test_inline_tables_and_rows_without_ids_are_counted(
        self, tmp_path: Path, addition: str, tables: int, rows: int
    ) -> None:
        tests_dir = _write_alpha(tmp_path, addition)
        found = (gen_inline_tables(tests_dir), gen_rows_without_id(tests_dir))
        assert tuple(len(list(sites)) for sites in found) == (tables, rows)

    @pytest.mark.parametrize(("text", "expected"), BACKSTOP_CASES)
    def test_backstop_comes_from_the_pytest_timeout(
        self, text: str, expected: int | None
    ) -> None:
        assert get_backstop(text) == expected

    @pytest.mark.parametrize(("options", "expected"), GLOBAL_BOUND_CASES)
    def test_pytest_timeout_globals_sit_on_the_ladder(
        self, options: str, expected: list[str]
    ) -> None:
        issues = gen_global_bound_issues(f"{_OPTIONS}{options}", Path("pyproject.toml"))
        assert [issue.message for issue in issues] == expected

    @pytest.mark.parametrize(("old", "new", "expected"), INDEX_FORMS)
    def test_the_index_must_match_its_generated_form(
        self, tmp_path: Path, old: str, new: str, expected: list[str]
    ) -> None:
        tests_dir = _write_suite(tmp_path)
        init = tests_dir / "public" / "__init__.py"
        init.write_text(init.read_text(encoding="utf-8").replace(old, new, 1))
        assert [message for message, _ in _messages(tests_dir)] == expected

    def test_long_files_get_advice_to_split(self, tmp_path: Path) -> None:
        tests_dir = _write_suite(tmp_path)
        (tests_dir / "public" / "test_alpha.py").write_text(_ALPHA + "\n" * SPLIT_LINES)
        messages = _messages(tests_dir)
        assert [fatal for _, fatal in messages] == [False]
        assert "Move its largest concept" in messages[0][0]
        assert "already owns" in messages[0][0]

    @pytest.mark.parametrize(("fatal", "line", "code"), FINDING_EXIT_CODES)
    def test_findings_print_and_set_the_exit_code(
        self,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        fatal: bool,
        line: str,
        code: int,
    ) -> None:
        issue = LayoutIssue(Path("a.py"), 3, "bad", fatal=fatal)
        monkeypatch.setattr(_lint, "gen_layout_issues", lambda *_: [issue])
        monkeypatch.setattr(_lint, "gen_inline_tables", lambda _: iter(()))
        monkeypatch.setattr(_lint, "gen_rows_without_id", lambda _: iter(()))
        monkeypatch.setattr(_lint, "gen_baseline_issues", lambda *_: iter(()))
        monkeypatch.setattr(_lint, "gen_typing_issues", lambda _: iter(()))
        monkeypatch.setattr(_lint, "ratchet_longest", lambda *_, **_kw: 0)

        assert str(issue) == line
        assert _lint._lint_tests() == code
        assert line in capsys.readouterr().out

    @pytest.mark.parametrize(("sibling", "name", "expected"), SHORT_FILE_CASES)
    def test_short_files_get_advice_not_failure(
        self, tmp_path: Path, sibling: int | None, name: str, expected: str
    ) -> None:
        tests_dir = _write_suite(tmp_path)
        tier = tests_dir / "public"
        (tier / "test_alpha.py").write_text(_SHORT_ALPHA, encoding="utf-8")

        if sibling is not None:
            text = f"from riko.x import {name}\nclass TestGamma: ...\n"
            path = tier / "test_gamma.py"
            path.write_text(text + "\n" * (sibling - 2), encoding="utf-8")

        (tier / "__init__.py").write_text(generate_tier_index(tier), encoding="utf-8")
        lines = len(_SHORT_ALPHA.splitlines())
        together = lines + (0 if sibling is None else sibling)
        message = expected.format(lines=lines, together=together)
        assert _messages(tests_dir) == [(message, False)]

    @pytest.mark.parametrize(("name", "source", "expected"), TYPING_CASES)
    def test_typing_cases_carry_their_markers(
        self, tmp_path: Path, name: str, source: str, expected: list[str]
    ) -> None:
        tests_dir = _write_suite(tmp_path, **{name: source})
        issues = gen_typing_issues(tests_dir)
        assert [issue.message for issue in issues] == expected

    @pytest.mark.parametrize(("key", "expected"), BASELINE_CASES)
    def test_baselined_typing_cases_are_rejected(
        self, key: str, expected: list[str]
    ) -> None:
        text = json.dumps({"files": {key: []}})
        issues = gen_baseline_issues(text, Path("baseline.json"))
        assert [issue.message for issue in issues] == expected


class TestTimeouts:
    def test_a_timeout_fails_an_xfail_test(self, pytester: pytest.Pytester) -> None:
        """
        An xfail test that ends by its timeout is reported as failed.

        Runs in a subprocess so the signal never fires under this process's
        coverage tracer.
        """
        pytester.makepyfile(_TIMEOUT_SUITE)
        result = pytester.runpytest_subprocess(
            "-p",
            "tests._timeouts",
            "-p",
            "no:cacheprovider",
            "-o",
            "addopts=",
            timeout=10,
        )
        result.assert_outcomes(failed=1, xfailed=1)
        result.stdout.fnmatch_lines(["*test_hangs hit its timeout*never ends*"])


_RUN_CALLS = [
    pytest.param("run(main)\n", True, id="leading"),
    pytest.param("total = run(anext, stream)\n", True, id="assigned"),
    pytest.param("[e.value for e in run(alist, stream)]\n", True, id="nested"),
    pytest.param("header = 'def run(flow):'\n", False, id="definition"),
    pytest.param("execution.run(plan)\n", False, id="method"),
    pytest.param("arun(plan)\n", False, id="suffix"),
    pytest.param("run_bridged(f.close)\n", False, id="prefix"),
]
_ASYNC_IMPORTS = [
    pytest.param("import anyio\n", True, id="import"),
    pytest.param("import anyio.abc\n", True, id="submodule"),
    pytest.param("from anyio import move_on_after\n", True, id="from"),
    pytest.param("from httpx import AsyncClient\n", True, id="httpx"),
    pytest.param("import asyncer\n", True, id="asyncer"),
    pytest.param("import anyio_foo\n", False, id="longer-name"),
    pytest.param("# import anyio\n", False, id="comment"),
    pytest.param("from riko import run\n", False, id="other-package"),
    pytest.param("x = 'import anyio'\n", False, id="string"),
]


class TestDoctestSkips:
    @pytest.mark.parametrize(("source", "skipped"), _RUN_CALLS)
    def test_run_call_is_found_anywhere_on_the_line(
        self, source: str, skipped: bool
    ) -> None:
        """Without the async extra, every bare ``run(`` call example is skipped."""
        assert bool(RUN_CALL.search(source)) is skipped

    @pytest.mark.parametrize(("source", "skipped"), _ASYNC_IMPORTS)
    def test_async_extra_import_is_found_by_its_package_name(
        self, source: str, skipped: bool
    ) -> None:
        """Without the async extra, every example that imports it is skipped."""
        assert bool(ASYNC_IMPORT.search(source)) is skipped
