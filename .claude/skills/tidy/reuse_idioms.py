"""
Index restated idioms for reuse_scan.py.

Purpose: index hand-written forms of helpers too general to fingerprint from their own
body. Some reuse targets can't be matched by their own body. ``gen_non_null`` has
eight overloads and a general body, ``with_cause``'s body is too small,
``maybe_closing`` is a class, and ``itertools.chain`` has no Python body at all. Each
row here is a small snippet of the hand-written form those targets replace.

Rows: an ``Idiom`` is a target (a dotted name), a snippet (the source of one ``def``
or ``async def`` whose body is the pattern), the replacement call (printed as the
lead's note), and the ruling that asked for it. The snippet is indexed through
``build_helper`` and matched by the same ``Matcher`` as every helper, so the rules in
reuse_scan.py's docstring apply: its parameters are wildcards that match any
expression, the names its body binds match any one site name, every other name must
resolve to the same origin at the site, and a statement list that is exactly ``...``
is a hole matching any non-empty site statement list. A wildcard or hole capture that
mentions a site name bound to a pattern-bound name rejects the match unless ``sees``
holds the pair ``(param, bound)`` (``"..."`` names the hole). Each helper is tagged
``idiom`` and homed on its target: a riko target's module-level definition (the last
one, past any ``@overload`` stubs; a class counts), so the own-body skip, the layer
bars, ``# reuse-ok: name``, and the changed-helper scope work unchanged. A library
target (``itertools.chain``) keeps the snippet's ``def``, under the library's module,
which no import layer bars. Rows follow the scanned roots: a riko row whose target
module isn't scanned is skipped, and a library row is kept only when a ``riko`` root
is. A scanned target module that lacks the definition raises.

Adding a row: write the snippet in the narrowest shape the ruling covers; add the real
pre-fix hunk as a fixture in ``test_reuse_idioms.py``, with a negative for the nearest
form that must not match; then run ``reuse_scan.py --all --tests --helper NAME`` and
read every lead before keeping the row. A fixture's id takes its fix commit's hash
prefix only once that commit is merged; until then it gets a descriptive id.

Known gaps: a row matches only its own shape (a first-hit loop with ``return`` instead
of ``break``, or a close under ``with suppress(...)``, needs its own row); a row
homed on a riko target merges into that target's lead group, so its header count
mixes exact and idiom leads. Rows considered and left out:

- ``require_instance``: custom messages and error types made most whole-tree hits false.
- ``partition``: no real site matched; the one historical site built a dict.
- ``compose``: historical sites had side effects or three statements.
- ``nullcontext``: no confirmed site.
- ``suppress``: Ruff's SIM105 is the cheaper check.
- ``isinf`` limiter branches and ``ExitStack`` ordering: judgment only.

Origin: 2026-12-14 functionality-based reuse sweep.

Run:

    python .claude/skills/tidy/reuse_scan.py --all --tests
    python .claude/skills/tidy/reuse_scan.py --all --tests --helper gen_non_null
    uv run --active --no-sync pytest .claude/skills/tidy/test_reuse_idioms.py --no-cov
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

sys.path.insert(0, str(Path(__file__).parent))

from reuse_index import Helper, Source, build_helper, build_source, get_body

if TYPE_CHECKING:
    from collections.abc import Iterator

_SNIPPET_PATH = "_idioms.py"
_DEFINITIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
_NON_NULL = "riko.base._iterutils.gen_non_null"
_ACLOSING = "riko.bado._aiterutils.maybe_aclosing"
_NON_NULL_RULING = "2026-11-27: use gen_non_null when possible"
_CLOSE_RULING = "2026-11-11: use the existing close helpers"
_ACLOSING_CALL = "async with maybe_aclosing(src) as it:"
_HOLE_SEES = (("...", "it"),)


class Idiom(NamedTuple):
    """One restated idiom: a pattern snippet and the call that replaces it."""

    target: str
    snippet: str
    call: str
    ruling: str
    sees: tuple[tuple[str, str], ...] = ()


IDIOMS: tuple[Idiom, ...] = (
    Idiom(
        _NON_NULL,
        "def _(xs):\n    return (x for x in xs if x is not None)\n",
        "gen_non_null(xs)",
        _NON_NULL_RULING,
    ),
    Idiom(
        _NON_NULL,
        """\
def _(items, expr):
    found = None

    for item in items:
        if (found := expr) is not None:
            break
""",
        "next(gen_non_null(expr for item in items), None)",
        _NON_NULL_RULING,
        (("expr", "item"),),
    ),
    Idiom(
        "riko.base._iterutils.with_cause",
        "def _(error, cause):\n    e = error\n    e.__cause__ = cause\n",
        "e = with_cause(error, cause)",
        "2026-12-10: centralize the __cause__ assignments",
    ),
    Idiom(
        "riko.base._iterutils.maybe_closing",
        """\
def _(src, kind):
    it = src

    try:
        ...
    finally:
        if isinstance(it, kind):
            it.close()
""",
        "with maybe_closing(src) as it:",
        _CLOSE_RULING,
        _HOLE_SEES,
    ),
    Idiom(
        _ACLOSING,
        """\
async def _(src, kind):
    it = src

    try:
        ...
    finally:
        if isinstance(it, kind):
            await it.aclose()
""",
        _ACLOSING_CALL,
        _CLOSE_RULING,
        _HOLE_SEES,
    ),
    Idiom(
        _ACLOSING,
        """\
async def _(src):
    it = src

    try:
        ...
    finally:
        if (aclose := getattr(it, "aclose", None)) is not None:
            await aclose()
""",
        _ACLOSING_CALL,
        _CLOSE_RULING,
        _HOLE_SEES,
    ),
    Idiom(
        "itertools.chain",
        "def _(xs, g):\n    for a in xs:\n        for b in g(a):\n            ...\n",
        "for b in chain.from_iterable(map(g, xs)):",
        "2026-11-24: library calls over hand-written loops",
        (("...", "b"),),
    ),
)


def resolve_target(
    sources: list[Source], module: str, name: str
) -> tuple[Source, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef] | None:
    """Resolves a riko target's source and last definition; ``None`` if not scanned."""
    source = next((source for source in sources if source.module == module), None)
    body = [] if source is None else source.tree.body
    found = [n for n in body if isinstance(n, _DEFINITIONS) and n.name == name]

    if source is not None and not found:
        raise LookupError(f"idiom target {module}.{name} does not resolve")

    return None if source is None else (source, found[-1])


def gen_idiom_helpers(sources: list[Source], min_size: int) -> Iterator[Helper]:
    """Generates one idiom-tier helper per row whose target is scanned."""
    scans_riko = any(source.module.startswith("riko") for source in sources)

    for row in IDIOMS:
        snippet = build_source(_SNIPPET_PATH, row.snippet)
        module, _, name = row.target.rpartition(".")

        match snippet.tree.body:
            case [ast.FunctionDef() | ast.AsyncFunctionDef() as func]:
                helper = build_helper(snippet, func, get_body(func), min_size, row.call)
            case _:
                raise ValueError(f"idiom snippet for {row.target} is not one def")

        if module.partition(".")[0] == "riko":
            home = resolve_target(sources, module, name)
        else:
            home = (snippet._replace(module=module), func) if scans_riko else None

        if helper is not None and home is not None:
            target, node = home
            yield helper._replace(
                source=target._replace(origins=snippet.origins),
                node=node,
                name=name,
                tier="idiom",
                sees=frozenset(row.sees),
            )
