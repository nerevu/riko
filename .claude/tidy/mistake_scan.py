"""
Scan riko for the defect classes past bug-fix sessions kept repairing.

Purpose: catch a new instance of a mistake class this repo has already paid to fix,
before it lands. The classes were mined from the 79 ``[FIX]`` commits (and fixups)
since v0.77.3 and the triage notes of 2026-10-05, 10-28/29, 10-30, and 10-31. Each
class's refs cite its fixes, each as ``CITE (MM-DD fix, fix; note)``: ``CITE`` is a
merged fix's 8-character sha (an integration branch, ``base_branches`` in
``.claude/land/land.toml``, reaches it) or an unmerged fix's exact subject in angle
brackets (``<[FIX] Honor an empty skip_if field name> (12-02 skip_if empty field)``),
which a rebase keeps; ``NON_BEHAVIORAL`` lists the merged fixes that changed no
behavior (typos, type errors, line length, tool config, script restores).

Rules (code, class, what it flags):

    RM101 truthiness  ``x or default`` where ``x`` is a value (``0``/``""`` valid);
                      ``x and f(x)`` that guards a value (or a lambda parameter)
                      and then reuses it
    RM102 truthiness  ``if x:`` / ``if not x:`` / a comprehension ``if x`` on a
                      value-like name (bound by a walrus included); ``bool(x)`` or
                      ``not x`` on one inside an expression
    RM103 stopiter    one-argument ``next(it)`` in a generator, outside ``try``
    RM201 hash-order  builtin ``hash()``; iterating, materializing, or splatting a
                      set without ``sorted``
    RM301 last-wins   ``json.load(s)`` without ``object_pairs_hook``
    RM302 last-wins   ``m.get(k) for k in ("a", "b")``: alias keys read in turn, one
                      silently wins over the other (reject a clash)
    RM401 close       only a ``Generator``/``AsyncGenerator`` is closed (no
                      ``else`` branch closes the rest)
    RM402 close       a user callback's result is discarded (an awaitable never runs)
    RM403 close       ``async for`` over a call in an async generator, without
                      ``aclosing``
    RM404 close       a bare ``.close()`` on a ``cast(...)`` or a generic-typed
                      parameter (its ``close()`` may be async and return a
                      coroutine that never runs)
    RM501 decode      ``.decode()`` on a chunk/line/raw value (use an incremental
                      decoder)
    RM502 find-slice  a ``.find()``/``.rfind()`` result sliced with no ``-1`` check
    RM601 unbounded   a ``timeout``/``grace`` parameter defaulting to ``0`` or ``inf``
    RM602 unbounded   a ``subprocess`` ``run``/``call``/``check_call``/``check_output``
                      call (module-qualified or imported by name) with no
                      ``timeout=`` (a hung child blocks forever); ``riko/cli``,
                      ``.claude``, and ``benchmarks`` tooling is skipped
    RM701 frozen      a frozen record field typed set/list/dict, typed frozen with
                      no ``converter=``, or typed ``X``/``XLike`` with no
                      ``converter=`` where ``riko/types/_frozendict.py`` defines a
                      ``FrozenX`` twin
    RM801 parity      sync/async twins (``x``/``ax``, ``_x``/``_ax``) passing
                      different I/O keywords (``timeout``, ``encoding``, ...)
    RM802 colors      an ``async def`` method of ``AsyncX`` named exactly like a plain
                      ``def`` method of its twin ``X``/``SyncX`` (same file first,
                      else anywhere under ``riko/``); prefix it ``a``. Dunders and an
                      ``AsyncX`` subclassing its twin are skipped
    RM1001 kwarg-shadow  a ``**kwargs`` function whose parameters a same-file
                      ``partial``/``async_partial`` binds by position but a forwarded
                      keyword could also name (make them positional-only, ``/``)
    RM1101 bad-config  a decimal-domain handler (naming ``InvalidOperation``) that
                      catches ``ValueError`` but not ``OverflowError`` around a
                      callable chosen at runtime (it may ``int()`` an infinite value)
    RM1102 bad-config  an ``_env_int``/``_env_bound`` ``RIKO_*`` read with no
                      ``minimum=`` (an out-of-range value is kept)

Classes with no rule (``equivalent-spellings``, ``races``, ``mixed-input``, and the
other probe-only classes ``--classes`` lists) carry only an audit probe in
``CLASS_HISTORY``: their pre-fix lines show no shape a line scan can tell from correct
code. ``--classes`` lists every class with its rules or probe.

Known gaps, found by running the rules on the pre-fix files: RM404 sees only a
receiver typed in the same function, so a generic value reached through an attribute
or a local slips past; an empty CSV fails inside meza; the exchangerate timeout rode
``Fetch``'s default, so RM801 never saw it (the planned sync/async parity test
covers it). RM301 and RM302 cover only the JSON-document and alias-key-read surfaces of
"last-wins"; most of that class's history is registry and id collisions, now guarded
by ``Registry`` and tests.
``--since`` merges ``REF...HEAD`` with the working-tree diff, so line numbers can drift
when uncommitted edits sit above a committed hunk. RM1001 sees only partials in the same
file, and its lead sits on the ``def`` line, so a fix that only adds ``/`` replays with
no lead (``replay_fixes.sh`` scans the pre-fix lines). RM1101 fires only when the
guarded call is chosen at runtime (a parameter, a local, or a subscripted lookup): a
named function's errors are its documented contract, so it raises its own ``ValueError``
rather than every caller catching ``OverflowError``.
The ``RIKO_ENCODING`` fix (an ``_env_str`` read never validated) has no shape distinct
from a free-text setting, so it is a probe, not a rule. RM502 sees only
``find()``/``rfind()``: an unchecked ``removeprefix()`` (the legacy-port fix) is legal
on its own, so it is a probe, not a rule.

Out of scope (needs a type checker or a run): lying overloads and guards that narrow
to ``Unknown`` (``reveal_types.py``); sync/async output parity (a harness run); a fix
later undone by a refactor (``~/.claude/skills/triage/fail_first.py``).

Inputs:
    default        lines changed in the working tree vs HEAD, plus untracked files
    --diff-file F  lines a saved unified diff adds (``-`` reads stdin, following the
                   pointer ``gates.py scope tidy`` prints for a large scope)
    --staged       lines changed in the index
    --since REF    lines changed in ``REF...HEAD`` plus the working tree
    --all          every line (expect already-triaged leads; use ``--rule``)
    --rule CODE    only these rule codes or prefixes (repeatable: ``--rule RM1``)
    --tests        also scan ``tests/``
    --classes      print the class table instead of scanning: per class, ranked by fix
                   count, its rule codes (or ``probe-only``), count, refs, an audit
                   ``probe:``, the ``safe:`` shapes ruled not to be defects, and
                   any ``guard:``, the test that covers the class (or the slice of
                   it the guard names); a new fix inside a guarded slice means the
                   guard has a hole
    --unclassified lists the ``[FIX]`` commits since the last tag (or ``--since REF``)
                   that no class's refs and no ``NON_BEHAVIORAL`` entry cite, one
                   ``sha subject`` per line; exits 1 when any is listed
    --status SHA   prints each fix's replay status, one ``sha status`` line per sha
                   (repeatable, or several after one flag): ``non-behavioral``,
                   ``probe-only`` (cited only in classes with no rule), ``explained``
                   (each ruled class's ref carries a ``;`` note), ``unexplained`` (a
                   ruled class cites it with no note), or ``uncited``; ``probe-only``
                   appends ``: class, ...`` (every citing class), ``explained`` the
                   ruled classes, and ``unexplained`` the ruled classes whose ref needs
                   a note
    --rewrap       rewrite this file's ``CLASS_HISTORY`` source with every string
                   re-wrapped to 88 columns (run after adding a ref; then
                   ``ruff format``)
    --remap        repair refs after a rebase or merge: a cited sha HEAD no longer
                   reaches becomes the one same-subject commit since it forked; a sha
                   of an unmerged commit becomes its ``<subject>``, and a
                   ``<subject>`` whose commit has merged becomes its sha; an
                   ``uncommitted (MM-DD note)`` ref takes the citation (sha if merged,
                   else ``<subject>``) of the ``--unclassified`` fix (or ``--since
                   REF``) authored that day whose patch holds the most of the note's
                   identifiers (backticked words, ``snake_case`` names, ``name()``
                   calls); prints each ref it could not place or ``--check-refs``
                   flags and exits 1 when any is left; never writes a sha of an
                   unmerged commit
    --check-refs   without writing, print each ``<subject>`` ref matching no commit
                   (reworded) or several (a generic subject) in HEAD's history, and
                   each sha ref or ``NON_BEHAVIORAL`` entry naming an unmerged commit;
                   exits 1 when any is printed
    --diff-ref REF compare this file with its committed copy at ``REF``: run both
                   over the selected files (every line unless ``--staged``,
                   ``--since``, or ``--diff-file`` narrows them) and print
                   ``# N added, M removed``, then each added (``+``) and removed
                   (``-``) lead; exits 1 when any lead changed
    paths          restrict to these files/directories

Truthiness and frozen-record rules skip ``riko/cli`` (flags and argv, not data).
Suppress a reviewed site with a trailing comment naming the rule's class, e.g.
``# intentional: truthiness`` (several: ``# intentional: truthiness, close``), the
shape of ``# noqa:``, not
``noqa``: ``ruff --fix`` strips unknown ``noqa`` codes.

Outputs: leads grouped by class, most-often-fixed class first (``CLASS_HISTORY`` cites
each class's fixes, and its fix count is derived from them; /triage adds a ref when a
fix lands), one ``path:line: CODE: message | source`` per lead, then per-class counts on
stderr. Exits 1 when any lead is reported.

Origin: /audit of the bug-fix sessions on 2026-11-01 (58bc2070 sibling re-audit,
84c7f004 close landscape, 05a01114 ijson, f5eeae62 meza), promoted to /tidy the same
day.

Run:

    python ~/.claude/skills/land/gates.py scope tidy \\
        | python .claude/tidy/mistake_scan.py --diff-file -
    python .claude/tidy/mistake_scan.py --since main
    python .claude/tidy/mistake_scan.py --classes
    python .claude/tidy/mistake_scan.py --unclassified
    python .claude/tidy/mistake_scan.py --remap
    python .claude/tidy/mistake_scan.py --check-refs
    python .claude/tidy/mistake_scan.py --diff-ref HEAD riko tests benchmarks

Smoke tests:

    uv run --active --no-sync pytest .claude/tidy/test_mistake_scan.py \\
        --no-cov
"""

from __future__ import annotations

import argparse
import ast
import re
import shutil
import subprocess
import sys
import tomllib
from collections import Counter
from functools import cache
from itertools import chain
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, Literal, NamedTuple

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

type _Methods = dict[str, ast.FunctionDef | ast.AsyncFunctionDef]
type _LeadKey = tuple[Path, int, str]
type ReplayStatus = Literal[
    "non-behavioral", "probe-only", "explained", "unexplained", "uncited"
]

_DATED = r"(?= \(\d\d-\d\d )"
_NONE_RECORDED = "none recorded yet"
_REF_GROUP = re.compile(r"\(\d\d-\d\d ([^()]*(?:\([^()]*\)[^()]*)*)\)")
_FOUND_BY = re.compile(r"; found by [\w-]+ probe$")
_CITED_GROUP = re.compile(rf"\b([0-9a-f]{{7,40}}) {_REF_GROUP.pattern}")
_CITED_SHA = re.compile(rf"\b[0-9a-f]{{7,40}}\b{_DATED}")
_SUBJECT_REF = re.compile(rf"<([^<>\n]+)>{_DATED}")
_CITED_SUBJECT = re.compile(rf"<([^<>\n]+)> {_REF_GROUP.pattern}")
_LAND_TOML = Path(".claude/land/land.toml")
_RULE_ROW = re.compile(r"^ {4}(RM\d+) (\S+) ", re.MULTILINE)
_SHA = re.compile(r"\b[0-9a-f]{7,40}\b")
_NOTE_TOKEN = re.compile(r"`(\w+)`|(\b\w*_\w+)|(\w+)\(\)")
_UNCOMMITTED = re.compile(
    r"uncommitted (\((\d\d-\d\d) ([^()]*(?:\([^()]*\)[^()]*)*)\))"
)
GIT = shutil.which("git") or "git"
ROOT = Path(__file__).resolve().parents[2]
FROZEN_TWINS_SOURCE = ROOT / "riko" / "types" / "_frozendict.py"
GENERATED = {"_configs.py", "_names.py", "_module_ids.py"}
SAVED_DIFF = re.compile(r"written to (\S+);")
SUPPRESS = re.compile(r"#\s*intentional:\s*([a-z][a-z-]*(?:\s*,\s*[a-z][a-z-]*)*)")
VALUE_NAME = re.compile(
    r"(count|limit|timeout|offset|start|stop|end|length|value|default|port|seed|key|"
    r"field|replace|sep|delim|num|index|idx|amount|step|width|size|delay|interval|"
    r"text|content|prefix|suffix|assign|func|match|repl|precision|places|base|max|"
    r"min|attr|path|ext|query|format|encoding|emit|newval|inputs|item|rule|word)",
    re.IGNORECASE,
)
PREDICATE = re.compile(
    r"^_?(is|has|can|should|use|allow|enable|strict|native)[_A-Z]|^_?(is|has)$"
)
BOOLISH = re.compile(
    r"(^|_)(flag|enabled|ok|done|closed|closing|found|seen|verbose|debug|test|async|binary|native|strict|emit|multi|reverse|recursive|lazy|dry|keepends|mode|seed)$|_is_|_has_|(match|ed|ing)$",
    re.IGNORECASE,
)
SUBPROCESS_WAITS = frozenset({"run", "call", "check_call", "check_output"})
EMPTY_DEFAULTS = {
    "''",
    '""',
    "{}",
    "[]",
    "()",
    "0",
    "False",
    "None",
    "set()",
    "dict()",
    "list()",
    "tuple()",
}
CALLBACK_NAME = re.compile(
    r"^_?(cleanup|callback|hook|on_[a-z_]+|factory|finalizer|teardown)$"
)
GENERIC_ANNOTATIONS = {"object", "Any"}
CHUNK_NAME = re.compile(
    r"(chunk|raw|piece|block|part|line|buf|data|content|payload)", re.IGNORECASE
)
IO_KEYWORDS = {
    "timeout",
    "encoding",
    "remove_BOM",
    "decode",
    "chunksize",
    "limit",
    "errors",
    "newline",
    "mode",
    "headers",
}
GENERATOR_TYPES = {"Generator", "AsyncGenerator", "GeneratorType", "AsyncGeneratorType"}
MUTABLE_TYPES = {
    "set",
    "list",
    "dict",
    "Set",
    "List",
    "Dict",
    "MutableMapping",
    "MutableSequence",
    "MutableSet",
    "bytearray",
}
SET_OPS = (ast.BitOr, ast.BitAnd, ast.Sub, ast.BitXor)
COLLECTION_BUILDERS = frozenset(
    {"sorted", "list", "set", "frozenset", "tuple", "dict", "difference", "union"}
    | {"intersection", "symmetric_difference"}
)
OVERFLOW_CATCHES = {"OverflowError", "ArithmeticError", "Exception", "BaseException"}
BOUNDED_ENV_READERS = {"_env_int", "_env_bound"}
TEST_PARENTS = (ast.If, ast.While, ast.IfExp, ast.Assert)
NON_BEHAVIORAL = (
    "9e0c0fbf",
    "ac572190",
    "501f0505",
    "98480a20",
    "6195a481",
    "6287676b",
    "c854d14b",
    "2ee7e72b",
    "a4f277be",
    "9a4d290f",
)


def strip_subject_refs(text: str) -> str:
    return _SUBJECT_REF.sub("", text)


class BugClass(NamedTuple):
    refs: str
    probe: str
    safe: str
    guard: str = ""

    @property
    def count(self) -> int:
        """
        Counts the fixes ``refs`` cites.

        Each fix is a comma-separated item inside a date-prefixed parenthetical
        (``(10-31 regex, falsy func)`` cites two), up to the first ``;``, which starts
        a note on the group rather than another fix. Undated parentheticals (``none
        RM801-shaped (...)``) cite none, and a ``<subject>`` ref's own text is no item.
        """
        groups = _REF_GROUP.findall(strip_subject_refs(self.refs))
        return sum(len(group.split(";")[0].split(", ")) for group in groups)


CLASS_HISTORY = {
    "close": BugClass(
        (
            "0e46faa0 (09-30 async pipeline iteration; collected not streamed); "
            "abd4816b (10-28 async_url_open reentry; missing guard); 9e22c64c (10-29 "
            "sync pipe returns); 3361786b (10-29 node streams on early close; missing "
            "closes); 72a1b096 (10-30 async seed once); 47bf1190 (10-31 node streams "
            "once); 7ee178c7 (10-31 loop aclosing, async_merge aclosing); c6a3838c "
            "(11-01 owned values by type, raw return, async close()); d229b9b9 (11-03 "
            "unify closers); d7528227 (11-05 fetch responses; missing ExitStack); "
            "ef55b123 (11-13 async processor streams; missing early close); 5de5cc80 "
            "(11-19 adapted async-only streams, worker-thread embed drain; closer "
            "pairs); 5ce6bad4 (11-19 loop embed results; bare fold); 5de5cc80 (11-20 "
            "raw outputs at node start, run-owned async raw, portal-built async "
            "stream, splitter cascade at node start; cancellation window, failed "
            "iter); 909a7369 (11-22 async-only hand-through); 909a7369 (11-23 native "
            "async inputs, seed and root wrappers run-owned); 909a7369 (11-23 callable "
            "stream wrappers own their input); 6f4187b9 (11-25 cancelled aauto_close "
            "aclose stops before later closers; cancellation mid-close); 6f4187b9 "
            "(11-25 auto_close source whose iterator is a separate object; no close "
            "call); 6f4187b9 (11-25 auto_close skipped an async-only close silently); "
            "6f4187b9 (11-26 maybe_closing async-only); 7e6c124f (11-27 auto_close "
            "repeated value; scanner miss, probe only); 7f93251e (12-03 seed close "
            "before the first read; not line-scannable); 7f93251e (12-03 rejected "
            "overlapping read ended the active reader; a close-once guard, not a close "
            "call); 7f93251e (12-03 seed close on open entry; lazy generator body "
            "never started, not line-scannable); 7f93251e (12-03 seed close on "
            "planning failure; raise before the owning with, not line-scannable); "
            "7f93251e (12-03 close failure noted on the with-block error; "
            "exception-chaining choice, no static shape); db9fd944 (12-07 seed left "
            "open when a run failed to start after planning; a close-on-raise around "
            "the setup, not line-scannable); 54c9f42c (12-07 resource scope shutdown; "
            "sync portal half only, a cancel scope pushed inside a resource's own, not "
            "line-scannable); d5d49ca5 (12-07 cascade close rollback; a try inside the "
            "cascade's with, not line-scannable); 65aa2848 (12-08 distinct iterable "
            "owner never closed; not line-scannable); 674d08b9 (12-08 unread coroutine "
            "seed left unstarted; not line-scannable); 0cb2e31e (12-08 closed "
            "auto_close wrappers kept pulling their source; a close-once guard, not a "
            "close call); 74792e2e (12-09 stopping a pool stream cut its source's "
            "awaiting cleanup short; the close ran inside the cancelled pool, not "
            "line-scannable); 481ac20a (12-10 an async open block's close skipped the "
            "shielded, bounded shutdown; a caller-task close, not line-scannable); "
            "74213548 (12-11 async_chain inner close; a wrapped iterable's own close, "
            "not line-scannable; found by close probe); <[FIX] Clean up a cancelled "
            "async temp folder> (12-16 async temp dir cancel leak; an unshielded "
            "cleanup await, not line-scannable); <[FIX] Read and close a scoped seed "
            "in one task> (12-18 scoped seed closed by a task other than its reader; "
            "not line-scannable); <[FIX] Read and close a scoped seed in one task> "
            "(12-18 pool source read by its feeder, closed by its host; not "
            "line-scannable)"
        ),
        (
            "end every value a function opens or receives on each exit path, error "
            "paths included; abandon an async iterator mid-stream and check its source "
            "closes; close each fan-in branch before, during, and after its first "
            "read, under cancellation, and check the source's cleanup completes"
        ),
        (
            "a `with`-managed value; a riko exception type as the closer's raises; "
            "`async_drain` leaving its source open (the exit stack owns seeds); an "
            "owned async stream's `aclose` bridged through the already-live portal; a "
            "real context manager's `__exit__` keeping its Python semantics"
        ),
        (
            "tests/public/test_module_close.py::TestModuleClose (partial: module side "
            "only; every list_modules() entry's opened file or URL, embed, or second "
            "input on early close, unread close, and mid-stream error, both colors; "
            "execution, bado, and seed closes still need the probe)"
        ),
    ),
    "truthiness": BugClass(
        (
            "098f7aa8 (09-01 skip text, gather None, listize falsy); 78952d53 (10-04 "
            "is-None fallbacks); e937e766 (10-05 port null); 0705f0cd (10-29 falsy "
            "input iterables); 7ee178c7 (10-31 regex, falsy func, rename '', DotDict "
            "''); 2bdc13e6 (11-11 skip_if presence); da63a1a3 (11-14 filter missing "
            "fields); 75dcdbd3 (11-25 gen_assignments yielded None read as empty; next "
            "default, not a falsy test); faec13da (11-30 join empty key); abffb987 "
            "(11-30 count/sum empty group key, tokenizer/subelement empty token key, "
            "count/sum missing group read as empty); e787e10b (12-01 regex empty "
            "text); bc0c63d3 (12-01 udf/aggregate falsy func, join empty other; "
            "`strict=True` callers, the falsy test is in `require_arg`); 30fd80b2 "
            "(12-02 skip_if empty field); 59258c71 (12-02 empty subkey dynamic; "
            "`conf_is_dynamic` presence test, not a falsy test); 5eb6b6c5 (12-02 "
            "rssitembuilder pubDate read as None; setdefault keeps a present None); "
            '72ca1a9a (12-03 empty assign fallback); 6ea7f396 (12-12 a `field` of `""` '
            "read the whole item; a falsy test inside an `and`, not line-scannable; "
            "found by truthiness probe)"
        ),
        'feed `0`, `False`, and `""` to every optional field and check each is kept',
        (
            "a `0` the docstring names as a sentinel; CLI flags/argv (`riko/cli` is "
            "skipped); `False` as the only opt-out of factory cleanup; tokenizer "
            "dropping empty and whitespace-only tokens, so text splits into words"
        ),
        (
            "tests/public/test_truthiness.py::TestTruthiness (partial: `0`, `False`, "
            'and `""` in the conf fields of count, sum, uniq, sort, filter, join, '
            "tokenizer, subelement, truncate, tail, split, simplemath, slugify, "
            "strconcat, strreplace, strfind, refind, regex, rename, itembuilder, "
            "rssitembuilder, urlbuilder, urlparse, exchangerate, csv, fetchtable, and "
            "feedautodiscovery where a falsy value changes the output, and in the item "
            "fields those modules key or transform; `skip_if` fields, `assign`, empty "
            "subkeys, falsy udf and aggregate functions, an empty join `other`, falsy "
            "operator, splitter, and processor inputs, a None processor result or "
            "pubDate, and a falsy resource cleanup; the substr and timeout `0` "
            "sentinels and `False` cleanup asserted to hold; both colors; fail_first "
            "proves 75dcdbd3, faec13da, abffb987, e787e10b, bc0c63d3, 30fd80b2, "
            "5eb6b6c5, and 72ca1a9a, and --probe scripts prove 2bdc13e6 and 7ee178c7; "
            "098f7aa8, 78952d53, e937e766, 0705f0cd, and da63a1a3 are unproven, and "
            "59258c71 changes no pipe output, so its internal test keeps it; receive's "
            "falsy func stays in TestReceive; CLI flags, loop, write, input, "
            "geolocate, receive and send waits, execution settings and overrides, "
            "dateformat's empty format, csv dedupe, fetchtext strip_bom, exchangerate "
            "memoize, split isolate, and the html5 flags still need the probe)"
        ),
    ),
    "parity": BugClass(
        (
            "072730e2 (09-12 async kwargs drained; source shape); ef566c5e (09-30 "
            "async and awaitable sources; source shape); 85e25563 (10-28 async "
            "write/aggregate sources; source shape); cb4ab17d (10-28 async_write "
            "iterables; source shape); 0cfbfc62 (10-29 lazy async processor reads; "
            "source shape); 7ee178c7 (10-31 exchangerate timeout, ijson shape, "
            "async_write, async fetchpage/exchangerate encoding); 592972a2 (11-05 "
            "async HTTP status; status handling); 6dba2fe3 (11-17 split branches in "
            "both colors; branch behavior, no keyword drift); none RM801-shaped "
            "(source shape, status handling, not keyword drift); 6ad28467 (11-21 twin "
            "type/subtype/identity; attributes, not keywords); 6f4187b9 (11-25 native "
            "splitter list branches; branch type, not keywords); 1c341d5a (12-01 async "
            "empty url; a missing guard, no pre-fix line); 5fc2bbed (12-12 sync "
            "receive duplicate name; a missing guard, not keyword drift); <[FIX] Keep "
            "sync stream context across reads> (12-18 sync stream context across "
            "reads; a sync stream lost the context an async one keeps, not keyword "
            "drift)"
        ),
        (
            "run each sync/async twin on the same input, an empty argument, an error "
            "status, and a bad encoding included, and diff outputs and raises"
        ),
        "raw entry keys that differ between feedparser and fastfeedparser",
    ),
    "last-wins": BugClass(
        (
            "e937e766 (10-05 parse_dag keys, alias collisions, id collisions, registry "
            "shadow); 39b93e99 (10-29 duplicate entry points; no JSON load); 05fd5672 "
            "(10-29 entry-point keys; no JSON load); 7ee178c7 (10-31 dup JSON keys, "
            "migrate keys, target shadow, codegen names); 6921e8a8 (11-19 `format` "
            "alias over an explicit null `fmt`; not a JSON key); a7a331f4 (12-01 v1 "
            "input name and input_key clash); df27b572 (12-07 one entry point declared "
            "by two distributions; not line-scannable); 748d60df (12-10 case-colliding "
            "conf keys flipped winner across a round trip; a dict merge order, not "
            "line-scannable); 9cdf6e6b (12-10 processor ports named test or inputs "
            "overwritten by the call, a wrapped plain pipe's port rejected as a parser "
            "positional; not line-scannable); 72791132 (12-12 with_input_schemas kept "
            "the second of two different schemas for one input; a dict merge, not "
            "line-scannable; found by last-wins probe)"
        ),
        (
            "register, alias, or key two things under one name and check the second "
            "raises instead of replacing the first"
        ),
        (
            "duplicate keys in fetched JSON data keep the last value (workflow "
            "documents reject them); identical (name, value, distribution) entry "
            "points dedupe; a runtime `register` shadows an entry point, and "
            "`replace=True` is the explicit override; `CompositeStore` returns its "
            "first hit; a wired `in:count` on an operator (only processors reserve "
            "it); case-colliding conf keys outside a pipe definition merge to the last "
            "key; a second `with_resource` under one name shadows the first; "
            "`with_context` replaces the carried context; module names that differ in "
            "case are distinct"
        ),
        (
            "tests/public/test_last_wins.py::TestLastWins (partial: module, target, "
            "and workflow-store registration twice and over a built-in; duplicate JSON "
            "keys, node ids, and resources in a workflow document, pipe definition, "
            "and bare DAG; alias, format, input-name, and input-schema clashes; "
            "several wires into one port and processor ports the call fills, both "
            "colors; resources, input schemas, and keyword arguments that clash across "
            "a union, a map, or a repeated declaration; each safe shape asserted not "
            "to raise, with its winner; entry points and CompositeStore are covered in "
            "tests/internal/test_resolution.py; fail_first cannot import the tests at "
            "e937e766, 39b93e99, 05fd5672, or 7ee178c7, and a plain --probe script "
            "shows 7ee178c7's duplicate-key flip)"
        ),
    ),
    "mixed-input": BugClass(
        (
            "47c409b5 (09-03 numeric strings); 9f1af91c (10-28 text-only XML root); "
            "682124d4 (10-28 DotDict non-str keys); 3a177544 (11-03 sort untyped "
            "values); e0f6e05b (11-03 empty CSV export); f82af774 (11-14 unindexable "
            "pairs); 4f642c6d (11-21 split count guard); abffb987 (11-30 sum "
            "non-numeric values, regex null field accepted); 7209ba1b (12-01 pool "
            "bounds bool/fractional/inf); 4ed8d76c (12-01 strtransform str rule after "
            "count); a7a331f4 (12-01 non-str output and input names); 046a3598 (12-03 "
            "NameEntry custom category bare KeyError); 45c0c07a (12-03 PackageStore "
            "dotted name raised ModuleNotFoundError); 987a8d3e (12-04 v1 conf non-str "
            "keys); 3a97ac8d (12-07 lone surrogate accepted in a workflow document); "
            "7946227b (12-07 workflow serialize raised a bare UnicodeEncodeError on a "
            "lone surrogate); f08bf10d (12-07 self-referencing node conf hit "
            "RecursionError while freezing); 77b26e97 (12-09 export mode that neither "
            "writes nor appends misreported its count); fa55fb99 (12-12 a bool sort "
            "rule over a nested value raised AttributeError; found by mixed-input "
            "probe); 2763bfd3 (12-12 DotDict non-str key or path raised "
            "AttributeError; found by mixed-input probe); 439b6e13 (12-12 "
            "geojson/ofx/qif export of wrong-shape records raised "
            "KeyError/AttributeError; found by mixed-input probe)"
        ),
        (
            "feed mixed-type, empty, and wrong-shape values to every sort, export, and "
            "pair input; each must give a defined result or a TypeError"
        ),
        (
            "a mixed str/int sort raising `TypeError`; DotDict `[]`/`in` one level "
            "past a scalar (pending its literal-access boundary); an unparseable date "
            "in an item's field fails a date rule silently (an out-of-range one warns)"
        ),
        (
            "tests/public/test_mixed_input.py::TestMixedInput (partial: sort in each "
            "rule type over mixed int and str, None and missing, bool and int, Decimal "
            "and float, nested, and empty values; export to csv, json, jsonl, geojson, "
            "ofx, and qif, and the write module, over empty, differing-key, "
            "non-str-key, nested, None, and non-mapping records; rename, strreplace, "
            "regex, and itembuilder rules and execution overrides that are empty, "
            "None, or the wrong shape; both colors where an async entry point exists; "
            "fail_first proves abffb987, while the other importable refs fix paths "
            "outside these tables; 3a177544, e0f6e05b, f82af774, and 4f642c6d predate "
            "the test helpers, so only a --probe script can prove them, and f82af774's "
            "path is not reachable from public input)"
        ),
    ),
    "decode": BugClass(
        (
            "dc2d8917 (09-02 Reencoder read/readlines; no decode call); 4013ebf1 "
            "(10-04 text source splitting; no decode call); beee7028 (10-28 decoded "
            "reads after read(n); buffer state); 7ee178c7 (10-31 async_write "
            "multibyte, fetchtext BOM); 45c0c07a (12-03 DirectoryStore read with the "
            "locale encoding; no decode call); 141cd665 (12-08 export byte count of "
            "multibyte text and a short last chunk; a meza miscount, no decode call); "
            "f3b78ec3 (12-10 a byte order mark per chunk and a doubled csv bom; a meza "
            "encoding, no decode call); <[FIX] Decode JSON with its configured "
            "encoding> (12-13 fetchdata JSON ignored a configured encoding; "
            "binary-mode choice, no decode call)"
        ),
        "split a multibyte character and a BOM across chunk boundaries",
        "`fetchtext` stripping a BOM by default (`strip_bom` opts out)",
    ),
    "stopiter": BugClass(
        (
            "654e3649 (09-30 splitter value peek); 4013ebf1 (10-04 empty source; no "
            "bare next); 7ee178c7 (10-31 empty CSV, regex zero-width, regex $N); "
            "ed100162 (12-01 empty reduce without an initial; not a generator, a "
            "`None` seed)"
        ),
        (
            "feed an empty source and a zero-width match to every generator and every "
            "reducer or first-item consumer"
        ),
        _NONE_RECORDED,
    ),
    "frozen": BugClass(
        (
            "e937e766 (10-05 deep-frozen definitions); fe0ef32a (10-14 DotDict nested "
            "writes; not a record field); 1906d375 (10-21 definition snapshots; no "
            "frozen record pre-fix); 7ee178c7 (10-31 WriteCapabilities); 6dba2fe3 "
            "(11-17 Tee _Read; introduced in the same commit); 7495fd13 (12-03 "
            "CompiledInputSchemas caller dict); 8af4c978 (12-03 ModuleMetadata "
            "subtypes; alias-typed fields, scanner miss)"
        ),
        "mutate the list/dict/set a caller passed in and check the record is unchanged",
        "the shared `objconf`'s mutability (pending its configuration redesign)",
    ),
    "unbounded": BugClass(
        (
            "df5b36fd (10-29 fetch timeout); f3f371ad (10-29 async_map limit); "
            "7ee178c7 (10-31 async fetch timeout; not a default); c6a3838c (11-01 "
            "async cleanup under for; missing bound); 6dba2fe3 (11-17 branch lag; "
            "missing bound); 33c481e4 (11-19 splitter branches collected before the "
            "count check; missing bound); fdb50489 (12-01 ruff format timeout; RM602 "
            "flags the unchanged `run()` line); bd9d5dd1 (12-03 date cache raises a "
            "fresh copy; a cached exception re-raised grows its traceback, no static "
            "shape); <[FIX] Hold one total per group in keyed reducers> (12-16 keyed "
            "count/sum hold one total per group; items held by a grouping, not "
            "line-scannable)"
        ),
        "run each wait, read, and pool against a source that never answers",
        (
            "a `timeout(1)` mark replaced by an in-body `fail_after(1)` is not a "
            "dropped bound; a caller-supplied `0`/`inf` fetch timeout disables the "
            "bound by ruling"
        ),
    ),
    "equivalent-spellings": BugClass(
        (
            "cdbeda1a (10-31 port spellings); ededc9ce (11-03 regex field case); "
            "83630c28 (11-03 dotted/case rename fields); 9bbcf0ab (11-14 ModuleName "
            "resolvers); 466a3477 (11-23 split phrasal-verb ban); 33525cef (11-27 "
            "Decimal negative zero identity); faec13da (11-30 join/filter caseless "
            "values); 8cef2417 (12-09 planner reference keys casefolded while prepare "
            "lowercases); fae6daec (12-10 an enum member in conf unequal to its "
            "serialized value); d365d6d0 (12-12 tokenizer split `a,,b` and `a, ,b` "
            "differently; a blank token stripped after the filter; found by truthiness "
            "probe)"
        ),
        (
            "try a case variant, dotted form, zero-padded index, or NewType/str twin "
            "of every key lookup, group, or count, and check both spellings land on "
            "one entry"
        ),
        (
            "field-name lookups keep `.lower()` to match DotDict; data-value "
            "comparisons casefold; numeric-string DotDict keys read as indexes "
            "(pending its literal-access boundary)"
        ),
    ),
    "failure-propagation": BugClass(
        (
            "64f59e8f (09-30 cleanup errors); c11c205d (10-27 dead worker process); "
            "9173167b (10-27 lone task failure); dd6867e8 (10-27 pickled errors); "
            "61aaa929 (11-21 failed close on a failed build); b2eceb31 (11-26 tee "
            "interrupted copy left the close failure off the interrupt); 53e28632 "
            "(11-27 failed run close left the run unfinished); a95653eb (11-30 "
            "shutdown finalizers); abffb987 (11-30 registry twin mismatch swallowed); "
            "3bc20f65 (12-03 pool feeder stops on a dead worker); 33696e2a (12-07 "
            "cancelled map call); d9f8a725 (12-07 grouped early close; each resource "
            "exit strips the injected GeneratorExit by identity via "
            "_require_only_generator_exit, so earlier resources get the original "
            "close: ordinary with-completion passes None, but riko injects "
            "GeneratorExit to close early; not line-scannable); 65aa2848 (12-08 source "
            "cancellation read as end of stream); 5dfb92c5 (12-10 an open block's "
            "suppressing lifecycle could not suppress its error; not line-scannable); "
            "ebff7664 (12-11 write-only append newline); 64a94153 (12-11 async exit "
            "chain; found by failure-propagation probe); 3c830c99 (12-11 an async run "
            "lost a map error when the seed's close also failed; contextlib aclosing "
            "let the close failure replace it, now a banned api; found by "
            "failure-propagation probe); <[CHANGE] Host per-item work and closes per "
            "task> (12-16 raise_stored kept a handled error as a context-free stored "
            "error's context; found by failure-propagation probe); <[CHANGE] Host "
            "per-item work and closes per task> (12-16 log_failures logged every "
            "earlier note again); <[CHANGE] Host per-item work and closes per task> "
            "(12-19 a refused closer start counted as a close failure after its "
            "in-place close succeeded; not line-scannable)"
        ),
        (
            "make a worker, task, or cleanup step die or raise, once and twice, and "
            "check the run raises the original error intact instead of hanging or "
            "replacing it"
        ),
        (
            "a source whose own close fails while its read failure unwinds (Python "
            "chains the read failure as the close failure's context); independent "
            "failures in concurrent tasks raised together as an ExceptionGroup; a "
            "failure in work a concurrent run did ahead of the failure it raises "
            "(discarded with the rest of its unread output); a `cleanup=` callback "
            "that fails under the caller's cancellation, logged and noted on the "
            "cancellation, which stays the outcome"
        ),
        (
            "tests/public/test_failure_propagation.py::TestFailurePropagation "
            "(partial: a failing seed, mapped call, tee branch merged by a union, seed "
            "read behind a tee, source in a union of independent sources, resource "
            "open, or resource cleanup, alone and paired with a failing cleanup or "
            "seed close; two failing resource exits, alone and with a failing mapped "
            "call; drained or closed early, inline, thread, and process, both colors; "
            "a dead worker process; a mapped call cancelled from within; a raised "
            "failure never has its own task group as context; a caller's cancellation; "
            "a tee's interrupted copy is unit-tested in tests/internal/test_tee.py)"
        ),
    ),
    "hash-order": BugClass(
        (
            "e937e766 (10-05 graph order); 7ee178c7 (10-31 tz abbreviations, hash "
            "module); 6395987b (11-04 docstring sections)"
        ),
        "rerun under two PYTHONHASHSEED values and diff the output order",
        "tz-abbreviation collisions resolved by sorted order (deterministic)",
    ),
    "option-forwarding": BugClass(
        (
            "274265b1 (10-21 run-pipe -t); e13819c4 (10-28 export writer/converter "
            "options); 516ee2ab (11-05 user agent over HTTP); a1a3d661 (12-01 --where "
            "paths with spaces); <[CHANGE] Host per-item work and closes per task> "
            "(12-15 sync map fn on a worker under async)"
        ),
        (
            "trace each caller-supplied option (keyword, flag, header, conf key) from "
            "the entry point to the call that consumes it and check it arrives "
            "unchanged and only there"
        ),
        (
            "unknown keywords on a direct module call reach the parser (they may be "
            "named inputs)"
        ),
    ),
    "bad-config": BugClass(
        (
            "fb7ea681 (10-29 out-of-range settings); 597a0181 (11-03 int cast "
            "overflow); cfbb627b (11-03 RIKO_ENCODING; not line-scannable); fcf97e1c "
            "(11-19 cast_datetime timestamp overflow; a named callee, not "
            "runtime-chosen)"
        ),
        (
            "set each RIKO_* variable and conf number to malformed, out-of-range, inf, "
            "and unknown values; each must warn and keep the default"
        ),
        (
            "a `try` that only builds a `Decimal` (construction never overflows); "
            "filter's `SWITCH` operations (comparisons never overflow)"
        ),
    ),
    "races": BugClass(
        (
            "cb586961 (11-03 racing plugin loads); acfd24be (11-03 nested node-thread "
            "waits); e01c4a58 (11-03 blocking cleanup bound); <[CHANGE] Reserve nested "
            "stored-workflow threads> (12-15 an early-close test closed before the "
            "pool had started every item; a cancelled item's stream was never opened, "
            "fixed by a test-only start barrier)"
        ),
        (
            "run two loads/registers concurrently and check one instance is published; "
            "look for waits taken on a node thread"
        ),
        (
            "a `setdefault` publish whose racing factory may run twice (no lock held "
            "across imports); `temporary_registrations` not thread-safe, like "
            "`warnings.catch_warnings`"
        ),
    ),
    "timezones": BugClass(
        (
            "098f7aa8 (09-01 offset-aware utime); 3642b77f (09-03 tzinfo "
            "abbreviations); 7476dd9c (09-13 aware struct_times); 436ca231 (12-08 "
            "canonical encoding overflowed on aware datetimes past UTC's year range)"
        ),
        (
            "run each date conversion under two `TZ` values, across a DST change, and "
            "with an ambiguous abbreviation, and check the instant and zone name"
        ),
        _NONE_RECORDED,
    ),
    "packaging": BugClass(
        "6c6c6031 (09-12 missing async imports); e1e1ce0f (11-14 tzdata)",
        (
            "install without each optional extra and on a host with no system zone "
            "data, then import and run every module that needs it"
        ),
        _NONE_RECORDED,
    ),
    "serializer-framing": BugClass(
        (
            "4e4a8f1c (09-09 double headers); b347201e (11-14 JSONL newline); a6a9fd07 "
            "(11-27 export appended a second JSON document); 141cd665 (12-08 export "
            "append joined a record onto an unterminated last line); 141cd665 (12-08 "
            "indented JSONL spread a record over several lines); 77b26e97 (12-09 "
            "export append separator not in the file's encoding, empty append ended an "
            "unterminated line); f3b78ec3 (12-10 csv append wrote the new record's key "
            "order and unknown fields); f3b78ec3 (12-10 append in a byte-order-mark "
            "encoding wrote a second mark); 99b4f7e8 (12-11 csv append with bom wrote "
            "a mark mid-file); 88d58714 (12-11 utf-16 append to an opposite-order file "
            "mixed byte orders); d36b793b (12-11 export csv append header; found by "
            "serializer-framing probe); 60ae0413 (12-11 write module append repeated "
            "the csv header, wrote a second json document, and joined an unterminated "
            "jsonl line; found by serializer-framing probe); fcd8a11e (12-11 write "
            "session csv append wrote the new record's key order; found by "
            "serializer-framing probe)"
        ),
        (
            "write zero, one, and several records in each format, appending too, and "
            "check headers, separators, and terminators appear once where required"
        ),
        "an empty csv/jsonl/json export writing its empty document",
        (
            "tests/public/test_write.py::TestAppendFraming (partial: export and the "
            "write module, both colors; csv and jsonl in utf-8 and cp500, binary and "
            "text, split appends against one whole write and onto files another tool "
            "wrote, unterminated, lf/crlf, with or without a utf-8 mark, a reordered "
            "csv header; an append with bom or in a byte-order-mark or UTF-16/UTF-32 "
            "encoding raises before writing; Pipeline.write rows wait for write nodes "
            "to run)"
        ),
    ),
    "colors": BugClass(
        (
            "6dba2fe3 (11-17 AsyncTee _advance/_close_source/_drop/_pull; introduced "
            "in the same commit)"
        ),
        "compare method names across each sync/async class pair",
        _NONE_RECORDED,
    ),
    "find-slice": BugClass(
        (
            "7ee178c7 (10-31 fetchpage.get_string); 6921e8a8 (11-19 legacy port "
            "suffix; removeprefix() not find())"
        ),
        (
            "search for an absent marker in every find()-then-slice path and every "
            "removeprefix()/removesuffix() whose result is read without a "
            "startswith()/endswith() check"
        ),
        _NONE_RECORDED,
    ),
    "kwarg-shadow": BugClass(
        (
            "a9079f9b (11-17 call keywords; a missing `/`); 322664c6 (11-19 "
            "prepare_call wrapper, _call_direct wrapper/items; a missing `/`); "
            "7f63a605 (12-03 node ids raw/target/family via **nodes, Pipeline.map fn "
            "keyword; a missing `/`, no partial); a2d6255e (12-10 port names collide "
            "with pipe internals; scanner miss: an explicit keyword beside a forwarded "
            "`**kwargs`, no partial)"
        ),
        (
            "pass a keyword named like each bound parameter through every `**kwargs` "
            "call path"
        ),
        (
            "a public first parameter passed twice (`pipe(items, item=x)`): Python's "
            "error is accurate and `item` is a reserved keyword"
        ),
    ),
    "inert-knob": BugClass(
        (
            "466a3477 (11-22 C90 selected; mccabe table configured without its rule); "
            "b98763f3 (12-01 yamlfmt config never read); <[DEV] Harden the GitHub "
            "Actions workflows> (12-20 CI format job never failed)"
        ),
        (
            "for each [tool.ruff.lint.<plugin>] table, confirm its rule prefix is "
            "selected; for each [tool.*] threshold, confirm the tool that reads it "
            "runs; for each tool config file, confirm the tool finds it from where it "
            "runs (`yamlfmt -debug config`)"
        ),
        (
            "a threshold read only by an explicit heavyweight check (pylint strict, "
            "basedpyright verify) that the standard lint suite leaves out"
        ),
    ),
    "hand-parsed-format": BugClass(
        (
            "00b6133e (11-29 planning parser on wenmode); 00b6133e (11-30 link-heading "
            "anchor)"
        ),
        (
            "feed each hand-written parser of a standard format the format's edge "
            "cases (a longer or nested fence, a child section, an underlined heading) "
            "and diff its output with a reference parser's"
        ),
        _NONE_RECORDED,
    ),
    "conflated-equality": BugClass(
        (
            "936d83c3 (12-03 split/union and schema composition merged 1 and True); "
            "577386fa (12-03 uniq keys by canonical identity); 45c0c07a (12-03 "
            "stored-workflow ids pythonised before lookup; café and cafè collided, a "
            "hyphenated document missed; unmapped ids need a single-file-name guard in "
            "DirectoryStore); edb4260a (12-07 worker call cache merged equal callable "
            "instances on two nodes); 4b4390be (12-07 callable version 1 and True); "
            "fb085b9c (12-08 uniq kept equal lone-surrogate strings apart; an identity "
            "fallback for unencodable text, the reverse of a conflation)"
        ),
        (
            "compare `1`/`True`/`1.0` and `0`/`False`/`-0.0` through every equality, "
            "set, or dict-key test over user values and check distinct types stay "
            "distinct"
        ),
        _NONE_RECORDED,
    ),
    "other": BugClass(
        (
            "5196ad3a (09-09 default sink mode); ae33e7ba (09-09 FeedParserDict key "
            "remap); ff6a6030 (09-12 autorss Attributes guard); 8b95ee51 (10-28 "
            "http-prefixed file names); 186f976d (10-29 Context shipped to workers); "
            "bffd2dc0 (10-29 self-embedding workflow); 46d7c568 (10-31 half-applied "
            "register); 263fffe7 (11-03 registry-unaware metadata); 5f351de8 (11-19 "
            "subscripted generic alias inference); ee464524 (11-20 is_async_callable "
            "through partial); 0e6e4c09 (12-01 moduleless pipe name); cad2949d (12-03 "
            "write unknown extension wrote JSON / invalid fmt skipped); 1108e14f "
            "(12-03 lint --bindings flagged container annotations); b45e594a (12-03 "
            "parse_rss long url string parsed as feed text); 10b21aea (12-07 warm "
            "stored-workflow tag kept a replaced module's subtype); f16caa6d (12-08 "
            "module override changed generated built-in ids, catalog applied the "
            "registry overlay twice); 31160407 (12-08 covdiff recording run measured "
            "subprocesses under ctrace and timed out the session probe; a coverage "
            "config, not line-scannable); 2afc4ca4 (12-09 release check said a gating "
            "slice gates no milestone; a second dependency graph, not line-scannable); "
            "d11b0917 (12-10 `is_lifecycle_factory` rejected a partial of a decorated "
            "factory; `_gen_wrapper_chain` stopped at a partial; not line-scannable); "
            "<[DEV] Check async-extra imports in lint --tests> (12-15 a test's "
            "type-only anyio import failed a rule only a CI grep ran; now a `lint "
            "--tests` check)"
        ),
        (
            "no shared cause: reread the cited fix and its regression test when a "
            "change touches the same code"
        ),
        "a self-embedding stored workflow rejected statically, with no depth limit",
    ),
}


class Lead(NamedTuple):
    path: Path
    line: int
    code: str
    kind: str
    message: str


def label(node: ast.AST) -> str:
    match node:
        case ast.Name(id=name):
            result = name
        case ast.Attribute(value=value, attr=attr):
            result = f"{label(value)}.{attr}"
        case ast.Call(func=func):
            result = f"{label(func)}()"
        case ast.Subscript(value=value):
            result = f"{label(value)}[]"
        case _:
            result = type(node).__name__

    return result


def is_value_like(node: ast.AST) -> bool:
    if isinstance(node, ast.Call):
        last = label(node.func).split(".")[-1]
        result = last == "get" and bool(node.args)
    elif isinstance(node, (ast.Name, ast.Attribute, ast.Subscript)):
        last = label(node).split(".")[-1].rstrip("[]")
        result = (
            not PREDICATE.search(last)
            and not BOOLISH.search(last)
            and not last.isupper()
            and any(
                VALUE_NAME.fullmatch(word.removesuffix("s")) for word in last.split("_")
            )
        )
    else:
        result = False

    return result


def is_set_expr(node: ast.AST) -> bool:
    match node:
        case ast.Set() | ast.SetComp():
            result = True
        case ast.Call(func=ast.Name(id="set" | "frozenset")):
            result = True
        case ast.Call(
            func=ast.Attribute(
                attr="difference" | "union" | "intersection" | "symmetric_difference"
            )
        ):
            result = True
        case ast.BinOp(op=op, left=left, right=right) if isinstance(op, SET_OPS):
            result = is_set_expr(left) or is_set_expr(right) or _is_keys(left)
        case _:
            result = False

    return result


def _is_keys(node: ast.AST) -> bool:
    return isinstance(node, ast.Call) and label(node.func).endswith(".keys")


def _annotation_names(node: ast.AST | None) -> set[str]:
    names = set()

    for sub in ast.walk(node) if node is not None else ():
        if isinstance(sub, ast.Name):
            names.add(sub.id)
        elif isinstance(sub, ast.Attribute):
            names.add(sub.attr)

    return names


def _outer_annotation(node: ast.AST | None) -> str:
    match node:
        case ast.Subscript(value=value):
            result = label(value).split(".")[-1]
        case ast.Name() | ast.Attribute():
            result = label(node).split(".")[-1]
        case ast.BinOp(left=left):
            result = _outer_annotation(left)
        case _:
            result = ""

    return result


@cache
def _frozen_twins(source: Path) -> frozenset[str]:
    names: set[str] = set()

    if source.is_file():
        for stmt in ast.parse(source.read_text()).body:
            if isinstance(stmt, ast.TypeAlias) and isinstance(stmt.name, ast.Name):
                names.add(stmt.name.id)
            elif isinstance(stmt, ast.ClassDef):
                names.add(stmt.name)

    return frozenset(name for name in names if name.startswith("Frozen"))


def _frozen_twin(outer: str) -> str | None:
    base = outer.removesuffix("Like")
    twin = f"Frozen{base}"
    return twin if base and twin in _frozen_twins(FROZEN_TWINS_SOURCE) else None


def _is_frozen_record(cls: ast.ClassDef) -> bool:
    result = False

    for dec in cls.decorator_list:
        name = label(dec.func if isinstance(dec, ast.Call) else dec)

        if name.split(".")[-1] == "frozen":
            result = True
        elif isinstance(dec, ast.Call) and name.split(".")[-1] in {
            "define",
            "dataclass",
            "attrs",
            "s",
        }:
            result = result or any(
                kw.arg == "frozen"
                and isinstance(kw.value, ast.Constant)
                and kw.value.value is True
                for kw in dec.keywords
            )

    return result


def _calls_close(body: list[ast.stmt]) -> bool:
    return any(
        isinstance(n, ast.Attribute) and n.attr in {"close", "aclose"}
        for n in chain.from_iterable(map(ast.walk, body))
    )


def _is_narrowed(name: ast.Name) -> bool:
    node: ast.AST | None = name
    result = False

    while node is not None and not result:
        node = getattr(node, "_rm_parent", None)
        result = isinstance(node, ast.If) and any(
            isinstance(n, ast.Name) and n.id == name.id for n in ast.walk(node.test)
        )

    return result


def _field_has_converter(value: ast.AST | None) -> bool:
    return (
        isinstance(value, ast.Call)
        and label(value.func).split(".")[-1] in {"field", "ib", "attrib"}
        and any(kw.arg == "converter" for kw in value.keywords)
    )


def _is_in_test(node: ast.AST) -> bool:
    child, parent = node, getattr(node, "_rm_parent", None)

    while isinstance(parent, (ast.BoolOp, ast.UnaryOp)):
        child, parent = parent, getattr(parent, "_rm_parent", None)

    return (isinstance(parent, TEST_PARENTS) and parent.test is child) or (
        isinstance(parent, ast.comprehension) and child in parent.ifs
    )


def _is_lambda_param(node: ast.AST) -> bool:
    parent = getattr(node, "_rm_parent", None)

    while parent is not None and not isinstance(parent, ast.Lambda):
        parent = getattr(parent, "_rm_parent", None)

    return (
        isinstance(parent, ast.Lambda)
        and isinstance(node, ast.Name)
        and node.id in {a.arg for a in parent.args.args}
    )


def _is_reused_guard(node: ast.BoolOp) -> bool:
    first = node.values[0]
    text = ast.unparse(first)
    reused = isinstance(first, (ast.Name, ast.Attribute)) and any(
        ast.unparse(sub) == text
        for value in node.values[1:]
        for sub in ast.walk(value)
        if isinstance(sub, (ast.Name, ast.Attribute))
    )
    return reused and (is_value_like(first) or _is_lambda_param(first))


class Scanner(ast.NodeVisitor):
    def __init__(self, path: Path, source: str) -> None:
        self.path = path
        self.lines = source.splitlines()
        self.leads: list[Lead] = []
        self.functions: list[ast.FunctionDef | ast.AsyncFunctionDef] = []
        self.try_depth = 0
        self.aclosing_depth = 0
        self.tooling = "cli" in path.parts and "riko" in path.parts
        self.skills = ".claude" in path.parts
        self.benchmarks = "benchmarks" in path.parts
        self.subprocess_names: set[str] = set()

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.module == "subprocess":
            self.subprocess_names.update(
                alias.asname or alias.name
                for alias in node.names
                if alias.name in SUBPROCESS_WAITS
            )

        self.generic_visit(node)

    def add(self, node: ast.AST, code: str, kind: str, message: str) -> None:
        self.leads.append(
            Lead(self.path, getattr(node, "lineno", 0), code, kind, message)
        )

    @property
    def function(self) -> ast.FunctionDef | ast.AsyncFunctionDef | None:
        return self.functions[-1] if self.functions else None

    def _is_generator(self, func: ast.AST | None) -> bool:
        return func is not None and any(
            isinstance(n, (ast.Yield, ast.YieldFrom))
            for n in ast.walk(func)
            if self._owner(n, func)
        )

    def _local_names(self, func: ast.AST | None) -> set[str]:
        """Gets the parameter and local names a function binds at runtime."""
        names: set[str] = set()

        if isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
            params = func.args
            every = [*params.posonlyargs, *params.args, *params.kwonlyargs]
            every += [a for a in (params.vararg, params.kwarg) if a is not None]
            names = {a.arg for a in every}
            names |= {
                n.id
                for n in ast.walk(func)
                if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)
            }

        return names

    def _is_variadic(self, node: ast.AST) -> bool:
        """Checks whether a name is the enclosing function's ``*args`` parameter."""
        func = self.function
        vararg = None if func is None else func.args.vararg
        return (
            isinstance(node, ast.Name) and vararg is not None and vararg.arg == node.id
        )

    def _owner(self, node: ast.AST, func: ast.AST) -> bool:
        return getattr(node, "_rm_func", None) is func

    def visit_FunctionDef(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        for sub in ast.walk(node):
            sub._rm_func = node  # type: ignore[attr-defined]

        for inner in ast.walk(node):
            if inner is not node and isinstance(
                inner, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
            ):
                for sub in ast.walk(inner):
                    sub._rm_func = inner  # type: ignore[attr-defined]

        self._check_unbounded(node)
        self._check_find_slice(node)
        self.functions.append(node)
        self.generic_visit(node)
        self.functions.pop()

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self.visit_FunctionDef(node)

    def visit_Try(self, node: ast.Try | ast.TryStar) -> None:
        catches = any(
            h.type is None
            or "StopIteration" in label(h.type)
            or "Exception" in ast.unparse(h.type)
            for h in node.handlers
        )
        self.try_depth += catches
        local_names = self._local_names(self.function)
        dynamic = any(
            isinstance(sub.func, ast.Subscript)
            or (isinstance(sub.func, ast.Name) and sub.func.id in local_names)
            for stmt in node.body
            for sub in ast.walk(stmt)
            if isinstance(sub, ast.Call)
        )

        for handler in node.handlers:
            names = _annotation_names(handler.type)

            if (
                "ValueError" in names
                and not names & OVERFLOW_CATCHES
                and "InvalidOperation" in names
                and dynamic
            ):
                self.add(
                    handler,
                    "RM1101",
                    "bad-config",
                    "a decimal cast catches ValueError but not OverflowError; "
                    "int() of an infinite value escapes the default",
                )

        for stmt in node.body:
            self.visit(stmt)

        self.try_depth -= catches

        for part in (*node.handlers, *node.orelse, *node.finalbody):
            self.visit(part)

    def visit_TryStar(self, node: ast.TryStar) -> None:
        self.visit_Try(node)

    def visit_AsyncWith(self, node: ast.AsyncWith) -> None:
        wraps = any("aclosing" in label(item.context_expr) for item in node.items)
        self.aclosing_depth += wraps
        self.generic_visit(node)
        self.aclosing_depth -= wraps

    def visit_With(self, node: ast.With) -> None:
        wraps = any("closing" in label(item.context_expr) for item in node.items)
        self.aclosing_depth += wraps
        self.generic_visit(node)
        self.aclosing_depth -= wraps

    def visit_BoolOp(self, node: ast.BoolOp) -> None:
        parent = getattr(node, "_rm_parent", None)

        if (
            isinstance(node.op, ast.Or)
            and is_value_like(node.values[0])
            and ast.unparse(node.values[-1]) not in EMPTY_DEFAULTS
            and not self.tooling
            and not isinstance(
                parent,
                (ast.If, ast.While, ast.IfExp, ast.Assert, ast.UnaryOp, ast.BoolOp),
            )
        ):
            self.add(
                node,
                "RM101",
                "truthiness",
                f"`{label(node.values[0])} or ...` replaces a falsy value; "
                "test `is None`",
            )
        elif (
            isinstance(node.op, ast.And)
            and not self.tooling
            and not _is_in_test(node)
            and _is_reused_guard(node)
        ):
            self.add(
                node,
                "RM101",
                "truthiness",
                f"`{label(node.values[0])} and ...` returns a falsy value as is; "
                "test `is None`",
            )

        self.generic_visit(node)

    def visit_UnaryOp(self, node: ast.UnaryOp) -> None:
        if (
            isinstance(node.op, ast.Not)
            and is_value_like(node.operand)
            and not isinstance(node.operand, ast.Call)
            and not self._is_variadic(node.operand)
            and not self.tooling
            and not _is_in_test(node)
        ):
            self.add(
                node,
                "RM102",
                "truthiness",
                f'`not {label(node.operand)}` in an expression; `0`/`""`/`False` '
                "may be valid",
            )

        self.generic_visit(node)

    def _check_test(self, node: ast.AST, test: ast.AST) -> None:
        if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
            target = test.operand
        else:
            target = test

        if isinstance(target, ast.BoolOp):
            for value in target.values:
                self._check_test(node, value)
        elif isinstance(target, ast.NamedExpr):
            value = target.value
            func = value.func if isinstance(value, ast.Call) else None
            name = getattr(func, "id", None) or getattr(func, "attr", None)

            if name not in COLLECTION_BUILDERS:
                self._check_test(node, target.target)
        elif (
            is_value_like(target)
            and not isinstance(target, ast.Call)
            and not self._is_variadic(target)
            and not self.tooling
        ):
            self.add(
                node,
                "RM102",
                "truthiness",
                f'truth test on `{label(target)}`; `0`/`""`/`False` may be valid',
            )

    def visit_If(self, node: ast.If | ast.While | ast.IfExp) -> None:
        self._check_test(node.test, node.test)
        test = node.test

        if (
            isinstance(node, ast.If)
            and isinstance(test, ast.Call)
            and label(test.func) == "isinstance"
            and len(test.args) == 2
            and _annotation_names(test.args[1]) & GENERATOR_TYPES
            and _calls_close(node.body)
            and not _calls_close(node.orelse)
        ):
            self.add(
                test,
                "RM401",
                "close",
                "only generators are closed; use get_sync_closer/get_async_closer",
            )

        self.generic_visit(node)

    def visit_While(self, node: ast.While) -> None:
        self.visit_If(node)

    def visit_IfExp(self, node: ast.IfExp) -> None:
        self.visit_If(node)

    def visit_comprehension(self, node: ast.comprehension) -> None:
        for test in node.ifs:
            self._check_test(test, test)

        if is_set_expr(node.iter):
            self.add(
                node.iter,
                "RM201",
                "hash-order",
                "comprehension over a set; order varies with PYTHONHASHSEED",
            )

        self.generic_visit(node)

    def visit_For(self, node: ast.For | ast.AsyncFor) -> None:
        if is_set_expr(node.iter):
            self.add(
                node,
                "RM201",
                "hash-order",
                "loop over a set; order varies with PYTHONHASHSEED",
            )

        if (
            isinstance(node, ast.AsyncFor)
            and isinstance(node.iter, ast.Call)
            and not self.aclosing_depth
            and isinstance(self.function, ast.AsyncFunctionDef)
            and self._is_generator(self.function)
        ):
            self.add(
                node,
                "RM403",
                "close",
                f"async generator iterates `{label(node.iter)}` without `aclosing`; "
                "abandoning it leaves the source open",
            )

        self.generic_visit(node)

    def visit_AsyncFor(self, node: ast.AsyncFor) -> None:
        self.visit_For(node)

    def _get_hash_order_message(self, node: ast.Call, name: str) -> str | None:
        """Gets the hash-order finding for a call, if it has one."""
        if any(isinstance(a, ast.Starred) and is_set_expr(a.value) for a in node.args):
            message = (
                "set splatted into a call; argument order varies with PYTHONHASHSEED"
            )
        elif name == "hash" and (
            self.function is None or self.function.name != "__hash__"
        ):
            message = "builtin hash() is seeded per process; use base._canonical.digest"
        elif (
            name in {"list", "tuple", "sorted"}
            and node.args
            and is_set_expr(node.args[0])
            and name != "sorted"
        ):
            message = f"{name}() of a set; order varies with PYTHONHASHSEED"
        elif name.endswith(".join") and node.args and is_set_expr(node.args[0]):
            message = "join over a set; order varies with PYTHONHASHSEED"
        else:
            message = None

        return message

    def visit_GeneratorExp(self, node: ast.GeneratorExp) -> None:
        if (
            isinstance(elt := node.elt, ast.Call)
            and isinstance(elt.func, ast.Attribute)
            and elt.func.attr == "get"
            and len(node.generators) == 1
            and isinstance(keys := node.generators[0].iter, ast.Tuple | ast.List)
            and len(keys.elts) > 1
            and all(
                isinstance(k, ast.Constant) and isinstance(k.value, str)
                for k in keys.elts
            )
        ):
            self.add(
                node,
                "RM302",
                "last-wins",
                "reads alias keys in turn, so one silently wins; reject a clash",
            )

        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        name = label(node.func)
        last = name.split(".")[-1].rstrip("()")
        hash_order = self._get_hash_order_message(node, name)

        if hash_order is not None:
            self.add(node, "RM201", "hash-order", hash_order)
        elif (
            name in {"json.load", "json.loads"}
            or (name in {"load", "loads"} and self._json_imported)
        ) and not any(kw.arg == "object_pairs_hook" for kw in node.keywords):
            self.add(
                node,
                "RM301",
                "last-wins",
                f"{name}() keeps the last of duplicate keys; pass object_pairs_hook",
            )
        elif (
            name.removeprefix("subprocess.") in SUBPROCESS_WAITS
            and name.startswith("subprocess.")
            or name in self.subprocess_names
        ) and not (
            self.tooling
            or self.skills
            or self.benchmarks
            or any(kw.arg in {"timeout", None} for kw in node.keywords)
        ):
            self.add(
                node,
                "RM602",
                "unbounded",
                f"{name}() has no timeout=; a hung child blocks forever",
            )
        elif (
            name == "bool"
            and len(node.args) == 1
            and is_value_like(node.args[0])
            and not isinstance(node.args[0], ast.Call)
            and not self.tooling
        ):
            self.add(
                node,
                "RM102",
                "truthiness",
                f'`bool({label(node.args[0])})`; `0`/`""`/`False` may be valid',
            )
        elif last in BOUNDED_ENV_READERS and not any(
            kw.arg == "minimum" for kw in node.keywords
        ):
            key = node.args[1] if len(node.args) > 1 else node
            self.add(
                key,
                "RM1102",
                "bad-config",
                f"`{last}` read has no `minimum=`; an out-of-range value is kept",
            )
        elif (
            name == "next"
            and len(node.args) == 1
            and not self.try_depth
            and self._is_generator(self.function)
        ):
            self.add(
                node,
                "RM103",
                "stopiter",
                "next() in a generator; StopIteration becomes RuntimeError "
                "(pass a default)",
            )
        elif (
            last == "decode"
            and isinstance(node.func, ast.Attribute)
            and CHUNK_NAME.search(label(node.func.value))
            and not any(kw.arg == "final" for kw in node.keywords)
        ):
            self.add(
                node,
                "RM501",
                "decode",
                f"`{label(node.func.value)}.decode()` per chunk splits multibyte "
                "characters; use getincrementaldecoder",
            )

        self.generic_visit(node)

    def _is_generic_param(self, node: ast.AST) -> bool:
        func = self.function
        result = False

        if func is not None and isinstance(node, ast.Name):
            args = func.args
            params = [*args.posonlyargs, *args.args, *args.kwonlyargs]
            annotation = next((a.annotation for a in params if a.arg == node.id), None)
            generic = GENERIC_ANNOTATIONS | {t.name for t in func.type_params}
            result = (
                annotation is not None
                and bool(_annotation_names(annotation) & generic)
                and not _is_narrowed(node)
            )

        return result

    def visit_Expr(self, node: ast.Expr) -> None:
        call = node.value

        if (
            isinstance(call, ast.Call)
            and isinstance(call.func, ast.Name)
            and CALLBACK_NAME.match(call.func.id)
        ):
            self.add(
                node,
                "RM402",
                "close",
                f"result of `{call.func.id}(...)` discarded; "
                "an awaitable return never runs",
            )
        elif (
            isinstance(call, ast.Call)
            and isinstance(call.func, ast.Attribute)
            and call.func.attr == "close"
            and not call.args
            and (
                (
                    isinstance(call.func.value, ast.Call)
                    and label(call.func.value.func).split(".")[-1] == "cast"
                )
                or self._is_generic_param(call.func.value)
            )
        ):
            self.add(
                node,
                "RM404",
                "close",
                f"`{label(call.func.value)}.close()` result discarded on a generic "
                "closable; an async close never runs (use resolve_closer)",
            )

        self.generic_visit(node)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        if _is_frozen_record(node) and not self.tooling:
            for stmt in node.body:
                if isinstance(stmt, ast.AnnAssign) and isinstance(
                    stmt.target, ast.Name
                ):
                    outer = _outer_annotation(stmt.annotation)
                    ann = ast.unparse(stmt.annotation)

                    if "ClassVar" in ann or _field_has_converter(stmt.value):
                        continue

                    if outer in MUTABLE_TYPES:
                        self.add(
                            stmt,
                            "RM701",
                            "frozen",
                            f"frozen field `{stmt.target.id}: {ann}` is mutable; "
                            "convert to a frozen type",
                        )
                    elif outer in {"frozenset", "tuple", "FrozenDict", "AbstractSet"}:
                        self.add(
                            stmt,
                            "RM701",
                            "frozen",
                            f"frozen field `{stmt.target.id}: {ann}` has no converter; "
                            "a caller's mutable value is kept",
                        )
                    elif twin := _frozen_twin(outer):
                        self.add(
                            stmt,
                            "RM701",
                            "frozen",
                            f"frozen field `{stmt.target.id}: {ann}` has a mutable "
                            f"alias; use `{twin}` with a converter",
                        )

        self.generic_visit(node)

    @property
    def _json_imported(self) -> bool:
        return any("from json import" in line for line in self.lines)

    def _check_unbounded(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        args = node.args
        positional = [*args.posonlyargs, *args.args]
        pairs = [
            *zip(
                positional[len(positional) - len(args.defaults) :],
                args.defaults,
                strict=True,
            ),
            *zip(args.kwonlyargs, args.kw_defaults, strict=True),
        ]

        for arg, default in pairs:
            if default is None or not re.search(r"(timeout|grace)$", arg.arg):
                continue

            text = ast.unparse(default)

            if text in {"0", "0.0", "inf", "math.inf", "float('inf')"}:
                self.add(
                    default,
                    "RM601",
                    "unbounded",
                    f"`{arg.arg}={text}` waits forever by default; default to settings",
                )

    def _check_find_slice(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        found: dict[str, ast.AST] = {}

        for sub in ast.walk(node):
            if (
                isinstance(sub, ast.Assign)
                and len(sub.targets) == 1
                and isinstance(sub.targets[0], ast.Name)
                and isinstance(sub.value, (ast.Call, ast.BinOp, ast.IfExp))
                and any(
                    isinstance(c, ast.Call)
                    and label(c.func).split(".")[-1].rstrip("()") in {"find", "rfind"}
                    for c in ast.walk(sub.value)
                )
            ):
                found[sub.targets[0].id] = sub

        checked = {
            n.id
            for cmp in ast.walk(node)
            if isinstance(cmp, ast.Compare)
            for n in ast.walk(cmp)
            if isinstance(n, ast.Name)
        }

        for sub in ast.walk(node):
            if isinstance(sub, ast.Slice):
                for name in {
                    n.id for n in ast.walk(sub) if isinstance(n, ast.Name)
                } & set(found) - checked:
                    self.add(
                        found[name],
                        "RM502",
                        "find-slice",
                        f"`{name}` from find() is sliced without a -1 check",
                    )
                    del found[name]


def _check_parity(tree: ast.Module, path: Path) -> Iterator[Lead]:
    funcs: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {}

    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            funcs.setdefault(node.name, node)

    for name, sync in funcs.items():
        prefix = "_" if name.startswith("_") else ""
        twin = funcs.get(f"{prefix}a{name.removeprefix('_')}") or funcs.get(
            f"async_{name}"
        )

        if twin is None or isinstance(sync, ast.AsyncFunctionDef):
            continue

        def keywords(func: ast.AST) -> set[str]:
            return {
                kw.arg
                for call in ast.walk(func)
                if isinstance(call, ast.Call)
                for kw in call.keywords
                if kw.arg in IO_KEYWORDS
            }

        for missing, has, where in (
            (keywords(sync) - keywords(twin), name, twin),
            (keywords(twin) - keywords(sync), twin.name, sync),
        ):
            if missing:
                yield Lead(
                    path,
                    where.lineno,
                    "RM801",
                    "parity",
                    f"`{where.name}` never passes {sorted(missing)} "
                    f"that its twin `{has}` does",
                )


def _get_partial_bounds(tree: ast.Module) -> dict[str, int]:
    bounds: dict[str, int] = {}

    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and label(node.func).split(".")[-1] in {"partial", "async_partial"}
            and node.args
            and not any(isinstance(a, ast.Starred) for a in node.args)
        ):
            target = label(node.args[0]).split(".")[-1]
            bounds[target] = max(bounds.get(target, 0), len(node.args) - 1)

    return bounds


def _check_kwarg_shadow(tree: ast.Module, path: Path) -> Iterator[Lead]:
    bounds = _get_partial_bounds(tree)
    methods = {
        id(func)
        for cls in ast.walk(tree)
        if isinstance(cls, ast.ClassDef)
        for func in cls.body
    }

    for node in ast.walk(tree):
        if (
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.args.kwarg is not None
            and bounds.get(node.name)
        ):
            params = [*node.args.posonlyargs, *node.args.args]
            receiver = bool(params) and params[0].arg in {"self", "cls"}
            skip = int(receiver and id(node) in methods)
            bound = params[skip : skip + bounds[node.name]]
            exposed = [a.arg for a in bound if a in node.args.args]

            if exposed:
                yield Lead(
                    path,
                    node.lineno,
                    "RM1001",
                    "kwarg-shadow",
                    f"`{node.name}` forwards **{node.args.kwarg.arg} but a partial "
                    f"binds {exposed} by position; a forwarded keyword of the same "
                    "name raises (make them positional-only)",
                )


def _get_methods(cls: ast.ClassDef) -> _Methods:
    kinds = (ast.FunctionDef, ast.AsyncFunctionDef)
    return {f.name: f for f in cls.body if isinstance(f, kinds)}


def _get_classes(tree: ast.Module) -> dict[str, ast.ClassDef]:
    classes: dict[str, ast.ClassDef] = {}

    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            classes.setdefault(node.name, node)

    return classes


@cache
def _index_classes(root: Path) -> dict[str, _Methods]:
    index: dict[str, _Methods] = {}

    for path in sorted((root / "riko").rglob("*.py")):
        try:
            tree = ast.parse(path.read_text())
        except (OSError, SyntaxError):
            continue

        for name, cls in _get_classes(tree).items():
            index.setdefault(name, _get_methods(cls))

    return index


def _check_colors(tree: ast.Module, path: Path) -> Iterator[Lead]:
    classes = _get_classes(tree)

    for name, cls in classes.items():
        base = name.removeprefix("Async")

        if base == name or not base:
            continue

        bases = {label(b).removesuffix("[]") for b in cls.bases}
        twins = [t for t in (base, f"Sync{base}") if t not in bases]
        local = [_get_methods(classes[t]) for t in twins if t in classes]
        index = _index_classes(ROOT)
        sync = (local or [index[t] for t in twins if t in index] or [{}])[0]

        for method, func in _get_methods(cls).items():
            if (
                isinstance(func, ast.AsyncFunctionDef)
                and isinstance(sync.get(method), ast.FunctionDef)
                and not method.startswith("__")
            ):
                yield Lead(
                    path,
                    func.lineno,
                    "RM802",
                    "colors",
                    f"async `{name}.{method}` shares its sync twin's plain "
                    "method name; prefix it `a`",
                )


def _annotate_parents(tree: ast.AST) -> None:
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            child._rm_parent = node  # type: ignore[attr-defined]


def scan_file(path: Path) -> list[Lead]:
    source = path.read_text()
    tree = ast.parse(source)
    _annotate_parents(tree)
    scanner = Scanner(path, source)
    scanner.visit(tree)
    leads = [
        *scanner.leads,
        *_check_parity(tree, path),
        *_check_colors(tree, path),
        *_check_kwarg_shadow(tree, path),
    ]
    lines = scanner.lines
    kept = []

    for lead in sorted(set(leads), key=lambda x: (x.line, x.code)):
        text = lines[lead.line - 1] if 0 < lead.line <= len(lines) else ""
        suppressed = SUPPRESS.search(text)

        kinds = () if suppressed is None else suppressed.group(1).split(",")

        if lead.kind not in {kind.strip() for kind in kinds}:
            kept.append(lead)

    return kept


def git(*args: str, check: bool = True) -> str:
    return subprocess.run(
        [GIT, *args], cwd=ROOT, capture_output=True, text=True, check=check
    ).stdout


def changed_lines(diff: str) -> dict[Path, set[int]]:
    changed: dict[Path, set[int]] = {}
    current: Path | None = None
    number = 0

    for line in diff.splitlines():
        if line.startswith("+++ "):
            current = None if line.endswith("/dev/null") else ROOT / line[6:]
        elif line.startswith("@@"):
            match = re.search(r"\+(\d+)", line)
            number = int(match.group(1)) if match is not None else 0
        elif current is not None and number:
            if line.startswith("+"):
                changed.setdefault(current, set()).add(number)
                number += 1
            elif line.startswith(" "):
                number += 1

    return changed


def load_diff(diff_file: str) -> str:
    if diff_file == "-":
        text = sys.stdin.read()
        pointer = SAVED_DIFF.search(text)

        if pointer is not None and "diff --git" not in text:
            text = (ROOT / pointer.group(1)).read_text()
    else:
        text = Path(diff_file).read_text()

    return text


def resolve_scope(args: argparse.Namespace) -> dict[Path, set[int]] | None:
    if args.all:
        scope = None
    elif args.diff_file is not None:
        scope = changed_lines(load_diff(args.diff_file))
    elif args.staged:
        scope = changed_lines(git("diff", "--cached", "-U0"))
    else:
        diff = git("diff", "-U0", f"{args.since}...HEAD") if args.since else ""
        scope = changed_lines(diff + git("diff", "-U0", "HEAD"))

        for name in git("ls-files", "--others", "--exclude-standard").splitlines():
            scope[ROOT / name] = set(range(1, 1_000_000))

    return scope


def gen_files(args: argparse.Namespace) -> Iterator[Path]:
    roots = [Path(p).resolve() for p in args.paths] or [
        ROOT / "riko",
        *([ROOT / "tests"] if args.tests else []),
    ]

    for root in roots:
        for path in sorted(root.rglob("*.py")) if root.is_dir() else [root]:
            if (
                path.suffix == ".py"
                and path.name not in GENERATED
                and "__pycache__" not in path.parts
            ):
                yield path


def _get_rule_codes() -> dict[str, list[str]]:
    codes: dict[str, list[str]] = {}

    for code, kind in _RULE_ROW.findall(__doc__ or ""):
        codes.setdefault(kind, []).append(code)

    return codes


def gen_class_table() -> Iterator[str]:
    codes = _get_rule_codes()

    for kind, entry in sorted(CLASS_HISTORY.items(), key=lambda x: (-x[1].count, x[0])):
        rules = " ".join(codes.get(kind, [])) or "probe-only"
        yield f"## {kind}: {rules}; fixed {entry.count}x"
        yield f"refs: {entry.refs}"
        yield f"probe: {entry.probe}"
        yield f"safe: {entry.safe}"

        if entry.guard:
            yield f"guard: {entry.guard}"

        yield ""


def _quote(text: str) -> str:
    escaped = text.replace("\\", "\\\\")
    quote = "'" if escaped.count('"') > escaped.count("'") else '"'
    return quote + escaped.replace(quote, f"\\{quote}") + quote


def _gen_wrapped(text: str, width: int = 74) -> Iterator[str]:
    line = ""

    for word in text.split(" "):
        candidate = f"{line} {word}" if line else word

        if len(candidate) + 1 > width and line:
            yield f"{line} "
            line = word
        else:
            line = candidate

    yield line


def _build_field(text: str) -> str:
    if text == _NONE_RECORDED:
        field = "        _NONE_RECORDED,"
    elif len(f"        {_quote(text)},") <= 88:
        field = f"        {_quote(text)},"
    else:
        body = "\n".join(f"            {_quote(c)}" for c in _gen_wrapped(text))
        field = f"        (\n{body}\n        ),"

    return field


def build_class_history_source(history: dict[str, BugClass] | None = None) -> str:
    lines = ["CLASS_HISTORY = {"]

    for name, entry in (CLASS_HISTORY if history is None else history).items():
        texts = (entry.refs, entry.probe, entry.safe, *filter(None, [entry.guard]))
        fields = [_build_field(text) for text in texts]
        joined = ", ".join(f.strip().removesuffix(",") for f in fields)
        flat = all("\n" not in f for f in fields)

        if flat and len(head := f'    "{name}": BugClass({joined}),') <= 88:
            lines.append(head)
        elif flat and len(f"        {joined}") <= 88:
            lines += [f'    "{name}": BugClass(', f"        {joined}", "    ),"]
        else:
            lines += [f'    "{name}": BugClass(', *fields, "    ),"]

    return "\n".join([*lines, "}"])


def rewrap_class_history(path: Path = Path(__file__)) -> int:
    source = path.read_text()
    start = source.index("CLASS_HISTORY = {")
    end = source.index("\n}\n", start) + 2
    path.write_text(source[:start] + build_class_history_source() + source[end:])
    return 0


def _get_texts(
    history: dict[str, BugClass], non_behavioral: tuple[str, ...]
) -> list[str]:
    return [*(entry.refs for entry in history.values()), *non_behavioral]


def load_subject_index(texts: list[str] | None = None) -> dict[str, list[str]]:
    """
    Loads each subject in HEAD's history with the full shas of its commits.

    Loads nothing when ``texts`` holds no ``<subject>`` ref, so a table citing only
    hashes never runs git.
    """
    cites = texts is None or any(_SUBJECT_REF.search(text) for text in texts)
    log = git("log", "--format=%H %s", "HEAD", check=False) if cites else ""
    index: dict[str, list[str]] = {}

    for line in log.splitlines():
        index.setdefault(line[41:], []).append(line[:40])

    return index


def load_merged(
    root: Path | None = None, run: Callable[..., str] | None = None
) -> set[str] | None:
    """
    Loads the full shas of every commit an integration branch reaches.

    The integration branches are ``base_branches`` in ``root``'s
    ``.claude/land/land.toml``, each kept when it names a commit; ``None`` when none
    does. ``root`` defaults to this repository and ``run``, the git runner whose
    working directory picks the repository, to ``git``.
    """
    run = git if run is None else run
    config = (ROOT if root is None else root) / _LAND_TOML
    data = tomllib.loads(config.read_text()) if config.exists() else {}
    found = [
        ref
        for ref in data.get("base_branches", [])
        if run("rev-parse", "--verify", "-q", f"{ref}^{{commit}}", check=False)
    ]
    return set(run("rev-list", *found).split()) if found else None


def _get_cited(texts: list[str], index: dict[str, list[str]]) -> set[str]:
    hashes = chain.from_iterable(_SHA.findall(strip_subject_refs(t)) for t in texts)
    subjects = chain.from_iterable(_SUBJECT_REF.findall(text) for text in texts)
    resolved = chain.from_iterable(index.get(subject, []) for subject in subjects)
    return {*hashes, *resolved}


def gen_unclassified(
    since: str | None = None,
    texts: list[str] | None = None,
    index: dict[str, list[str]] | None = None,
) -> Iterator[str]:
    base = since or git("describe", "--tags", "--abbrev=0").strip()
    texts = _get_texts(CLASS_HISTORY, NON_BEHAVIORAL) if texts is None else texts
    index = load_subject_index(texts) if index is None else index
    cited = _get_cited(texts, index)
    log = git("log", "--format=%h %s", f"{base}..HEAD", r"--grep=^\[FIX\]")

    for line in log.splitlines():
        sha = line.split(" ", 1)[0]

        if not any(sha.startswith(c) or c.startswith(sha) for c in cited):
            yield line


def report_unclassified(since: str | None = None) -> int:
    lines = list(gen_unclassified(since))

    for line in lines:
        print(line)

    return int(bool(lines))


def _gen_cited_groups(
    refs: str, index: dict[str, list[str]]
) -> Iterator[tuple[str, str]]:
    yield from _CITED_GROUP.findall(strip_subject_refs(refs))

    for subject, group in _CITED_SUBJECT.findall(refs):
        yield from ((sha, group) for sha in index.get(subject, []))


def get_replay_status(sha: str) -> tuple[ReplayStatus, list[str]]:
    """
    Gets a fix's replay status from ``NON_BEHAVIORAL`` and ``CLASS_HISTORY``.

    Shas compare on their first 8 characters; a ``<subject>`` ref cites the commit in
    HEAD's history whose subject equals it. The classes are every class citing the
    fix for ``probe-only``, the ruled ones for ``explained``, the ruled ones whose
    citing ref has no ``;`` note for ``unexplained``, and none otherwise. A trailing
    ``; found by <class> probe`` tag says which audit probe found the fix; it is no
    note.
    """
    short = sha[:8]
    codes = _get_rule_codes()
    index = load_subject_index([entry.refs for entry in CLASS_HISTORY.values()])
    notes = {
        kind: [
            ";" in _FOUND_BY.sub("", group)
            for cited, group in _gen_cited_groups(entry.refs, index)
            if cited[:8] == short
        ]
        for kind, entry in CLASS_HISTORY.items()
    }
    cited = [kind for kind, groups in notes.items() if groups]
    ruled = [kind for kind in cited if kind in codes]
    bare = [kind for kind in ruled if not all(notes[kind])]

    if short in {entry[:8] for entry in NON_BEHAVIORAL}:
        status: tuple[ReplayStatus, list[str]] = ("non-behavioral", [])
    elif bare:
        status = ("unexplained", bare)
    elif ruled:
        status = ("explained", ruled)
    elif cited:
        status = ("probe-only", cited)
    else:
        status = ("uncited", [])

    return status


def report_status(shas: list[str]) -> int:
    for sha in shas:
        status, kinds = get_replay_status(sha)
        print(f"{sha} {status}: {', '.join(kinds)}" if kinds else f"{sha} {status}")

    return 0


def resolve_successor(sha: str) -> str | None:
    """
    Resolves a cited sha HEAD no longer reaches to its rewritten commit.

    The successor is the one commit since ``sha`` forked from HEAD with its subject,
    abbreviated to the cited length; none when no commit or several match.
    """
    subject = git("log", "-1", "--format=%s", sha, check=False).strip()
    base = git("merge-base", sha, "HEAD", check=False).strip()
    log = git("log", "--format=%H %s", f"{base}..HEAD") if subject and base else ""
    matches = [line[: len(sha)] for line in log.splitlines() if line[41:] == subject]
    return matches[0] if len(matches) == 1 else None


def build_ref(full: str, merged: set[str], index: dict[str, list[str]]) -> str | None:
    """
    Builds the citation of the commit ``full``: its 8-character hash once merged.

    An unmerged commit is cited as ``<subject>``, since a rebase keeps its subject but
    not its hash; none when its subject names another commit too or holds ``<``/``>``.
    """
    subject = next((s for s, shas in index.items() if full in shas), "")
    unique = index.get(subject) == [full] and not re.search("[<>]", subject)

    if full in merged:
        ref = full[:8]
    elif unique:
        ref = f"<{subject}>"
    else:
        ref = None

    return ref


def _load_fix(sha: str) -> tuple[str, str]:
    day, _, patch = git("show", "--format=%ad", "--date=format:%m-%d", sha).partition(
        "\n"
    )
    return day, patch


def _place_uncommitted(
    match: re.Match[str],
    fixes: dict[str, tuple[str, str]],
    cite: Callable[[str], str | None],
) -> str:
    _, day, note = match.groups()
    tokens = {
        token for groups in _NOTE_TOKEN.findall(note) for token in groups if token
    }
    scores = Counter(
        {
            sha: sum(bool(re.search(rf"\b{re.escape(t)}\b", patch)) for t in tokens)
            for sha, (fixed, patch) in fixes.items()
            if fixed == day
        }
    ).most_common(2)
    leads = (
        scores and scores[0][1] and (len(scores) == 1 or scores[1][1] < scores[0][1])
    )
    ref = cite(scores[0][0]) if leads else None
    return match.group() if ref is None else f"{ref} {match.group(1)}"


def _replace_span(source: str, start: str, end: str, text: str) -> str:
    head = source.index(start)
    tail = source.index(end, head) + len(end)
    return source[:head] + text + source[tail:]


def _find_full(sha: str, reachable: list[str]) -> str | None:
    return next((full for full in reachable if full.startswith(sha)), None)


def gen_ref_problems(
    history: dict[str, BugClass],
    non_behavioral: tuple[str, ...],
    merged: set[str] | None,
    index: dict[str, list[str]],
) -> Iterator[str]:
    """
    Generates each ref that cites no single commit or cites an unmerged one by hash.

    A ``<subject>`` ref must match exactly one commit in HEAD's history (a reworded
    commit matches none, a generic subject several); a hash ref, or a
    ``NON_BEHAVIORAL`` entry, must name a merged commit when ``merged`` is known.
    """
    reachable = [sha for shas in index.values() for sha in shas]

    for name, entry in history.items():
        for subject in _SUBJECT_REF.findall(entry.refs):
            found = len(index.get(subject, []))

            if found != 1:
                yield f"{name}: <{subject}> matches {found} commits"

        for sha in _CITED_SHA.findall(strip_subject_refs(entry.refs)):
            full = _find_full(sha, reachable)

            if merged is not None and full is not None and full not in merged:
                yield f"{name}: {sha} is not merged; cite it as <subject>"

    for sha in non_behavioral:
        full = _find_full(sha, reachable)

        if merged is not None and full is not None and full not in merged:
            yield f"NON_BEHAVIORAL: {sha} is not merged; it has no subject form"


def check_refs() -> int:
    """
    Checks every ``CLASS_HISTORY`` and ``NON_BEHAVIORAL`` ref without writing.

    Prints each problem ``gen_ref_problems`` finds and returns 1 when any is found.
    """
    problems = list(
        gen_ref_problems(
            CLASS_HISTORY, NON_BEHAVIORAL, load_merged(), load_subject_index()
        )
    )

    for line in problems:
        print(line)

    return int(bool(problems))


def _remap(path: Path, since: str | None, merged: set[str]) -> list[str]:
    index = load_subject_index()
    reachable = list(chain.from_iterable(index.values()))
    texts = _get_texts(CLASS_HISTORY, NON_BEHAVIORAL)
    cited = sorted(
        set(chain.from_iterable(_SHA.findall(strip_subject_refs(t)) for t in texts))
    )
    stale = [sha for sha in cited if not any(h.startswith(sha) for h in reachable)]
    successors = {sha: s for sha in stale if (s := resolve_successor(sha)) is not None}

    def cite(sha: str) -> str | None:
        full = _find_full(sha, reachable)
        return None if full is None else build_ref(full, merged, index)

    def rename(match: re.Match[str]) -> str:
        sha = successors.get(match.group(), match.group())
        return cite(sha) or match.group()

    def rename_entry(sha: str) -> str:
        ref = cite(successors.get(sha, sha)) or sha
        return sha if ref.startswith("<") else ref

    def swap(subject: str) -> str:
        shas = index.get(subject, [])
        merges = len(shas) == 1 and shas[0] in merged
        return shas[0][:8] if merges else f"<{subject}>"

    def rewrite(refs: str) -> str:
        pieces = _SUBJECT_REF.split(refs)
        return "".join(
            swap(piece) if n % 2 else _CITED_SHA.sub(rename, piece)
            for n, piece in enumerate(pieces)
        )

    non_behavioral = tuple(rename_entry(sha) for sha in NON_BEHAVIORAL)
    renamed = {
        name: entry._replace(refs=rewrite(entry.refs))
        for name, entry in CLASS_HISTORY.items()
    }
    unclassified = gen_unclassified(since, _get_texts(renamed, non_behavioral), index)
    fixes = {
        line.split(" ", 1)[0]: _load_fix(line.split(" ", 1)[0]) for line in unclassified
    }
    history = {
        name: entry._replace(
            refs=_UNCOMMITTED.sub(
                lambda m: _place_uncommitted(m, fixes, cite), entry.refs
            )
        )
        for name, entry in renamed.items()
    }
    source = _replace_span(
        path.read_text(),
        "CLASS_HISTORY = {",
        "\n}\n",
        f"{build_class_history_source(history)}\n",
    )
    source = _replace_span(
        source,
        "NON_BEHAVIORAL = (",
        "\n)\n",
        "\n".join(
            ["NON_BEHAVIORAL = (", *(f'    "{sha}",' for sha in non_behavioral), ")\n"]
        ),
    )
    path.write_text(source)
    return [
        *(
            f"{sha}: no single same-subject commit"
            for sha in stale
            if sha not in successors
        ),
        *(
            f"{sha}: successor {new[:8]} is unmerged and its subject is not unique"
            for sha, new in successors.items()
            if cite(new) is None
        ),
        *(
            f"NON_BEHAVIORAL: {sha}: successor {successors[sha][:8]} is unmerged"
            for sha in non_behavioral
            if sha in successors
        ),
        *gen_ref_problems(history, non_behavioral, merged, index),
        *(
            f"{name}: uncommitted {group}"
            for name, entry in history.items()
            for group, *_ in _UNCOMMITTED.findall(entry.refs)
        ),
    ]


def remap_class_history(path: Path = Path(__file__), since: str | None = None) -> int:
    """
    Remaps this file's refs to the commits HEAD reaches after a rebase, fold, or merge.

    A ref cites a merged commit (an integration branch reaches it) by its 8-character
    hash and an unmerged one by ``<subject>``: a stale hash takes its successor, an
    unmerged hash and a pending ``uncommitted`` ref take the citation ``build_ref``
    gives, and a ``<subject>`` ref whose commit has merged becomes its hash. Rewrites
    ``CLASS_HISTORY`` (re-wrapped as ``--rewrap`` builds it) and ``NON_BEHAVIORAL`` in
    place, then prints each ref left unplaced or failing ``gen_ref_problems`` and
    returns 1 when any is. Writes nothing when no integration branch resolves.
    """
    merged = load_merged()
    missing = ["no integration branch resolves: nothing remapped"]
    unplaced = missing if merged is None else _remap(path, since, merged)

    for line in unplaced:
        print(line)

    return int(bool(unplaced))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(__doc__ or "").split("\n\n")[0].strip(),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("paths", nargs="*")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--all", action="store_true")
    group.add_argument("--staged", action="store_true")
    group.add_argument("--since")
    group.add_argument("--diff-file")
    parser.add_argument("--rule", action="append", default=[])
    parser.add_argument("--tests", action="store_true")
    parser.add_argument("--classes", action="store_true")
    parser.add_argument("--unclassified", action="store_true")
    parser.add_argument("--status", action="extend", nargs="+", default=[])
    parser.add_argument("--rewrap", action="store_true")
    parser.add_argument("--remap", action="store_true")
    parser.add_argument("--check-refs", action="store_true")
    parser.add_argument("--diff-ref")
    args = parser.parse_args(argv)

    if args.classes:
        print("\n".join(gen_class_table()).rstrip())
        result = 0
    elif args.unclassified:
        result = report_unclassified(args.since)
    elif args.status:
        result = report_status(args.status)
    elif args.rewrap:
        result = rewrap_class_history()
    elif args.remap:
        result = remap_class_history(since=args.since)
    elif args.check_refs:
        result = check_refs()
    elif args.diff_ref is not None:
        result = report_rule_diff(args)
    else:
        result = scan(args)

    return result


def gen_leads(
    args: argparse.Namespace,
    scope: dict[Path, set[int]] | None,
    scan_path: Callable[[Path], list[Lead]] = scan_file,
) -> Iterator[tuple[Lead, str]]:
    for path in gen_files(args):
        if scope is not None and path not in scope:
            continue

        lines = path.read_text().splitlines()

        for lead in scan_path(path):
            in_scope = scope is None or lead.line in scope[path]
            selected = not args.rule or any(lead.code.startswith(r) for r in args.rule)

            if in_scope and selected:
                yield lead, lines[lead.line - 1].strip()[:90] if lead.line else ""


def format_lead(lead: Lead, text: str) -> str:
    inside = lead.path.is_relative_to(ROOT)
    where = lead.path.relative_to(ROOT) if inside else lead.path
    return f"{where}:{lead.line}: {lead.code}: {lead.message} | {text}"


def require_ref_path(ref: str, current: str) -> str:
    """
    Requires the path ``ref`` tracks this scanner under, found by name once it moved.

    Raises:
        SystemExit: ``ref`` tracks no file of this scanner's name.

    """
    name = Path(current).name
    tracked = git("ls-tree", "-r", "--name-only", ref).splitlines()
    named = [path for path in tracked if Path(path).name == name]

    if not named:
        msg = f"{ref} tracks no {name}"
        raise SystemExit(msg)

    return min(named, key=lambda path: not path.startswith(".claude/"))


def load_scanner(ref: str) -> ModuleType:
    """
    Loads this scanner as committed at ``ref``, under a module name of its own.

    The committed copy is read from this file's path, or, when ``ref`` predates a move,
    from wherever ``ref`` tracks it. It runs with ``__file__`` at that path under the
    repository root, so it scans from the same root, and a distinct name leaves the
    imported ``mistake_scan`` module untouched.
    """
    current = Path(__file__).resolve().relative_to(ROOT).as_posix()
    source = git("show", f"{ref}:{current}", check=False)
    rel = current if source else require_ref_path(ref, current)
    source = source or git("show", f"{ref}:{rel}")
    module = ModuleType("mistake_scan_at_ref")
    module.__file__ = str(ROOT / rel)
    sys.modules[module.__name__] = module
    exec(compile(source, module.__file__, "exec"), module.__dict__)  # noqa: S102
    return module


def report_rule_diff(args: argparse.Namespace) -> int:
    narrowed = args.staged or args.since is not None or args.diff_file is not None
    scope = resolve_scope(args) if narrowed else None
    old_scan = load_scanner(args.diff_ref).scan_file

    def gen_keyed(
        scan_path: Callable[[Path], list[Lead]],
    ) -> Iterator[tuple[_LeadKey, tuple[Lead, str]]]:
        for lead, text in gen_leads(args, scope, scan_path):
            yield (lead.path, lead.line, lead.code), (lead, text)

    old = dict(gen_keyed(old_scan))
    new = dict(gen_keyed(scan_file))
    added = sorted(new.keys() - old.keys())
    removed = sorted(old.keys() - new.keys())
    print(f"# {len(added)} added, {len(removed)} removed")

    for mark, keys, leads in (("+", added, new), ("-", removed, old)):
        for key in keys:
            print(f"{mark} {format_lead(*leads[key])}")

    return int(bool(added or removed))


def scan(args: argparse.Namespace) -> int:
    scope = resolve_scope(args)
    found = list(gen_leads(args, scope))

    def rank(entry: tuple[Lead, str]) -> tuple[int, str, str, int]:
        lead = entry[0]
        return (-CLASS_HISTORY[lead.kind].count, lead.code, str(lead.path), lead.line)

    counts = Counter(lead.kind for lead, _ in found)
    kind = None

    for lead, text in sorted(found, key=rank):
        if lead.kind != kind:
            kind = lead.kind
            entry = CLASS_HISTORY[kind]
            print(
                f"\n## {kind}: fixed {entry.count}x before ({entry.refs}); "
                f"{counts[kind]} leads"
            )

        print(format_lead(lead, text))

    print(
        f"\n{len(found)} leads "
        + " ".join(
            f"{k}={counts[k]}"
            for k in sorted(counts, key=lambda k: -CLASS_HISTORY[k].count)
        ),
        file=sys.stderr,
    )
    return int(bool(found))


if __name__ == "__main__":
    sys.exit(main())
