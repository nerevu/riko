# vim: sw=4:ts=4:expandtab
"""Checks docstring summaries and examples against the Riko documentation rules."""

from __future__ import annotations

import builtins
import re
from ast import (
    AST,
    AsyncFunctionDef,
    Attribute,
    Call,
    ClassDef,
    ExceptHandler,
    FunctionDef,
    Import,
    ImportFrom,
    Load,
    Module,
    Name,
    ParamSpec,
    Store,
    Subscript,
    TypeAlias,
    TypeVar,
    TypeVarTuple,
    arg,
    get_docstring,
    iter_child_nodes,
    parse,
    unparse,
    walk,
)
from doctest import DocTestParser
from itertools import chain, pairwise
from operator import attrgetter
from typing import TYPE_CHECKING, NamedTuple

from riko.base._api_surface import (
    BADO,
    EXT_CODEGEN,
    EXT_MODULES,
    EXT_TARGETS,
    EXT_WORKFLOWS,
    EXTENSION,
    IO_,
    MODULES,
    STABLE,
    TYPES,
)
from riko.base._config import ASYNC_DOCTEST_MARKERS, ASYNC_EXTRA
from riko.base._iterutils import gen_instances, gen_non_null
from riko.base._paths import ROOT_DIR
from riko.base._strutils import get_indent
from riko.base._verbs import VERBS

from ._import_graph import FUNCTION_NODES

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

_RAISES_ENTRY: re.Pattern[str] = re.compile(r"[\w.]+:(\s|$)")
_NONE_CHECK: re.Pattern[str] = re.compile(r">>> .* is None")
_RUN_BINDING: re.Pattern[str] = re.compile(r">>> \w+ = run\(")
_REVIEW_NOTE: re.Pattern[str] = re.compile(
    r"(#\s*)?TODO\b|(?!>>>|\.\.\.).*(?<!``)\?\?\?(?!``)"
)
_ENTRY: re.Pattern[str] = re.compile(r"\*{0,2}(?P<name>\w+)( \(.*\))?:(\s|$)")
_LEAD_VERBS: dict[str, str] = {rule.lead: rule.verb for rule in VERBS}
_NAME_VERBS: frozenset[str] = frozenset(_LEAD_VERBS.values())
_TYPE_ONLY_BASES: frozenset[str] = frozenset({"Protocol", "TypedDict"})
_EXCEPTION_SUFFIXES: tuple[str, ...] = ("Error", "Exception", "Warning")
_PUBLIC_NAMES: frozenset[str] = STABLE | EXTENSION | EXT_CODEGEN | TYPES
_BUILTINS: frozenset[str] = frozenset(dir(builtins))

_PUBLIC_PATHS: tuple[tuple[str, frozenset[str]], ...] = (
    ("riko", STABLE),
    ("riko.ext", EXTENSION),
    ("riko.ext.codegen", EXT_CODEGEN),
    ("riko.types", TYPES),
    ("riko.bado", BADO),
    ("riko.io", IO_),
    ("riko.modules", MODULES),
    ("riko.ext.modules", EXT_MODULES),
    ("riko.ext.targets", EXT_TARGETS),
    ("riko.ext.workflows", EXT_WORKFLOWS),
)

BANNED_LEADS: tuple[str, ...] = ("Return", "Yield")
EXTRA_READ_MESSAGE = (
    "reads {} from an import that is skipped without async support (read it inside a "
    "function or an async example)"
)
RUN_BINDING_MESSAGE = (
    "binds a run( result that is skipped without async support "
    "(move it to an async example)"
)

COMPOUND_FUNCTIONS: frozenset[tuple[str, str]] = frozenset(
    {
        ("_require_guards.py", "require_from_attrs"),
        ("_require_guards.py", "require_from_form"),
        ("_require_guards.py", "require_from_keys"),
        ("_require_guards.py", "require_from_typed_dict"),
    }
)


class DocstringIssue(NamedTuple):
    """
    A docstring that breaks a documentation rule.

    Attributes:
        path: The file containing the docstring.
        lineno: The line its module, class, or function is defined on.
        name: The function or class name, or ``"<module>"``.
        problem: The rule it breaks.
        text: The offending docstring line.

    """

    path: Path
    lineno: int
    name: str
    problem: str
    text: str

    def __str__(self) -> str:
        """Renders the issue as a ``path:line name() problem: 'text'`` line."""
        return f"{self.path}:{self.lineno} {self.name}() {self.problem}: {self.text!r}"


def summary_leads_with_output(summary: str) -> bool:
    """
    Detects a docstring summary that opens with ``Returns``/``Yields``.

    Args:
        summary: The first line of a docstring.

    Returns:
        Whether the first word is a banned output verb.

    """
    first = summary.strip().split(" ", 1)[0].rstrip(".:,")
    return any(first.startswith(lead) for lead in BANNED_LEADS)


def get_name_verb(name: str, *, is_async: bool = False) -> str | None:
    """
    Gets the general-purpose verb a function name starts with.

    Skips leading underscores, ``async_`` prefix, and the ``a`` prefix of a coroutine
    named for its synchronous twin.

    Args:
        name: The function name.

    Keyword Args:
        is_async: Whether the function is an async function.

    Returns:
        The verb, or ``None`` when the name starts with none of them.

    Examples:
        >>> get_name_verb("_build_item_call")
        'build'
        >>> get_name_verb("_aload_settings", is_async=True)
        'load'
        >>> get_name_verb("async_get_temp_file")
        'get'
        >>> get_name_verb("gen_items")

    """
    first = name.lstrip("_").removeprefix("async_").split("_", 1)[0]
    twin = first.removeprefix("a") if is_async else first
    verb = twin if twin in _NAME_VERBS else first
    return verb if verb in _NAME_VERBS else None


def get_summary_verb(summary: str) -> str | None:
    """
    Gets the general-purpose verb a docstring summary starts with.

    Args:
        summary: The first line of a docstring.

    Returns:
        The verb, or ``None`` when the summary starts with none of them.

    Examples:
        >>> get_summary_verb("Resolves a seed to one stream.")
        'resolve'
        >>> get_summary_verb("Finds the first match.")

    """
    return _LEAD_VERBS.get(summary.strip().split(" ", 1)[0])


def gen_example_prose(doc: str) -> Iterator[str]:
    """
    Finds prose paragraphs that narrate between doctest examples.

    A paragraph that follows an example and introduces the next one belongs in a ``#``
    comment instead. A paragraph ending in ``::`` labels a new example group and is
    allowed.

    Args:
        doc: A cleaned docstring.

    Yields:
        The first line of each narrating paragraph.

    Examples:
        >>> doc = ">>> f(1)\\n1\\n\\nWith two:\\n\\n>>> f(2)\\n2"
        >>> list(gen_example_prose(doc))
        ['With two:']
        >>> list(gen_example_prose(">>> f(1)\\n1\\n\\n# With two\\n>>> f(2)\\n2"))
        []
        >>> bare = ">>> f(1)\\n1\\n\\n# With two\\n>>> f(2)\\n2\\n\\n>>> f(3)\\n3"
        >>> list(gen_example_prose(bare))
        []

    """
    lines = [line.strip() for line in doc.splitlines()]
    started = False

    for i, line in enumerate(lines):
        starts_paragraph = started and line and (i == 0 or not lines[i - 1])
        started = started or line.startswith(">>>")

        if starts_paragraph and not line.startswith((">>>", "...", "#")):
            end = next((j for j in range(i, len(lines)) if not lines[j]), len(lines))
            following = next((rest for rest in lines[end:] if rest), "")

            if following.startswith(">>>") and not lines[end - 1].endswith("::"):
                yield line


def gen_malformed_raises(doc: str) -> Iterator[str]:
    """
    Finds ``Raises:`` entries that do not start with an exception name and a colon.

    Args:
        doc: A cleaned docstring.

    Yields:
        Each entry line that does not read ``SomeError: description``.

    Examples:
        >>> doc = "Raises:\\n    ValueError: If bad.\\n    KeyError if missing.\\n"
        >>> list(gen_malformed_raises(doc))
        ['KeyError if missing.']

    """
    section: int | None = None
    entry: int | None = None

    for raw in doc.splitlines():
        indent, line = get_indent(raw), raw.strip()

        if line == "Raises:":
            section, entry = indent, None
        elif section is None or not line:
            continue
        elif indent <= section:
            section = None
        elif entry is None or indent <= entry:
            entry = indent

            if not _RAISES_ENTRY.match(line):
                yield line


def _gen_section_entries(doc: str, section: str) -> Iterator[re.Match[str]]:
    """Matches each entry of a docstring section, skipping continuation lines."""
    start: int | None = None
    entry: int | None = None

    for raw in doc.splitlines():
        indent, line = get_indent(raw), raw.strip()

        if line == f"{section}:":
            start, entry = indent, None
        elif start is None or not line:
            continue
        elif indent <= start:
            start = None
        elif (entry is None or indent <= entry) and (match := _ENTRY.match(line)):
            entry = indent
            yield match


def gen_section_names(doc: str, section: str) -> Iterator[str]:
    """
    Finds the parameter names a docstring section documents.

    Args:
        doc: A cleaned docstring.
        section: The section header without its colon, e.g. ``"Keyword Args"``.

    Yields:
        Each entry's name, without any ``*``/``**`` prefix or type label.

    Examples:
        >>> doc = "Args:\\n    a: One.\\n        More.\\n    *rest (int): Two.\\n"
        >>> list(gen_section_names(doc, "Args"))
        ['a', 'rest']

    """
    for match in _gen_section_entries(doc, section):
        yield match["name"]


def gen_starred_entries(doc: str) -> Iterator[str]:
    """
    Finds ``Args:`` and ``Keyword Args:`` entries that star a variadic parameter.

    A variadic parameter's entry is its bare name (``args:``, ``kwargs:``).

    Args:
        doc: A cleaned docstring.

    Yields:
        Each starred entry's name as written, e.g. ``*args``.

    Examples:
        >>> doc = "Args:\\n    a: One.\\n    *rest: Two.\\n"
        >>> list(gen_starred_entries(doc))
        ['*rest']

    """
    for section in ("Args", "Keyword Args"):
        for match in _gen_section_entries(doc, section):
            if match[0].startswith("*"):
                yield match.string[: match.end("name")]


def gen_misplaced_params(node: FunctionDef | AsyncFunctionDef) -> Iterator[str]:
    """
    Finds parameters documented in the wrong one of ``Args:`` and ``Keyword Args:``.

    A keyword-only parameter, a positional one with a default, and a ``**kwargs`` bag
    belong under ``Keyword Args:``. A positional parameter without a default belongs
    under ``Args:``.

    Args:
        node: The function whose signature and docstring are compared.

    Yields:
        A ``name under Section: (move to Section:)`` note per misplaced parameter.

    Examples:
        >>> from ast import parse
        >>>
        >>> source = "def f(a, *, c):\\n '''S.\\n\\n Args:\\n  c: C.\\n\\n"
        >>> source += " Keyword Args:\\n  a: A.\\n '''\\n"
        >>> first, second = gen_misplaced_params(parse(source).body[0])
        >>> first
        'c under Args: (move to Keyword Args:)'
        >>> second
        'a under Keyword Args: (move to Args:)'

    """
    get_arg = attrgetter("arg")
    args = node.args
    positional = [*args.posonlyargs, *args.args]
    split = len(positional) - len(args.defaults)
    bag = [] if args.kwarg is None else [args.kwarg]
    keyword = set(map(get_arg, chain(positional[split:], args.kwonlyargs, bag)))
    required = set(map(get_arg, positional[:split]))
    doc = get_docstring(node) or ""

    for name in filter(keyword.__contains__, gen_section_names(doc, "Args")):
        yield f"{name} under Args: (move to Keyword Args:)"

    for name in filter(required.__contains__, gen_section_names(doc, "Keyword Args")):
        yield f"{name} under Keyword Args: (move to Args:)"


def gen_unordered_params(node: FunctionDef | AsyncFunctionDef) -> Iterator[str]:
    """
    Finds ``Args:`` and ``Keyword Args:`` entries listed out of signature order.

    Entries that name no parameter, such as the keys of a ``**kwargs`` bag, are not
    compared.

    Args:
        node: The function whose signature and docstring are compared.

    Yields:
        A ``Section: earlier before later`` note per out-of-order pair.

    Examples:
        >>> from ast import parse
        >>>
        >>> source = "def f(a, *, b=1, c=2):\\n '''S.\\n\\n Keyword Args:\\n"
        >>> source += "  c: C.\\n  b: B.\\n '''\\n"
        >>> list(gen_unordered_params(parse(source).body[0]))
        ['Keyword Args: c before b']

    """
    args = node.args
    variadic = gen_non_null([args.vararg, args.kwarg])
    params = [*args.posonlyargs, *args.args, *args.kwonlyargs, *variadic]
    position = {param.arg: index for index, param in enumerate(params)}
    doc = get_docstring(node) or ""

    for section in ("Args", "Keyword Args"):
        listed = [*filter(position.__contains__, gen_section_names(doc, section))]

        for earlier, later in pairwise(listed):
            if position[later] < position[earlier]:
                yield f"{section}: {earlier} before {later}"


def gen_null_checks(doc: str) -> Iterator[str]:
    """
    Finds doctest lines that check for ``None`` instead of showing the result.

    A call that returns ``None`` shows no output, so the bare call already
    demonstrates it.

    Args:
        doc: A cleaned docstring.

    Yields:
        Each ``>>>`` line ending in ``is None``.

    Examples:
        >>> doc = ">>> f(1) is None\\nTrue\\n>>> f(2)\\n"
        >>> list(gen_null_checks(doc))
        ['>>> f(1) is None']

    """
    lines = (line.strip() for line in doc.splitlines())
    yield from (line for line in lines if _NONE_CHECK.fullmatch(line))


def gen_run_bindings(doc: str, name: str) -> Iterator[str]:
    """
    Finds doctest lines that bind a ``run(`` result skipped without async support.

    Without async support each ``run(`` example is skipped on its own, so the name it
    binds is undefined for the examples after it. A doctest whose name contains
    ``async`` or ``bado`` is skipped whole and passes.

    Args:
        doc: A cleaned docstring.
        name: The doctest name, a dotted module path plus qualified name.

    Yields:
        Each ``>>> NAME = run(`` line.

    Examples:
        >>> list(gen_run_bindings(">>> items = run(f())", "riko.mod.f"))
        ['>>> items = run(f())']
        >>> list(gen_run_bindings(">>> items = run(f())", "riko.mod.async_f"))
        []

    """
    skipped_whole = any(marker in name.lower() for marker in ASYNC_DOCTEST_MARKERS)
    lines = () if skipped_whole else (line.strip() for line in doc.splitlines())
    yield from (line for line in lines if _RUN_BINDING.match(line))


def _get_import_name(node: Import | ImportFrom, name: str, asname: str | None) -> str:
    """Gets the name an import alias binds."""
    bound = asname or name
    return bound.split(".", 1)[0] if isinstance(node, Import) else bound


def _gen_example_trees(doc: str) -> Iterator[Module]:
    """Parses each doctest example in a docstring, skipping unparsable ones."""
    for example in DocTestParser().get_examples(doc):
        try:
            tree = parse(example.source)
        except SyntaxError:
            tree = Module(body=[], type_ignores=[])

        yield tree


def _gen_extra_imports(tree: Module) -> Iterator[str]:
    """Lists the names a doctest example binds by importing the async extra."""
    for node in gen_instances(walk(tree), (Import, ImportFrom)):
        if isinstance(node, Import):
            aliases = (a for a in node.names if a.name.split(".")[0] in ASYNC_EXTRA)
        elif node.level == 0 and (node.module or "").split(".")[0] in ASYNC_EXTRA:
            aliases = iter(node.names)
        else:
            aliases = iter(())

        yield from (_get_import_name(node, a.name, a.asname) for a in aliases)


def _has_run_call(tree: Module) -> bool:
    """Checks whether a doctest example calls a bare ``run``."""
    calls = gen_instances(walk(tree), Call)
    return any(isinstance(call.func, Name) and call.func.id == "run" for call in calls)


def _gen_eager_reads(node: AST) -> Iterator[str]:
    """Lists the names a doctest example reads as it runs, skipping function bodies."""
    if isinstance(node, Name) and isinstance(node.ctx, Load):
        yield node.id

    if isinstance(node, FUNCTION_NODES):
        defaults = gen_non_null(node.args.kw_defaults)
        children = chain(node.decorator_list, node.args.defaults, defaults)
    else:
        children = iter_child_nodes(node)

    yield from chain.from_iterable(map(_gen_eager_reads, children))


def gen_extra_reads(doc: str, name: str) -> Iterator[str]:
    """
    Finds names a doctest imports from the async extra and reads in a later example.

    Without async support each example that imports ``anyio``, ``asyncer``, or
    ``httpx`` is skipped on its own, so the names it binds are undefined for the
    examples after it. A function body that reads them is fine, since it only runs
    from an example that is skipped too. A doctest whose name contains ``async`` or
    ``bado`` is skipped whole and passes.

    Args:
        doc: A cleaned docstring.
        name: The doctest name, a dotted module path plus qualified name.

    Yields:
        Each name read too early, once per example, in sorted order.

    Examples:
        >>> doc = ">>> import anyio\\n>>> anyio.sleep"
        >>> list(gen_extra_reads(doc, "riko.mod.f"))
        ['anyio']
        >>> list(gen_extra_reads(doc, "riko.mod.async_f"))
        []
        >>> doc = ">>> import anyio\\n>>> async def g():\\n...     await anyio.sleep(0)"
        >>> list(gen_extra_reads(doc, "riko.mod.f"))
        []

    """
    skipped_whole = any(marker in name.lower() for marker in ASYNC_DOCTEST_MARKERS)
    trees = () if skipped_whole else _gen_example_trees(doc)
    unbound: set[str] = set()

    for tree in trees:
        imported = set(_gen_extra_imports(tree))
        skipped = imported or _has_run_call(tree)
        reads = set() if skipped else set(_gen_eager_reads(tree))
        yield from sorted(unbound.intersection(reads))
        unbound.update(imported)


def gen_review_notes(doc: str) -> Iterator[str]:
    """
    Finds review notes left in docstring text.

    A line that starts with a ``TODO`` marker, bare or after ``#``, or that contains
    an unquoted ``???`` is an open question for a reviewer, not documentation. A
    ``TODO`` mid-line is prose and passes.

    Args:
        doc: A cleaned docstring.

    Yields:
        Each line carrying a review note.

    Examples:
        >>> doc = "S.\\n\\n# TODO: clarify\\nA positional??? record.\\nA mid-line TODO."
        >>> len(list(gen_review_notes(doc)))
        2
        >>> list(gen_review_notes("A mid-line TODO."))
        []

    """
    lines = (line.strip() for line in doc.splitlines())
    yield from (line for line in lines if _REVIEW_NOTE.match(line))


def resolve_public_path(name: str) -> str | None:
    """
    Finds the supported import path of a public name.

    Args:
        name: An importable name.

    Returns:
        The first supported namespace that exports ``name`` (``riko``, ``riko.ext``,
        ``riko.ext.codegen``, and ``riko.types`` before the narrower namespaces), or
        ``None`` when none does.

    Examples:
        >>> resolve_public_path("Pipeline")
        'riko'
        >>> resolve_public_path("processor")
        'riko.ext'
        >>> resolve_public_path("summary_leads_with_output")

    """
    return next((path for path, names in _PUBLIC_PATHS if name in names), None)


def gen_unsupported_imports(doc: str) -> Iterator[tuple[str, str, str]]:
    """
    Finds doctest imports of public names through paths that don't export them.

    A public name imports only from a supported namespace that exports it, never from
    its defining module, private or not.

    Args:
        doc: A cleaned docstring.

    Yields:
        The offending import line, the imported name, and its public path.

    Examples:
        >>> doc = ">>> from riko.runtime._pipeline import Pipeline"
        >>> list(gen_unsupported_imports(doc))
        [('from riko.runtime._pipeline import Pipeline', 'Pipeline', 'riko')]
        >>> doc = ">>> from riko.bado.itertools import aauto_close"
        >>> list(gen_unsupported_imports(doc))
        [('from riko.bado.itertools import aauto_close', 'aauto_close', 'riko.ext')]
        >>> list(gen_unsupported_imports(">>> from riko.bado import run"))
        []

    """
    for tree in _gen_example_trees(doc):
        for node in gen_instances(walk(tree), ImportFrom):
            module = "" if node.module is None else node.module
            names = (alias.name for alias in node.names)
            text = unparse(node)

            for name in names if module.split(".")[0] == "riko" else ():
                public = resolve_public_path(name)
                paths = (path for path, names in _PUBLIC_PATHS if name in names)

                if public is not None and module not in paths:
                    yield text, name, public


def _gen_bound_names(tree: Module) -> Iterator[str]:
    """Lists the names a doctest example binds by assignment, import, or definition."""
    for node in walk(tree):
        if isinstance(node, (Import, ImportFrom)):
            names = node.names
            yield from (_get_import_name(node, a.name, a.asname) for a in names)
        elif isinstance(node, Name) and isinstance(node.ctx, Store):
            yield node.id
        elif isinstance(node, (*FUNCTION_NODES, ClassDef)):
            yield node.name
        elif isinstance(node, arg):
            yield node.arg
        elif isinstance(node, (TypeVar, ParamSpec, TypeVarTuple)):
            yield node.name
        elif isinstance(node, ExceptHandler):
            yield from gen_non_null([node.name])


def gen_own_name_imports(doc: str, *names: str) -> Iterator[tuple[str, str]]:
    """
    Finds doctest imports of names the enclosing module defines.

    A class or function example runs with its module's globals, so it uses the names
    its own module defines without importing them.

    Args:
        doc: A cleaned class or function docstring.
        names: The names the enclosing module defines.

    Yields:
        The offending import line and the imported name.

    Examples:
        >>> doc = ">>> from riko import Pipeline, run"
        >>> list(gen_own_name_imports(doc, "Pipeline"))
        [('from riko import Pipeline, run', 'Pipeline')]
        >>> list(gen_own_name_imports(">>> from riko import run", "f"))
        []

    """
    trees = _gen_example_trees(doc)
    defined = frozenset(names)

    for node in chain.from_iterable(
        gen_instances(walk(tree), (Import, ImportFrom)) for tree in trees
    ):
        text = unparse(node)

        for alias in node.names:
            if (name := _get_import_name(node, alias.name, alias.asname)) in defined:
                yield text, name


def gen_unbound_names(doc: str, *defined: str) -> Iterator[str]:
    """
    Finds names a docstring's examples use without binding them.

    A name counts as bound when an example assigns, imports, or defines it, when it is
    a builtin, or when it is in ``defined``. The value of a ``type`` statement is
    evaluated lazily, so the names it uses need not be bound.

    Args:
        doc: A cleaned docstring.
        defined: The enclosing module's names a class or function example may use
            bare; empty for a module docstring, whose examples import everything.

    Yields:
        Each unbound name, once, in sorted order.

    Examples:
        >>> doc = ">>> from riko import run\\n>>> items = [Path(), f()]"
        >>> list(gen_unbound_names(doc, "f"))
        ['Path']
        >>> list(gen_unbound_names(doc))
        ['Path', 'f']

    """
    trees = list(_gen_example_trees(doc))
    bound = set(chain.from_iterable(map(_gen_bound_names, trees)))
    nodes = list(chain.from_iterable(map(walk, trees)))
    aliases = gen_instances(nodes, TypeAlias)
    lazy = set(map(id, chain.from_iterable(walk(alias.value) for alias in aliases)))
    names = gen_instances(nodes, Name)
    used = {node.id for node in names if id(node) not in lazy}
    yield from sorted(used.difference(bound, defined, _BUILTINS))


def _gen_global_bindings(node: AST) -> Iterator[tuple[bool, str]]:
    """
    Lists the names a module binds at its top level, each flagged when imported.

    Bindings under ``if``/``try``/``with`` blocks count; the bodies of functions and
    classes do not.

    """
    if isinstance(node, (*FUNCTION_NODES, ClassDef)):
        yield False, node.name
    elif isinstance(node, Name) and isinstance(node.ctx, Store):
        yield False, node.id
    elif isinstance(node, (Import, ImportFrom)):
        names = node.names
        yield from ((True, _get_import_name(node, a.name, a.asname)) for a in names)
    else:
        children = iter_child_nodes(node)
        yield from chain.from_iterable(map(_gen_global_bindings, children))


def _get_global_names(tree: Module) -> frozenset[str]:
    """
    Gets the names a module defines rather than imports.

    A name it both imports and assigns, such as an optional import with a fallback,
    counts as imported. The loop variables of a module-level comprehension count as
    defined, which only widens the names an example may use bare.

    """
    bindings = list(_gen_global_bindings(tree))
    imported = {name for is_import, name in bindings if is_import}
    return frozenset(name for _, name in bindings) - imported


def _gen_module_example_issues(path: Path, tree: Module) -> Iterator[DocstringIssue]:
    """
    Flags a private module whose module example does not match its public API.

    A private module that defines no public name carries no module example, one whose
    public names include a runtime function or class must carry one, and one whose
    public names are all type-only carries none.

    A runtime function or class does something when used. Type-only classes (protocols
    and typed dicts) and exceptions do not count. A base such as ``typing.Protocol[T]``
    is known by its bare class name.

    """
    type_only: set[str] = set(_TYPE_ONLY_BASES)
    runtime_names: list[str] = []

    for node in tree.body:
        if isinstance(node, FUNCTION_NODES):
            runtime_names.append(node.name)
        elif isinstance(node, ClassDef):
            heads = [b.value if isinstance(b, Subscript) else b for b in node.bases]
            attributes = {head.attr for head in heads if isinstance(head, Attribute)}
            bases = attributes | {head.id for head in heads if isinstance(head, Name)}

            if not type_only.isdisjoint(bases):
                type_only.add(node.name)
            elif not node.name.endswith(_EXCEPTION_SUFFIXES):
                runtime_names.append(node.name)

    doc = get_docstring(tree) or ""
    private = path.name.startswith("_") and path.name != "__init__.py"
    exported = not _PUBLIC_NAMES.isdisjoint(_get_global_names(tree))
    runtime = sorted(_PUBLIC_NAMES.intersection(runtime_names))
    has_example = bool(DocTestParser().get_examples(doc))

    if private and not exported and has_example:
        problem = "private module without a public API carries a module example"
        first = next(line.strip() for line in doc.splitlines() if ">>>" in line)
        yield DocstringIssue(path, 1, "<module>", problem, first)
    elif private and runtime and not has_example:
        problem = "private module with a public runtime API has no module example"
        yield DocstringIssue(path, 1, "<module>", problem, ", ".join(runtime))
    elif private and exported and not runtime and has_example:
        problem = "private module with a type-only public API carries a module example"
        first = next(line.strip() for line in doc.splitlines() if ">>>" in line)
        yield DocstringIssue(path, 1, "<module>", problem, first)


def _get_module_name(path: Path) -> str:
    """Gets the dotted module name pytest gives a file's doctests."""
    _path = path.resolve()
    inside = _path.is_relative_to(ROOT_DIR)
    parts = _path.relative_to(ROOT_DIR).with_suffix("").parts if inside else ()
    return ".".join(part for part in parts or (path.stem,) if part != "__init__")


def _gen_qualnames(node: AST, prefix: str) -> Iterator[tuple[AST, str]]:
    """Pairs each class and function under ``node`` with its dotted doctest name."""
    children = gen_instances(getattr(node, "body", ()), (ClassDef, *FUNCTION_NODES))

    for child in children:
        qualname = f"{prefix}.{child.name}"
        yield child, qualname
        yield from _gen_qualnames(child, qualname)


def _iter_python_files(root: Path) -> Iterator[Path]:
    """Expands a root into the Python files under it (or itself, for a file)."""
    files = sorted(root.rglob("*.py")) if root.is_dir() else [root]
    yield from files


def _gen_function_issues(
    path: Path, node: FunctionDef | AsyncFunctionDef, summary: str
) -> Iterator[DocstringIssue]:
    """Checks a function docstring's summary verb and parameter sections."""
    lineno, name = node.lineno, node.name

    if summary and summary_leads_with_output(summary):
        problem = "summary leads with the output"
        yield DocstringIssue(path, lineno, name, problem, summary)

    if (path.name, name) not in COMPOUND_FUNCTIONS:
        is_async = isinstance(node, AsyncFunctionDef)
        name_verb = get_name_verb(name, is_async=is_async)
        summary_verb = get_summary_verb(summary)

        if name_verb is not None and summary_verb not in {None, name_verb}:
            problem = f"summary verb does not match the name verb {name_verb}"
            yield DocstringIssue(path, lineno, name, problem, summary)

    for note in gen_misplaced_params(node):
        problem = "documents a parameter in the wrong section"
        yield DocstringIssue(path, lineno, name, problem, note)

    for note in gen_unordered_params(node):
        problem = "lists parameters out of signature order"
        yield DocstringIssue(path, lineno, name, problem, note)


def _gen_text_issues(
    path: Path, lineno: int, name: str, doc: str
) -> Iterator[DocstringIssue]:
    """Checks a docstring's layout, raises entries, example prose, and review notes."""
    if "\n\n\n" in doc:
        problem = "has a run of blank lines"
        excerpt = doc.split("\n\n\n", 1)[0].rsplit("\n", 1)[-1]
        yield DocstringIssue(path, lineno, name, problem, excerpt)

    for entry in gen_malformed_raises(doc):
        problem = "Raises: entry does not start with 'SomeError:'"
        yield DocstringIssue(path, lineno, name, problem, entry)

    for prose in gen_example_prose(doc):
        problem = "narrates between examples (use a # comment)"
        yield DocstringIssue(path, lineno, name, problem, prose)

    for check in gen_null_checks(doc):
        problem = "checks for None (show the bare call instead)"
        yield DocstringIssue(path, lineno, name, problem, check)

    for note in gen_review_notes(doc):
        problem = "leaves a TODO or ??? review note"
        yield DocstringIssue(path, lineno, name, problem, note)

    for entry in gen_starred_entries(doc):
        problem = "stars a variadic parameter entry (use the bare name)"
        yield DocstringIssue(path, lineno, name, problem, entry)


def gen_docstring_issues(*roots: Path) -> Iterator[DocstringIssue]:
    """
    Walks ``roots`` for docstrings that break the summary or example rules.

    Function summaries must not lead with the output or with a different general-purpose
    verb than the function name. No docstring may narrate between its doctest examples,
    check a result with ``is None``, leave a ``TODO`` or ``???`` review note, import
    a public name through a private module, or bind a ``run(`` result in a doctest
    that is not skipped whole without async support.

    Examples use only names they import or define, builtins, and, in a class or
    function docstring, the names their own module defines, which they use bare
    rather than import. A module docstring imports its own names too.

    A parameter with a default is documented under ``Keyword Args:``, one without under
    ``Args:``, and a variadic parameter's entry is its bare name, never starred. A
    private module without a public API or with only a type-only public API carries no
    module example, and one with a public runtime API carries one.

    Args:
        roots: Files or directories to scan.

    Yields:
        One :class:`DocstringIssue` per offending line, in path then line order.

    """
    types = (Module, ClassDef, *FUNCTION_NODES)

    for path in chain.from_iterable(map(_iter_python_files, roots)):
        tree = parse(path.read_text(encoding="utf-8"))
        nodes = gen_instances(walk(tree), types)
        module_name = _get_module_name(path)
        qualnames = {tree: module_name, **dict(_gen_qualnames(tree, module_name))}
        global_names = _get_global_names(tree)

        for node in sorted(nodes, key=lambda node: getattr(node, "lineno", 0)):
            doc = get_docstring(node) or ""
            summary = doc.strip().split("\n", 1)[0].strip()
            lineno = getattr(node, "lineno", 1)
            name = getattr(node, "name", "<module>")

            if isinstance(node, FUNCTION_NODES):
                yield from _gen_function_issues(path, node, summary)

            yield from _gen_text_issues(path, lineno, name, doc)
            doctest_name = qualnames.get(node, f"{module_name}.{name}")

            for binding in gen_run_bindings(doc, doctest_name):
                yield DocstringIssue(path, lineno, name, RUN_BINDING_MESSAGE, binding)

            reads = gen_extra_reads(doc, doctest_name)
            problems = ((EXTRA_READ_MESSAGE.format(read), read) for read in reads)
            yield from (DocstringIssue(path, lineno, name, *pair) for pair in problems)

            for line, imported, public in gen_unsupported_imports(doc):
                problem = f'imports {imported} outside its public path (use "from '
                problem += f'{public} import {imported}")'
                yield DocstringIssue(path, lineno, name, problem, line)

            is_module = node is tree
            own_names = frozenset() if is_module else global_names

            for line, imported in gen_own_name_imports(doc, *own_names):
                problem = f"imports its own module's {imported} (use it bare)"
                yield DocstringIssue(path, lineno, name, problem, line)

            for unbound in gen_unbound_names(doc, *own_names):
                if unbound in global_names:
                    problem = "uses its own name without importing it (import it "
                    problem += "through its public path)"
                else:
                    problem = "uses a name it neither imports nor defines"

                yield DocstringIssue(path, lineno, name, problem, unbound)

        yield from _gen_module_example_issues(path, tree)


__all__ = [
    "BANNED_LEADS",
    "COMPOUND_FUNCTIONS",
    "EXTRA_READ_MESSAGE",
    "RUN_BINDING_MESSAGE",
    "DocstringIssue",
    "gen_docstring_issues",
    "gen_example_prose",
    "gen_extra_reads",
    "gen_malformed_raises",
    "gen_misplaced_params",
    "gen_null_checks",
    "gen_own_name_imports",
    "gen_review_notes",
    "gen_run_bindings",
    "gen_section_names",
    "gen_starred_entries",
    "gen_unbound_names",
    "gen_unordered_params",
    "gen_unsupported_imports",
    "get_name_verb",
    "get_summary_verb",
    "resolve_public_path",
    "summary_leads_with_output",
]
