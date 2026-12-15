"""
Find code that restates an existing riko or library helper instead of calling it.

Purpose: catch hand-written copies of a helper's body: new code that never learned a
helper exists, and old code written before a new helper landed.

Modules: this file holds the matcher, the command line, and the report.
``reuse_index.py`` loads sources and builds the helper index. ``reuse_forms.py``
builds the specialized bodies. ``reuse_idioms.py`` holds the idiom table.
``reuse_shapes.py`` clusters shapes for ``--shapes``. ``reuse_library.py`` indexes the
public functions of the stdlib modules and dependencies riko leans on (meza, AnyIO,
attrs, ...) whenever a ``riko`` root is scanned; their leads print the library's
dotted name in place of ``path:line``.

Helpers: every module-level function under ``riko/`` (generated files and
``@overload`` stubs skipped), and with ``--tests`` every one under ``tests/`` too
(``test_*`` functions and fixtures skipped), whose body, past its docstring, has one
of these shapes:

- one ``return <expr>``: an expression helper (``alist``);
- a short run of statements with no ``return``: a statement helper (a generator loop
  or a small procedure);
- such a run followed by ``return`` of a parameter, of a name the run binds, or of a
  tuple of names the run binds: a statement helper over the setup statements alone,
  so the site may keep the result under any name.

Its parameters become wildcards (``?0``, ``?1``) that match any expression, bound
consistently; the names its body binds (comprehension and loop targets, assignment
targets, lambda parameters) match any one site name each; every other name must
resolve to the same origin at the site (the same import, the same module-level
definition, or the same builtin; a site local of that name never matches). Patterns
under ``--min-size`` nodes, pure forwarding calls (``return f(a, b)``, every
argument a wildcard or constant), bare passthrough loops (one ``for``/``async for``
whose body is a single ``yield`` of its target), a pipe's ``parser``/``async_parser``,
and ``processor``/``operator``/``splitter``-decorated pipes are not indexed: each is a
module contract or the only delegation form, never a copy to reuse.

A helper with ``bool``/``None`` defaults or ``*args``/``**kwargs`` splats is also
indexed once per specialized body: the first two such defaults take each preset (a
``bool`` also its opposite), the branches they decide fold away, and the splats drop.
The preset prints as the match's note. A variant that would leave a required block
empty is skipped.

Idiom rows index hand-written forms of helpers too general to match by their own
body (see ``reuse_idioms.py``). Each row is a snippet homed on its target, so it
reports under the target's name and follows the target's layer and ``# reuse-ok``
rules.

Matches: an expression helper matches any expression; a statement helper matches any
contiguous run of statements in a block. Statement helpers are looked up by every
statement type in the run, not just the first. A generator helper also matches a list
or set comprehension of the same shape, tagged ``as list(...)`` or ``as set(...)``. A
pattern block that is exactly ``...`` is a hole: it matches any non-empty statement
list and prints as ``?...``. A wildcard or hole may not capture an expression that
mentions a site name the pattern binds, unless the helper ``sees`` that name: a capture
that uses the loop variable is not the helper's argument.

A match is skipped inside the helper's own body, where the import layers bar the
site's package from the helper's (the ``[tool.importlinter]`` layers in
``pyproject.toml``), where a ``tests/`` helper meets a site outside ``tests/`` and
``examples/``, and on a span carrying ``# reuse-ok`` or ``# reuse-ok: name[, name]``.
A private ``_helper`` matched from another file is tagged ``private: promote?``; a
site that is another helper's whole body (the same statement or expression nodes) is
tagged ``duplicate helper``, or ``color twin`` when exactly one of the two is an
``async def`` (a sync/async pair to keep in step). A helper with no parameters whose
pattern holds no names only restates a literal; its matches are tagged ``shared
literal: name a constant``, since the fix is a module-level constant both the helper
and the site use, not a call.

Tiers: each match has one.

- ``exact``: the site is the helper's body, or a specialized body with its presets in
  the note. Mechanical: adopt the helper, or mark the site ``# reuse-ok: helper``.
- ``idiom``: the site matches an idiom row. Judgment: adopt the helper only if the
  site gets shorter and the types stay narrow.

When one helper matches one line in both tiers, ``exact`` wins.

Scopes (sites x helpers):

    default        lines added in the working tree vs HEAD plus untracked files x
                   every helper; and the whole tree x helpers the diff added or changed
    --diff-file F  the same, from a saved unified diff (``-`` reads stdin, following
                   the pointer ``gates.py scope tidy`` prints for a large scope)
    --staged       the same, from the index
    --since REF    the same, from ``REF...HEAD`` plus the working tree
    --all          the whole tree x every helper (the bootstrap sweep)
    --tests        also take sites from ``tests/`` and ``examples/``, and index
                   ``tests/`` helpers (for those sites only)
    --min-size N   the smallest pattern indexed, in AST nodes (default 5)
    --helper NAME  only these helpers (repeatable)
    --counts       print per-helper match counts only
    ROOT ...       scan only these roots (``riko``, ``tests``, ``examples``) for
                   sites and helpers, instead of ``riko`` (and ``--tests``'s two)
    --shapes       cluster near-identical constructions instead (below); ignores
                   ``--helper``, ``--counts``, and ``--min-size``
    --shape-min-size N  the smallest shape candidate, in AST nodes (default 6)
    --min-count N  the fewest members a reported shape cluster has (default 3)
    --all-callees  keep the declaration-idiom calls ``--shapes`` skips (below)
    --spans SPEC   with ``--shapes``, keep only clusters whose members span the
                   roots SPEC names: a comma list of terms, each ``ROOT`` (a member
                   lies in ROOT), ``only:ROOT`` (every member lies in an ``only:``
                   root), or ``mixed`` (members lie in two or more roots), as in
                   ``examples,tests``, ``only:examples``, or ``riko,mixed``

Outputs: matches grouped by helper, most matches first: a ``## helper (path:line):
N matches`` header, then one lead per site:

    path:line: could use helper(?0=..., ...) [tier; note; tags] | source

The brackets hold the tier, then the note (a specialized body's preset, or an idiom's
replacement call), then any tags. A helper matched more than once on one line prints
once. Per-scope totals and the match counts per tier and tag go to stderr. Exits 1 when
any match is reported.

Known gaps:

- Surface forms are not canonicalized: a loop with ``.append`` never matches a
  comprehension, ``filter`` or ``map(partial(...))`` never matches a generator, and
  f-string pieces are not wildcards.
- Methods and classes are not indexed as helpers.
- Statement runs are not clustered: three near-identical runs with no helper yet
  report nothing.
- An idiom row homed on a class counts as sync for the ``color twin`` tag.
- A name reached through a re-exporting package resolves to a different origin than
  its defining module, so that site is missed.

Shapes (``--shapes``): instead of helpers, cluster near-identical constructions (dict,
call, list, tuple, and set literals) that differ only in arbitrary values and keys,
each cluster a lead for one shared constant or builder. A candidate is a load-context
node outside annotations, subscript slices, and ``type`` aliases, of at least
``--shape-min-size`` AST nodes (a constant or f-string counts as one), holding at least
one constant or f-string, with at least one argument (a call) or two entries (any other
kind). Plain data is not a construction: a list, tuple, or set of bare constants, or a
keyword-less call over only such values (``frozenset({...})``, ``__all__``), is
skipped, as are declaration idioms whose shape is the API's, not a copy: calls to
``IDIOM_CALLEES`` (attrs ``field``/``define``, ``dataclass``, the ``processor``/
``operator``/``splitter`` decorators, ``click.option``/``argument``,
``ArgumentParser``, ``parser.add_argument``, ``re.compile``,
``pytest.raises``/``param``/``mark.xfail``/``mark.parametrize``), matched on the
callee's dotted name, or on its last part for an undotted entry (``attrs.field``
matches ``field``); their arguments are still scanned. Two levels group them:

    values  the node with every constant and f-string replaced by its type name;
            dict keys, keyword names, callees, and other names stay
    keys    a dict is its ``key=value-shape`` entries; a call is its callee and
            positional arguments (which must match) plus its keyword entries; a
            list, tuple, or set has no keys level. Two values shapes link when one
            has an entry the other lacks, or both share all but one entry and that
            entry's key differs (an entry whose value alone differs never links);
            linked shapes merge transitively

Key names stay in the entries rather than being abstracted: with no key anchor,
every two-string dict in the tree would merge. A group of ``--min-count`` members or
more is reported once: as a values cluster when every member has one values shape,
else as a keys cluster. Skipped: a cluster whose members are all direct elements of
one container (a table already shares its definition), a cluster whose every member
lies inside members of one larger cluster, and a member whose span carries any
``# reuse-ok`` marker (an outer node's marker covers the nodes inside it). Each
cluster prints a ``## skeleton: N members`` header (entries some members lack in
``[...]``), its distinct exact variants and the most common one, up to six varying
slots with their values (``absent`` counts members without it), the roots and files
spanned, and up to five ``path:line`` samples, most members first. The default and
diff scopes report a cluster when a member touches a changed line; ``--spans`` then
keeps the clusters whose spanned roots satisfy every term (a cross-root cluster is a
lead for a shared fixture or builder rather than a file-local constant).

Origin: 2026-11-24 /tidy question "what picks up a duplicate refactoring", after
``_AsyncFileWriteSession._aserialize`` restated ``alist``.
2026-12-14: specialized variants, idiom rows, and tiers, after a name-based sweep
produced 23 leads and no real restatements.

Run:

    python .claude/skills/tidy/reuse_scan.py
    python .claude/skills/tidy/reuse_scan.py --all --counts
    python .claude/skills/tidy/reuse_scan.py --all --tests
    python .claude/skills/tidy/reuse_scan.py --all --tests --helper gen_non_null
    python .claude/skills/tidy/reuse_scan.py --diff-file .claude/tidy-scope.diff
    python .claude/skills/tidy/reuse_scan.py --all --tests --shapes
    python .claude/skills/tidy/reuse_scan.py --all --shapes examples
    python .claude/skills/tidy/reuse_scan.py --all --tests --shapes --spans mixed
    python .claude/skills/tidy/reuse_scan.py --all --tests --shapes --spans riko,mixed
"""

from __future__ import annotations

import argparse
import ast
import builtins
import sys
from collections import Counter, defaultdict
from itertools import chain
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

sys.path.insert(0, str(Path(__file__).parent))

from reuse_idioms import gen_idiom_helpers
from reuse_index import (
    MAX_STATEMENTS,
    MIN_SIZE,
    ROOT,
    SITE_ROOTS,
    SKIP_FIELDS,
    TEST_ROOTS,
    Helper,
    Node,
    Source,
    gen_helpers,
    gen_paths,
    get_bound,
    get_ok_names,
    get_roots,
    is_reachable,
    load_source,
    resolve_diff,
)
from reuse_library import gen_library_helpers
from reuse_shapes import MIN_COUNT, SHAPE_MIN_SIZE, Spans, report_shapes, scan_shapes

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

type Env = dict[str, str]
type Position = tuple[int, int]
type Kind = type | tuple[type, ...]
type Bodies = dict[tuple[Path, Position, Position], tuple[str, bool]]

_HOLE = "?..."
_COMPREHENSION_TAGS = {ast.ListComp: "as list(...)", ast.SetComp: "as set(...)"}
BUILTINS = frozenset(dir(builtins))


class Match(NamedTuple):
    """One site that restates a helper's body."""

    helper: Helper
    source: Source
    line: int
    end: int
    bindings: tuple[str, ...]
    tags: tuple[str, ...]

    @property
    def key(self) -> tuple[str, Path, int]:
        return self.helper.where, self.source.path, self.line


def get_scope_locals(tree: ast.Module) -> dict[int, frozenset[str]]:
    """Gets, per node id, the local names of the function enclosing it."""
    scopes: dict[int, frozenset[str]] = {}

    def visit(node: ast.AST, names: frozenset[str]) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            body = node.body if isinstance(node.body, list) else [node.body]
            params = {
                arg.arg for arg in ast.walk(node.args) if isinstance(arg, ast.arg)
            }
            names = names | params | get_bound(body)

        scopes[id(node)] = names

        for child in ast.iter_child_nodes(node):
            visit(child, names)

    visit(tree, frozenset())
    return scopes


class Matcher:
    """Matches one helper's pattern against site nodes of one source."""

    def __init__(self, helper: Helper, site: Source, scopes: dict[int, frozenset[str]]):
        self.helper = helper
        self.site = site
        self.scopes = scopes
        self.wild = {name: f"?{i}" for i, name in enumerate(helper.params)}
        self.captured: dict[str, Sequence[ast.AST]] = {}

    def get_origin(self, name: str, origins: dict[str, str]) -> str:
        return origins.get(name) or (f"builtins.{name}" if name in BUILTINS else name)

    def match_name(self, pat: ast.Name, node: ast.AST, env: Env) -> bool:
        if pat.id in self.wild:
            matched = isinstance(node, ast.expr) and self.capture(
                self.wild[pat.id], [node], ast.unparse(node), env
            )
        elif pat.id in self.helper.bound:
            matched = isinstance(node, ast.Name) and self.bind(pat.id, node.id, env)
        else:
            local = isinstance(node, ast.Name) and node.id in self.scopes.get(
                id(node), frozenset()
            )
            matched = (
                isinstance(node, ast.Name)
                and node.id == pat.id
                and not local
                and self.get_origin(pat.id, self.helper.source.origins)
                == self.get_origin(node.id, self.site.origins)
            )

        return matched

    def capture(self, key: str, nodes: Sequence[ast.AST], text: str, env: Env) -> bool:
        self.captured.setdefault(key, nodes)
        return env.setdefault(key, text) == text

    def bind(self, pat: str, name: str, env: Env) -> bool:
        key = f"@{pat}"
        taken = {v for k, v in env.items() if k.startswith("@") and k != key}
        return name not in taken and env.setdefault(key, name) == name

    def match(self, pat: ast.AST, node: ast.AST, env: Env) -> bool:
        if isinstance(pat, ast.Name):
            matched = self.match_name(pat, node, env)
        elif isinstance(pat, ast.arg) and pat.arg in self.helper.bound:
            matched = isinstance(node, ast.arg) and self.bind(pat.arg, node.arg, env)
        elif type(pat) is not type(node):
            matched = False
        else:
            matched = all(
                self.match_field(getattr(pat, field), getattr(node, field, None), env)
                for field in pat._fields
                if field not in SKIP_FIELDS
            )

        return matched

    def match_field(self, pat: object, node: object, env: Env) -> bool:
        match pat:
            case [ast.Expr(value=ast.Constant(value=value))] if value is ...:
                is_hole = True
            case _:
                is_hole = False

        if is_hole and isinstance(node, list):
            stmts = [n for n in node if isinstance(n, ast.stmt)]
            text = ast.unparse(ast.Module(body=stmts, type_ignores=[]))
            matched = bool(node) and len(stmts) == len(node)
            matched = matched and self.capture(_HOLE, stmts, text, env)
        elif isinstance(pat, list) and isinstance(node, list):
            matched = len(pat) == len(node) and all(
                self.match_field(p, n, env) for p, n in zip(pat, node, strict=True)
            )
        elif isinstance(pat, ast.AST) and isinstance(node, ast.AST):
            matched = self.match(pat, node, env)
        else:
            matched = pat == node

        return matched

    def match_run(self, nodes: Sequence[Node]) -> Env | None:
        env: Env = {}
        self.captured = {}

        match self.helper.pattern, nodes:
            case [ast.GeneratorExp() as pat], [ast.ListComp() | ast.SetComp() as node]:
                matched = all(
                    self.match_field(getattr(pat, field), getattr(node, field), env)
                    for field in pat._fields
                )
            case pattern, _:
                matched = len(nodes) == len(pattern) and all(
                    self.match(pat, node, env)
                    for pat, node in zip(pattern, nodes, strict=True)
                )

        return env if matched else None

    def is_leaky(self, env: Env) -> bool:
        """Checks whether a capture mentions a site name the pattern binds."""
        bound = {name: key for key, name in env.items() if key.startswith("@")}
        wild = {**self.wild, "...": _HOLE}
        sees = {(wild.get(param), f"@{name}") for param, name in self.helper.sees}
        return any(
            isinstance(name, ast.Name)
            and name.id in bound
            and (key, bound[name.id]) not in sees
            for key, nodes in self.captured.items()
            for node in nodes
            for name in ast.walk(node)
        )


def get_head(node: ast.AST, params: tuple[str, ...] = ()) -> str | None:
    """Gets the fixed callee name a call starts with; ``None`` matches any head."""
    match node:
        case ast.Call(func=ast.Name(id=name)) if name not in params:
            head = name
        case ast.Call(func=ast.Attribute(attr=name)):
            head = f".{name}"
        case ast.Expr(value=value) | ast.Assign(value=value) | ast.Return(value=value):
            head = None if value is None else get_head(value, params)
        case _:
            head = None

    return head


def gen_blocks(tree: ast.AST) -> Iterator[list[ast.stmt]]:
    for node in ast.walk(tree):
        for field in ("body", "orelse", "finalbody"):
            block = getattr(node, field, None)

            if isinstance(block, list) and block and isinstance(block[0], ast.stmt):
                yield block


def get_location(path: Path, nodes: Sequence[Node]) -> tuple[Path, Position, Position]:
    first, last = nodes[0], nodes[-1]
    end = (last.end_lineno or last.lineno, last.end_col_offset or 0)
    return path, (first.lineno, first.col_offset), end


def get_whole_bodies(helpers: list[Helper]) -> Bodies:
    """Gets each helper's name and color keyed by its pattern's path and position."""
    return {
        get_location(helper.source.path, helper.pattern): (helper.name, helper.is_async)
        for helper in helpers
    }


def gen_matches(
    helpers: list[Helper],
    sources: list[Source],
    lines: dict[Path, set[int]] | None,
    bodies: Bodies,
) -> Iterator[Match]:
    by_key: dict[tuple[int, Kind, str | None], list[Helper]] = defaultdict(list)

    for helper in helpers:
        root = helper.pattern[0]
        head = get_head(root, helper.params)
        size = 0 if helper.is_expr else len(helper.pattern)
        shape = type(root) if helper.is_expr else tuple(map(type, helper.pattern))
        by_key[(size, shape, head)].append(helper)

    for site in sources:
        wanted = None if lines is None else lines.get(site.path)

        if lines is not None and not wanted:
            continue

        scopes = get_scope_locals(site.tree)
        runs: list[tuple[bool, Sequence[Node]]] = [
            (True, [node]) for node in ast.walk(site.tree) if isinstance(node, ast.expr)
        ]
        runs.extend(
            (False, block[i : i + size])
            for block in gen_blocks(site.tree)
            for size in range(1, MAX_STATEMENTS + 1)
            for i in range(len(block) - size + 1)
        )

        for is_expr, nodes in runs:
            start = nodes[0].lineno
            end = nodes[-1].end_lineno or start

            if wanted is not None and not wanted.intersection(range(start, end + 1)):
                continue

            size = 0 if is_expr else len(nodes)
            kind, head = type(nodes[0]), get_head(nodes[0])
            kinds = (kind, ast.GeneratorExp) if kind in _COMPREHENSION_TAGS else (kind,)
            kinds = kinds if is_expr else (tuple(map(type, nodes)),)
            candidates = [
                helper
                for each in kinds
                for key in dict.fromkeys((None, head))
                for helper in by_key.get((size, each, key), [])
            ]

            for helper in candidates:
                match = check_site(helper, site, nodes, scopes, bodies, (start, end))

                if match is not None:
                    yield match


def check_site(
    helper: Helper,
    site: Source,
    nodes: Sequence[Node],
    scopes: dict[int, frozenset[str]],
    bodies: Bodies,
    span: tuple[int, int],
) -> Match | None:
    start, end = span
    own = site.path == helper.source.path and start in helper.span
    matcher = Matcher(helper, site, scopes)
    env = None if own else matcher.match_run(nodes)
    env = env if env is not None and is_reachable(site, helper) else None
    env = None if env is None or matcher.is_leaky(env) else env
    ok = None if env is None else get_ok_names(site, start, end)
    found = None

    if env is not None and not (ok and ({"*", helper.name} & ok)):
        tags = []
        other, is_async = bodies.get(get_location(site.path, nodes), (None, False))

        if other is not None and other != helper.name:
            kind = "color twin" if is_async != helper.is_async else "duplicate helper"
            tags.append(f"{kind} {other}")

        if helper.is_literal:
            tags.append("shared literal: name a constant")

        if isinstance(helper.pattern[0], ast.GeneratorExp) and isinstance(
            nodes[0], (ast.ListComp, ast.SetComp)
        ):
            tags.append(_COMPREHENSION_TAGS[type(nodes[0])])

        if helper.name.startswith("_") and site.path != helper.source.path:
            tags.append("private: promote?")

        bindings = tuple(
            " ".join(f"{k}={v}".replace("\n", "; ").split())
            for k, v in sorted(env.items())
            if k[0] == "?"
        )
        found = Match(helper, site, start, end, bindings, tuple(tags))

    return found


def scan(args: argparse.Namespace) -> list[Match]:
    sources = [
        s for s in map(load_source, gen_paths(*get_roots(args))) if s is not None
    ]
    helpers = [
        helper
        for helper in chain(
            gen_helpers(sources, args.min_size, args.tests),
            gen_idiom_helpers(sources, args.min_size),
            gen_library_helpers(args.min_size) if "riko" in get_roots(args) else (),
        )
        if not args.helper or helper.name in args.helper
    ]
    bodies = get_whole_bodies(helpers)

    if args.all:
        matches = list(gen_matches(helpers, sources, None, bodies))
        print(f"helpers indexed: {len(helpers)}", file=sys.stderr)
    else:
        lines = resolve_diff(args)
        changed = [h for h in helpers if lines.get(h.source.path, set()) & set(h.span)]
        new_code = list(gen_matches(helpers, sources, lines, bodies))
        new_helper = list(gen_matches(changed, sources, None, bodies))
        seen = {m.key for m in new_code}
        matches = new_code + [m for m in new_helper if m.key not in seen]
        print(
            f"helpers indexed: {len(helpers)}; changed: {len(changed)}; "
            f"new-code matches: {len(new_code)}; "
            f"new-helper matches: {len(matches) - len(new_code)}",
            file=sys.stderr,
        )

    return matches


def report(matches: list[Match], counts_only: bool) -> None:
    grouped: dict[str, list[Match]] = defaultdict(list)
    ranked = sorted(matches, key=lambda m: m.helper.tier == "exact")
    matches = list({m.key: m for m in ranked}.values())

    for match in matches:
        grouped[match.helper.where].append(match)

    order = sorted(grouped, key=lambda where: (-len(grouped[where]), where))

    for where in order:
        group = sorted(grouped[where], key=lambda m: (str(m.source.path), m.line))
        helper = group[0].helper
        print(f"## {helper.name} ({where}): {len(group)} matches")

        if not counts_only:
            for m in group:
                path = m.source.path.relative_to(ROOT)
                note = (m.helper.note,) if m.helper.note else ()
                tags = f" [{'; '.join((m.helper.tier, *note, *m.tags))}]"
                text = m.source.lines[m.line - 1].strip()[:90]
                print(
                    f"{path}:{m.line}: could use {helper.name}"
                    f"({', '.join(m.bindings)}){tags} | {text}"
                )

    tags = Counter(tag.partition(" ")[0] for m in matches for tag in m.tags)
    tiers = Counter(m.helper.tier for m in matches)
    print(
        f"matches: {len(matches)} across {len(grouped)} helpers; "
        f"tiers: {dict(tiers)}; tags: {dict(tags)}",
        file=sys.stderr,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(__doc__ or "").split("\n\n")[0].strip(),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--all", action="store_true")
    group.add_argument("--staged", action="store_true")
    group.add_argument("--since")
    group.add_argument("--diff-file")
    parser.add_argument("--tests", action="store_true")
    parser.add_argument("--min-size", type=int, default=MIN_SIZE)
    parser.add_argument("--helper", action="append", default=[])
    parser.add_argument("--counts", action="store_true")
    parser.add_argument("--shapes", action="store_true")
    parser.add_argument("--shape-min-size", type=int, default=SHAPE_MIN_SIZE)
    parser.add_argument("--min-count", type=int, default=MIN_COUNT)
    parser.add_argument("--all-callees", action="store_true")
    parser.add_argument("--spans", type=Spans.parse)
    parser.add_argument("roots", nargs="*", choices=(*SITE_ROOTS, *TEST_ROOTS))
    args = parser.parse_args(argv)

    if args.spans is not None and not args.shapes:
        parser.error("--spans needs --shapes")

    if args.shapes:
        clusters = scan_shapes(args)
        report_shapes(clusters)
        found = bool(clusters)
    else:
        matches = scan(args)
        report(matches, args.counts)
        found = bool(matches)

    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
