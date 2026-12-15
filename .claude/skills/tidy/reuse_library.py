"""
Index stdlib and dependency functions for reuse_scan.py.

Purpose: catch riko code that restates a library function, such as a loop an AnyIO or
``contextlib`` helper already is. riko's own helpers are indexed by reuse_index.py; this
module adds the libraries riko builds on.

Libraries: ``LIBRARIES`` names public modules: pure-Python stdlib modules riko's code
leans on, and the runtime dependencies it imports most (meza, AnyIO, attrs, networkx,
dateutil, ...). ``WALKED`` packages also contribute every public submodule (no
``_``-prefixed part, no tests) outside ``SKIPPED_MODULES``. Each public function a
module exposes is indexed, re-exports included (``anyio.create_task_group`` is defined
in ``anyio._core``), under its first public name; a function reached through several
names is indexed once. Only Python functions with source count: C builtins
(``itertools``, ``operator``) have no body to match, which is what the
``itertools.chain`` idiom row in reuse_idioms.py is for. networkx is left out: three
riko files import it, and its 339 indexed bodies doubled the sweep's runtime for no lead
(2026-12-14).

Helpers: each function body goes through the same ``gen_built_helpers`` as a riko
helper, so the shapes, specialized variants, and size floor in reuse_scan.py's
docstring apply. Names in a library body resolve against its defining module, so a
site matches only when it uses the same builtins and the same imports. Library
helpers are kept only when a ``riko`` root is scanned; no import layer bars them.

Output: a library lead prints the function's public dotted name
(``package.module.name``) where a riko lead prints ``path:line``, in the ``idiom`` tier
with a ``library call`` note: swapping in a library call adds an import and must still
shrink the code, so it is always a judgment call. Mark a deliberate copy with
``# reuse-ok: name`` like any other.

Origin: 2026-12-14, the user asked that tidy's function check use stdlib, riko, and the
libraries riko leans on. First whole-tree run: three leads, all meza's
``use_keys_from`` (the dict key-subset filter already listed as a shape lead); triage
dropped them by skipping ``meza.unicsv``, so the index prints no lead on that tree.
"""

from __future__ import annotations

import ast
import importlib
import inspect
import pkgutil
import sys
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING

sys.path.insert(0, str(Path(__file__).parent))

from reuse_index import Helper, Source, build_origins, gen_built_helpers

if TYPE_CHECKING:
    from collections.abc import Iterator
    from types import FunctionType, ModuleType

LIBRARIES = (
    "base64",
    "bisect",
    "calendar",
    "codecs",
    "collections",
    "concurrent.futures",
    "contextlib",
    "copy",
    "dataclasses",
    "datetime",
    "enum",
    "fnmatch",
    "functools",
    "glob",
    "heapq",
    "html",
    "inspect",
    "io",
    "json",
    "keyword",
    "os",
    "os.path",
    "queue",
    "re",
    "shutil",
    "statistics",
    "string",
    "tempfile",
    "textwrap",
    "threading",
    "typing",
    "urllib.parse",
    "weakref",
    "asyncio",
    "anyio",
    "attrs",
    "babel",
    "click",
    "dateutil",
    "feedparser",
    "jinja2",
    "meza",
    "mezmorize",
    "pygogo",
    "requests",
    "slugify",
)
WALKED = frozenset({"anyio", "dateutil", "meza", "mezmorize", "pygogo", "slugify"})
SKIPPED_MODULES = frozenset({"meza.unicsv"})


def _is_public(name: str) -> bool:
    return not any(part.startswith("_") or part == "tests" for part in name.split("."))


def gen_modules(*names: str) -> Iterator[tuple[str, ModuleType]]:
    """Generates each importable public module, walking the ``WALKED`` packages."""
    for name in names:
        try:
            module = importlib.import_module(name)
        except ImportError:
            module = None

        walked = name in WALKED and module is not None
        infos = pkgutil.walk_packages(module.__path__, f"{name}.") if walked else ()
        subnames = [
            info.name
            for info in infos
            if _is_public(info.name) and info.name not in SKIPPED_MODULES
        ]

        if module is not None:
            yield name, module

        for subname in subnames:
            try:
                yield subname, importlib.import_module(subname)
            except ImportError:
                pass


def gen_functions(module: ModuleType) -> Iterator[tuple[str, FunctionType]]:
    """Generates each public Python function ``module`` exposes, re-exports included."""
    names = getattr(module, "__all__", None) or dir(module)

    for name in names:
        value = getattr(module, name, None)

        if _is_public(name) and inspect.isfunction(value):
            yield name, inspect.unwrap(value)


@cache
def load_library_source(path: str, module: str) -> Source | None:
    """Loads a library file as a source whose names resolve in its defining module."""
    try:
        text = Path(path).read_text()
        tree = ast.parse(text)
    except (OSError, SyntaxError, UnicodeDecodeError):
        found = None
    else:
        origins = build_origins(tree, module, Path(path))
        found = Source(Path(path), module, tree, text.splitlines(), origins)

    return found


def _find_definition(source: Source, func: FunctionType):
    line = func.__code__.co_firstlineno
    return next(
        (
            node
            for node in ast.walk(source.tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name == func.__name__
            and line <= node.lineno <= line + len(node.decorator_list)
        ),
        None,
    )


def gen_library_helpers(min_size: int, *names: str) -> Iterator[Helper]:
    """Generates one helper per indexed body of each public library function."""
    seen: set[tuple[str, int]] = set()

    for public, module in gen_modules(*(names or LIBRARIES)):
        for name, func in gen_functions(module):
            path = inspect.getsourcefile(func)
            key = (path or "", func.__code__.co_firstlineno)
            defining = getattr(func, "__module__", None) or public
            fresh = key not in seen and path is not None
            source = load_library_source(path, defining) if fresh else None
            node = None if source is None else _find_definition(source, func)
            seen.add(key)

            if source is not None and node is not None:
                home = source._replace(module=public)

                for helper in gen_built_helpers(home, node, min_size):
                    note = "; ".join(filter(None, ("library call", helper.note)))
                    yield helper._replace(name=name, tier="idiom", note=note)
