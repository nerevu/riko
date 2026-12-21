# vim: sw=4:ts=4:expandtab
"""Provides internal tests for the docs, docstring, prose, and binding lints."""

from __future__ import annotations

from textwrap import indent
from typing import TYPE_CHECKING

import pytest

from riko.cli import _docs, _lint
from riko.cli._docs import (
    gen_label_stragglers,
    gen_stale_path_citations,
    gen_stale_private_names,
    gen_stale_source_symbol_citations,
    gen_stale_test_citations,
    gen_stale_test_symbol_citations,
    gen_unruled_terms,
)
from riko.cli._docstyle import gen_docstring_issues, gen_example_prose
from riko.cli._lint_bindings import gen_binding_issues, gen_binding_lines
from riko.cli._lint_literals import gen_literal_issues
from riko.cli._lint_rst import (
    _get_doc_anchors,
    gen_plain_block_lines,
    gen_skipped_example_issues,
    gen_unrendered_literal_lines,
)
from riko.cli._lint_terms import BannedTerm, gen_phrase_issues, gen_term_issues
from riko.cli._planning import PlanningData, PlanningError

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator
    from pathlib import Path

_MODULE_EXAMPLE = '"""\nDoes.\n\n>>> 1\n1\n"""\n'
_PRIVATE_MODULE = ["private module without a public API carries a module example"]
_NO_MODULE_EXAMPLE = "private module with a public runtime API has no module example"

_TYPE_ONLY_EXAMPLE = (
    "private module with a type-only public API carries a module example"
)

_TYPE_ONLY = "class Item(Protocol): ...\nclass Stream(Item): ...\n"
_TYPED_DOC = f"{_MODULE_EXAMPLE}{_TYPE_ONLY}"
_ALPHA_TESTS = (
    "class TestAlpha:\n    def test_one(self): ...\n\n\ndef test_top(): ...\n"
)

_RUN_BINDING = (
    "binds a run( result that is skipped without async support "
    "(move it to an async example)"
)

_RUN_DOC = ">>> from riko import run\n>>> g = list\n>>> x = run(g())"
_EXTRA_READ = (
    "reads {} from an import that is skipped without async support (read it inside a "
    "function or an async example)"
)
_FAQ_DOC = ">>> import anyio\n>>> async def g():\n...     await anyio.sleep(0)"
_BLOCK = ".. code-block:: python\n\n"

EXAMPLE_PROSE = [
    pytest.param(">>> a\n1\n\nWith b\nand c:\n\n>>> b", ["With b"], id="multi-line"),
    pytest.param(">>> a\n1\n\nAsync usage::\n\n>>> b", [], id="labelled-group"),
    pytest.param("Calls a.\n\n>>> a\n1", [], id="before-examples"),
    pytest.param(">>> a\n1\n\nRaises:\n    TypeError: x.", [], id="section"),
]


@pytest.fixture
def docs_root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setattr(_docs, "ROOT_DIR", tmp_path)
    return tmp_path


def _function(doc: str) -> str:
    body = indent(f"Runs.\n\n{doc}", "    ")
    return f'def f():\n    """\n{body}\n    """\n'


def _doctest(source: str) -> str:
    return _function(f">>> {source}")


EXAMPLE_RULES = [
    pytest.param(
        "mod.py",
        _doctest("from riko.runtime._pipeline import Pipeline"),
        ['imports Pipeline outside its public path (use "from riko import Pipeline")'],
        id="stable-name",
    ),
    pytest.param(
        "mod.py",
        _doctest("from riko.modules._decorators import processor"),
        [
            (
                "imports processor outside its public path "
                '(use "from riko.ext import processor")'
            )
        ],
        id="extension-name",
    ),
    pytest.param(
        "mod.py",
        _doctest("from riko.bado.itertools import aauto_close"),
        [
            (
                "imports aauto_close outside its public path "
                '(use "from riko.ext import aauto_close")'
            )
        ],
        id="public-module-not-exporting",
    ),
    pytest.param("mod.py", _doctest("from riko.bado import run"), [], id="subpackage"),
    pytest.param(
        "mod.py", _doctest("from riko.cli._docs import gen_todo_lines"), [], id="nopub"
    ),
    pytest.param("mod.py", _doctest("from riko import Pipeline"), [], id="public"),
    pytest.param("_mod.py", _MODULE_EXAMPLE, _PRIVATE_MODULE, id="private-module"),
    pytest.param("_mod.py", f"{_MODULE_EXAMPLE}class Pipeline: ...\n", [], id="api"),
    pytest.param("mod.py", _MODULE_EXAMPLE, [], id="public-module"),
    pytest.param("_mod.py", "def export(): ...\n", [_NO_MODULE_EXAMPLE], id="missing"),
    pytest.param("_mod.py", _TYPE_ONLY, [], id="type-only"),
    pytest.param("_mod.py", _TYPED_DOC, [_TYPE_ONLY_EXAMPLE], id="type-only-example"),
    pytest.param("_mod.py", "class RikoError(Exception): ...\n", [], id="exception"),
    pytest.param("mod.py", "def export(): ...\n", [], id="public-missing"),
    pytest.param(
        "mod.py",
        'def _build_x():\n    """Resolves x."""\n',
        ["summary verb does not match the name verb build"],
        id="verb-mismatch",
    ),
    pytest.param(
        "mod.py",
        'async def _abuild_x():\n    """Resolves x."""\n',
        ["summary verb does not match the name verb build"],
        id="verb-mismatch-twin",
    ),
    pytest.param("mod.py", 'async def abuild():\n    """Builds x."""\n', [], id="twin"),
    pytest.param("mod.py", 'def build_x():\n    """Finds x."""\n', [], id="off-table"),
    pytest.param(
        "_require_guards.py",
        'def require_from_keys():\n    """Builds x."""\n',
        [],
        id="compound",
    ),
    pytest.param(
        "mod.py",
        'def f():\n    """Returns x."""\n',
        ["summary leads with the output"],
        id="output-lead",
    ),
    pytest.param(
        "mod.py",
        _function("Raises:\n    KeyError if missing."),
        ["Raises: entry does not start with 'SomeError:'"],
        id="malformed-raises",
    ),
    pytest.param(
        "mod.py",
        _function(">>> a = 1\n>>> a\n1\n\nWith b:\n\n>>> b = 2\n>>> b\n2"),
        ["narrates between examples (use a # comment)"],
        id="narration",
    ),
    pytest.param(
        "mod.py",
        _doctest("f() is None"),
        ["checks for None (show the bare call instead)"],
        id="none-check",
    ),
    pytest.param(
        "mod.py",
        _function("Args:\n    a: A.\n    b: B.\n    c: C.").replace(
            "f()", "f(a, b=1, *, c)"
        ),
        ["documents a parameter in the wrong section"] * 2,
        id="misplaced-params",
    ),
    pytest.param(
        "mod.py",
        _function("Args:\n    a: A.\n\nKeyword Args:\n    b: B.\n    c: C.").replace(
            "f()", "f(a, b=1, *, c)"
        ),
        [],
        id="placed-params",
    ),
    pytest.param(
        "mod.py",
        _function("Args:\n    a: A.\n    kwargs: K.").replace("f()", "f(a, **kwargs)"),
        ["documents a parameter in the wrong section"],
        id="bag-under-args",
    ),
    pytest.param(
        "mod.py",
        _function("Keyword Args:\n    c: C.\n    b: B.").replace(
            "f()", "f(*, b=1, c=2)"
        ),
        ["lists parameters out of signature order"],
        id="unordered-params",
    ),
    pytest.param(
        "mod.py",
        _function("Args:\n    a: A.\n    *args: X.").replace("f()", "f(a, *args)"),
        ["stars a variadic parameter entry (use the bare name)"],
        id="starred-entry",
    ),
    pytest.param(
        "mod.py",
        _function("More.\n\n\nArgs:\n    a: A.").replace("f()", "f(a)"),
        ["has a run of blank lines"],
        id="blank-run",
    ),
    pytest.param(
        "mod.py",
        _function("# TODO: clarify\nA mid-line TODO is prose."),
        ["leaves a TODO or ??? review note"],
        id="review-note",
    ),
    pytest.param("mod.py", _function(_RUN_DOC), [_RUN_BINDING], id="run-bind"),
    pytest.param(
        "mod.py",
        _function(_RUN_DOC).replace("f()", "async_f()"),
        [],
        id="run-bind-async",
    ),
    pytest.param(
        "mod.py",
        "class AsyncThing:\n" + indent(_function(_RUN_DOC), "    "),
        [],
        id="run-bind-method",
    ),
    pytest.param(
        "mod.py",
        _function(">>> import anyio\n>>> anyio.sleep"),
        [_EXTRA_READ.format("anyio")],
        id="extra-read",
    ),
    pytest.param(
        "mod.py",
        _function(">>> from anyio import move_on_after\n>>> move_on_after(1)"),
        [_EXTRA_READ.format("move_on_after")],
        id="extra-read-from",
    ),
    pytest.param(
        "mod.py",
        _function(">>> import httpx as h\n>>> h.Client"),
        [_EXTRA_READ.format("h")],
        id="extra-read-alias",
    ),
    pytest.param(
        "mod.py",
        _function(">>> import anyio\n>>> def g(t=anyio.sleep): ..."),
        [_EXTRA_READ.format("anyio")],
        id="extra-read-default",
    ),
    pytest.param("mod.py", _function(_FAQ_DOC), [], id="extra-read-in-function"),
    pytest.param(
        "mod.py",
        _function(
            ">>> from riko import run\n>>> import anyio\n>>> run(anyio.sleep, 0)"
        ),
        [],
        id="extra-read-in-run",
    ),
    pytest.param(
        "mod.py",
        _function(">>> import anyio\n>>> anyio.sleep").replace("f()", "async_f()"),
        [],
        id="extra-read-async",
    ),
    pytest.param(
        "mod.py",
        _function(">>> import anyio_foo\n>>> anyio_foo.x"),
        [],
        id="extra-read-other-package",
    ),
    pytest.param(
        "mod.py",
        _doctest("from mod import f"),
        ["imports its own module's f (use it bare)"],
        id="own-name-import",
    ),
    pytest.param(
        "mod.py",
        _doctest("g()"),
        ["uses a name it neither imports nor defines"],
        id="unbound-name",
    ),
]


class TestDocstyle:
    """Docstring summary and example-prose checks."""

    @pytest.mark.parametrize(("doc", "expected"), EXAMPLE_PROSE)
    def test_example_prose_detection(self, doc: str, expected: list[str]) -> None:
        assert list(gen_example_prose(doc)) == expected

    @pytest.mark.parametrize(("name", "source", "expected"), EXAMPLE_RULES)
    def test_example_import_and_module_example_rules(
        self, tmp_path: Path, name: str, source: str, expected: list[str]
    ) -> None:
        path = tmp_path / name
        path.write_text(source, encoding="utf-8")
        assert [issue.problem for issue in gen_docstring_issues(path)] == expected


CITATION_SCANS = [
    pytest.param(
        gen_stale_test_citations,
        "public/test_{}.py",
        "tests/public/test_kept.py",
        id="tests",
    ),
    pytest.param(gen_stale_path_citations, "riko/{}.py", "riko/kept.py", id="paths"),
    pytest.param(gen_stale_private_names, "_{}", "_kept", id="private"),
    pytest.param(
        gen_stale_test_symbol_citations,
        "TestKept::test_{}",
        "TestKept::test_kept",
        id="symbols",
    ),
    pytest.param(gen_stale_test_symbol_citations, "test_{}", "test_kept", id="bare"),
    pytest.param(
        gen_stale_test_symbol_citations,
        "test_{}[sync]",
        "test_kept",
        id="bare-param-id",
    ),
]


# Each row: a citation naming the file it lives in, and whether it is stale.
IN_PATH_CITATIONS = [
    pytest.param("TestAlpha::test_one` in `public/test_alpha.py", False, id="method"),
    pytest.param("test_one` in `public/test_alpha.py", False, id="bare"),
    pytest.param("test_top` in `tests/public/test_alpha.py", False, id="function"),
    pytest.param("TestAlpha::test_one` in `public/test_beta.py", True, id="moved"),
    pytest.param("test_one` in `public/test_beta.py", True, id="bare-moved"),
    pytest.param("test_two` in `public/test_alpha.py", True, id="bare-gone"),
    pytest.param("public/test_alpha.py::test_top", False, id="classless"),
    pytest.param("tests/public/test_alpha.py::test_two", True, id="classless-gone"),
]


class TestDocsCitations:
    """The stale test-file and source-file citation checks."""

    @pytest.mark.parametrize(("scan", "template", "kept"), CITATION_SCANS)
    def test_every_document_is_checked_against_the_known_files(
        self,
        docs_root: Path,
        scan: Callable[[str, Iterable[str]], Iterator[tuple[int, str]]],
        template: str,
        kept: str,
    ) -> None:
        gone = template.format("gone")
        reported = gone.partition("[")[0]
        paths = (docs_root / "a.md", docs_root / "b.md")

        for path in paths:
            text = f"See `{template.format('kept')}` and `{gone}`.\n"
            path.write_text(text, encoding="utf-8")

        known = (name for name in (kept,))
        offenders = _docs._gen_citation_offenders(scan, known, *paths)
        assert list(offenders) == [f"a.md:1: {reported}", f"b.md:1: {reported}"]

    @pytest.mark.parametrize(("scan", "template", "kept"), CITATION_SCANS)
    def test_history_words_exempt_their_wrapped_sentence_only(
        self,
        scan: Callable[[str, Iterable[str]], Iterator[tuple[int, str]]],
        template: str,
        kept: str,
    ) -> None:
        gone = template.format("gone")
        reported = gone.partition("[")[0]
        text = (
            f"`{gone}` and its\nneighbors were deleted. See\n`{gone}`.\n\n"
            f"- `{gone}` stays.\n- Another was removed.\n"
        )
        assert list(scan(text, (kept,))) == [(3, reported), (5, reported)]

    def test_test_symbols_cover_files_classes_and_tests(self, docs_root: Path) -> None:
        path = docs_root / "tests" / "public" / "test_alpha.py"
        path.parent.mkdir(parents=True)
        path.write_text("class TestAlpha:\n    def test_one(self): ...\n")
        rel = "tests/public/test_alpha.py"
        expected = [
            rel,
            "test_alpha",
            f"{rel}::TestAlpha",
            f"{rel}::TestAlpha::test_one",
            f"{rel}::test_one",
        ]
        bare = ["TestAlpha::test_one", "test_one"]
        assert list(_docs.gen_test_symbols(path)) == [*expected, *bare]

    @pytest.mark.parametrize(("citation", "stale"), IN_PATH_CITATIONS)
    def test_a_symbol_cited_in_a_file_must_live_in_that_file(
        self, docs_root: Path, citation: str, stale: bool
    ) -> None:
        tier = docs_root / "tests" / "public"
        tier.mkdir(parents=True)
        alpha, beta = tier / "test_alpha.py", tier / "test_beta.py"
        alpha.write_text(_ALPHA_TESTS)
        beta.write_text("")
        known = list(_docs.gen_test_symbols(alpha, beta))
        found = gen_stale_test_symbol_citations(f"See `{citation}`.", known)
        assert list(found) == ([(1, citation)] if stale else [])

    def test_source_symbol_pairs_check_both_names_with_the_class_prefix(self) -> None:
        path = "riko/x.py"
        known = (path, f"{path}::C", f"{path}::C.y")
        text = f"`C.x()`/`y()` (`{path}`), `C.y`/`z` (`{path}`)"
        stale = [f"{path}::C.x", f"{path}::C.z"]
        assert [
            key for _, key in gen_stale_source_symbol_citations(text, known)
        ] == stale

    def test_source_symbols_cover_bindings_in_every_scope_shape(
        self, docs_root: Path
    ) -> None:
        path = docs_root / "riko" / "alpha.py"
        path.parent.mkdir()
        source = (
            "import os.path as osp\n"
            "if TYPE:\n    from x import Y\n"
            "try:\n    import z\nexcept ImportError:\n    w = None\n"
            "type Alias = int\nCONST: int = 1\na, b = 1, 2\n"
            "class C:\n    attr = 1\n    def method(self): ...\n"
            "def func():\n    local = 1\n"
        )
        path.write_text(source)
        names = ("osp", "Y", "z", "w", "Alias", "CONST", "a", "b", "C", "func")
        members = ("C.attr", "C.method")
        expected = {"riko/alpha.py", *(f"riko/alpha.py::{n}" for n in names + members)}
        assert set(_docs.gen_source_symbols(path)) == expected

    def test_private_names_cover_every_binding_shape(self, docs_root: Path) -> None:
        path = docs_root / "riko" / "_pkg" / "_mod.py"
        path.parent.mkdir(parents=True)
        source = (
            "from . import _sib as _alias\nimport os.path\n"
            "class _C:\n    def __init__(self, _arg):\n        self._attr = _arg\n"
            "async def _f(pool):\n    _local = '_TOKEN'\n    plain = pool._read\n"
        )
        path.write_text(source)
        names = {"riko", "_pkg", "_mod", "_alias", "os", "path", "_C", "__init__"}
        names |= {"self", "_arg", "_attr", "_f", "pool", "_local", "_TOKEN", "plain"}
        names |= {"_read"}
        assert set(_docs.gen_private_names(path)) == names


class TestDocsTodos:
    """The internal-docs lint checks over the shipped user docs."""

    def test_todo_lines_are_named_by_path_and_line(
        self, monkeypatch: pytest.MonkeyPatch, docs_root: Path
    ) -> None:
        monkeypatch.setattr(_docs, "DOCS_DIR", docs_root / "docs")
        (docs_root / "docs").mkdir()
        (docs_root / "README.rst").write_text("TODO: intro\n", encoding="utf-8")
        (docs_root / "docs" / "FAQ.rst").write_text(
            "Intro.\n\nTODO: add seeding\n", encoding="utf-8"
        )
        offenders = list(_docs._gen_todo_offenders())
        assert offenders == ["README.rst:1", "docs/FAQ.rst:3"]


LABEL_STRAGGLERS = [
    pytest.param("mcp | M3 (read-only)", "mcp", ["M3"], False, [], id="not-after-name"),
    pytest.param("(`db.pushdown`, not `S3`)", "db", ["S3"], False, [], id="dotted-id"),
    pytest.param("| C4 | [cli.md](cli.md) |", "cli", ["C4"], False, [], id="column"),
    pytest.param(
        "with ms-admin\nMA1–MA3 and",
        "ms-admin",
        ["MA1", "MA3"],
        False,
        [(2, "MA1"), (2, "MA3")],
        id="wrapped-range",
    ),
    pytest.param(
        "[az.md](az.md) AZ0, AZ2/AZ9",
        "az",
        ["AZ0", "AZ2"],
        False,
        [(1, "AZ0"), (1, "AZ2")],
        id="link-list",
    ),
    pytest.param(
        "the extensibility § E3.1 boundary",
        "extensibility",
        ["E3"],
        False,
        [(1, "E3.1")],
        id="section-subsection",
    ),
    pytest.param(
        "the extensibility §3.1 boundary and E3.2",
        "extensibility",
        ["E3"],
        False,
        [],
        id="section-number",
    ),
    pytest.param(
        "extensibility E3.1 and E3.2",
        "extensibility",
        ["E3"],
        False,
        [(1, "E3.1"), (1, "E3.2")],
        id="subsection-list",
    ),
    pytest.param("cli C2.1 first", "cli", ["C3"], False, [], id="unknown-subsection"),
    pytest.param("C10 shipped", "cli", ["C1"], True, [], id="own-longer-label"),
    pytest.param(
        "Earlier notes call it C2.\n\nC2 shipped the registry.",
        "cli",
        ["C2"],
        True,
        [(3, "C2")],
        id="own-recorded-label",
    ),
]


class TestLabelStragglers:
    """The internal-docs lint over migrated plans' old slice labels."""

    @pytest.mark.parametrize(
        ("text", "plan", "labels", "own", "expected"), LABEL_STRAGGLERS
    )
    def test_stragglers(
        self,
        text: str,
        plan: str,
        labels: list[str],
        own: bool,
        expected: list[tuple[int, str]],
    ) -> None:
        assert list(gen_label_stragglers(text, plan, *labels, own=own)) == expected

    @pytest.mark.parametrize("parent", ["archive", "research"])
    def test_checkout_under_an_unscanned_folder_name_is_scanned(
        self, monkeypatch: pytest.MonkeyPatch, docs_root: Path, parent: str
    ) -> None:
        internal = docs_root / parent / "_docs"
        gameplans = internal / "gameplans"
        unscanned = internal / parent
        gameplans.mkdir(parents=True)
        unscanned.mkdir()
        (gameplans / "cli.toml").write_text("", encoding="utf-8")
        (gameplans / "cli.md").write_text(
            "Earlier notes call it C2.\n", encoding="utf-8"
        )
        tracked = frozenset(
            {gameplans / "cli.md", internal / "ROADMAP.md", unscanned / "old.md"}
        )

        for path in (internal / "ROADMAP.md", unscanned / "old.md"):
            path.write_text("Needs cli C2 first.\n", encoding="utf-8")

        monkeypatch.setattr(_docs, "INTERNAL_DOCS_DIR", internal)
        monkeypatch.setattr(_docs, "GAMEPLANS_DIR", gameplans)
        monkeypatch.setattr(_docs, "_tracked_docs", lambda: tracked)
        offenders = _docs._gen_label_straggler_offenders(PlanningError("unloaded"))
        assert list(offenders) == [f"{parent}/_docs/ROADMAP.md:1: cli C2"]


UNSCHEDULED_CASES = [
    pytest.param("**a: Old work.** Unscheduled for now.\n", [], id="deferred-lead-in"),
    pytest.param(
        "**b: New work.** Unscheduled for now.\n", ["plan.md:1: Unscheduled"], id="open"
    ),
    pytest.param(
        "Intro.\n\n* **Unsequenced** - no owner.\n",
        ["plan.md:3: Unsequenced"],
        id="bullet",
    ),
    pytest.param("Scheduled work only.\n", [], id="no-marker"),
    pytest.param("Say `unscheduled` only in a lead-in.\n", [], id="code-span"),
    pytest.param(
        "Example:\n\n```text\nstatus: unscheduled\n```\n\n~~~\nunsequenced\n~~~\n",
        [],
        id="fenced",
    ),
    pytest.param(
        "```\nx\n```\n\nStill unscheduled.\n",
        ["plan.md:5: unscheduled"],
        id="after-fence",
    ),
]


class TestUnscheduledLint:
    """The internal-docs lint over work marked unscheduled outside a deferred slice."""

    @pytest.mark.parametrize(("text", "expected"), UNSCHEDULED_CASES)
    def test_only_a_deferred_lead_in_may_say_unscheduled(
        self,
        monkeypatch: pytest.MonkeyPatch,
        docs_root: Path,
        text: str,
        expected: list[str],
    ) -> None:
        path = docs_root / "plan.md"
        path.write_text(text, encoding="utf-8")
        slices = [{"id": "a", "deferred": True}, {"id": "b"}]
        data = PlanningData.from_documents({"plan": {"slices": slices}}, {})
        monkeypatch.setattr(_docs, "_gameplan_paths", lambda: [path])
        assert list(_docs._gen_unscheduled_offenders(data)) == expected


PLAIN_BLOCK_CASES = [
    pytest.param(f"{_BLOCK}    # pipe.py\n    x = 1\n", [], id="file-comment"),
    pytest.param(
        ".. code-block:: python\n\n    x = 1\n\n.. note::\n\n   Pending. Soon.\n",
        [],
        id="pending-note-after",
    ),
    pytest.param(
        ".. note::\n\n   Pending. Soon.\n\n.. code-block:: python\n\n    x = 1\n",
        [],
        id="pending-note-before",
    ),
    pytest.param(
        ".. code-block:: python\n\n    x = 1\n\n.. note::\n\n   Use ``x``.\n",
        [1],
        id="other-note-after",
    ),
    pytest.param(
        "Intro.\n\n.. code-block:: python\n\n    x = 1\n\nOutro.\n\n"
        ".. code-block:: python\n\n    >>> x\n    1\n\n"
        ".. code-block:: python\n\n    y = 2\n",
        [3, 14],
        id="only-unmarked-blocks-with-their-lines",
    ),
]


UNRENDERED_LITERAL_CASES = [
    pytest.param(
        "Intro.\n\n*Use ``map`` lazily*\n", [(3, "Use ``map`` lazily")], id="emphasis"
    ),
    pytest.param(
        ".. code-block:: python\n\n    # filter by ``loopable``\n    x = 1\n",
        [],
        id="code-block-comment",
    ),
    pytest.param("Use ``map`` lazily.\n", [], id="plain-literal"),
    pytest.param("Use ``a``X`` here.\n", [], id="glued-literal"),
]


SKIPPED_EXAMPLE_CASES = [
    pytest.param(
        f"{_BLOCK}    >>> import anyio\n    >>> anyio.sleep\n",
        [_EXTRA_READ.format("anyio")],
        id="extra-read",
    ),
    pytest.param(
        f"{_BLOCK}    >>> from riko import run\n    >>> x = run(list)\n    >>> x\n",
        [f"{_RUN_BINDING}: >>> x = run(list)"],
        id="run-bind",
    ),
    pytest.param(
        f"{_BLOCK}{indent(_FAQ_DOC, '    ')}\n", [], id="extra-read-in-function"
    ),
]


DOC_ANCHOR_CASES = [
    pytest.param("A b\n===\n\nA b\n===\n", {"a-b", "a-b-1"}, id="repeated-title")
]


class TestRstLint:
    """The code-block marker, nested literal, skipped example, and anchor checks."""

    @pytest.mark.parametrize(("text", "expected"), PLAIN_BLOCK_CASES)
    def test_plain_python_blocks_need_a_marker(
        self, text: str, expected: list[int]
    ) -> None:
        assert list(gen_plain_block_lines(text)) == expected

    @pytest.mark.parametrize(("text", "expected"), UNRENDERED_LITERAL_CASES)
    def test_nested_literals_do_not_render(
        self, text: str, expected: list[tuple[int, str]]
    ) -> None:
        core = pytest.importorskip("docutils.core")
        doctree = core.publish_doctree(text, settings_overrides={"report_level": 5})
        assert list(gen_unrendered_literal_lines(doctree)) == expected

    @pytest.mark.parametrize(("text", "expected"), SKIPPED_EXAMPLE_CASES)
    def test_examples_break_once_async_ones_are_skipped(
        self, text: str, expected: list[str]
    ) -> None:
        assert list(gen_skipped_example_issues(text, "FAQ.rst")) == expected

    @pytest.mark.parametrize(("text", "expected"), DOC_ANCHOR_CASES)
    def test_heading_anchors_follow_github(self, text: str, expected: set[str]) -> None:
        core = pytest.importorskip("docutils.core")
        doctree = core.publish_doctree(text, settings_overrides={"report_level": 5})
        assert _get_doc_anchors(doctree) == expected


BINDING_CASES = [
    pytest.param("def f(workflow: Workflow): ...\n", [1], id="param"),
    pytest.param("def f(workflow: WorkflowLike | None): ...\n", [1], id="like-param"),
    pytest.param("def f(workflow: RawWorkflow): ...\n", [], id="raw-param"),
    pytest.param("def f(workflow: list[Workflow]): ...\n", [], id="container-param"),
    pytest.param("def f(workflow: Callable[..., Workflow]): ...\n", [], id="callable"),
    pytest.param("def f(workflow: Optional[Workflow]): ...\n", [1], id="optional"),
    pytest.param("def f() -> list[Workflow]: ...\nworkflow = f()\n", [], id="in-list"),
    pytest.param("workflow = Workflow.parse(dag)\n", [1], id="parsed-local"),
    pytest.param("workflow = pipeline.workflow\n", [1], id="attribute-local"),
    pytest.param("workflow = load(dag)\n", [], id="unknown-call"),
    pytest.param("def f() -> Workflow: ...\nworkflow = f()\n", [2], id="helper-local"),
    pytest.param("class P:\n    workflow: Workflow = field()\n", [], id="field"),
    pytest.param("evolve(self, workflow=flow)\n", [], id="keyword"),
    pytest.param(
        "class P:\n    workflow: Workflow\n"
        "    def replace(self, *, workflow: Workflow | None = None): ...\n",
        [],
        id="field-keyword",
    ),
    pytest.param(
        "class P:\n    flow: Workflow\n"
        "    def replace(self, *, workflow: Workflow | None = None): ...\n",
        [3],
        id="non-field-keyword",
    ),
    pytest.param(
        "class P:\n    workflow: Workflow\n"
        "    def replace(self, workflow: Workflow): ...\n",
        [3],
        id="positional-field-name",
    ),
    pytest.param("def from_workflow(cls, flow: Workflow): ...\n", [], id="method"),
    pytest.param(
        'def f():\n    """\n    >>> workflow = Workflow(nodes=[])\n    """\n',
        [3],
        id="doctest",
    ),
]


class TestBindingLint:
    """The ``Workflow`` binding-name lint check."""

    @pytest.mark.parametrize(("source", "expected"), BINDING_CASES)
    def test_workflow_values_bound_as_workflow_are_flagged(
        self, source: str, expected: list[int]
    ) -> None:
        assert list(gen_binding_lines(source)) == expected

    def test_check_exits_by_whether_issues_were_found(
        self, tmp_path: Path, capsys
    ) -> None:
        clean, flagged = tmp_path / "clean.py", tmp_path / "flagged.py"
        clean.write_text("flow = Workflow()\n", encoding="utf-8")
        flagged.write_text("workflow = Workflow()\n", encoding="utf-8")

        assert _lint._lint_bindings(str(clean)) == 0
        assert _lint._lint_bindings(str(flagged)) == 1
        assert "flagged.py:1" in capsys.readouterr().out

    def test_prose_doctests_are_checked_from_a_file_or_directory_root(
        self, tmp_path: Path
    ) -> None:
        guide = tmp_path / "GUIDE.rst"
        guide.write_text(
            "Parse it::\n\n    >>> workflow = Workflow.parse(dag)\n"
            "    >>> flow = Workflow.parse(dag)\n",
            encoding="utf-8",
        )
        (tmp_path / "NOTES.md").write_text("workflow = Workflow()\n", encoding="utf-8")
        found = [(issue.path.name, issue.lineno) for issue in gen_binding_issues(guide)]
        assert found == [("GUIDE.rst", 3)]
        assert [issue.path.name for issue in gen_binding_issues(tmp_path)] == [
            "GUIDE.rst"
        ]


TERM_PATTERNS = [
    pytest.param(
        'REASON = "owned by R5C: write is still a sink module"\n'
        "# see R4B.2 and P10, not R2D2 or PR9\n",
        [(1, "R5C"), (2, "R4B.2"), (2, "P10")],
        id="phase-codes",
    ),
    pytest.param(
        "# scope the run with open(), or Scopes a run\n"
        "# open it to scope one; scope a run's resources is fine\n",
        [(1, "scope the run"), (1, "Scopes a run"), (2, "open it to scope")],
        id="run-scoping",
    ),
    pytest.param(
        "# import from riko.ext.registry, not riko.ext.modules\n"
        "# riko.ext.names is gone too\n",
        [(1, "riko.ext.registry"), (2, "riko.ext.names")],
        id="removed-ext-paths",
    ),
    pytest.param(
        "# it pulls its upstream, then its upstream node runs\n"
        "# a suspended upstream; their upstream reader reads upstream\n",
        [(1, "its upstream"), (2, "a suspended upstream")],
        id="upstream-nouns",
    ),
    pytest.param(
        "# pass ExecutionMode.DESCRIBE; ExecutionModes stays\n# a Describe-Mode run\n",
        [(1, "ExecutionMode"), (2, "Describe-Mode")],
        id="retired-describe",
    ),
    pytest.param(
        "class Resolver: ...\nclass TestPipelineResolver: ...\n"
        "class InputResolver: ...\n",
        [(3, "InputResolver")],
        id="resolver-class",
    ),
    pytest.param(
        "# leaving early tears the run down\n"
        "# it enters the value and tears it down afterward\n",
        [(1, "tears the run down"), (2, "tears it down")],
        id="split-phrasal-verb",
    ),
]


RETIRED_NAMES = [
    pytest.param("Import riko.ext.registry.\n", id="removed-ext-path"),
    pytest.param("Pass ExecutionMode.\n", id="retired-describe"),
]


class TestTermLint:
    """The reserved-terms lint check."""

    def test_a_missing_reserved_terms_section_rules_on_nothing(self) -> None:
        text = "## Voice\n\nSay sync for `Other Mode`.\n"
        terms = (BannedTerm("other mode", "sync"), BannedTerm("cross-mode", "sync"))
        assert list(gen_unruled_terms(text, *terms)) == ["other mode", "cross-mode"]

    def test_python_strings_and_comments_are_checked_but_code_is_not(
        self, tmp_path: Path
    ) -> None:
        source = tmp_path / "mod.py"
        source.write_text(
            "cross_mode = 1  # a cross-mode bridge\n"
            'MESSAGE = "two Execution Contexts"\n'
            "def other_mode(): ...\n"
            'ERROR = f"{ref} in the other mode"\n',
            encoding="utf-8",
        )
        found = [(issue.lineno, issue.found) for issue in gen_term_issues(source)]
        assert found == [
            (1, "cross-mode"),
            (2, "Execution Contexts"),
            (4, "other mode"),
        ]

    @pytest.mark.parametrize(("text", "expected"), TERM_PATTERNS)
    def test_patterns_are_checked(
        self, tmp_path: Path, text: str, expected: list[tuple[int, str]]
    ) -> None:
        source = tmp_path / "mod.py"
        source.write_text(text, encoding="utf-8")
        found = [(issue.lineno, issue.found) for issue in gen_term_issues(source)]
        assert found == expected

    def test_phrases_split_across_lines_are_checked(self, tmp_path: Path) -> None:
        (tmp_path / "GUIDE.md").write_text(
            "Intro.\n\nA node with bound\nkeywords and a\nsub-pipeline.\n",
            encoding="utf-8",
        )
        (tmp_path / "mod.py").write_text(
            '"""\nSummary.\n\nRuns in the other\n    mode.\n"""\n', encoding="utf-8"
        )
        found = [(issue.path.name, issue.lineno) for issue in gen_term_issues(tmp_path)]
        assert found == [("GUIDE.md", 3), ("GUIDE.md", 5), ("mod.py", 4)]

    def test_prose_files_are_checked_except_the_migration_guide(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / "GUIDE.rst").write_text("Run a sub-pipeline.\n", encoding="utf-8")
        (tmp_path / "CHANGES.rst").write_text("Run a sub-pipeline.\n", encoding="utf-8")
        (tmp_path / "MIGRATION.rst").write_text(
            "Run a sub-pipeline.\n", encoding="utf-8"
        )
        found = [issue.path.name for issue in gen_term_issues(tmp_path)]
        assert found == ["CHANGES.rst", "GUIDE.rst"]

    @pytest.mark.parametrize("text", RETIRED_NAMES)
    def test_the_changelog_may_name_retired_names(
        self, tmp_path: Path, text: str
    ) -> None:
        for name in ("GUIDE.rst", "CHANGES.rst"):
            (tmp_path / name).write_text(text, encoding="utf-8")

        found = [issue.path.name for issue in gen_term_issues(tmp_path)]
        assert found == ["GUIDE.rst"]

    def test_internal_docs_are_held_to_phrases_but_not_phase_codes(
        self, tmp_path: Path
    ) -> None:
        source = tmp_path / "IMPLEMENTED.md"
        source.write_text("Landed in R4C.\n\nRun a sub-pipeline.\n", encoding="utf-8")
        found = [(issue.lineno, issue.found) for issue in gen_phrase_issues(source)]
        assert found == [(3, "sub-pipeline")]

    def test_lint_exits_by_whether_issues_were_found(
        self, tmp_path: Path, capsys
    ) -> None:
        clean, flagged = tmp_path / "CLEAN.rst", tmp_path / "GUIDE.rst"
        clean.write_text("Nothing to see.\n", encoding="utf-8")
        flagged.write_text("Run a sub-pipeline.\n", encoding="utf-8")

        assert _lint._lint_terms(str(clean)) == 0
        assert _lint._lint_terms(str(flagged)) == 1
        assert "GUIDE.rst" in capsys.readouterr().out


class TestLiteralLint:
    """The inline-literal quoting lint check."""

    def test_lint_exits_by_whether_issues_were_found(
        self, tmp_path: Path, capsys
    ) -> None:
        clean, flagged = tmp_path / "CLEAN.rst", tmp_path / "GUIDE.rst"
        clean.write_text("Nothing to see.\n", encoding="utf-8")
        flagged.write_text("Pass ``'list'``.\n", encoding="utf-8")

        assert _lint._lint_literals(str(clean)) == 0
        assert _lint._lint_literals(str(flagged)) == 1
        assert "GUIDE.rst" in capsys.readouterr().out

    def test_python_strings_and_comments_are_checked_but_code_is_not(
        self, tmp_path: Path
    ) -> None:
        source = tmp_path / "mod.py"
        source.write_text(
            "fmt = 'list'  # fmt may be ``'list'``\n"
            '"""field (str): Item field (default: ``"content"``)."""\n'
            "def f(x=\"``'x'``\"): ...\n",
            encoding="utf-8",
        )
        found = [(issue.lineno, issue.found) for issue in gen_literal_issues(source)]
        assert found == [
            (1, "``'list'``"),
            (2, '(default: ``"content"``'),
            (3, "``'x'``"),
        ]

    def test_plain_defaults_constant_names_and_double_quotes_pass(
        self, tmp_path: Path
    ) -> None:
        source = tmp_path / "mod.py"
        source.write_text(
            '"""\n'
            'field (str): Item field (default: "content").\n'
            "limit: Maximum calls (default: ``DEF_CONCURRENCY_LIMIT``).\n"
            'executor: One of ``"thread"`` or ``"process"``; yields ``""``.\n'
            '"""\n',
            encoding="utf-8",
        )
        assert list(gen_literal_issues(source)) == []

    def test_bare_string_defaults_are_flagged_only_for_string_signature_defaults(
        self, tmp_path: Path
    ) -> None:
        source = tmp_path / "mod.py"
        source.write_text(
            "def f(a='content', b=None, *, c='x', d=3):\n"
            '    """\n'
            "    Args:\n"
            "        a: The field (default: content).\n"
            "        b: The other field (default: content).\n"
            "    Keyword Args:\n"
            "        c: A key (default: x).\n"
            "        d: A count (default: 3).\n"
            '    """\n',
            encoding="utf-8",
        )
        found = [(issue.lineno, issue.found) for issue in gen_literal_issues(source)]
        assert found == [(4, "(default: content)"), (7, "(default: x)")]

    def test_prose_files_are_checked_including_the_changelog(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / "GUIDE.rst").write_text("Set ``'auto'``.\n", encoding="utf-8")
        (tmp_path / "CHANGES.rst").write_text("Set ``'auto'``.\n", encoding="utf-8")
        found = [issue.path.name for issue in gen_literal_issues(tmp_path)]
        assert found == ["CHANGES.rst", "GUIDE.rst"]
