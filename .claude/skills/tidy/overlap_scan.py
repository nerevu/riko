"""
Lists candidate test overlaps, misfits, and move targets for an agent to verify.

Usage:
    python .claude/skills/tidy/overlap_scan.py [--files PATH ...] [--no-doctests]
        [--min-shared N] [--limit N] [--json]

The scan is static (AST only, nothing is imported or run) and prints *candidates*:
every line is a lead to read, not a verdict. Sections:

- ``helpers`` -- ``tests/_*.py`` names with zero or one importing file (fold the name
  beside its one user), functions (nested ones included) repeated in one or several
  test files with the same source once their name, docstring, and local names are
  erased (one copy belongs in ``tests/_*.py`` or at module level), module-level
  assignments repeated across files, one value bound to different names in several
  files, and a helper's body repeated inline in a test elsewhere.
  A fixture also counts each other file naming it as a test parameter or a string
  (``request.getfixturevalue``), so any string equal to its name counts as a use.
- ``shapes`` -- test methods whose bodies are identical once literals are blanked
  (one parametrized table), within a class or across files; ``(small)`` marks short
  same-shape tests in one class; a standalone test that matches a parametrized test
  of its file (make it a row).
- ``rows`` -- ``pytest.param`` rows split over several lines that would miss the line
  length by at most ``NEAR_MISS`` columns once joined: a shorter id or ``match``
  fragment, or a module alias for a repeated value, puts each on one line (prettify
  already joins every row that fits). Rows with a comment or a multi-line string are
  skipped.
- ``overlaps`` -- test pairs in different files (or a test and a collected doctest)
  that share distinctive literals: inputs and expected values seen in few places.
  Module-level tables a test names are counted as that test's literals.
- ``doctest-args`` -- a doctest call whose arguments all appear in a ``pytest.param``
  row of a test naming the same callee, with an expected value in common (short
  literals such as ``"8"`` or ``"many"`` that ``overlaps`` cannot see). A test or
  row names a callee when it calls it or reads it as an imported or module-level
  name; a parameter or local that merely shares the callee's name does not.
- ``doctest-messages`` -- a test string literal of several words and
  ``MIN_MESSAGE`` to ``MAX_MESSAGE`` characters found inside the expected output
  (traceback message included) of at most ``MAX_MESSAGE_DOCS`` doctests: a message
  pinned by both a test and the doctest beside the code that raises it. An
  f-string is one message, shown with ``{}`` placeholders: its literal parts must
  all match, in order, on one output line.
- ``doctest-raises`` -- a doctest ``Traceback`` and a ``pytest.raises`` (inline, or a
  table row carrying the exception and a fragment of at least ``MIN_STR``
  characters) for the same exception whose ``match`` fragment is found in the
  doctest's message; ``(same callee)`` marks the pairs most likely to be one case.
- ``names`` -- test methods with the same name (``async_`` dropped) in different
  files: often one rule asserted twice.
- ``cross-subject`` -- classes that lean on a name whose ``Test<Subject>`` class
  lives in another file of the same tier (a move candidate).
- ``unsupported`` -- public-tier classes that use names missing from the supported
  surface in ``riko/base/_api_surface.py`` (internal, or a deliberate exception),
  directly, through a module-level helper, or as a ``monkeypatch`` string target;
  and internal-tier classes that use only supported riko names (public-tier
  candidates; code-generator sweeps stay internal by the tier rule, so drop those).
- ``placement`` -- module-level helpers with exactly one user class that sit
  below it or with other classes in between (the rule puts them directly above;
  file-wide ``*_PENDING`` tripwire markers and every constant other than a
  ``pytest.param`` table stay at the top); helpers with several
  users that sit below the first; classes whose behavior tests follow a rejection
  table or tripwire (a sync/async twin pair, matched by class and test name once a
  ``Sync``/``Async`` word is dropped, is a rejection when either twin is one);
  classes whose subject is a riko name (a class, function,
  or constant defined under ``riko/``) that they never name; and classes whose
  subject (a leading ``Async``/``Sync`` dropped, or kept when the whole colored
  subject is itself defined) does not start with a riko name (``RikoNames``:
  leading underscores, case, and a module's underscores are ignored), the
  concept classes ``tests/__init__.py`` lists aside. A class uses whatever the
  module-level helper functions it calls use, transitively, so a helper reached
  through another helper counts that helper's classes as its users and is never
  sent below a caller;
  when a calling helper already sits directly above that class, the lead sends
  the helper directly above its caller instead.
- ``tier`` -- functional-tier classes that touch none of the end-to-end markers
  (CLI runners, examples, stored fixture workflows, a ``run_python`` process).
- ``doctest-balance`` -- docstrings with many doctest examples, and the tests whose
  tables name the function, method, or class the docstring belongs to, as
  ``doctest-args`` names a callee (move the edge cases into a table). A module
  docstring, or one on a generically named method (a name more than
  ``UBIQUITOUS`` test classes use), gets no lead.
- ``assertless`` -- tests with no assertion-shaped node (an ``assert``, a call
  whose name ends in ``raises``/``warns``/``fail``/``approx``/``deprecated_call``
  or a pytester ``match_lines``/``match_line``, or starts with
  ``assert``/``check``/``expect``, or a call to a helper of the file or class that
  asserts), tests whose every check sits inside a ``for`` loop or is an
  ``assert all(...)`` over an iterable that may be empty (an empty iterable passes;
  a non-empty literal, or a name bound to one in the test, is exempt), and asserts
  that a ``.get(...)`` is ``None`` or falsy (a wrong key passes too).
- ``processes`` -- tests that start a subprocess (``run_module``, ``run_python``,
  ``subprocess.*``, ``runpytest_subprocess``) with no reason a process is needed: no
  ``entry_point``/``cwd``/``env``/``hash_seed`` keyword and no docstring naming one
  (``python -m``, a console script or entry point, a fresh process). Run it
  in-process, or say why it needs a process so a later conversion keeps it.
- ``twins`` -- a sync/async twin pair in one file (``placement``'s pairing) whose
  same-named tests differ in their count of asserts plus ``raises``/``warns``
  calls, and tests on one side only of a class pair whose test names are at
  least ``MIRROR_SHARE`` shared. A twin that checks the same thing in fewer
  statements (one ``assert`` over a tuple) is a false positive.
- ``endless`` -- a module-level helper or fixture of a test file or
  ``tests/_*.py`` with a ``while True`` loop: bound the source, or confirm every
  user stops it. A loop that ``break``s or ``return``s is still listed.
- ``once`` -- a test named ``once`` (not the conjunction, ``once_it_...``) that
  counts nothing: no ``len``/``count``/``call_count``/``Counter`` or
  ``pulled``/``closes`` log, and no comparison to ``1``, a list, tuple, or dict
  display, or multi-line text. "Can only be set once" is a false positive.
- ``determinism`` -- a test named deterministic, reproducible, or stable that
  makes one call twice and compares results with no subprocess (``run_python``,
  ``run_module``, ``subprocess``, ``hash_seed``): hash randomization cannot vary
  within one process.
- ``drains`` -- an ``async def`` test that calls ``aclose`` or
  ``create_task_group`` with no ``fail_after``/``move_on_after`` and no
  ``timeout`` marker on the test, class, or module. The global pytest timeout
  backstops these, so a hang still ends, only slowly. A bound applied inside a
  helper or fixture is not seen.

Both doctest sections miss rows given as a bare list with ``ids=[...]`` and doctest
constants reachable only through a variable, and a ``match`` given as an
f-string.
Callees are matched by their final name only, so ``(same callee)`` also pairs
two different methods that share a name (``WorkflowResolver.register`` and
``ModuleRegistry.register``), and a call made through ``getattr`` or a stored
reference has no callee at all; read both sides before folding.

``--where NAME...`` instead prints where each test class or method (``Class``,
``test_x``, or ``Class::test_x``) lives now, as ``path::Class[::method]``.

``--files`` limits the report to entries that touch the given test files: run it
with both halves after a split or merge.

``--limit N`` caps each capped section at ``N`` leads (default 40); ``--limit 0``
lists every lead.
"""

from __future__ import annotations

import argparse
import ast
import builtins
import doctest
import json
import os
import re
import sys
import tokenize
import tomllib
from collections import Counter, defaultdict
from copy import deepcopy
from dataclasses import dataclass, field
from functools import cache
from io import StringIO
from itertools import chain, combinations, pairwise
from pathlib import Path

from typing_extensions import TypeIs

from riko.base._config import LINE_LENGTH
from riko.cli._lint_tests import BOUND_CALLS

_ACTIVE = (ast.Call, ast.Await, ast.Yield, ast.YieldFrom, ast.comprehension)
_LOOPS = (ast.For, ast.AsyncFor, ast.While)
_REASONS = r"python -m|console script|entry point|fresh process|own process|subprocess"
_CLASS_COLOR = re.compile(r"(?:Async|Sync)(?=[A-Z\d]|$)")
_TEST_COLOR = re.compile(r"_a?sync(?=_|$)")
_LEADING_COLOR = re.compile(r"^(?:Async|Sync)(?=[A-Z\d]|$)")
_CAMEL_WORD = re.compile(r"(?<!^)(?=[A-Z])")
_ONCE = re.compile(r"(?:^|_)once(?:_|$)(?!(?:it|they|the|an?)_)")
_STABLE = re.compile(r"(?:^|_)(?:deterministic|reproducible|stable)(?:_|$)")
_CONCEPT_SENTENCE = re.compile(
    r"named\s+for\s+a\s+concept(.*?)every\s+other\s+class\s+takes\s+a\s+riko\s+name",
    re.DOTALL,
)
_CONCEPT_CLASS = re.compile(r"``(Test\w+)``")
DESCRIPTION = "List candidate test overlaps, misfits, and move targets."
TIERS = ("public", "internal", "functional")
DOCTEST_ROOTS = ("riko", "examples")
DOCTEST_FILES = ("README.rst", "docs")
MIN_STR = 5
MIN_ARG = 2
MIN_INT = 10
MAX_SPREAD = 6
MIN_SHAPE_DUMP = 300
MIN_VALUE = 20
CROSS_SUBJECT_MIN = 3
UBIQUITOUS = 6
MAX_DOCTEST_EXAMPLES = 6
NEAR_MISS = 8
MIN_MESSAGE = 12
MAX_MESSAGE = 120
MAX_MESSAGE_DOCS = 3

SECTIONS = (
    "helpers",
    "shapes",
    "rows",
    "overlaps",
    "doctest-args",
    "doctest-messages",
    "doctest-raises",
    "names",
    "cross-subject",
    "unsupported",
    "placement",
    "tier",
    "doctest-balance",
    "assertless",
    "processes",
    "twins",
    "endless",
    "once",
    "determinism",
    "drains",
)

LIMITED = frozenset(
    {
        "overlaps",
        "doctest-args",
        "doctest-messages",
        "doctest-raises",
        "doctest-balance",
    }
)

KIND_OVERRIDES: dict[str, int] = {}

JOIN_SUBS = (
    (re.compile(r"\s*\n\s*"), " "),
    (re.compile(r"([(\[{]) "), r"\1"),
    (re.compile(r",? ([)\]}])"), r"\1"),
)

QUOTED = re.compile(r"'([^']{5,})'|\"([^\"]{5,})\"")
NUMBER = re.compile(r"(?<![\w.])-?\d+(?:\.\d+)?(?![\w.])")
BUILTINS = frozenset(dir(builtins))
FUNCTION_NODES = (ast.FunctionDef, ast.AsyncFunctionDef)
API_SURFACE = "riko/base/_api_surface.py"
PUBLIC_MODULES = frozenset({"riko.coercion._configs", "riko.types.modules"})

E2E_NAMES = frozenset(
    {
        "CliRunner",
        "run_command",
        "run_module",
        "run_python",
        "run_document",
        "run_workflow",
        "gen_fixture_paths",
        "EXAMPLES_DIR",
        "dispatcher",
        "workflow_resolver",
        "subprocess",
        "main",
    }
)

PATCH_CALLS = frozenset({"setattr", "delattr", "setitem"})
E2E_STR = re.compile(r"(^|[/_])(pipe_|workflows/|examples)|\.json$")

SPAWN_CALLS = frozenset(
    {"run_module", "run_python", "runpytest_subprocess", "check_output", "Popen"}
)

CHECK_SUFFIXES = (
    "raises",
    "warns",
    "fail",
    "approx",
    "deprecated_call",
    "match_lines",
    "match_line",
)
CHECK_PREFIXES = ("assert", "check", "_assert", "_check", "expect", "_expect")

PROCESS_KEYWORDS = frozenset({"entry_point", "cwd", "env", "hash_seed"})
CHECK_CALLS = frozenset({"raises", "warns"})
COUNT_NAMES = frozenset({"len", "count", "call_count", "Counter", "pulled", "closes"})
PROCESS_NAMES = frozenset({"run_python", "run_module", "subprocess", "hash_seed"})
DRAIN_CALLS = frozenset({"aclose", "create_task_group"})
MIRROR_SHARE = 0.75
PROCESS_REASON = re.compile(_REASONS, re.IGNORECASE)

WORD_STOP = frozenset(
    {"title", "content", "description", "value", "items", "utf-8", "error"}
)


@dataclass
class Unit:
    """One test method, or one docstring's doctest examples."""

    path: str
    name: str
    line: int
    literals: set[str] = field(default_factory=set)

    @property
    def where(self) -> str:
        return f"{self.path}:{self.line} {self.name}"


@dataclass
class TestFile:
    path: Path
    tier: str
    tree: ast.Module
    source: str
    tables: dict[str, set[str]] = field(default_factory=dict)

    @property
    def rel(self) -> str:
        return self.path.as_posix()


def gen_literals(node: ast.AST):
    for child in ast.walk(node):
        value = child.value if isinstance(child, ast.Constant) else None
        if isinstance(value, bytes):
            value = value.decode(errors="replace")
        if isinstance(value, str):
            text = value.strip()
            if len(text) >= MIN_STR and text.lower() not in WORD_STOP:
                yield text


def gen_names(node: ast.AST):
    for child in ast.walk(node):
        if isinstance(child, ast.Name):
            yield child.id
        elif isinstance(child, ast.Attribute):
            yield child.attr


@cache
def get_name_set(node: ast.AST) -> frozenset[str]:
    return frozenset(gen_names(node))


class _Blank(ast.NodeTransformer):
    def __init__(self, *names: str):
        self.names = frozenset(names)

    def visit_Constant(self, node: ast.Constant) -> ast.AST:
        return ast.copy_location(ast.Constant(value="_"), node)

    def visit_Name(self, node: ast.Name) -> ast.AST:
        blank = ast.Constant(value="_") if node.id in self.names else node
        return ast.copy_location(blank, node)


def get_body(func: ast.FunctionDef | ast.AsyncFunctionDef) -> list[ast.stmt]:
    body = list(func.body)
    first = body[0] if body else None
    if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
        body = body[1:]
    return body


def get_dumps(
    func: ast.FunctionDef | ast.AsyncFunctionDef, *blank_names: str
) -> list[str]:
    blank = _Blank(*blank_names)
    return [ast.dump(blank.visit(ast.parse(ast.unparse(st)))) for st in get_body(func)]


@cache
def get_shape(func: ast.FunctionDef | ast.AsyncFunctionDef, *blank_names: str) -> str:
    prefix = "async " if isinstance(func, ast.AsyncFunctionDef) else ""
    return prefix + "\n".join(get_dumps(func, *blank_names))


def load_test_files(root: Path) -> list[TestFile]:
    files = []

    for tier in TIERS:
        for path in sorted((root / "tests" / tier).glob("test_*.py")):
            source = path.read_text()
            rel = path.relative_to(root)
            files.append(TestFile(rel, tier, ast.parse(source), source))

    for file in files:
        for stmt in file.tree.body:
            targets = []
            if isinstance(stmt, ast.Assign):
                targets = [t.id for t in stmt.targets if isinstance(t, ast.Name)]
            elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                targets = [stmt.target.id]
            for target in targets:
                file.tables[target] = set(gen_literals(stmt))

    return files


def gen_classes(file: TestFile):
    for stmt in file.tree.body:
        if isinstance(stmt, ast.ClassDef) and stmt.name.startswith("Test"):
            yield stmt


def gen_tests(cls: ast.ClassDef):
    for stmt in cls.body:
        is_func = isinstance(stmt, FUNCTION_NODES)
        if is_func and stmt.name.startswith("test"):
            yield stmt


def build_units(files: list[TestFile]) -> list[Unit]:
    units = []

    for file in files:
        for cls in gen_classes(file):
            for func in gen_tests(cls):
                literals = set(gen_literals(func))
                for name in gen_names(func):
                    literals |= file.tables.get(name, set())
                name = f"{cls.name}.{func.name}"
                units.append(Unit(file.rel, name, func.lineno, literals))

    return units


def gen_doctest_sources(root: Path):
    for top in DOCTEST_ROOTS:
        yield from sorted((root / top).rglob("*.py"))
    for top in DOCTEST_FILES:
        path = root / top
        yield from ([path] if path.is_file() else sorted(path.rglob("*.rst")))


def get_leaf(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        leaf = node.id
    elif isinstance(node, ast.Attribute):
        leaf = node.attr
    else:
        leaf = None
    return leaf


def gen_constants(*nodes: ast.AST):
    for child in chain.from_iterable(map(ast.walk, nodes)):
        is_value = isinstance(child, ast.Constant) and not isinstance(child.value, bool)
        if is_value:
            yield repr(child.value)


def get_number(text: str) -> str:
    return repr(float(text) if "." in text else int(text))


def get_outputs(want: str) -> set[str]:
    try:
        tree = ast.parse(want.strip(), mode="eval")
    except SyntaxError:
        quoted = {repr(t) for found in QUOTED.findall(want) for t in found if t}
        outputs = quoted | {get_number(text) for text in NUMBER.findall(want)}
    else:
        outputs = set(gen_constants(tree))
    return outputs


@dataclass
class Example:
    """One doctest example: its parsed source, expected output, and exception line."""

    path: str
    name: str
    line: int
    source: str
    tree: ast.Module | None
    want: str
    exc_msg: str | None

    @property
    def where(self) -> str:
        return f"{self.path}:{self.line} doctest {self.name}"

    @property
    def callees(self) -> set[str]:
        nodes = [] if self.tree is None else ast.walk(self.tree)
        calls = (get_leaf(node.func) for node in nodes if isinstance(node, ast.Call))
        return {name for name in calls if name is not None} - BUILTINS

    @property
    def outputs(self) -> set[str]:
        return get_outputs(self.want)

    @property
    def exception(self) -> str:
        head = (self.exc_msg or "").partition(":")[0].strip()
        return head.rsplit(".", 1)[-1]

    @property
    def message(self) -> str:
        return (self.exc_msg or "").partition(":")[2].strip()


def gen_docstring_groups(root: Path, parser: doctest.DocTestParser):
    for path in gen_doctest_sources(root):
        rel = path.relative_to(root).as_posix()
        text = path.read_text()

        if path.suffix == ".rst":
            yield rel, rel, 1, parser.get_examples(text)
            continue

        try:
            tree = ast.parse(text)
        except SyntaxError:
            continue

        for node in ast.walk(tree):
            is_doc = isinstance(node, (ast.Module, ast.ClassDef, *FUNCTION_NODES))
            doc = ast.get_docstring(node, clean=False) if is_doc else None
            if doc and ">>>" in doc:
                line = getattr(node, "lineno", 1)
                name = getattr(node, "name", "<module>")
                yield rel, name, line, parser.get_examples(doc)


def build_examples(root: Path) -> list[Example]:
    parser = doctest.DocTestParser()
    examples = []

    for rel, name, line, found in gen_docstring_groups(root, parser):
        for example in found:
            try:
                tree = ast.parse(example.source)
            except SyntaxError:
                tree = None
            examples.append(
                Example(
                    rel, name, line, example.source, tree, example.want, example.exc_msg
                )
            )

    return examples


def build_doctest_units(examples: list[Example]) -> list[Unit]:
    groups = defaultdict(set)

    for example in examples:
        literals = groups[example.path, example.name, example.line]
        if example.tree is not None:
            literals |= set(gen_literals(example.tree))
        literals |= {
            text
            for found in QUOTED.findall(example.want)
            for text in found
            if text and text.lower() not in WORD_STOP
        }

    return [
        Unit(path, f"doctest {name}", line, literals)
        for (path, name, line), literals in groups.items()
        if literals
    ]


def gen_overlaps(units: list[Unit], doc_units: list[Unit], min_shared: int):
    spread = Counter(chain.from_iterable(unit.literals for unit in units + doc_units))
    keep = {lit for lit, count in spread.items() if count <= MAX_SPREAD}
    trimmed = [(unit, unit.literals & keep) for unit in units]
    trimmed_docs = [(unit, unit.literals & keep) for unit in doc_units]
    by_literal = defaultdict(list)

    for index, (_, lits) in enumerate(trimmed + trimmed_docs):
        for lit in lits:
            by_literal[lit].append(index)

    pool = trimmed + trimmed_docs
    pairs = Counter()

    pair_groups = (
        combinations(sorted(set(indexes)), 2) for indexes in by_literal.values()
    )

    for a, b in chain.from_iterable(pair_groups):
        left, right = pool[a][0], pool[b][0]
        both_docs = left.name.startswith("doctest") and right.name.startswith("doctest")
        if left.path != right.path and not both_docs:
            pairs[a, b] += 1

    for (a, b), count in pairs.most_common():
        if count >= min_shared:
            left, right = pool[a][0], pool[b][0]
            shared = sorted(pool[a][1] & pool[b][1], key=len, reverse=True)
            lits = ", ".join(repr(lit[:40]) for lit in shared[:4])
            text = (
                f"{count} shared: {left.where}\n      <-> {right.where}\n      {lits}"
            )
            yield text, [left.path, right.path]


@dataclass
class Row:
    """One ``pytest.param`` row and the test that consumes it."""

    path: str
    line: int
    test: str
    names: set[str]
    constants: set[str]


@dataclass
class Raise:
    """One ``pytest.raises`` call, or a table row carrying an exception and message."""

    path: str
    line: int
    test: str
    names: set[str]
    exceptions: set[str]
    matches: tuple[str, ...]


def is_param(node: ast.AST) -> TypeIs[ast.Call]:
    return isinstance(node, ast.Call) and get_leaf(node.func) == "param"


def get_defined(stmt: ast.stmt) -> list[str]:
    if isinstance(stmt, (*FUNCTION_NODES, ast.ClassDef)):
        names = [stmt.name]
    elif isinstance(stmt, ast.Assign):
        names = [t.id for t in stmt.targets if isinstance(t, ast.Name)]
    elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
        names = [stmt.target.id]
    else:
        names = []
    return names


def build_param_tables(file: TestFile) -> dict[str, list[ast.Call]]:
    tables = {}

    for stmt in file.tree.body:
        if isinstance(stmt, ast.Assign | ast.AnnAssign) and stmt.value is not None:
            params = [node for node in ast.walk(stmt.value) if is_param(node)]
            for name in get_defined(stmt):
                tables[name] = params

    return tables


def gen_param_rows(
    func: ast.FunctionDef | ast.AsyncFunctionDef, tables: dict[str, list[ast.Call]]
):
    for node in chain.from_iterable(map(ast.walk, func.decorator_list)):
        if is_param(node):
            yield node
        elif isinstance(node, ast.Name):
            yield from tables.get(node.id, [])


def get_joined(segment: str) -> str | None:
    """Gets a call joined onto one line; ``None`` for a comment or long string."""
    tokens = list(tokenize.generate_tokens(StringIO(segment).readline))
    unsafe = any(
        token.type == tokenize.COMMENT
        or (token.type == tokenize.STRING and token.start[0] != token.end[0])
        for token in tokens
    )
    joined = segment

    for pattern, repl in JOIN_SUBS:
        joined = pattern.sub(repl, joined)

    return None if unsafe else joined


def gen_joinable_rows(files: list[TestFile]):
    for file in files:
        lines = file.source.splitlines()
        for node in ast.walk(file.tree):
            if not is_param(node) or node.end_lineno == node.lineno:
                continue
            segment = ast.get_source_segment(file.source, node) or ""
            joined = get_joined(segment)
            tail = lines[node.end_lineno - 1][node.end_col_offset :]
            comma = 1 if tail.startswith(",") else 0
            width = None if joined is None else node.col_offset + len(joined) + comma
            over = None if width is None else width - LINE_LENGTH
            if over is not None and 0 <= over <= NEAR_MISS:
                ids = [k.value for k in node.keywords if k.arg == "id"]
                label = ast.unparse(ids[0]) if ids else "row"
                lead = f"{label} would be {width} columns on one line ({over} over)"
                yield f"{file.rel}:{node.lineno} {lead}", [file.rel]


def get_exceptions(node: ast.AST) -> set[str]:
    elts = node.elts if isinstance(node, ast.Tuple) else [node]
    return {leaf for leaf in map(get_leaf, elts) if leaf is not None}


def gen_strings(*nodes: ast.AST):
    for node in nodes:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            yield node.value
        elif isinstance(node, ast.Call):
            yield from gen_strings(*node.args)


def get_matches(call: ast.Call) -> tuple[str, ...]:
    values = (keyword.value for keyword in call.keywords if keyword.arg == "match")
    return tuple(gen_strings(*values))


def get_row_raise(row: ast.Call) -> tuple[set[str], tuple[str, ...]]:
    leaves = (get_leaf(arg) for arg in row.args)
    exceptions = {
        leaf for leaf in leaves if leaf and leaf.endswith(("Error", "Exception"))
    }
    fragments = (
        text for text in gen_strings(*row.args) if len(text.strip()) >= MIN_STR
    )
    return exceptions, tuple(fragments)


def get_file_names(tree: ast.Module) -> frozenset[str]:
    """Gets the names a file imports or defines at module level."""
    imported = {
        (alias.asname or alias.name).split(".")[0]
        for stmt in tree.body
        if isinstance(stmt, ast.Import | ast.ImportFrom)
        for alias in stmt.names
    }
    return frozenset(imported.union(*map(get_defined, tree.body)))


def get_used_names(node: ast.AST, file_names: frozenset[str], *bound: str) -> set[str]:
    """
    Gets the names a node uses: those it calls, and the file-level names it reads.

    A parameter or local (``bound``) that merely shares a callee's name is not a use.
    """
    called = {name for name in gen_called(node) if name}
    read = {n.id for n in ast.walk(node) if isinstance(n, ast.Name)} & file_names
    return (called | read) - set(bound)


def build_rows(files: list[TestFile]) -> tuple[list[Row], list[Raise]]:
    rows, raises = [], []

    for file in files:
        tables = build_param_tables(file)
        file_names = get_file_names(file.tree)
        for cls in gen_classes(file):
            for func in gen_tests(cls):
                test = f"{cls.name}.{func.name}"
                names = get_used_names(func, file_names, *get_bound(func))
                for row in gen_param_rows(func, tables):
                    row_names = names | get_used_names(row, file_names)
                    constants = set(gen_constants(*row.args))
                    if constants:
                        rows.append(
                            Row(file.rel, row.lineno, test, row_names, constants)
                        )
                    exceptions, matches = get_row_raise(row)
                    if exceptions and "raises" in names:
                        raises.append(
                            Raise(
                                file.rel,
                                row.lineno,
                                test,
                                row_names,
                                exceptions,
                                matches,
                            )
                        )
                for node in ast.walk(func):
                    is_raises = isinstance(node, ast.Call) and node.args
                    if is_raises and get_leaf(node.func) == "raises":
                        exceptions = get_exceptions(node.args[0])
                        raises.append(
                            Raise(
                                file.rel,
                                node.lineno,
                                test,
                                names,
                                exceptions,
                                get_matches(node),
                            )
                        )

    return rows, raises


def get_name_spread(files: list[TestFile]) -> Counter[str]:
    spread = Counter()

    for cls in chain.from_iterable(map(gen_classes, files)):
        spread.update(get_name_set(cls))

    return spread


@cache
def is_distinctive(literal: str) -> bool:
    try:
        value = ast.literal_eval(literal)
    except (ValueError, SyntaxError):
        value = None
    if value is None or isinstance(value, bool):
        distinctive = False
    elif isinstance(value, int | float):
        distinctive = abs(value) >= MIN_INT
    elif isinstance(value, str | bytes):
        distinctive = len(value) >= MIN_ARG
    else:
        distinctive = True
    return distinctive


def get_head(text: str, width: int) -> str:
    lines = text.strip().splitlines()
    return lines[0][:width] if lines else ""


def gen_call_inputs(example: Example):
    nodes = [] if example.tree is None else ast.walk(example.tree)

    for node in nodes:
        callee = get_leaf(node.func) if isinstance(node, ast.Call) else None
        if callee is not None and callee not in BUILTINS:
            arguments = (*node.args, *(keyword.value for keyword in node.keywords))
            yield callee, set(gen_constants(*arguments))


def gen_doctest_args(examples: list[Example], rows: list[Row], spread: Counter[str]):
    leads = {}

    for example in examples:
        outputs = example.outputs
        calls = [
            (callee, inputs, {lit for lit in inputs if is_distinctive(lit)})
            for callee, inputs in gen_call_inputs(example)
            if inputs and spread[callee] <= UBIQUITOUS
        ]
        for row in rows:
            shared_out = row.constants & outputs
            for callee, inputs, shared_in in calls:
                fits = callee in row.names and inputs <= row.constants
                if fits and shared_in and shared_out:
                    key = example.where, row.path, row.test
                    lead = leads.setdefault(key, (example, row, [], set(), set()))
                    if row.line not in lead[2]:
                        lead[2].append(row.line)
                    lead[3].update(shared_in)
                    lead[4].update(shared_out)

    for example, row, lines, shared_in, shared_out in leads.values():
        source, want = get_head(example.source, 60), get_head(example.want, 30)
        at = ",".join(map(str, lines))
        ins, outs = ", ".join(sorted(shared_in)), ", ".join(sorted(shared_out))
        text = (
            f"{example.where}: {source} -> {want}\n"
            f"      <-> {row.path}:{at} {row.test}\n"
            f"      in {ins}; out {outs}"
        )
        yield text, [example.path, row.path]


def has_match(fragment: str, message: str) -> bool:
    try:
        found = re.search(fragment, message) is not None
    except re.error:
        found = fragment in message
    return found


def get_message_parts(node: ast.AST) -> list[ast.expr]:
    if isinstance(node, ast.JoinedStr):
        parts = list(node.values)
    elif isinstance(node, ast.Constant) and isinstance(node.value, str):
        parts = [node]
    else:
        parts = []
    return parts


def gen_messages(node: ast.AST):
    """
    Generates a node's message strings as ``(shown, pattern)`` pairs.

    An f-string is one message: its literal parts, in order, joined by a wildcard
    that stays on one line; ``shown`` marks each placeholder ``{}``.
    """
    nested = {
        id(part)
        for child in ast.walk(node)
        if isinstance(child, ast.JoinedStr)
        for part in ast.walk(child)
        if part is not child
    }

    for child in ast.walk(node):
        parts = [] if id(child) in nested else get_message_parts(child)
        texts = [p.value for p in parts if isinstance(p, ast.Constant)]
        text = "".join(texts)
        fits = MIN_MESSAGE <= len(text) <= MAX_MESSAGE
        if fits and "\n" not in text and " " in text.strip():
            shown = "".join(
                p.value if isinstance(p, ast.Constant) else "{}" for p in parts
            )
            yield shown, ".*?".join(map(re.escape, texts))


def gen_doctest_messages(files: list[TestFile], examples: list[Example]):
    groups = defaultdict(list)

    for example in examples:
        groups[example.path, example.name, example.line].append(example.want)

    blocks = [(key, "\n".join(texts)) for key, texts in groups.items()]

    for file in files:
        for cls in gen_classes(file):
            for func in gen_tests(cls):
                for message, pattern in sorted(set(gen_messages(func))):
                    found = [key for key, text in blocks if re.search(pattern, text)]
                    test = f"{file.rel}:{func.lineno} {cls.name}::{func.name}"

                    for path, name, line in found[: len(found) <= MAX_MESSAGE_DOCS]:
                        doc = f"{path}:{line} doctest {name}"
                        yield f"{test} {message!r} -> {doc}", [file.rel, path]


def gen_doctest_raises(examples: list[Example], raises: list[Raise]):
    seen = set()

    for example in examples:
        if example.exc_msg is None:
            continue
        exception, message, callees = (
            example.exception,
            example.message,
            example.callees,
        )
        for raised in raises:
            key = example.where, raised.path, raised.test
            fragment = next((f for f in raised.matches if has_match(f, message)), None)
            hit = exception in raised.exceptions and fragment is not None
            if hit and key not in seen:
                seen.add(key)
                tag = " (same callee)" if callees & raised.names else ""
                text = (
                    f"{example.where}: {exception}: {get_head(message, 60)}\n"
                    f"      <-> {raised.path}:{raised.line} {raised.test}"
                    f" match={fragment!r}{tag}"
                )
                yield text, [example.path, raised.path]


def gen_doctest_balance(examples: list[Example], rows: list[Row], spread: Counter[str]):
    groups = defaultdict(list)

    for example in examples:
        if not example.path.endswith(".rst"):
            groups[example.path, example.name, example.line].append(example)

    for group in groups.values():
        owner = group[0].name.rsplit(".", 1)[-1]
        if len(group) >= MAX_DOCTEST_EXAMPLES and spread[owner] <= UBIQUITOUS:
            found = [row for row in rows if owner in row.names]
            tests = sorted({f"{row.path}::{row.test}" for row in found})
            if not tests:
                continue
            where = group[0].where
            paths = [group[0].path, *sorted({row.path for row in found})]
            yield f"{where}: {len(group)} examples; tables: {', '.join(tests)}", paths


def get_param_names(func: ast.FunctionDef | ast.AsyncFunctionDef) -> frozenset[str]:
    names = set()

    for decorator in func.decorator_list:
        is_table = isinstance(decorator, ast.Call) and decorator.args
        if is_table and get_leaf(decorator.func) == "parametrize":
            for node in ast.walk(decorator.args[0]):
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    names |= {name.strip() for name in node.value.split(",")}

    return frozenset(names)


def gen_row_candidates(file: TestFile):
    tests = [(cls, func) for cls in gen_classes(file) for func in gen_tests(cls)]
    tables = {}

    for cls, func in tests:
        names = get_param_names(func)
        if names:
            where = f"{file.rel}:{func.lineno} {cls.name}.{func.name}"
            tables.setdefault(get_shape(func, *names), where)

    for cls, func in tests:
        table = None if get_param_names(func) else tables.get(get_shape(func))
        if table is not None:
            where = f"{file.rel}:{func.lineno} {cls.name}.{func.name}"
            yield f"{where} matches table test {table}: make it a row"


def gen_shapes(files: list[TestFile]):
    by_shape = defaultdict(list)
    small = defaultdict(list)

    for file in files:
        for cls in gen_classes(file):
            for func in gen_tests(cls):
                shape = get_shape(func)
                where = f"{file.rel}:{func.lineno} {cls.name}.{func.name}"
                if len(shape) >= MIN_SHAPE_DUMP:
                    by_shape[shape].append((file.rel, where))
                else:
                    small[file.rel, cls.name, shape].append(where)

    for group in (group for group in by_shape.values() if len(group) > 1):
        text = "\n      ".join(where for _, where in group)
        yield text, sorted({path for path, _ in group})

    for (path, _, _), group in small.items():
        if len(group) > 1:
            yield "(small) " + "\n      ".join(group), [path]

    for file in files:
        yield from ((text, [file.rel]) for text in gen_row_candidates(file))


def gen_same_names(units: list[Unit]):
    by_name = defaultdict(list)

    for unit in units:
        method = unit.name.split(".", 1)[1].removeprefix("test_")
        by_name[method.removeprefix("async_")].append(unit)

    for method, group in sorted(by_name.items()):
        paths = sorted({unit.path for unit in group})
        if len(paths) > 1:
            yield f"{method}\n      " + "\n      ".join(u.where for u in group), paths


def _import_module(node: ast.ImportFrom) -> str:
    return "." * node.level + (node.module or "")


def gen_helper_bodies(root: Path, files: list[TestFile]):
    helpers = sorted(root.glob("tests/_*.py"))
    trees = [
        (p.relative_to(root).as_posix(), ast.parse(p.read_text())) for p in helpers
    ]

    for rel, tree in [*trees, *((file.rel, file.tree) for file in files)]:
        for stmt in tree.body:
            if isinstance(stmt, FUNCTION_NODES):
                params = {arg.arg for arg in stmt.args.args + stmt.args.kwonlyargs}
                dumps = get_dumps(stmt, *params)
                if len(dumps) >= 2:
                    yield f"{rel}:{stmt.lineno} {stmt.name}", rel, dumps


def gen_inlined_helpers(root: Path, files: list[TestFile]):
    by_head = defaultdict(list)

    for helper, rel, dumps in gen_helper_bodies(root, files):
        by_head[dumps[0]].append((helper, rel, dumps))

    for file in files:
        for cls in gen_classes(file):
            for func in gen_tests(cls):
                body = get_dumps(func)
                for start, dump in enumerate(body):
                    for helper, rel, dumps in by_head.get(dump, []):
                        inlined = body[start : start + len(dumps)] == dumps
                        if inlined and rel != file.rel:
                            where = f"{file.rel}:{func.lineno} {cls.name}.{func.name}"
                            text = f"{helper} body inlined in {where}"
                            yield text, [rel, file.rel]


def is_fixture(stmt: ast.stmt) -> bool:
    """Whether a statement defines a fixture by decorator or ``pytest.fixture(...)``."""
    if isinstance(stmt, FUNCTION_NODES):
        nodes = stmt.decorator_list
    elif isinstance(stmt, ast.Assign):
        nodes = [stmt.value]
    else:
        nodes = []

    return any(
        get_leaf(node.func if isinstance(node, ast.Call) else node) == "fixture"
        for node in nodes
    )


def gen_requested(tree: ast.AST):
    """Generates the names a file may request as fixtures: parameters and strings."""
    for node in ast.walk(tree):
        if isinstance(node, FUNCTION_NODES):
            yield from (arg.arg for arg in node.args.args + node.args.kwonlyargs)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            yield node.value


class _Rename(ast.NodeTransformer):
    def __init__(self, names: dict[str, str]):
        self.names = names

    def visit_Name(self, node: ast.Name) -> ast.AST:
        node.id = self.names.get(node.id, node.id)
        return node

    def visit_arg(self, node: ast.arg) -> ast.AST:
        node.arg = self.names.get(node.arg, node.arg)
        return self.generic_visit(node)

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> ast.AST:
        node.name = None if node.name is None else self.names.get(node.name, node.name)
        return self.generic_visit(node)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> ast.AST:
        node.name = self.names.get(node.name, node.name)
        return self.generic_visit(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> ast.AST:
        node.name = self.names.get(node.name, node.name)
        return self.generic_visit(node)

    def visit_ClassDef(self, node: ast.ClassDef) -> ast.AST:
        node.name = self.names.get(node.name, node.name)
        return self.generic_visit(node)


def get_binding(node: ast.AST) -> str | None:
    """Gets the local name a node binds, if any."""
    match node:
        case ast.arg(arg=name):
            binding = name
        case ast.Name(id=name, ctx=ast.Store() | ast.Del()):
            binding = name
        case ast.ExceptHandler(name=str() as name):
            binding = name
        case ast.FunctionDef(name=name) | ast.AsyncFunctionDef(name=name):
            binding = name
        case ast.ClassDef(name=name):
            binding = name
        case _:
            binding = None
    return binding


def get_bound(func: ast.FunctionDef | ast.AsyncFunctionDef) -> dict[str, str]:
    """Gets each local name of a function mapped to a placeholder in binding order."""
    declared = {
        name
        for node in ast.walk(func)
        if isinstance(node, ast.Global | ast.Nonlocal)
        for name in node.names
    }
    nodes = [node for node in ast.walk(func) if hasattr(node, "lineno")]
    ordered = sorted(nodes, key=lambda node: (node.lineno, node.col_offset))
    names = (get_binding(node) for node in ordered if node is not func)
    bound = dict.fromkeys(n for n in names if n is not None and n not in declared)
    return {name: f"_{index}" for index, name in enumerate(bound)}


def get_def_key(func: ast.FunctionDef | ast.AsyncFunctionDef) -> str | None:
    """
    Gets a function's source with its name, docstring, and local names erased.

    Parameters and every name bound inside the function become ``_0``, ``_1``, ...
    in binding order; free names (globals, attributes, callees, keyword arguments)
    and decorators stay. Returns ``None`` for a ``test_*`` function (the ``shapes``
    check owns those) and for a trivial body: one with no call, ``await``,
    ``yield``, loop, or comprehension (``pass``, ``...``, ``return x``).
    """
    body = get_body(func)
    active = (*_ACTIVE, *_LOOPS)
    trivial = not any(isinstance(n, active) for st in body for n in ast.walk(st))

    if func.name.startswith("test_") or trivial:
        key = None
    else:
        clone = deepcopy(func)
        _Rename(get_bound(clone)).visit(clone)
        clone.name = "_"
        clone.body = get_body(clone)
        key = ast.unparse(clone)

    return key


def get_short_methods(tree: ast.Module) -> set[ast.AST]:
    """Gets the methods of a tree whose body, docstring aside, is one statement."""
    return {
        stmt
        for cls in ast.walk(tree)
        if isinstance(cls, ast.ClassDef)
        for stmt in cls.body
        if isinstance(stmt, FUNCTION_NODES) and len(get_body(stmt)) == 1
    }


def gen_duplicate_defs(trees: list[tuple[str, ast.Module]]):
    """
    Generates functions whose sources match once names are erased (``get_def_key``).

    Nested definitions (a test-local closure) count, and two copies in one file are a
    group too. A group whose every copy is a one-statement method (defined directly in
    a class body, any name: a fake's ``close``/``aclose`` or ``utcoffset``/``dst``) is
    skipped as protocol boilerplate; one module-level function or closure among the
    copies keeps the group.
    """
    by_key = defaultdict(list)

    for rel, tree in trees:
        short = get_short_methods(tree)
        for node in ast.walk(tree):
            if isinstance(node, FUNCTION_NODES):
                key = get_def_key(node)
                where = f"{rel}:{node.lineno} {node.name}"
                if key is not None:
                    by_key[key].append((rel, where, node in short))

    for found in by_key.values():
        paths = sorted({path for path, _, _ in found})
        names = " / ".join(dict.fromkeys(w.rsplit(" ", 1)[1] for _, w, _ in found))
        where = "\n      ".join(w for _, w, _ in found)
        if len(paths) > 1:
            head = f"identical in {len(paths)} files"
        else:
            head = f"repeated {len(found)} times in {paths[0]}"
        if len(found) > 1 and not all(boilerplate for *_, boilerplate in found):
            yield f"{head}: def {names}\n      {where}", paths


def gen_duplicate_issues(files: list[TestFile], *helpers: tuple[str, ast.Module]):
    """
    Generates definitions and values repeated across test files.

    Functions in the ``helpers`` modules (``tests/_*.py``) join the function check,
    so a test-local copy of a shared helper is a group too.
    """
    by_source = defaultdict(list)
    by_value = defaultdict(list)

    for file in files:
        for stmt in file.tree.body:
            if isinstance(stmt, ast.Assign | ast.AnnAssign):
                value = "" if stmt.value is None else ast.unparse(stmt.value)
                where = f"{file.rel}:{stmt.lineno}"
                by_source[ast.unparse(stmt)].append(where)
                if len(value) >= MIN_VALUE:
                    by_value[value].extend((name, where) for name in get_defined(stmt))

    yield from gen_duplicate_defs(
        [*helpers, *((file.rel, file.tree) for file in files)]
    )

    for text, where in by_source.items():
        paths = {w.split(":", 1)[0] for w in where}
        if len(paths) > 1:
            head = text.splitlines()[0][:70]
            yield (
                f"identical in {len(paths)} files: {head}\n      "
                + "\n      ".join(where),
                sorted(paths),
            )

    for found in by_value.values():
        paths = {w.split(":", 1)[0] for _, w in found}
        if len(paths) > 1 and len({name for name, _ in found}) > 1:
            names = ", ".join(f"{name} ({w})" for name, w in found)
            yield f"identical value under different names: {names}", sorted(paths)


def gen_helper_issues(root: Path, files: list[TestFile]):  # noqa: C901
    users = defaultdict(set)
    requests = defaultdict(set)
    trees = []

    for path in [*root.glob("tests/**/*.py"), *root.glob("conftest.py")]:
        tree = ast.parse(path.read_text())
        rel = path.relative_to(root).as_posix()
        for name in set(gen_requested(tree)):
            requests[name].add(rel)
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                module = _import_module(node).rsplit(".", 1)[-1] or "tests"
                module = "__init__" if module == "tests" else module
                for alias in node.names:
                    users[module, alias.name].add(rel)

    for helper in sorted(root.glob("tests/_*.py")):
        tree = ast.parse(helper.read_text())
        rel = helper.relative_to(root).as_posix()
        trees.append((rel, tree))
        inside = Counter(
            node.id
            for node in ast.walk(tree)
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)
        )
        for stmt in tree.body:
            names = []
            if isinstance(stmt, (*FUNCTION_NODES, ast.ClassDef)):
                names = [stmt.name]
            elif isinstance(stmt, ast.Assign):
                names = [t.id for t in stmt.targets if isinstance(t, ast.Name)]
            for name in (n for n in names if not n.startswith(("_", "pytest_"))):
                found = users.get((helper.stem, name), set())
                if is_fixture(stmt):
                    found = found | (requests[name] - {rel})
                internal = inside[name] > 0
                if not internal and len(found) <= 1:
                    who = ", ".join(sorted(found)) or "no test file"
                    yield f"{rel}:{stmt.lineno} {name}: used by {who}", [rel, *found]

    yield from gen_duplicate_issues(files, *trees)
    yield from gen_inlined_helpers(root, files)


def _camel(name: str) -> str:
    return "".join(part[:1].upper() + part[1:] for part in name.strip("_").split("_"))


def gen_cross_subject(files: list[TestFile]):
    owner = {
        (file.tier, cls.name.removeprefix("Test").removeprefix("Async")): file.rel
        for file in files
        for cls in gen_classes(file)
    }
    spread = defaultdict(Counter)

    for file in files:
        for cls in gen_classes(file):
            spread[file.tier].update(get_name_set(cls))

    for file in files:
        riko_names = set()
        imports = (s for s in ast.walk(file.tree) if isinstance(s, ast.ImportFrom))
        for stmt in (s for s in imports if (s.module or "").startswith("riko")):
            riko_names |= {alias.asname or alias.name for alias in stmt.names}

        for cls in gen_classes(file):
            own = cls.name.removeprefix("Test").removeprefix("Async")
            counts = Counter(name for name in gen_names(cls) if name in riko_names)
            for name, count in counts.most_common():
                other = owner.get((file.tier, _camel(name)))
                common = spread[file.tier][name] > UBIQUITOUS
                elsewhere = other is not None and other != file.rel
                lean = count >= CROSS_SUBJECT_MIN and not common
                if elsewhere and lean and _camel(name) != own:
                    where = f"{file.rel}:{cls.lineno} {cls.name}"
                    lead = f"uses {name} x{count}; Test{_camel(name)} lives in {other}"
                    yield f"{where} {lead}", [file.rel, other]


def load_supported(root: Path) -> frozenset[str]:
    tree = ast.parse((root / API_SURFACE).read_text())
    names = set()

    for stmt in tree.body:
        if isinstance(stmt, ast.Assign):
            targets = [t.id for t in stmt.targets if isinstance(t, ast.Name)]
            if targets and not any(t.startswith("PRIVATE") for t in targets):
                names |= {
                    node.value
                    for node in ast.walk(stmt)
                    if isinstance(node, ast.Constant) and isinstance(node.value, str)
                }

    return frozenset(names)


def _is_public_module(module: str) -> bool:
    parts = module.split(".")
    is_pipe = parts[:2] == ["riko", "modules"] and len(parts) == 3
    return module in PUBLIC_MODULES or (is_pipe and not parts[2].startswith("_"))


def gen_riko_imports(file: TestFile):
    for stmt in ast.walk(file.tree):
        module = (stmt.module or "") if isinstance(stmt, ast.ImportFrom) else ""
        if module.startswith("riko"):
            for alias in stmt.names:
                yield module, alias.asname or alias.name, alias.name


def get_helper_uses(file: TestFile, private: dict[str, str]) -> dict[str, set[str]]:
    uses = {}

    for stmt in file.tree.body:
        if isinstance(stmt, (*FUNCTION_NODES, ast.Assign, ast.AnnAssign)):
            found = set(gen_names(stmt)) & set(private)
            for name in get_defined(stmt) if found else []:
                uses[name] = found

    return uses


def is_private_target(target: str, *supported: str) -> bool:
    parts = target.split(".")
    hidden = any(part.startswith("_") for part in parts)
    return parts[0] == "riko" and (hidden or parts[-1] not in supported)


def gen_patch_targets(cls: ast.ClassDef, *supported: str):
    for node in ast.walk(cls):
        is_patch = isinstance(node, ast.Call) and get_leaf(node.func) in PATCH_CALLS
        for arg in node.args if is_patch else []:
            is_text = isinstance(arg, ast.Constant) and isinstance(arg.value, str)
            if is_text and is_private_target(arg.value, *supported):
                yield arg.value


def gen_unsupported(files: list[TestFile], *names: str):
    supported = frozenset(names)

    for file in files:
        imports = list(gen_riko_imports(file))
        private = {
            bound: name
            for module, bound, name in imports
            if not _is_public_module(module) and name not in supported
        }
        helpers = get_helper_uses(file, private)
        for cls in gen_classes(file):
            names = list(gen_names(cls))
            used = Counter(name for name in names if name in private)
            via = Counter(name for name in names if name in helpers)
            patched = list(gen_patch_targets(cls, *supported))
            where = f"{file.rel}:{cls.lineno} {cls.name}"
            if file.tier == "public":
                found = [f"{n} x{c}" for n, c in used.most_common()]
                for helper, count in via.most_common():
                    found += [
                        f"{n} via {helper} x{count}" for n in sorted(helpers[helper])
                    ]
                found += [f"monkeypatch {target}" for target in patched]
                if found:
                    yield f"{where}: {', '.join(found)}", [file.rel]
            elif file.tier == "internal":
                riko = {bound for _, bound, _ in imports} & set(names)
                if riko and not (used or via or patched):
                    lead = "uses only supported names (public-tier candidate)"
                    yield f"{where}: {lead}", [file.rel]


def get_helper_reach(file: TestFile) -> dict[str, frozenset[str]]:
    direct = {
        stmt.name: get_name_set(stmt)
        for stmt in file.tree.body
        if isinstance(stmt, FUNCTION_NODES)
    }
    reach = {}

    for name in direct:
        seen, todo = set(), [name]
        while todo:
            current = todo.pop()
            if current not in seen:
                seen.add(current)
                todo += [n for n in direct[current] if n in direct]
        reach[name] = frozenset().union(*(direct[n] for n in seen))

    return reach


def get_reached(node: ast.AST, reach: dict[str, frozenset[str]]) -> frozenset[str]:
    names = get_name_set(node)
    return names.union(*(reach[name] for name in names & set(reach)))


def resolve_twin_anchor(
    classes: list[ast.ClassDef], user: ast.ClassDef
) -> ast.ClassDef:
    """Resolves the sync twin just above an async user class, else the user itself."""
    index = classes.index(user)
    twin = user.name.replace("TestAsync", "Test", 1)
    previous = classes[index - 1] if index else None

    if previous is not None and previous.name == twin:
        user = previous

    return user


def get_misplaced(file: TestFile) -> list[tuple[str, str, int, str]]:
    classes = list(gen_classes(file))
    reach = get_helper_reach(file)
    class_names = [get_reached(c, reach) for c in classes]
    helper_lines = {
        stmt.name: stmt.lineno
        for stmt in file.tree.body
        if isinstance(stmt, FUNCTION_NODES)
    }
    module_uses = set().union(
        *(
            set(gen_names(stmt)) - set(get_defined(stmt))
            for stmt in file.tree.body
            if not isinstance(stmt, (ast.ClassDef, *FUNCTION_NODES))
        )
    )

    misplaced = []
    defined_at = {
        name: stmt.lineno for stmt in file.tree.body for name in get_defined(stmt)
    }

    for stmt in file.tree.body:
        is_test = isinstance(stmt, ast.ClassDef) and stmt.name.startswith("Test")
        for name in [] if is_test else get_defined(stmt):
            users = [c for c, n in zip(classes, class_names, strict=True) if name in n]
            is_value = isinstance(stmt, (ast.Assign, ast.AnnAssign))
            is_table = is_value and any(is_param(n) for n in ast.walk(stmt))
            is_constant = is_value and not is_table
            pending = name.endswith("_PENDING")
            skip = not users or pending or name in module_uses or is_constant
            if skip:
                continue
            if len(users) > 1:
                first = users[0]
                is_def = isinstance(stmt, (*FUNCTION_NODES, ast.ClassDef))
                if is_def and first.lineno < stmt.lineno:
                    lead = (
                        f"below its first user {first.name}; "
                        "several users put it at the top"
                    )
                    misplaced.append((name, "", stmt.lineno, lead))
                continue
            user = resolve_twin_anchor(classes, users[0])
            needs = set(gen_names(stmt)) - set(get_defined(stmt))
            later = [n for n in needs if defined_at.get(n, 0) > user.lineno]
            if later and not isinstance(stmt, FUNCTION_NODES):
                continue
            between = [c.name for c in classes if stmt.lineno < c.lineno < user.lineno]
            callers = sorted(
                (line, caller)
                for caller, line in helper_lines.items()
                if caller != name
                and name in reach[caller]
                and line < user.lineno
                and not any(line < c.lineno < user.lineno for c in classes)
            )
            if user.lineno < stmt.lineno:
                lead = f"below its one user {user.name}"
            elif between:
                lead = f"not directly above its one user {user.name}"
            else:
                continue
            target, lead = (
                (callers[0][1], f"not directly above its caller {callers[0][1]}")
                if callers
                else (user.name, lead)
            )
            misplaced.append((name, target, stmt.lineno, lead))

    return misplaced


def get_kind(stmt: ast.stmt, markers: set[str]) -> int:
    is_func = isinstance(stmt, FUNCTION_NODES)
    kind = 0

    if is_func and stmt.name in KIND_OVERRIDES:
        kind = KIND_OVERRIDES[stmt.name]
    elif is_func and stmt.name.startswith("test"):
        kind = 1
        for deco in stmt.decorator_list:
            text = ast.unparse(deco)
            strict = "xfail" in text and "strict=True" in text
            if strict or text.split("(")[0] in markers:
                kind = 3
        if kind == 1 and is_rejection(stmt):
            kind = 2

    return kind


def _is_raises(node: ast.AST) -> bool:
    func = node.func if isinstance(node, ast.Call) else None
    return isinstance(func, ast.Attribute) and func.attr == "raises"


def _is_check(node: ast.AST, errors: set[str]) -> bool:
    func = node.func if isinstance(node, ast.Call) else None
    leaf = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
    names = {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}
    is_assert = isinstance(node, ast.Assert) or leaf.startswith("assert")
    return is_assert and not names & errors


def is_rejection(func: ast.AST) -> bool:
    """
    Whether a test only checks that a call raises.

    A rejection holds a ``pytest.raises`` (block or call) and asserts nothing
    outside it, except about the error it binds (``as exc``) or a value assigned
    from it (``message = str(exc.value)``); a test that also
    asserts before, after, or around the raise is a behavior test.
    """
    blocks = [
        node
        for node in ast.walk(func)
        if isinstance(node, (ast.With, ast.AsyncWith))
        and any(_is_raises(item.context_expr) for item in node.items)
    ]
    calls = [n for n in ast.walk(func) if _is_raises(n)]
    inside = set(map(id, chain.from_iterable(map(ast.walk, blocks))))
    inside |= set(map(id, chain.from_iterable(map(ast.walk, calls))))
    errors = {
        item.optional_vars.id
        for block in blocks
        for item in block.items
        if isinstance(item.optional_vars, ast.Name)
    }
    outside = [n for n in ast.walk(func) if id(n) not in inside]
    assigns = [n for n in outside if isinstance(n, ast.Assign)]
    size = -1

    while size != len(errors):
        size = len(errors)

        for assign in assigns:
            if {
                n.id for n in ast.walk(assign.value) if isinstance(n, ast.Name)
            } & errors:
                errors |= {
                    n.id
                    for t in assign.targets
                    for n in ast.walk(t)
                    if isinstance(n, ast.Name)
                }

    return bool(calls) and not any(_is_check(n, errors) for n in outside)


def get_xfail_markers(tree: ast.Module) -> set[str]:
    return {
        target.id
        for st in tree.body
        if isinstance(st, ast.Assign)
        and "xfail" in ast.unparse(st.value)
        and "strict=True" in ast.unparse(st.value)
        for target in st.targets
        if isinstance(target, ast.Name)
    }


def get_twin_key(cls: str, test: str) -> tuple[str, str]:
    """Gets a test's twin key: its names with a ``Sync``/``Async`` word dropped."""
    return _CLASS_COLOR.sub("", cls), _TEST_COLOR.sub("", test)


def get_kinds(tree: ast.Module) -> dict[tuple[str, str], int]:
    """
    Gets the kind of each method of a file's classes, keyed by class and method name.

    A behavior test whose sync/async twin (``get_twin_key``) is a rejection is a
    rejection too; a ``KIND_OVERRIDES`` name keeps its override.
    """
    markers = get_xfail_markers(tree)
    kinds = {
        (cls.name, stmt.name): get_kind(stmt, markers)
        for cls in tree.body
        if isinstance(cls, ast.ClassDef)
        for stmt in cls.body
        if isinstance(stmt, FUNCTION_NODES)
    }
    twins = defaultdict(list)

    for key in kinds:
        twins[get_twin_key(*key)].append(key)

    rejected = {
        key
        for group in twins.values()
        if any(kinds[twin] == 2 for twin in group)
        for key in group
        if key[1] not in KIND_OVERRIDES
    }
    return {
        key: 2 if key in rejected and kind == 1 else kind for key, kind in kinds.items()
    }


def gen_order_issues(file: TestFile):
    kinds_by_test = get_kinds(file.tree)

    for cls in gen_classes(file):
        kinds = [kinds_by_test[cls.name, func.name] for func in gen_tests(cls)]
        if any(a > b for a, b in pairwise(kinds)):
            lead = (
                "behavior after a rejection table or tripwire; run move_tests.py --sort"
            )
            yield f"{file.rel}:{cls.lineno} {cls.name}: {lead}"


def _snake(name: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()


def get_words(name: str) -> frozenset[str]:
    return frozenset(w.removesuffix("s") for w in name.strip("_").split("_") if w)


@dataclass(frozen=True)
class RikoNames:
    """
    The names ``riko/`` defines, as a test class subject may start with them.

    A name is a class, function, type alias, or assigned name (a leading underscore
    dropped and case folded); a module or package basename (its words, plurals
    folded, or the basename with its underscores removed); a Click command or
    console script; or a class name followed by one of its methods or fields.
    """

    defined: frozenset[str]
    folded: frozenset[str]
    modules: frozenset[frozenset[str]]
    joined: frozenset[str]
    commands: frozenset[str]
    members: dict[str, frozenset[str]]

    def is_defined(self, camel: str) -> bool:
        snake = _snake(camel)
        return bool(
            {camel, snake} & self.defined or {camel.lower(), snake} & self.folded
        )

    def is_name(self, camel: str) -> bool:
        snake = _snake(camel)
        splits = ((camel[:i], camel[i:]) for i in range(1, len(camel)))
        return (
            self.is_defined(camel)
            or get_words(snake) in self.modules
            or snake.replace("_", "") in self.joined
            or snake.removesuffix("_command") in self.commands
            or any(
                tail[0].isupper() and _snake(tail) in self.members.get(head, ())
                for head, tail in splits
            )
        )

    def starts_with_name(self, subject: str, color: str = "") -> bool:
        parts = _CAMEL_WORD.split(subject)
        heads = ("".join(parts[:i]) for i in range(1, len(parts) + 1))
        colored = bool(color) and self.is_defined(color + subject)
        return colored or any(self.is_name(head) for head in heads)


def load_riko_names(root: Path) -> RikoNames:
    defined, commands, members = set(), set(), defaultdict(set)
    package = root / DOCTEST_ROOTS[0]
    paths = sorted(package.rglob("*.py"))

    for node in chain.from_iterable(
        ast.walk(ast.parse(path.read_text())) for path in paths
    ):
        if isinstance(node, (ast.ClassDef, *FUNCTION_NODES)):
            defined.add(node.name)
        elif isinstance(node, ast.TypeAlias) and isinstance(node.name, ast.Name):
            defined.add(node.name.id)
        elif isinstance(node, ast.Assign):
            defined |= {t.id for t in node.targets if isinstance(t, ast.Name)}
        if isinstance(node, ast.ClassDef):
            members[node.name] |= {
                stmt.name if isinstance(stmt, FUNCTION_NODES) else stmt.target.id
                for stmt in node.body
                if isinstance(stmt, FUNCTION_NODES)
                or (
                    isinstance(stmt, ast.AnnAssign)
                    and isinstance(stmt.target, ast.Name)
                )
            }
        elif isinstance(node, ast.Call) and get_leaf(node.func) in {"command", "group"}:
            commands |= {
                keyword.value.value
                for keyword in node.keywords
                if keyword.arg == "name"
                and isinstance(keyword.value, ast.Constant)
                and isinstance(keyword.value.value, str)
            }

    pyproject = root / "pyproject.toml"
    project = tomllib.loads(pyproject.read_text()) if pyproject.exists() else {}
    commands |= set(project.get("project", {}).get("scripts", {}))
    modules = {get_words(path.stem) for path in paths if path.stem != "__init__"}
    modules |= {get_words(path.name) for path in package.rglob("*") if path.is_dir()}
    joined = {
        path.stem.strip("_").replace("_", "")
        for path in paths
        if path.stem != "__init__"
    }
    return RikoNames(
        frozenset(defined),
        frozenset(name.lstrip("_").lower() for name in defined),
        frozenset(modules),
        frozenset(joined),
        frozenset(command.replace("-", "_") for command in commands),
        {name: frozenset(found) for name, found in members.items()},
    )


def load_concept_classes(root: Path) -> frozenset[str]:
    """
    Loads the test classes ``tests/__init__.py`` names for a concept.

    Reads the docstring sentence that lists them; a missing file or sentence gives
    an empty set.
    """
    path = root / "tests" / "__init__.py"
    text = ast.get_docstring(ast.parse(path.read_text())) if path.exists() else None
    found = _CONCEPT_SENTENCE.search(text or "")
    return frozenset(_CONCEPT_CLASS.findall(found[1]) if found else ())


def gen_unnamed_subjects(file: TestFile, *names: str):
    defined = frozenset(names)
    table_names = {
        name: set(gen_names(stmt))
        for stmt in file.tree.body
        if isinstance(stmt, ast.Assign | ast.AnnAssign)
        for name in get_defined(stmt)
    }

    reach = get_helper_reach(file)

    for cls in gen_classes(file):
        subject = cls.name.removeprefix("Test").removeprefix("Async")
        if subject not in defined and _snake(subject) not in defined:
            continue
        names = set(get_reached(cls, reach))
        for name in names & set(table_names):
            names |= table_names[name] | file.tables[name]
        names |= {
            node.value if isinstance(node, ast.Constant) else node.name
            for node in ast.walk(cls)
            if isinstance(node, FUNCTION_NODES)
            or (isinstance(node, ast.Constant) and isinstance(node.value, str))
        }
        words = _snake(subject).split("_")
        text = " ".join(names).lower()
        if not all(word in text for word in words):
            yield f"{file.rel}:{cls.lineno} {cls.name}: never names {subject}"


def gen_foreign_subjects(file: TestFile, names: RikoNames, concepts: frozenset[str]):
    for cls in gen_classes(file):
        subject = cls.name.removeprefix("Test")
        base = _LEADING_COLOR.sub("", subject)
        color = subject.removesuffix(base)
        known = names.starts_with_name(base, color)
        if not known and cls.name not in concepts:
            yield f"{file.rel}:{cls.lineno} {cls.name}: {base} is not a riko name"


def gen_placement(files: list[TestFile], names: RikoNames, concepts: frozenset[str]):
    for file in files:
        for name, _, lineno, lead in get_misplaced(file):
            yield f"{file.rel}:{lineno} {name}: {lead}", [file.rel]
        for text in gen_order_issues(file):
            yield text, [file.rel]
        for text in gen_unnamed_subjects(file, *names.defined):
            yield text, [file.rel]
        for text in gen_foreign_subjects(file, names, concepts):
            yield text, [file.rel]


def gen_tier_issues(files: list[TestFile]):
    for file in files:
        if file.tier != "functional":
            continue
        for cls in gen_classes(file):
            names = get_name_set(cls)
            strings = {
                node.value
                for node in ast.walk(cls)
                if isinstance(node, ast.Constant) and isinstance(node.value, str)
            }
            for name in names & set(file.tables):
                strings |= file.tables[name]
            e2e = names & E2E_NAMES or any(E2E_STR.search(s) for s in strings)
            if not e2e:
                message = "no CLI, example, or fixture-workflow marker"
                yield f"{file.rel}:{cls.lineno} {cls.name}: {message}", [file.rel]


def gen_called(node: ast.AST):
    for child in ast.walk(node):
        if isinstance(child, ast.Call):
            func = child.func

            if isinstance(func, ast.Attribute):
                called = func.attr
            else:
                called = getattr(func, "id", "")

            yield called


def is_check_name(name: str, helpers: set[str]) -> bool:
    return (
        name.endswith(CHECK_SUFFIXES)
        or name.startswith(CHECK_PREFIXES)
        or name in helpers
    )


def gen_checks(node: ast.AST, helpers: set[str]):
    for child in ast.walk(node):
        name = get_leaf(child.func) if isinstance(child, ast.Call) else None

        if isinstance(child, ast.Assert) or is_check_name(name or "", helpers):
            yield child


def has_check(node: ast.AST, helpers: set[str]) -> bool:
    return next(gen_checks(node, helpers), None) is not None


def get_all_iterable(node: ast.AST) -> ast.expr | None:
    match node:
        case ast.Assert(test=ast.Call(func=ast.Name(id="all"), args=[arg])):
            match arg:
                case (
                    ast.GeneratorExp(generators=[first, *_])
                    | ast.ListComp(generators=[first, *_])
                ):
                    iterable = first.iter
                case ast.Call(func=ast.Name(id="map"), args=[_, mapped, *_]):
                    iterable = mapped
                case _:
                    iterable = arg
        case _:
            iterable = None

    return iterable


def get_sized(func: ast.AST) -> set[str]:
    return {
        target.id
        for node in ast.walk(func)
        if isinstance(node, ast.Assign)
        and isinstance(node.value, (ast.List, ast.Tuple, ast.Set))
        and node.value.elts
        for target in node.targets
        if isinstance(target, ast.Name)
    }


def is_unsized_all(node: ast.AST, sized: set[str]) -> bool:
    iterable = get_all_iterable(node)

    if isinstance(iterable, (ast.List, ast.Tuple, ast.Set)):
        unsized = not iterable.elts
    elif isinstance(iterable, ast.Name):
        unsized = iterable.id not in sized
    else:
        unsized = iterable is not None

    return unsized


def is_vacuous(func: ast.AST, helpers: set[str]) -> bool:
    loops = [
        node for node in ast.walk(func) if isinstance(node, (ast.For, ast.AsyncFor))
    ]
    looped = set(map(id, chain.from_iterable(map(ast.walk, loops))))
    sized = get_sized(func)
    return all(
        id(check) in looped or is_unsized_all(check, sized)
        for check in gen_checks(func, helpers)
    )


def is_get_call(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "get"
    )


def is_absent_get(node: ast.Assert) -> bool:
    match node.test:
        case ast.UnaryOp(op=ast.Not(), operand=operand):
            absent = is_get_call(operand)
        case ast.Compare(
            left=left, ops=[ast.Is() | ast.Eq()], comparators=[ast.Constant(None)]
        ):
            absent = is_get_call(left)
        case _:
            absent = False

    return absent


def get_vacuity(func: ast.AST, helpers: set[str]) -> str | None:
    if not has_check(func, helpers):
        reason = "no assertion"
    elif is_vacuous(func, helpers):
        reason = "asserts only inside a for loop or all(...)"
    else:
        reason = None

    return reason


def gen_assertless(files: list[TestFile]):
    for file in files:
        module = {
            node.name
            for node in file.tree.body
            if isinstance(node, FUNCTION_NODES) and has_check(node, set())
        }

        for cls in gen_classes(file):
            methods = [node for node in cls.body if isinstance(node, FUNCTION_NODES)]
            helpers = module | {
                node.name
                for node in methods
                if not node.name.startswith("test") and has_check(node, module)
            }

            for func in gen_tests(cls):
                where = f"{cls.name}::{func.name}"

                if (reason := get_vacuity(func, helpers)) is not None:
                    yield f"{file.rel}:{func.lineno} {where}: {reason}", [file.rel]

                for node in ast.walk(func):
                    if isinstance(node, ast.Assert) and is_absent_get(node):
                        message = (
                            "asserts a .get() is None or falsy (a wrong key passes too)"
                        )
                        yield f"{file.rel}:{node.lineno} {where}: {message}", [file.rel]


def is_spawn(node: ast.AST) -> TypeIs[ast.Call]:
    if isinstance(node, ast.Call):
        func = node.func
        is_run = (
            isinstance(func, ast.Attribute)
            and func.attr == "run"
            and isinstance(func.value, ast.Name)
            and func.value.id == "subprocess"
        )
        spawns = is_run or get_leaf(func) in SPAWN_CALLS
    else:
        spawns = False

    return spawns


def gen_process_issues(files: list[TestFile]):
    for file in files:
        for cls in gen_classes(file):
            for func in gen_tests(cls):
                calls = [node for node in ast.walk(func) if is_spawn(node)]
                keywords = {
                    kw.arg
                    for kw in chain.from_iterable(call.keywords for call in calls)
                }
                reason = PROCESS_REASON.search(ast.get_docstring(func) or "")
                if calls and not (keywords & PROCESS_KEYWORDS or reason):
                    lead = "starts a process with no stated reason (in-process?)"
                    text = f"{file.rel}:{func.lineno} {cls.name}::{func.name}: {lead}"
                    yield text, [file.rel]


def get_check_count(func: ast.AST) -> int:
    return sum(
        isinstance(node, ast.Assert)
        or (isinstance(node, ast.Call) and get_leaf(node.func) in CHECK_CALLS)
        for node in ast.walk(func)
    )


def gen_twin_tests(file: TestFile):
    """Generates each test with its twin key (``get_twin_key``)."""
    for cls in gen_classes(file):
        for func in gen_tests(cls):
            yield get_twin_key(cls.name, func.name), cls, func


def gen_twin_issues(files: list[TestFile]):
    for file in files:
        groups = defaultdict(list)

        for key, cls, func in gen_twin_tests(file):
            groups[key].append((cls, func))

        sides = defaultdict(lambda: defaultdict(set))

        for (subject, method), group in groups.items():
            for cls, _ in group:
                sides[subject][cls.name].add(method)

        mirrored = {
            subject
            for subject, found in sides.items()
            if len(found) > 1
            and len(set.intersection(*found.values()))
            >= MIRROR_SHARE * len(set.union(*found.values()))
        }

        for (subject, method), group in groups.items():
            for (cls, func), (other, twin) in combinations(group, 2):
                counts = get_check_count(func), get_check_count(twin)
                if counts[0] != counts[1]:
                    lead = (
                        f"{counts[0]} checks vs {counts[1]} in "
                        f"{other.name}::{twin.name}"
                    )
                    text = f"{file.rel}:{func.lineno} {cls.name}::{func.name}: {lead}"
                    yield text, [file.rel]
            missing = [
                name for name, found in sides[subject].items() if method not in found
            ]
            for cls, func in group if missing and subject in mirrored else []:
                lead = f"no twin in {', '.join(missing)}"
                text = f"{file.rel}:{func.lineno} {cls.name}::{func.name}: {lead}"
                yield text, [file.rel]


def is_endless(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.While)
        and isinstance(node.test, ast.Constant)
        and node.test.value is True
    )


def gen_endless_issues(root: Path, files: list[TestFile]):
    helpers = [
        (path.relative_to(root).as_posix(), ast.parse(path.read_text()))
        for path in sorted(root.glob("tests/_*.py"))
    ]

    for rel, tree in [*helpers, *((file.rel, file.tree) for file in files)]:
        for stmt in tree.body:
            is_func = isinstance(stmt, FUNCTION_NODES)
            if is_func and any(is_endless(node) for node in ast.walk(stmt)):
                lead = "loops forever; bound the source or confirm every user stops it"
                yield f"{rel}:{stmt.lineno} {stmt.name}: {lead}", [rel]


def is_count_literal(node: ast.AST) -> bool:
    """Whether a compared value pins a count: ``1``, a display, or multi-line text."""
    value = node.value if isinstance(node, ast.Constant) else None
    is_one = type(value) is int and value == 1
    is_lines = isinstance(value, str | bytes) and len(value.splitlines()) > 1
    return isinstance(node, ast.List | ast.Tuple | ast.Dict) or is_one or is_lines


def is_counted(func: ast.AST) -> bool:
    """Whether a test counts something: a count name, or a compared count literal."""
    compares = (node for node in ast.walk(func) if isinstance(node, ast.Compare))
    counted = any(
        is_count_literal(side)
        for node in compares
        for side in (node.left, *node.comparators)
    )
    return counted or bool(set(gen_names(func)) & COUNT_NAMES)


def gen_once_issues(files: list[TestFile]):
    for file in files:
        for cls in gen_classes(file):
            for func in gen_tests(cls):
                if _ONCE.search(func.name) and not is_counted(func):
                    lead = "says once but never counts"
                    text = f"{file.rel}:{func.lineno} {cls.name}::{func.name}: {lead}"
                    yield text, [file.rel]


def is_repeated_run(func: ast.AST) -> bool:
    """Whether a test makes one call twice or compares two computed results."""
    calls = Counter(
        ast.unparse(node) for node in ast.walk(func) if isinstance(node, ast.Call)
    )
    computed = (ast.Name, ast.Call, ast.Attribute, ast.Subscript)
    compared = any(
        isinstance(node.left, computed)
        and isinstance(node.comparators[0], computed)
        and isinstance(node.ops[0], ast.Eq)
        for node in ast.walk(func)
        if isinstance(node, ast.Compare)
    )
    return compared and any(count > 1 for count in calls.values())


def gen_determinism_issues(files: list[TestFile]):
    for file in files:
        for cls in gen_classes(file):
            for func in gen_tests(cls):
                names = set(gen_names(func)) | {
                    keyword.arg
                    for node in ast.walk(func)
                    if isinstance(node, ast.Call)
                    for keyword in node.keywords
                }
                spawns = names & PROCESS_NAMES
                if _STABLE.search(func.name) and is_repeated_run(func) and not spawns:
                    lead = (
                        "compares two runs in one process; hash randomization "
                        "cannot vary there"
                    )
                    text = f"{file.rel}:{func.lineno} {cls.name}::{func.name}: {lead}"
                    yield text, [file.rel]


def has_timeout_marker(*nodes: ast.AST) -> bool:
    return any("timeout" in ast.unparse(node) for node in nodes)


def get_pytestmarks(body: list[ast.stmt]) -> list[ast.stmt]:
    return [stmt for stmt in body if "pytestmark" in get_defined(stmt)]


def gen_drain_issues(files: list[TestFile]):
    for file in files:
        if has_timeout_marker(*get_pytestmarks(file.tree.body)):
            continue
        for cls in gen_classes(file):
            marks = [*cls.decorator_list, *get_pytestmarks(cls.body)]
            if has_timeout_marker(*marks):
                continue
            for func in gen_tests(cls):
                called = set(gen_called(func))
                is_async = isinstance(func, ast.AsyncFunctionDef)
                bounded = called & BOUND_CALLS or has_timeout_marker(
                    *func.decorator_list
                )
                if is_async and called & DRAIN_CALLS and not bounded:
                    lead = "drains with no fail_after or timeout marker"
                    text = f"{file.rel}:{func.lineno} {cls.name}::{func.name}: {lead}"
                    yield text, [file.rel]


def where(root: Path, *names: str) -> int:
    """Prints each test file's ``path::Class[::method]`` matching a name."""
    found = 0

    for file in load_test_files(root):
        for cls in gen_classes(file):
            for func in [None, *gen_tests(cls)]:
                symbol = cls.name if func is None else f"{cls.name}::{func.name}"
                leaf = cls.name if func is None else func.name
                if leaf in names or symbol in names:
                    line = cls.lineno if func is None else func.lineno
                    print(f"{file.rel}:{line} {file.rel}::{symbol}")
                    found += 1

    return 0 if found else 1


def build_sections(root: Path, min_shared: int, doctests: bool = True) -> dict:
    files = load_test_files(root)
    units = build_units(files)
    examples = build_examples(root) if doctests else []
    doc_units = build_doctest_units(examples)
    rows, raises = build_rows(files)
    spread = get_name_spread(files)
    return {
        "helpers": gen_helper_issues(root, files),
        "shapes": gen_shapes(files),
        "rows": gen_joinable_rows(files),
        "overlaps": gen_overlaps(units, doc_units, min_shared),
        "doctest-args": gen_doctest_args(examples, rows, spread),
        "doctest-messages": gen_doctest_messages(files, examples),
        "doctest-raises": gen_doctest_raises(examples, raises),
        "names": gen_same_names(units),
        "cross-subject": gen_cross_subject(files),
        "unsupported": gen_unsupported(files, *load_supported(root)),
        "placement": gen_placement(
            files, load_riko_names(root), load_concept_classes(root)
        ),
        "tier": gen_tier_issues(files),
        "doctest-balance": gen_doctest_balance(examples, rows, spread),
        "assertless": gen_assertless(files),
        "processes": gen_process_issues(files),
        "twins": gen_twin_issues(files),
        "endless": gen_endless_issues(root, files),
        "once": gen_once_issues(files),
        "determinism": gen_determinism_issues(files),
        "drains": gen_drain_issues(files),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=DESCRIPTION)
    parser.add_argument("--files", nargs="*", default=[], help="focus on these files")
    parser.add_argument("--no-doctests", action="store_true", help="skip doctests")
    parser.add_argument("--min-shared", type=int, default=2, help="overlap threshold")
    parser.add_argument(
        "--limit",
        type=int,
        default=40,
        help="max leads per capped section; 0 for no cap (default: 40)",
    )
    parser.add_argument("--json", action="store_true", help="print JSON")
    parser.add_argument("--where", nargs="+", help="locate test classes or methods")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[3]

    if args.where:
        status = where(root, *args.where)
    else:
        focus = {Path(f).resolve().relative_to(root).as_posix() for f in args.files}

        def keep(paths) -> bool:
            return not focus or bool(focus & set(paths))

        os.chdir(root)
        report = {section: [] for section in SECTIONS}
        sections = build_sections(
            Path("."), args.min_shared, doctests=not args.no_doctests
        )

        for section, found in sections.items():
            limit = args.limit if section in LIMITED and args.limit > 0 else None
            for text, paths in found:
                if keep(paths) and (limit is None or len(report[section]) < limit):
                    report[section].append(text)

        if args.json:
            print(json.dumps(report, indent=2))
        else:
            for section, lines in report.items():
                print(f"== {section} ({len(lines)})")
                for line in lines:
                    print(f"  - {line}")
        status = 0

    return status


if __name__ == "__main__":
    sys.exit(main())
