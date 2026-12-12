# vim: sw=4:ts=4:expandtab

"""Internal-documentation lint helpers for the manage CLI."""

from __future__ import annotations

import ast
import re
from ast import Name
from collections import Counter
from datetime import date
from functools import cache, partial
from itertools import chain
from shutil import which
from subprocess import run
from typing import TYPE_CHECKING

from riko.base._guards import require_mapping
from riko.base._paths import (
    API_SURFACE_PATH,
    DOCS_DIR,
    GAMEPLANS_DIR,
    INTERNAL_DOCS_DIR,
    PACKAGE_DIR,
    PYPROJECT,
    ROOT_DIR,
    TESTS_DIR,
    TRACKER_PATH,
)
from riko.base._require_guards import require_str

from ._gen_api_surface import (
    API_SURFACE_BLOCK,
    API_SURFACE_MARKERS,
    generate_api_surface,
)
from ._gen_blocks import gen_block_offenders, load_pyproject, read_doc
from ._gen_planning import gen_planning_offenders
from ._gen_verbs import VERB_DOCS, VERB_PATTERNS, generate_verb_tables
from ._import_graph import FUNCTION_NODES
from ._lint_terms import BANNED_TERMS
from ._planning import PlanningData, PlanningError, load_planning

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator, Sequence
    from pathlib import Path

    from riko.types._wrappers import Func

    from ._lint_terms import BannedTerm

_STANDARD = INTERNAL_DOCS_DIR / "DOCUMENTATION_STANDARD.md"

_RESERVED_TERMS = re.compile(
    r"^## Reserved terms$(.*?)(?=^## |\Z)", re.DOTALL | re.MULTILINE
)

_ROADMAP = INTERNAL_DOCS_DIR / "ROADMAP.md"
_EXPECTED_SECTIONS = 28

_SECTION_INDEX_RULE = (
    f"section index must contain each §0-{_EXPECTED_SECTIONS - 1} once"
)

_ROOT_MARKDOWN = frozenset(
    {
        "API_SURFACE.md",
        "DOCUMENTATION_STANDARD.md",
        "IMPLEMENTED.md",
        "INTERNALS.md",
        "KEY_PATHS.md",
        "MILESTONES.md",
        "ONBOARDING.md",
        "PHASE_CHECKLISTS.md",
        "ROADMAP.md",
        "RUNTIME_CONTRACT.md",
    }
)

_LEGACY_INSPIRATION = INTERNAL_DOCS_DIR / "inspiration"
_INSPIRATION_RULE = "prior-art material belongs under research/inspiration/"

_API_SURFACE_GROUPS = frozenset(
    {"export", "compile", "bado", "modules", "root-exceptions", "other", "extension"}
)

_GIT: str | None = which("git")

_STATUS_BANNER = re.compile(
    r"^\s*>?\s*\*\*status\b\s*(?::|\*\*)", re.IGNORECASE | re.MULTILINE
)

_SECTION_ROW = re.compile(r"^\|\s*(\d+)\s*\|", re.MULTILINE)
_UNSCHEDULED = re.compile(r"(?<!`)\b(?:unscheduled|unsequenced)\b(?!`)", re.IGNORECASE)
_LEAD_IN_ID = re.compile(r"\*\*(?P<id>[A-Za-z0-9.-]+): ")
_FENCED_BLOCK = re.compile(
    r"^ {0,3}(?P<run>(?P<ch>[`~])(?P=ch){2,}).*?(?:^ {0,3}(?P=run)(?P=ch)*[ \t]*$|\Z)",
    re.MULTILINE | re.DOTALL,
)
_GAMEPLAN_LINK = re.compile(r"gameplans/([A-Za-z0-9._-]+\.md)")

_NON_AUTHORITATIVE_HEADER = re.compile(
    r"\b(retired|archived)\b|research/adr notebook|prior-art research|"
    r"not as a task list",
    re.IGNORECASE,
)

_NON_AUTHORITATIVE_TABLE_LINK = re.compile(r"\]\((?:archive|research)/")

_BLOCK_START = re.compile(r"\s*(?:[-*+]|\d+[.)]|\||(?P<heading>#{1,6}))\s")

_VERSION = re.compile(r"v?(\d+)\.(\d+)\.(\d+)")

_COMPLETION = re.compile(
    r"\b(complete|completed|delivered|shipped|landed|done)\b", re.IGNORECASE
)

_TEST_CITATION = re.compile(
    r"`((?:tests/)?(?:public|internal|functional)/test_\w+\.py)"
)

_SYMBOL_CITATION = re.compile(
    r"`(?:(?P<path>(?:tests/)?(?:public|internal|functional)/test_\w+\.py)::)?"
    r"(?:(?P<cls>Test\w+)(?:::(?P<method>test_\w+))?"
    r"|(?P<bare>test_\w+)(?=(?:\[[^\]`]*\])?`))"
    r"(?:(?:\[[^\]`]*\])?`\s+in\s+"
    r"`(?P<in_path>(?:tests/)?(?:public|internal|functional)/test_\w+\.py)`)?"
)

_HISTORY_WORDS = re.compile(
    r"\b(?:deleted|retired|removed|dropped|merged|superseded)\b", re.IGNORECASE
)

_SENTENCE = re.compile(r"\S.*?(?:[.!?](?=\s)|\Z)", re.DOTALL)

_CITING_DOCS = (ROOT_DIR / "CONTRIBUTING.rst", ROOT_DIR / "CLAUDE.md")
_PATH_CITATION = re.compile(r"`(riko/[A-Za-z0-9_./-]+\.py)`")

_SOURCE_SYMBOL_CITATION = re.compile(
    r"(?:`(?P<first>[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)?)(?=[`(\[])[^`]*`/)?"
    r"`(?P<name>[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)?)(?=[`(\[])[^`]*`"
    r" \(`(?P<path>riko/[A-Za-z0-9_./-]+\.py)`"
)

_PRIVATE_NAME = re.compile(r"`(?P<name>_[A-Za-z]\w*)(?=[`(\[])[^`]*`")
_UNSCANNED_DOCS = frozenset({"archive", "research"})
_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
_CURRENT_STATE_DOCS = (*_CITING_DOCS, ROOT_DIR / "README.rst")
_TODO = re.compile(r"^\s*TODO\b")
_EARLIER_LABEL = re.compile(r"^Earlier notes call it (?P<label>[^.]+)\.$", re.MULTILINE)
_OLD_LABEL = r"[A-Z]{1,3}-?\d+[a-z]?(?:\.\d+)?"
_OLD_LABEL_RUN = rf"{_OLD_LABEL}(?:\s*(?:,|/|–|-|and)\s*{_OLD_LABEL})*"

_TARGET = re.compile(
    r"\b(target|targeted|planned|plan|next|prerequisite|prereq|future)\b", re.IGNORECASE
)

_PRIVATE_NAME_EXEMPT = re.compile(
    rf"{_HISTORY_WORDS.pattern}|{_TARGET.pattern}", re.IGNORECASE
)


@cache
def _tracked_docs() -> frozenset[Path]:
    """Lists internal Markdown documents tracked by git, once per run."""
    if not _GIT:
        raise RuntimeError("git not found")

    result = run(
        [_GIT, "ls-files", "*.md"],
        cwd=INTERNAL_DOCS_DIR,
        capture_output=True,
        text=True,
        check=False,
    )
    return frozenset(INTERNAL_DOCS_DIR / line for line in result.stdout.splitlines())


def _scanned_docs() -> list[Path]:
    """Lists tracked internal docs outside the archive and research folders."""
    return sorted(
        path
        for path in _tracked_docs()
        if _UNSCANNED_DOCS.isdisjoint(path.relative_to(INTERNAL_DOCS_DIR).parts)
    )


def _gameplan_paths() -> list[Path]:
    """Lists authoritative Markdown gameplans tracked by git in stable order."""
    tracked = _tracked_docs()
    globbed = GAMEPLANS_DIR.glob("*.md") if GAMEPLANS_DIR.exists() else []
    return sorted(path for path in globbed if path in tracked)


def _non_authoritative_listing_offenders(roadmap: str) -> list[str]:
    """Finds archive or research links listed in ROADMAP tables."""
    return [
        line.strip()
        for line in roadmap.splitlines()
        if line.lstrip().startswith("|") and _NON_AUTHORITATIVE_TABLE_LINK.search(line)
    ]


def _section_index_offenders(roadmap: str) -> list[int]:
    """Finds section numbers the roadmap index lists other than exactly once."""
    counts = Counter(int(n) for n in _SECTION_ROW.findall(roadmap))
    expected = Counter(range(_EXPECTED_SECTIONS))
    return sorted((counts - expected) | (expected - counts))


def _unindexed_gameplan_offenders(roadmap: str) -> list[str]:
    """Finds authoritative gameplans the roadmap never links."""
    linked = set(_GAMEPLAN_LINK.findall(roadmap))
    return sorted({path.name for path in _gameplan_paths()} - linked)


def _missing_gameplan_offenders(roadmap: str) -> list[str]:
    """Finds roadmap gameplan links that name no tracked gameplan."""
    linked = set(_GAMEPLAN_LINK.findall(roadmap))
    return sorted(linked - {path.name for path in _gameplan_paths()})


_ROADMAP_CHECKS: dict[str, Callable[[str], Iterable[object]]] = {
    _SECTION_INDEX_RULE: _section_index_offenders,
    "unindexed authoritative gameplans": _unindexed_gameplan_offenders,
    "links to missing gameplans": _missing_gameplan_offenders,
    "archive/research documents cannot appear in authority tables": (
        _non_authoritative_listing_offenders
    ),
}

AS_BUILT_DOCS: tuple[Path, ...] = tuple(
    INTERNAL_DOCS_DIR / name
    for name in (
        "IMPLEMENTED.md",
        "INTERNALS.md",
        "KEY_PATHS.md",
        "MILESTONES.md",
        "PHASE_CHECKLISTS.md",
        "ROADMAP.md",
    )
)

get_posix_root = lambda path: path.relative_to(ROOT_DIR).as_posix()


def _root_doc_paths() -> list[Path]:
    """Lists root internal Markdown documents tracked by git in stable order."""
    tracked = _tracked_docs()
    return sorted(path for path in INTERNAL_DOCS_DIR.glob("*.md") if path in tracked)


def _root_markdown_offenders() -> list[str]:
    """Finds tracked root Markdown documents outside the authority allowlist."""
    paths = _root_doc_paths()
    return [path.name for path in paths if path.name not in _ROOT_MARKDOWN]


def _version_tuple(text: str) -> tuple[int, int, int]:
    """Parses the first semantic version in text."""
    if match := _VERSION.search(text):
        major, minor, patch = match.groups()
        parsed = (int(major), int(minor), int(patch))
    else:
        parsed = (0, 0, 0)

    return parsed


def _packaged_version() -> tuple[int, int, int]:
    """Reads the packaged project version from pyproject.toml."""
    data = load_pyproject(PYPROJECT) if PYPROJECT.exists() else {}
    project = require_mapping(data.get("project", {}), "project", error=ValueError)
    raw = require_str(project.get("version", "0.0.0"), "version", error=ValueError)
    return _version_tuple(raw)


def _status_banner_offenders() -> list[str]:
    """Finds gameplans that claim phase status locally."""
    paths = _gameplan_paths()
    return [path.name for path in paths if _STATUS_BANNER.search(read_doc(path))]


def _authority_namespace_offenders() -> list[str]:
    """Finds non-authoritative documents left in the active gameplan namespace."""
    offenders: list[str] = []

    for path in _gameplan_paths():
        header = "\n".join(read_doc(path).splitlines()[:8])

        if _NON_AUTHORITATIVE_HEADER.search(header):
            offenders.append(path.name)

    return offenders


def gen_paragraphs(lines: Sequence[str]) -> Iterator[tuple[int, Sequence[str]]]:
    """
    Generates each Markdown paragraph, list item, table row, and heading.

    A block ends at a blank line, a blank quoted line (``>`` alone), or before a line
    that opens a list item, table row, or heading. A heading is always a block of its
    own.

    Args:
        lines: The Markdown's lines.

    Yields:
        Each block's first line index and its lines.

    Examples:
        >>> list(gen_paragraphs(["# Title", "Intro", "1) item", "", "> A", ">", "> B"]))
        [(0, ['# Title']), (1, ['Intro']), (2, ['1) item']), (4, ['> A']), (6, ['> B'])]

    """
    start: int | None = None
    heading = False

    for index, line in enumerate(chain(lines, [""])):
        blank = not line.strip(" \t>")
        match = _BLOCK_START.match(line)

        if start is not None and (blank or heading or match):
            yield start, lines[start:index]
            start = None

        if not blank and start is None:
            start, heading = index, match is not None and match["heading"] is not None


def _gen_current_citations(
    text: str,
    citation: re.Pattern[str],
    history: re.Pattern[str] = _HISTORY_WORDS,
    note: re.Pattern[str] | None = None,
) -> Iterator[tuple[int, re.Match[str]]]:
    """
    Finds ``citation`` matches outside the sentences that record history.

    A sentence runs across wrapped lines and ends at ``.``, ``!``, or ``?``, a blank
    line; or a line opening a list item, table row, or heading. Skips any that
    ``history`` matches (default: one that says what it cites was deleted, retired,
    removed, dropped, merged, or superseded). Skips paragraphs that ``note`` matches.
    """
    paragraphs = (
        (start + 1, "\n".join(lines))
        for start, lines in gen_paragraphs(text.splitlines())
    )
    noted = (pair for pair in paragraphs if note is None or not note.search(pair[1]))

    for start, block in noted:
        for sentence in _SENTENCE.finditer(block):
            flat = sentence[0].replace("\n", " ")

            if not history.search(flat):
                for match in citation.finditer(flat):
                    offset = sentence.start() + match.start()
                    yield (start + block.count("\n", 0, offset), match)


def gen_stale_test_citations(
    text: str, known: Iterable[str]
) -> Iterator[tuple[int, str]]:
    """
    Finds the test-file citations in ``text`` that name no current test file.

    A sentence that says the file was deleted, retired, removed, dropped, merged, or
    superseded records history, so its citations are not checked.

    Args:
        text: The document text.
        known: The current test files, as ``tests/<tier>/test_<name>.py`` paths.

    Yields:
        Each stale citation's line number and the path as cited.

    Examples:
        >>> known = ("tests/public/test_pipeline.py",)
        >>> text = "See `public/test_pipeline.py` and `public/test_gone.py`."
        >>> list(gen_stale_test_citations(text, known))
        [(1, 'public/test_gone.py')]
        >>> text = "`public/test_gone.py` was deleted."
        >>> list(gen_stale_test_citations(text, known))
        []

    """
    _known = frozenset(known)

    for lineno, match in _gen_current_citations(text, _TEST_CITATION):
        cited = match[1]
        path = cited if cited.startswith("tests/") else f"tests/{cited}"

        if path not in _known:
            yield (lineno, cited)


def gen_stale_test_symbol_citations(
    text: str, known: Iterable[str]
) -> Iterator[tuple[int, str]]:
    """
    Finds test-class and test-method citations in ``text`` that name nothing current.

    A citation is ``path::Class``, ``path::Class::test``, ``path::test``,
    ``Class::test``, or a bare ``test`` name (a ``[param-id]`` suffix allowed), where
    ``path`` is a ``tests/<tier>/test_<name>.py`` file (the ``tests/`` prefix may be
    omitted). A bare name is current when a test of that name or a test file of that
    basename exists; ``path::test`` must name a test in that file.
    A citation followed by `` in `path` `` must name a symbol in that file. A citation
    whose file is missing is left to the test-file check, and a sentence that records
    history (deleted, retired, removed, dropped, merged, superseded) is not checked.

    Args:
        text: The document text.
        known: The current symbols, each as ``tests/<tier>/test_x.py::Class``,
            ``tests/<tier>/test_x.py::Class::test``, ``tests/<tier>/test_x.py::test``,
            ``Class::test``, or a bare ``test`` name or test-file basename, plus the
            current test files as plain paths.

    Yields:
        Each stale citation's line number and the citation as written.

    Examples:
        >>> path = "tests/public/test_pipeline.py"
        >>> known = (path, f"{path}::TestClose", "TestClose::test_twice", "test_twice")
        >>> text = "`public/test_pipeline.py::TestClose` and `TestClose::test_once`"
        >>> list(gen_stale_test_symbol_citations(text, known))
        [(1, 'TestClose::test_once')]
        >>> text = "`public/test_pipeline.py::TestGone` was removed."
        >>> list(gen_stale_test_symbol_citations(text, known))
        []
        >>> list(gen_stale_test_symbol_citations("`test_twice`, `test_thrice`", known))
        [(1, 'test_thrice')]

    """
    _known = frozenset(known)

    for lineno, match in _gen_current_citations(text, _SYMBOL_CITATION):
        method, bare = match["method"], match["bare"]
        cited = match["in_path"] if match["path"] is None else match["path"]
        path = None if cited is None else f"tests/{cited.removeprefix('tests/')}"
        symbol = match["cls"] if method is None else f"{match['cls']}::{method}"
        name = symbol if bare is None else bare
        key = name if path is None else f"{path}::{name}"
        checked = method is not None or path is not None or bare is not None
        present = path is None or path in _known

        if checked and present and key not in _known:
            yield (lineno, match[0].strip("`"))


@cache
def _parse_python(path: Path) -> ast.Module:
    """Parses a Python file once per run."""
    return ast.parse(read_doc(path))


def gen_test_symbols(*paths: Path) -> Iterator[str]:
    """
    Walks test files for the citable symbols ``gen_stale_test_symbol_citations`` reads.

    Args:
        paths: The test files to index.

    Yields:
        Each file's path and basename, then ``path::Class``, ``path::Class::test``,
        ``path::test``, ``Class::test``, and the bare ``test`` name for every top-level
        ``Test<Subject>`` class and its tests, and ``path::test`` and the bare name of
        every top-level test function.

    """
    for path in paths:
        rel = get_posix_root(path)
        yield rel
        yield path.stem
        tree = _parse_python(path)

        for node in tree.body:
            if isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
                yield f"{rel}::{node.name}"

                for member in node.body:
                    is_func = isinstance(member, FUNCTION_NODES)

                    if is_func and member.name.startswith("test"):
                        yield f"{rel}::{node.name}::{member.name}"
                        yield f"{rel}::{member.name}"
                        yield f"{node.name}::{member.name}"
                        yield member.name
            elif isinstance(node, FUNCTION_NODES) and node.name.startswith("test"):
                yield f"{rel}::{node.name}"
                yield node.name


def gen_stale_path_citations(
    text: str, known: Iterable[str]
) -> Iterator[tuple[int, str]]:
    """
    Finds backticked ``riko/*.py`` citations that name no current source file.

    A sentence that says the file was deleted, retired, removed, dropped, merged, or
    superseded records history, so its citations are not checked.

    Args:
        text: The document text.
        known: The current source files, as ``riko/...py`` paths.

    Yields:
        Each stale citation's line number and cited path.

    Examples:
        >>> known = ("riko/runtime/_export.py",)
        >>> text = "See `riko/runtime/_export.py` and `riko/runtime/collections.py`."
        >>> list(gen_stale_path_citations(text, known))
        [(1, 'riko/runtime/collections.py')]
        >>> list(gen_stale_path_citations("`riko/old.py` was deleted.", known))
        []

    """
    _known = frozenset(known)

    for lineno, match in _gen_current_citations(text, _PATH_CITATION):
        if match[1] not in _known:
            yield (lineno, match[1])


def gen_stale_source_symbol_citations(
    text: str, known: Iterable[str]
) -> Iterator[tuple[int, str]]:
    """
    Finds ``name`` (``riko/...py``) citations whose file no longer binds the name.

    The name is an identifier or ``Class.member``, optionally followed by a call or
    subscript (``name(...)``, ``Name[T]``). A ``first``/``name`` pair checks both, and
    a bare ``name`` after a dotted ``first`` takes its class (``C.x()``/``y()`` cites
    ``C.y``). A citation whose file is missing is left to the source-file check. A
    sentence that records history (deleted, retired, removed, dropped, merged,
    superseded) is not checked.

    Args:
        text: The document text.
        known: The current source files as ``riko/...py`` paths, plus their symbols
            as ``path::name`` and ``path::Class.member``.

    Yields:
        Each stale citation's line number and the citation as ``path::name``.

    Examples:
        >>> path = "riko/runtime/_export.py"
        >>> known = (path, f"{path}::export", f"{path}::Formats.JSON")
        >>> text = f"`export(...)` (`{path}`) and `list_formats` (`{path}`)"
        >>> list(gen_stale_source_symbol_citations(text, known))
        [(1, 'riko/runtime/_export.py::list_formats')]
        >>> text = f"`Formats.CSV`/`JSON` (`{path}`) and `gone`/`export` (`{path}`)"
        >>> for _, key in gen_stale_source_symbol_citations(text, known):
        ...     print(key)
        riko/runtime/_export.py::Formats.CSV
        riko/runtime/_export.py::gone
        >>> text = f"`Formats.CSV` (`{path}`) was removed."
        >>> list(gen_stale_source_symbol_citations(text, known))
        []

    """
    _known = frozenset(known)

    for lineno, match in _gen_current_citations(text, _SOURCE_SYMBOL_CITATION):
        path, first, name = match["path"], match["first"], match["name"]

        if first is not None and "." in first and "." not in name:
            name = f"{first.rpartition('.')[0]}.{name}"

        for cited in (first, name):
            key = f"{path}::{cited}"

            if cited is not None and path in _known and key not in _known:
                yield (lineno, key)


def _gen_bound_names(*body: ast.stmt) -> Iterator[tuple[str, ast.stmt]]:
    """Walks a scope's statements, into conditional blocks, for the names bound."""
    for node in body:
        match node:
            case ast.FunctionDef() | ast.AsyncFunctionDef() | ast.ClassDef():
                yield (node.name, node)
            case ast.Assign(targets=targets):
                _ast = chain.from_iterable(map(ast.walk, targets))
                yield from ((name.id, node) for name in _ast if isinstance(name, Name))
            case (
                ast.AnnAssign(target=Name(id=name)) | ast.TypeAlias(name=Name(id=name))
            ):
                yield (name, node)
            case ast.Import(names=aliases) | ast.ImportFrom(names=aliases):
                for alias in aliases:
                    yield (alias.asname or alias.name.partition(".")[0], node)
            case ast.If() | ast.Try() | ast.With():
                handlers = getattr(node, "handlers", ())
                nested = (*node.body, *getattr(node, "orelse", ()))
                final = (*getattr(node, "finalbody", ()),)
                handled = chain.from_iterable(handler.body for handler in handlers)
                yield from _gen_bound_names(*nested, *handled, *final)


def gen_source_symbols(*paths: Path) -> Iterator[str]:
    """
    Walks source files for the symbols ``gen_stale_source_symbol_citations`` reads.

    Args:
        paths: The source files to index.

    Yields:
        - Each file's path and ``path::name`` for every name a top-level module binds
          (imports included).
        - ``path::Class.member`` for every name a top-level class binds.

    """
    for path in paths:
        rel = get_posix_root(path)
        yield rel

        for name, node in _gen_bound_names(*_parse_python(path).body):
            yield f"{rel}::{name}"

            if isinstance(node, ast.ClassDef):
                for member, _ in _gen_bound_names(*node.body):
                    yield f"{rel}::{name}.{member}"


def gen_stale_private_names(
    text: str, known: Iterable[str]
) -> Iterator[tuple[int, str]]:
    """
    Finds backticked private names that nothing currently binds.

    A private name is an identifier starting with one ``_``, optionally followed by a
    call or subscript (``_name(…)``, ``_Name[T]``). A sentence that records history
    (deleted, retired, removed, dropped, merged, superseded) or plans ahead (target,
    planned, next, prerequisite, future) is not checked. Nor is a dated history note (a
    paragraph carrying an ISO date).

    Args:
        text: The document text.
        known: The currently bound names, as ``gen_private_names`` yields them.

    Yields:
        Each stale citation's line number and the name.

    Examples:
        >>> known = ("_read", "_docs")
        >>> text = "`_read()` lives in `_docs`; `_gone` is cited."
        >>> next(gen_stale_private_names(text, known))
        (1, '_gone')
        >>> text = "Done 2026-11-22. `_gone` was inlined.\\n\\nA planned `_new` helper."
        >>> list(gen_stale_private_names(text, known))
        []

    """
    _known = frozenset(known)
    citations = _gen_current_citations(text, _PRIVATE_NAME, _PRIVATE_NAME_EXEMPT, _DATE)

    for lineno, match in citations:
        if match["name"] not in _known:
            yield (lineno, match["name"])


def gen_private_names(*paths: Path) -> Iterator[str]:
    """
    Walks source files for the names ``gen_stale_private_names`` reads.

    Args:
        paths: The source files to index.

    Yields:
        Each file's module and package names, every name bound or read in any scope
        (definitions, names, attributes, parameters, imports), and every string literal
        that starts with ``_``.

    """
    for path in paths:
        yield from get_posix_root(path).removesuffix(".py").split("/")

        for node in ast.walk(_parse_python(path)):
            match node:
                case ast.FunctionDef() | ast.AsyncFunctionDef() | ast.ClassDef():
                    yield node.name
                case Name(id=name) | ast.Attribute(attr=name) | ast.arg(arg=name):
                    yield name
                case ast.alias(name=name, asname=asname):
                    yield from (asname or name).split(".")
                case ast.Constant(value=str(value)) if value.startswith("_"):
                    yield value


def gen_todo_lines(text: str) -> Iterator[int]:
    """
    Finds lines that start with a ``TODO`` marker.

    Args:
        text: The document text.

    Yields:
        Each marker's line number.

    Examples:
        >>> text = "Intro.\\n\\nTODO: add seeding\\nA mid-line TODO is fine"
        >>> list(gen_todo_lines(text))
        [3]

    """
    for lineno, line in enumerate(text.splitlines(), 1):
        if _TODO.match(line):
            yield lineno


def gen_label_stragglers(
    text: str, plan: str, *labels: str, own: bool = False
) -> Iterator[tuple[int, str]]:
    """
    Finds a migrated plan's old slice labels still cited in a document.

    A plan that moved to planning TOML records each old label once, in an ``Earlier
    notes call it <label>.`` line. Any other citation is a straggler: in the plan's own
    file, every whole-word use of a label; elsewhere, a label (or a list or range of
    them) directly after the plan's name, its file name, or a link to it, optionally
    behind a ``§``. Outside the plan's own file, a label's dotted subsection form
    (``E3.1`` for the old label ``E3``) is a straggler too.

    Args:
        text: The document text.
        plan: The plan's name, its gameplan file stem.
        labels: The plan's old labels.

    Keyword Args:
        own: Whether the document is the plan's own file.

    Yields:
        Each straggler's line number and label.

    Examples:
        >>> list(gen_label_stragglers("Needs cli C2 first.", "cli", "C2", "C3"))
        [(1, 'C2')]
        >>> list(gen_label_stragglers("Per extensibility §E3.1", "extensibility", "E3"))
        [(1, 'E3.1')]
        >>> list(gen_label_stragglers("Per feeds M3a and HG-2", "feeds", "M3a", "HG-2"))
        [(1, 'M3a'), (1, 'HG-2')]

    """
    known = frozenset(labels)
    alternation = "|".join(sorted(map(re.escape, known), key=len, reverse=True))
    name = re.escape(plan)

    if own:
        pattern = re.compile(rf"\b(?P<run>{alternation})\b")
    else:
        pattern = re.compile(
            rf"\b{name}(?:\.md)?(?:\]\([^)]*\))?\s+(?:§\s*)?(?P<run>{_OLD_LABEL_RUN})\b"
        )

    recorded = [range(*match.span()) for match in _EARLIER_LABEL.finditer(text)]
    matches = pattern.finditer(text) if known else ()

    for match in matches:
        start = match.start("run")

        if not any(start in span for span in recorded):
            lineno = text.count("\n", 0, start) + 1
            cited = re.findall(_OLD_LABEL, match["run"])
            stragglers = (cite for cite in cited if cite.partition(".")[0] in known)
            yield from ((lineno, label) for label in stragglers)


def gen_unruled_terms(text: str, *terms: BannedTerm) -> Iterator[str]:
    """
    Finds banned phrases the reserved-terms section gives no ruling for.

    Args:
        text: The documentation standard's Markdown text.

        terms: The banned terms each needing a ruling.

    Yields:
        Each banned phrase missing from the ``## Reserved terms`` section, which ends at
        the next level-two heading; a missing section rules on nothing.

    Example:
        >>> from riko.cli._lint_terms import BannedTerm
        >>> text = "## Reserved terms\\nNot `Fast Lane`.\\n## Voice\\nslow lane\\n"
        >>> terms = (BannedTerm("fast lane", "run"), BannedTerm("slow lane", "run"))
        >>> list(gen_unruled_terms(text, *terms))
        ['slow lane']

    """
    match = _RESERVED_TERMS.search(text)
    section = "" if match is None else match[1].lower()
    yield from (term.phrase for term in terms if term.phrase.lower() not in section)


def _gen_unruled_term_offenders() -> Iterator[str]:
    """Finds banned phrases the tracked documentation standard gives no ruling for."""
    yield from gen_unruled_terms(read_doc(_STANDARD), *BANNED_TERMS)


def _gen_todo_offenders() -> Iterator[str]:
    """Names each ``TODO`` line left in the shipped user docs."""
    docs = (ROOT_DIR / "README.rst", ROOT_DIR / "CONTRIBUTING.rst")

    for path in (*docs, *sorted(DOCS_DIR.glob("*.rst"))):
        for lineno in gen_todo_lines(read_doc(path)):
            yield f"{get_posix_root(path)}:{lineno}"


def _gen_citation_offenders(
    scan: Callable[[str, Iterable[str]], Iterator[tuple[int, str]]],
    known: Iterable[str],
    *paths: Path,
) -> Iterator[str]:
    """Formats each document's stale citations as ``path:line: cited`` offenders."""
    _known = frozenset(known)

    for path in paths:
        for lineno, cited in scan(read_doc(path), _known):
            yield f"{get_posix_root(path)}:{lineno}: {cited}"


def _gen_test_citing_doc_paths() -> Iterator[Path]:
    """Finds the tracked docs whose test-file and test-symbol citations are checked."""
    yield from chain(
        _root_doc_paths(),
        _gameplan_paths(),
        _CITING_DOCS,
        sorted(DOCS_DIR.glob("*.rst")),
    )


def _gen_stale_test_citation_offenders() -> Iterator[str]:
    """Finds tracked docs citing test files that no longer exist."""
    known = map(get_posix_root, TESTS_DIR.glob("*/test_*.py"))
    docs = _gen_test_citing_doc_paths()
    yield from _gen_citation_offenders(gen_stale_test_citations, known, *docs)


def _gen_stale_test_symbol_offenders() -> Iterator[str]:
    """Finds tracked docs citing test classes or tests that no longer exist."""
    known = gen_test_symbols(*sorted(TESTS_DIR.glob("*/test_*.py")))
    docs = _gen_test_citing_doc_paths()
    yield from _gen_citation_offenders(gen_stale_test_symbol_citations, known, *docs)


def _gen_stale_path_citation_offenders() -> Iterator[str]:
    """
    Finds current-state docs citing source files that no longer exist.

    ``MILESTONES.md`` records history, so it is not scanned.
    """
    py_paths = PACKAGE_DIR.rglob("*.py")
    known = map(get_posix_root, py_paths)
    internal = (path for path in _root_doc_paths() if path.name != "MILESTONES.md")
    docs = chain(internal, _CURRENT_STATE_DOCS)
    yield from _gen_citation_offenders(gen_stale_path_citations, known, *docs)


def _gen_stale_source_symbol_offenders() -> Iterator[str]:
    """Finds current-state docs citing names their cited source file no longer binds."""
    known = gen_source_symbols(*sorted(PACKAGE_DIR.rglob("*.py")))
    internal = (path for path in _root_doc_paths() if path.name != "MILESTONES.md")
    docs = chain(internal, _CURRENT_STATE_DOCS)
    yield from _gen_citation_offenders(gen_stale_source_symbol_citations, known, *docs)


def _gen_stale_private_name_offenders() -> Iterator[str]:
    """
    Finds tracked internal docs citing private names nothing current binds.

    The names come from ``riko/`` and ``tests/``. ``MILESTONES.md``, archived, and
    research material record history or other projects. They are not scanned.
    """
    known = gen_private_names(*PACKAGE_DIR.rglob("*.py"), *TESTS_DIR.rglob("*.py"))
    docs = [path for path in _scanned_docs() if path.name != "MILESTONES.md"]
    yield from _gen_citation_offenders(gen_stale_private_names, known, *docs)


def _gen_api_surface_offenders() -> Iterator[str]:
    """Finds API-surface blocks that drift from the contract declaration."""
    yield from gen_block_offenders(
        API_SURFACE_PATH,
        API_SURFACE_BLOCK,
        _API_SURFACE_GROUPS,
        generate_api_surface,
        "--api",
        API_SURFACE_MARKERS,
    )


def _gen_verb_table_offenders() -> Iterator[str]:
    """Finds verb tables that drift from the verb declaration."""
    for path, (fmt, blocks) in VERB_DOCS.items():
        regenerate = partial(generate_verb_tables, fmt=fmt)
        pattern = VERB_PATTERNS[fmt]
        yield from gen_block_offenders(path, pattern, blocks, regenerate, "--verbs")


def _gen_label_straggler_offenders(data: PlanningData | PlanningError) -> Iterator[str]:
    """
    Finds old slice labels of migrated plans still cited in the internal docs.

    In a plan's own file, a label that is also a planning ref (an ``M3`` label beside
    milestone M3) is not checked.
    """
    refs = frozenset() if isinstance(data, PlanningError) else data.refs
    docs = {
        toml.stem: GAMEPLANS_DIR / f"{toml.stem}.md"
        for toml in GAMEPLANS_DIR.glob("*.toml")
    }
    plans = {
        plan: frozenset(_EARLIER_LABEL.findall(read_doc(doc)))
        for plan, doc in docs.items()
        if doc.exists()
    }
    for path in _scanned_docs():
        text = read_doc(path)

        for plan, labels in plans.items():
            own = path == docs[plan]
            scanned = labels - refs if own else labels

            for lineno, label in gen_label_stragglers(text, plan, *scanned, own=own):
                yield f"{get_posix_root(path)}:{lineno}: {plan} {label}"


def _gen_unscheduled_offenders(data: PlanningData | PlanningError) -> Iterator[str]:
    """
    Finds gameplan prose that marks work unscheduled instead of deferring a slice.

    Only a deferred slice's lead-in paragraph may call its work unscheduled; any other
    planned work becomes a slice, scheduled behind its blockers or deferred. A word in a
    code span or fenced code block names the marker rather than using it.
    """
    slices = {} if isinstance(data, PlanningError) else data.slices
    deferred = frozenset(ref for ref, item in slices.items() if item.deferred)

    for path in _gameplan_paths():
        text = _FENCED_BLOCK.sub(lambda m: "\n" * m[0].count("\n"), read_doc(path))
        lines = text.splitlines()

        for start, block in gen_paragraphs(lines):
            found = _UNSCHEDULED.search(" ".join(block))
            lead_in = _LEAD_IN_ID.match(block[0])
            refs = ()

            if lead_in is not None:
                refs = (lead_in["id"], f"{path.stem}.{lead_in['id']}")

            if found is not None and deferred.isdisjoint(refs):
                yield f"{get_posix_root(path)}:{start + 1}: {found[0]}"


def _gen_planning_problems(data: PlanningData | PlanningError) -> Iterator[str]:
    """Finds planning-data problems, or the one error that stops it loading."""
    if isinstance(data, PlanningError):
        problems = [f"planning data does not load: {data}"]
    else:
        problems = [str(problem) for problem in data.gen_problems(date.today())]

    yield from problems


def _gen_planning_block_offenders(data: PlanningData | PlanningError) -> Iterator[str]:
    """Finds planning blocks that are unknown, missing, or stale."""
    yield from () if isinstance(data, PlanningError) else gen_planning_offenders(data)


def _version_claim_offenders(current: tuple[int, int, int]) -> list[str]:
    """Finds completion claims for versions newer than the packaged version."""
    return [
        line.strip()
        for path in (TRACKER_PATH, _ROADMAP)
        for line in read_doc(path).splitlines()
        if _VERSION.search(line)
        and _version_tuple(line) > current
        and _COMPLETION.search(line)
        and not _TARGET.search(line)
    ]


def _legacy_inspiration_offenders() -> list[str]:
    """Finds the retired prior-art folder when it still exists."""
    return [_LEGACY_INSPIRATION.name] if _LEGACY_INSPIRATION.exists() else []


def lint_docs() -> int:
    """Validates static internal-document consistency and authority rules."""
    _tracked_docs.cache_clear()
    _parse_python.cache_clear()
    roadmap = read_doc(_ROADMAP)

    try:
        planning: PlanningData | PlanningError = load_planning()
    except PlanningError as error:
        planning = error

    roadmap_items = _ROADMAP_CHECKS.items()
    roadmap_checks = {
        f"{_ROADMAP}: {rule}": partial(check, roadmap) for rule, check in roadmap_items
    }
    checks: dict[str, Func[Iterable[object]]] = {
        **roadmap_checks,
        f"{INTERNAL_DOCS_DIR}: root Markdown docs require explicit authority": (
            _root_markdown_offenders
        ),
        f"{_LEGACY_INSPIRATION}: {_INSPIRATION_RULE}": _legacy_inspiration_offenders,
        f"{GAMEPLANS_DIR}: archive/research material must leave gameplans/": (
            _authority_namespace_offenders
        ),
        f"{GAMEPLANS_DIR}: status banners belong only in PHASE_CHECKLISTS.md": (
            _status_banner_offenders
        ),
        f"{INTERNAL_DOCS_DIR}: completion claimed above packaged version": partial(
            _version_claim_offenders, _packaged_version()
        ),
        "API-surface blocks drift": _gen_api_surface_offenders,
        "verb tables drift": _gen_verb_table_offenders,
        "planning data problems": partial(_gen_planning_problems, planning),
        "planning blocks drift": partial(_gen_planning_block_offenders, planning),
        "work marked unscheduled outside a deferred slice": partial(
            _gen_unscheduled_offenders, planning
        ),
        "migrated plans' old slice labels still cited": partial(
            _gen_label_straggler_offenders, planning
        ),
        "cited test files no longer exist": _gen_stale_test_citation_offenders,
        "cited tests no longer exist": _gen_stale_test_symbol_offenders,
        "cited source files no longer exist": _gen_stale_path_citation_offenders,
        "cited source names no longer exist": _gen_stale_source_symbol_offenders,
        "cited private names no longer exist": _gen_stale_private_name_offenders,
        f"{_STANDARD}: banned phrases without a reserved-terms ruling": (
            _gen_unruled_term_offenders
        ),
        "user docs carry TODO lines": _gen_todo_offenders,
    }
    problems = [
        f"{label}: {'; '.join(map(str, found))}"
        for label, check in checks.items()
        if (found := list(check()))
    ]

    for problem in problems:
        print(problem)

    return 1 if problems else 0
