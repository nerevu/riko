# vim: sw=4:ts=4:expandtab
"""
Provides the riko test suite and its shared helpers.

Placing a test takes two lookups. A case that asserts only what the type checker
reports is not a pytest test: it goes in ``typing/valid`` when the checker accepts it
(an ``assert_type`` call) or in ``typing/invalid`` when it rejects it (read the value
on its own line, then assign it on a line carrying a rule-scoped pyright ignore).
Pytest never collects that folder.

1. Tier, first match wins: ``functional`` when the test runs a CLI command, an
   ``examples`` pipeline, or a stored fixture workflow end to end; ``public`` when
   it uses only supported names (the stable, extension, and typing surfaces);
   ``internal`` otherwise. A code-generator check that sweeps every fixture stays
   with the generator in ``internal``, and so does the sweep that runs each stored
   workflow's typed probe module against its document
   (``internal/test_codegen.py::TestWorkflowProbes::test_probe_matches_document``).
2. File: find the subject (the riko name whose behavior the test asserts) in that
   tier's index, the ``__init__.py`` docstring of its folder. Each subject has
   exactly one file. When the subject is missing, add its ``Test<Subject>`` class
   to the closest file. Each tier's ``__init__.py`` is generated whole from those
   classes, so run ``manage codegen --tests`` and never edit it by hand.

Before adding a test, search every tier and the doctests for the behavior it
asserts (the setting, error, or outcome, not just the subject's name); the tidy
overlap scanner finds a test's current home. Add a test only for a behavior no
existing test asserts; a behavior already asserted at another level (say, end to
end through ``Pipeline``) needs no lower-level twin unless that twin checks
something the other cannot reach.

Inside a file, every test belongs to a ``Test<Subject>`` class (its async twin,
``TestAsync<Subject>``, follows it). Twenty-one classes are named for a concept that
spans several riko names instead: ``TestOverloadTypes``, ``TestTimeouts``,
``TestWorkflowFields``, ``TestWorkflowFixtures``, ``TestRequireGuards``,
``TestAsyncOperatorLaziness``, ``TestSyncPipeAsyncInput``, ``TestImportSurface``,
``TestConfigCodegen``, ``TestMeza``, ``TestExamplePipelines``, ``TestConsoleScripts``,
``TestDoctestSkips``, ``TestCapabilityFlags``, ``TestBareDecorator``,
``TestModuleClose``, ``TestAppendFraming``, ``TestFailurePropagation``,
``TestMixedInput``, ``TestLastWins``, and ``TestTruthiness``; every other class takes a
riko name. Helpers sit directly above the one class that uses them, at the top of the
file when several classes do, or in a ``tests/_*.py`` module when several files do.
Module-level constants are the exception: every one except a ``pytest.param`` table sits
at the top of the file, private names first, with any helper a constant needs above
them. Code repeated inline three or more times becomes one such helper. Within a class,
behavior tests come first, then rejection tables, then strict-xfail tripwires. A
regression test goes in its subject's class; a tripwire goes where the real test will
live once it flips. A strict xfail names the exception it fails with today in
``raises=``, so a setup error cannot satisfy it.

Tests that share setup and assertion and differ only in data are one
parametrized test, and a new case of an existing shape is a row, not a method.
Keep the table as a module-level constant above its class, one
``pytest.param(..., id="kebab-id")`` per row, each on one line where it fits:
name long or repeated values once and drop the trailing comma from a row that
fits. An ``ids=[...]`` list is fine only when the values and the ids fit
together on one line, e.g. ``parametrize("v", [a, b], ids=["one", "two"])``. An
inline table spanning several lines counts against a ceiling recorded in
``pyproject.toml`` until it moves to a module-level table. A test whose name
states a distinct rule stays its own test, as do sync and async twins. Folding
tests should leave the file shorter; if it grows, compact the rows.

Tests standardize so they can share. An id, module name, key, or value the test
never refers to is arbitrary, so align it with the shared form and let one constant
or helper serve every site. A shared definition goes in the most widely shared test
module its imports allow (this file, else the lowest ``tests/_*.py``), after
checking riko for an existing equivalent. Shared constants use immutable types:
``freeze(...)`` for rows and mappings, frozen node definitions, and tuples.

A fixture holds only what its test reads plus what the code under test requires of
its input, so a rule added elsewhere never grows it. A validator test is the
exception: a case that expects a problem breaks exactly that rule, and a case that
expects none breaks no rule, so each case isolates one rule and a later rule cannot
change what an earlier case shows.

Every bound a test sets (``mark.timeout``, ``fail_after``, a ``wait``/``join``/
``result`` timeout, and the ``timeout``/``faulthandler_timeout`` globals in
``pyproject.toml``) is the smallest feasible value, never a round guess: measure the
worst ``call`` time over three ``pytest -n auto --durations=0`` runs and take the
smallest of 1, 2, 3, 5, 8, 10, 15, 20, 30 seconds that is at least five times it, with a
floor of 1 second. Every bound in a ``tests/_*.py`` helper sits on the same ladder. An
inner bound stays below its outer one. A value that is the test's subject
(``shutdown_timeout=0.05``) is not a bound, and a ``wait``/``join`` inside a fake the
test defines is blocking work under test, not a bound, so it is off the ladder. A
``timeout`` marker is a backstop for a true hang (``tests/_timeouts.py``): a test
guarding "this stops promptly" blocks for longer than its elapsed-time assertion but
shorter than the backstop, so a regression fails the assertion instead. A ``timeout``
marker never equals the backstop, which already applies. Every ``subprocess`` call sets
``timeout=``. An ``async def`` test awaits something; otherwise it is a plain ``def``.

Files start coarse. ``manage lint --tests`` fails a file longer than the longest
recorded in ``pyproject.toml``, a ceiling that ratchets down to 2000 lines as files
split. Before splitting one past about 2000 lines, move out what
belongs elsewhere and trim its overlaps; if it is still over, move its largest
subject row, with the rows that share its concept, into the tier file that already
owns that concept when the two stay under 2000 lines together, or else into a file
named for that concept (``test_write.py`` came out of ``test_pipeline.py``); the tidy
``move_tests.py --plan-split`` lists the candidate files. Merge one under about 300
lines into the neighbor ``manage lint --tests`` names. A split or merge ends with
an overlap check across the files it touched and their tier: each moved test asserts
the subject its new row names, no test repeats another's input and outcome (in either
file, the other tiers, or a doctest), no class left behind belongs with the moved
row, and every helper sits where the helper rule above puts it now that its users
changed.
"""

from __future__ import annotations

import copy
import os
import pickle  # noqa: S403
import subprocess
import sys
from importlib.util import find_spec
from typing import TYPE_CHECKING, Any

import pytest

from riko.bado._backend import is_sync
from riko.base._funcutils import resolve_default
from riko.base._paths import ROOT_DIR
from riko.base._paths import TESTS_DIR as TESTS_DIR
from riko.types._frozendict import freeze

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from riko.runtime._pipeline import Pipeline
    from riko.types._feed import _ItemEnvelope
    from riko.types._streams import Item, Items

SCRIPT_TIMEOUT = 5
X_ROWS = freeze([{"x": 1}, {"x": 2}])
X_ROW = X_ROWS[:1]
TWO_NODES = freeze([{"id": "a", "name": "fetch"}, {"id": "b", "name": "filter"}])
FAN_IN_WIRES = freeze([["a", "u"], ["b", "u", "in:1"]])
OUT_MODULE = freeze({"id": "_OUTPUT", "type": "output", "conf": {}})

FAN_IN_MODULES = freeze(
    [
        {"id": "a", "name": "fetch"},
        {"id": "b", "name": "fetch"},
        {"id": "u", "name": "union"},
    ]
)

FAN_IN_DAG = freeze({"modules": FAN_IN_MODULES, "wires": FAN_IN_WIRES})

TRANSACTIONS = (
    {
        "Account": "Checking",
        "Date": "2024-01-01",
        "Amount": "100.00",
        "Description": "Acme",
        "Reference": "Widget",
        "Row": "1",
    },
    {
        "Account": "Checking",
        "Date": "2024-01-02",
        "Amount": "-50.00",
        "Description": "Store",
        "Reference": "Refund",
        "Row": "2",
    },
)


def pickle_round_trip[T](value: T) -> T:
    """Rebuilds ``value`` from its pickled bytes."""
    return pickle.loads(pickle.dumps(value))  # noqa: S301


ROUND_TRIPS = [
    pytest.param(pickle_round_trip, id="pickle"),
    pytest.param(copy.copy, id="copy"),
    pytest.param(copy.deepcopy, id="deepcopy"),
]


skipif_sync = pytest.mark.skipif(is_sync, reason="async support not available")


def async_test(f):
    """Shortcut to apply multiple pytest markers at once."""
    f = pytest.mark.anyio(f)
    f = skipif_sync(f)
    return f


def strict_xfail(raises: type[BaseException], reason: str) -> pytest.MarkDecorator:
    """Builds a strict xfail mark that expects ``raises`` for the pending ``reason``."""
    return pytest.mark.xfail(strict=True, raises=raises, reason=reason)


def is_installed(module: str) -> bool:
    """Check whether *module* is importable in this environment."""
    return find_spec(module) is not None


def get_values(stream: Iterable[Mapping[str, Any]], key: str) -> list[Any]:
    """Gets each item's ``key`` value from ``stream``, ``None`` where it is absent."""
    return [item.get(key) for item in stream]


def as_dicts(items: Iterable[Item]) -> list[dict[str, object]]:
    """Gets a plain ``dict`` copy of each of ``items``, in order."""
    return [dict(item) for item in items]


def get_envelope_values[T](envelopes: Iterable[_ItemEnvelope[T]]) -> list[T]:
    """Gets the value each of ``envelopes`` carries, in order."""
    return [envelope.value for envelope in envelopes]


def tag_db(item: Item, db: int) -> dict[str, object]:
    """Gets a copy of ``item`` tagged with the ``db`` resource value."""
    return {**item, "db": db}


def first_in_open(pipeline: Pipeline, seed: Items | None = None) -> object:
    """Gets the first item of a ``pipeline.open(seed)`` run, leaving it early."""
    with pipeline.open(seed) as stream:
        return next(stream)


def run_python(
    *args: str, hash_seed: str | None = None, check: bool = True, **kwargs: Any
) -> subprocess.CompletedProcess[str]:
    """
    Runs ``python *args`` from the checkout root and returns the finished process.

    The run captures text output, raises on a nonzero exit unless ``check`` is
    false, and is killed after ``SCRIPT_TIMEOUT`` seconds; ``kwargs`` override
    the other ``subprocess.run`` options.
    ``hash_seed`` sets ``PYTHONHASHSEED`` for the child.
    """
    seed = resolve_default(hash_seed, fallback={"PYTHONHASHSEED": hash_seed})
    options = {
        "capture_output": True,
        "cwd": ROOT_DIR,
        "env": os.environ | seed,
        "text": True,
        "timeout": SCRIPT_TIMEOUT,
    }
    return subprocess.run([sys.executable, *args], check=check, **options | kwargs)
