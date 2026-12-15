"""
Lists new names that invent vocabulary where a precedent already names the thing.

Usage:
    python .claude/skills/tidy/precedent_scan.py --diff-file .claude/tidy-scope.diff
    python .claude/skills/tidy/precedent_scan.py --all

Names: functions, classes, parameters, module- and class-level assignments, and
``self.x`` attribute stores under ``riko/``, skipping any name the last release tag
already defines under ``riko/`` (a released name needs a changelog rename; an
unreleased one renames freely).

Sections (each lead is ``path:line: precedent section name: detail``):

    noun      close used as a noun (``start_close``, ``_closes``, ``PassingClose``),
              or owner wording about closing (``close_owner``, ``_owning_closes``):
              close is a verb only, the noun is "closer", and nothing "owns" a close.
    delegate  a method that forwards its parameters to a held object's public method
              under another name (``queue_callback`` -> ``self._stack.callback``,
              ``AsyncExecution._queue_work`` -> ``self._driver.push_work_callback``):
              the callee's name is the precedent, whether it comes from the stdlib, a
              dependency, or riko. Container methods (``get``, ``append``, ...) are
              skipped: forwarding to them is storage, not a rename. So is a method
              whose class already defines the callee's name, one named the callee
              plus a ``_<qualifier>`` suffix (``resolve_inputs`` -> ``resolve``), and
              one forwarding a local it bound from a call (the callee gets a derived
              value, not the caller's arguments).
    alias     a module- or class-level name bound to an imported callable under
              another name (``start_root_task = asyncio.create_task``): call it by its
              own name.
    ruled     a name a precedent ruling already settled (``PRECEDENTS``), with the
              ruling it breaks.

Each lead is a judgment call: rename to the precedent, or keep the name and say why in
the ruling record (a kept ``ruled`` row is dropped from ``PRECEDENTS``; a name kept
against any section goes in ``KEPT`` with its reason). With ``--diff-file`` (tidy's
scope), only names on added lines print; ``--all`` (the architect sweep) prints every
unreleased name. ``--released`` flips the name filter to the names the last release
defines, for a one-off sweep of shipped vocabulary (renaming one needs a changelog
entry). ``--all --rev REV`` scans ``riko/`` as it stood at ``REV`` (extracted into a
temp folder), to measure recall on names a mid-rename working tree has already
dropped. It always exits 0.

Origin: 2026-12-14 precedent sweep (41 invented names found by hand against contextlib,
AnyIO, multiprocessing, and riko's released vocabulary). On that tree (2026-12-14)
it prints 28 leads: 27 name a row of that sweep, and 1 does not
(``_probe_reencoder_close``). The sweep's rows it misses (``Driver.enter``,
``run_async``, the ``CapacityLimiter`` counters, the deadline flags) need knowing what
the code does, so they stay check 1's hand check. Library vocabulary enters through the
callee a ``delegate`` lead forwards to, the import an ``alias`` lead rebinds, and the
``PRECEDENTS`` rows; matching names token by token against stdlib, dependency, and
released riko names was tried first and dropped (every hit was noise).
"""

from __future__ import annotations

import argparse
import ast
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

from mistake_scan import GENERATED, GIT, ROOT, changed_lines, git, load_diff

if TYPE_CHECKING:
    from collections.abc import Iterator

type Definition = ast.FunctionDef | ast.AsyncFunctionDef

DESCRIPTION = "List new names that invent vocabulary a precedent already names."
FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
WORD = re.compile(r"[A-Z]?[a-z0-9]+|[A-Z]+(?![a-z])")
CLOSE_MODIFIERS = frozenset({"a", "aauto", "auto", "maybe", "on"})
CLOSERS = frozenset({"aclose", "close", "closer", "closers", "closes", "closing"})
OWNERS = frozenset({"owned", "owner", "owners", "owning", "owns"})
CONTAINER_METHODS = frozenset(
    {
        "add",
        "append",
        "clear",
        "copy",
        "discard",
        "extend",
        "get",
        "insert",
        "items",
        "keys",
        "pop",
        "remove",
        "set",
        "setdefault",
        "values",
        "wait",
    }
)
SKIPPED_METHODS = re.compile(r"^(__\w+__|visit_\w+)$")
KEPT = {
    ("riko/bado/_concurrent.py", "window"): (
        "batch size of the fixed-window helper the lazy ordered window replaces"
    )
}


class Precedent(NamedTuple):
    """One settled ruling: names it covers, the precedent, and where it was ruled."""

    pattern: re.Pattern[str]
    kinds: frozenset[str]
    precedent: str
    ruling: str


PRECEDENTS = (
    Precedent(
        re.compile(r"^_?a?map_unordered$"),
        frozenset({"def"}),
        "imap_unordered (multiprocessing.pool.Pool)",
        "lazy pool maps, 2026-12-14",
    ),
    Precedent(
        re.compile(r"^_?a?map_ordered$"),
        frozenset({"def"}),
        "imap (multiprocessing.pool.Pool)",
        "lazy pool maps, 2026-12-14",
    ),
    Precedent(
        re.compile(r"^window$"),
        frozenset({"param"}),
        "buffer (an items-held bound; Executor.map(buffersize=))",
        "read-ahead bound, 2026-12-14",
    ),
    Precedent(
        re.compile(r"(^|_)holders?(_|$)"),
        frozenset({"param", "attribute", "assign"}),
        "borrower (anyio.CapacityLimiter.acquire_on_behalf_of)",
        "thread budget vocabulary, 2026-12-14",
    ),
    Precedent(
        re.compile(r"^(reserve|restore)$"),
        frozenset({"def"}),
        "acquire_on_behalf_of / release_on_behalf_of (anyio.CapacityLimiter)",
        "thread budget vocabulary, 2026-12-14",
    ),
)


class Name(NamedTuple):
    """One defined name: where, what kind, and the node that defines it."""

    path: Path
    line: int
    name: str
    kind: str


def get_words(name: str) -> list[str]:
    """Gets a name's lowercase words, splitting snake_case and CapWords."""
    return [word.lower() for word in WORD.findall(name)]


def get_noun_reason(name: str) -> str | None:
    """Gets why ``name`` uses close as a noun or owner wording, or ``None``."""
    words = get_words(name)
    nouns = any(
        word == "close" and index and words[index - 1] not in CLOSE_MODIFIERS
        for index, word in enumerate(words)
    )

    if "closes" in words or nouns:
        reason = "close used as a noun; name the closer or the action"
    elif OWNERS.intersection(words) and CLOSERS.intersection(words):
        reason = "owner wording about closing; name what closes what"
    else:
        reason = None

    return reason


def _gen_params(func: Definition) -> Iterator[ast.arg]:
    args = func.args
    yield from (*args.posonlyargs, *args.args, *args.kwonlyargs)
    yield from (arg for arg in (args.vararg, args.kwarg) if arg is not None)


def gen_names(path: Path, tree: ast.Module) -> Iterator[Name]:
    """Generates each name ``tree`` defines, with its kind."""
    tops = {id(stmt) for stmt in tree.body}
    tops.update(
        id(stmt)
        for node in ast.walk(tree)
        if isinstance(node, ast.ClassDef)
        for stmt in node.body
    )

    for node in ast.walk(tree):
        if isinstance(node, (*FUNCTIONS, ast.ClassDef)):
            yield Name(path, node.lineno, node.name, "def")

        if isinstance(node, FUNCTIONS):
            params = (
                arg for arg in _gen_params(node) if arg.arg not in {"self", "cls"}
            )
            yield from (Name(path, arg.lineno, arg.arg, "param") for arg in params)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)) and id(node) in tops:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names = (t for t in targets if isinstance(t, ast.Name))
            yield from (Name(path, node.lineno, t.id, "assign") for t in names)
        elif (
            isinstance(node, ast.Attribute)
            and isinstance(node.ctx, ast.Store)
            and isinstance(node.value, ast.Name)
            and node.value.id == "self"
        ):
            yield Name(path, node.lineno, node.attr, "attribute")


def _get_body(func: Definition) -> list[ast.stmt]:
    body = func.body
    docstring = body and isinstance(body[0], ast.Expr)
    docstring = docstring and isinstance(body[0].value, ast.Constant)
    return body[1:] if docstring else body


def _get_tail_call(stmt: ast.stmt) -> ast.Call | None:
    while isinstance(stmt, ast.If) and not stmt.orelse and len(stmt.body) == 1:
        stmt = stmt.body[0]

    value = stmt.value if isinstance(stmt, (ast.Return, ast.Expr)) else None
    value = value.value if isinstance(value, ast.Await) else value
    return value if isinstance(value, ast.Call) else None


def _is_same_name(name: str, method: str) -> bool:
    bare = name.lstrip("_")
    return method in {bare, f"a{bare}"} or bare == f"a{method}"


def get_delegate(func: Definition) -> str | None:
    """Gets the held method ``func`` renames by forwarding all its parameters to it."""
    body = _get_body(func)
    call = _get_tail_call(body[-1]) if 0 < len(body) <= 3 else None
    callee = call.func if call is not None else None
    held = callee.value if isinstance(callee, ast.Attribute) else None
    is_held = (
        isinstance(held, ast.Attribute)
        and isinstance(held.value, ast.Name)
        and held.value.id == "self"
    )
    params = {arg.arg for arg in _gen_params(func)} - {"self", "cls"}
    derived = {
        target.id
        for stmt in body[:-1]
        if isinstance(stmt, ast.Assign) and isinstance(stmt.value, ast.Call)
        for target in stmt.targets
        if isinstance(target, ast.Name)
    }
    forwarded: set[str] = set()

    for arg in [*call.args, *(k.value for k in call.keywords)] if call else ():
        value = arg.value if isinstance(arg, ast.Starred) else arg
        forwarded.update([value.id] if isinstance(value, ast.Name) else [])

    found = None

    is_whole = params <= forwarded and not derived & forwarded

    if is_held and isinstance(callee, ast.Attribute) and is_whole:
        method = callee.attr
        qualified = func.name.lstrip("_").startswith(f"{method}_")
        renamed = not (
            method.startswith("_") or qualified or _is_same_name(func.name, method)
        )

        if params and renamed and method not in CONTAINER_METHODS:
            found = f"self.{ast.unparse(held)}.{method}".replace("self.self.", "self.")

    return found


def _is_overload(func: Definition) -> bool:
    names = (ast.unparse(d).rpartition(".")[2] for d in func.decorator_list)
    return "overload" in names


def gen_delegates(path: Path, tree: ast.Module) -> Iterator[tuple[Name, str]]:
    """Generates each method that renames the held method it forwards to."""
    for node in ast.walk(tree):
        methods = node.body if isinstance(node, ast.ClassDef) else []
        defined = {func.name for func in methods if isinstance(func, FUNCTIONS)}

        for func in methods:
            is_method = isinstance(func, FUNCTIONS) and not _is_overload(func)

            if is_method and not SKIPPED_METHODS.match(func.name):
                delegate = get_delegate(func)
                method = None if delegate is None else delegate.rpartition(".")[2]

                if delegate is not None and method not in defined:
                    name = Name(path, func.lineno, func.name, "def")
                    yield name, f"{node.name}.{func.name} forwards to {delegate}"


def _gen_imported(tree: ast.Module) -> Iterator[str]:
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            yield from (
                (alias.asname or alias.name).partition(".")[0] for alias in node.names
            )


def gen_aliases(path: Path, tree: ast.Module) -> Iterator[tuple[Name, str]]:
    """Generates each top-level name bound to an imported callable's other name."""
    imported = set(_gen_imported(tree))
    blocks = [
        tree.body,
        *(n.body for n in ast.walk(tree) if isinstance(n, ast.ClassDef)),
    ]

    for stmt in (stmt for block in blocks for stmt in block):
        match stmt:
            case ast.Assign(
                targets=[ast.Name(id=target)],
                value=ast.Name() | ast.Attribute() as value,
            ):
                text = ast.unparse(value)
                root, last = text.partition(".")[0], text.rpartition(".")[2]
                is_alias = (
                    root in imported
                    and last[:1].islower()
                    and not target.isupper()
                    and not SKIPPED_METHODS.match(target)
                    and not _is_same_name(target, last)
                )

                if is_alias:
                    yield Name(path, stmt.lineno, target, "assign"), text


def get_ruled(name: Name) -> Precedent | None:
    """Gets the settled ruling ``name`` breaks, or ``None``."""
    return next(
        (
            row
            for row in PRECEDENTS
            if name.kind in row.kinds and row.pattern.search(name.name)
        ),
        None,
    )


def gen_leads(
    path: Path,
    tree: ast.Module,
    released: set[str],
    *,
    shipped: bool = False,
    root: Path = ROOT,
) -> Iterator[tuple[int, str]]:
    """
    Generates ``(line, lead)`` for each unreleased name in one file under ``root``.

    With ``shipped``, it covers only the names the last release defines instead.
    """
    rel = path.relative_to(root)
    seen: set[tuple[int, str, str]] = set()

    def is_new(name: Name, section: str) -> bool:
        key = (name.line, name.name, section)
        kept = (rel.as_posix(), name.name) in KEPT
        fresh = (name.name in released) is shipped and key not in seen and not kept
        seen.add(key)
        return fresh

    for name in gen_names(path, tree):
        reason = get_noun_reason(name.name)
        row = get_ruled(name)

        if reason is not None and is_new(name, "noun"):
            yield name.line, f"{rel}:{name.line}: precedent noun {name.name}: {reason}"

        if row is not None and is_new(name, "ruled"):
            detail = f"use {row.precedent} ({row.ruling})"
            yield name.line, f"{rel}:{name.line}: precedent ruled {name.name}: {detail}"

    for name, detail in gen_delegates(path, tree):
        if is_new(name, "delegate"):
            method = detail.rpartition(".")[2]
            lead = f"{detail}; name it {method}"
            yield (
                name.line,
                f"{rel}:{name.line}: precedent delegate {name.name}: {lead}",
            )

    for name, text in gen_aliases(path, tree):
        if is_new(name, "alias"):
            lead = f"aliases {text}; call it by its own name"
            yield name.line, f"{rel}:{name.line}: precedent alias {name.name}: {lead}"


def load_released_names() -> set[str]:
    """Loads every name the last release tag defines under ``riko/``."""
    tag = git("describe", "--tags", "--abbrev=0", check=False).strip()
    paths = git("ls-tree", "-r", "--name-only", tag, "riko", check=False).split()
    wanted = [p for p in paths if p.endswith(".py")]
    batch = "".join(f"{tag}:{p}\n" for p in wanted)
    found = subprocess.run(
        [GIT, "cat-file", "--batch"],
        cwd=ROOT,
        input=batch.encode(),
        capture_output=True,
        check=False,
    ).stdout
    names: set[str] = set()
    offset = 0

    while offset < len(found):
        header_end = found.index(b"\n", offset)
        header = found[offset:header_end].split()
        size = int(header[2]) if len(header) == 3 else 0
        text = found[header_end + 1 : header_end + 1 + size].decode(errors="replace")
        offset = header_end + 1 + (size + 1 if size else 0)

        try:
            tree = ast.parse(text)
        except SyntaxError:
            tree = ast.Module(body=[], type_ignores=[])

        names.update(n.name for n in gen_names(ROOT, tree))

    return names


def load_tree(rev: str) -> Path:
    """Loads ``riko/`` as it stood at ``rev`` into a fresh temp folder."""
    root = Path(tempfile.mkdtemp())
    archive = subprocess.run(
        [GIT, "archive", rev, "riko"], cwd=ROOT, capture_output=True, check=True
    ).stdout
    subprocess.run(["tar", "-x", "-C", str(root)], input=archive, check=True)  # noqa: S607
    return root


def parse_file(path: Path) -> ast.Module:
    """Parses one source file, as an empty module when it doesn't parse."""
    try:
        tree = ast.parse(path.read_text())
    except SyntaxError:
        tree = ast.Module(body=[], type_ignores=[])

    return tree


def gen_paths(root: Path = ROOT) -> Iterator[Path]:
    """Generates each scanned riko source path under ``root``."""
    for path in sorted((root / "riko").rglob("*.py")):
        if path.name not in GENERATED and "__pycache__" not in path.parts:
            yield path


def main(argv: list[str] | None = None) -> int:
    """Prints the precedent leads for the tree or a diff's added lines."""
    parser = argparse.ArgumentParser(description=DESCRIPTION)
    scope = parser.add_mutually_exclusive_group(required=True)
    scope.add_argument("--all", action="store_true", help="scan every unreleased name")
    scope.add_argument("--diff-file", help="a unified diff, or -")
    parser.add_argument(
        "--released",
        action="store_true",
        help="scan only the names the last release defines (renames need a changelog)",
    )
    parser.add_argument(
        "--rev", help="with --all, scan riko/ as it stood at this revision"
    )
    args = parser.parse_args(argv)

    if args.rev and not args.all:
        parser.error("--rev needs --all")

    root = load_tree(args.rev) if args.rev else ROOT
    added = None if args.all else changed_lines(load_diff(args.diff_file))
    paths = list(gen_paths(root))
    paths = paths if added is None else [path for path in paths if path in added]
    released = load_released_names() if paths else set()

    for path in paths:
        lines = None if added is None else added[path]
        tree = parse_file(path)
        leads = gen_leads(path, tree, released, shipped=args.released, root=root)

        for line, lead in leads:
            if lines is None or line in lines:
                print(lead)

    return 0


if __name__ == "__main__":
    sys.exit(main())
