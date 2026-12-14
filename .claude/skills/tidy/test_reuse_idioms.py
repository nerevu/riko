"""
Smoke-tests reuse_idioms.py rows on real pre-fix hunks and synthetic sites.

Run after editing the tidy scripts:

    uv run --active --no-sync pytest .claude/skills/tidy/test_reuse_idioms.py --no-cov
"""

from __future__ import annotations

import ast
import sys
from functools import cache
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import reuse_index
import reuse_scan
from reuse_idioms import IDIOMS, gen_idiom_helpers, resolve_target

_NON_NULL = {("gen_non_null", "idiom")}
_CHAIN = {("chain", "idiom")}

CLOSE_NOTING = """\
def close_noting(
    close: Callable[[], object], msg: str, *, primary: BaseException | None = None
) -> None:
    try:
        close()
    except Exception as failure:
        raise_failures(msg, failure, primary=primary)
"""

ACLOSE_NOTING = """\
async def aclose_noting(
    close: Callable[[], Awaitable[object]],
    msg: str,
    *,
    primary: BaseException | None = None,
) -> None:
    try:
        await close()
    except Exception as failure:
        cancelled = isinstance(primary, get_cancelled_exc_class())
        raise_failures(msg, failure, primary=None if cancelled else primary)
"""

AMAP_VALUES = """\
async def amap_values[K, V, R](
    func: Callable[[V], Awaitable[R]], item: Mapping[K, V]
) -> dict[K, R]:
    return {key: await func(value) for key, value in item.items()}
"""

REQUIRE_LIMIT = """\
def require_limit(
    value: object, what: str | None = "limit", *, minimum: int = 1
) -> Limit:
    if isinstance(value, float) and value == inf:
        limit: Limit = value
    else:
        expected = "an integer or math.inf"
        limit = require_int(value, what, expected=expected, minimum=minimum)

    return limit
"""

LOCATION = """\
def f(trail):
    return {
        "location": " › ".join(part for part in trail if part is not None),
    }
"""

MILESTONE = """\
def f(legs):
    return {
            "milestone": next((leg for leg in legs if leg is not None), None),
    }
"""

LANDED = """\
def f(dates):
    landed = max((d for d in dates if d is not None), default=None)
"""

STATUSES = """\
def f(found):
        statuses = {progress.status for progress in found if progress is not None}
"""

FIRST_HIT = """\
class WorkflowStores:
    def load(self, name):
        found = None

        for store in self._stores:
            if (found := store.load(name)) is not None:
                break

        return found
"""

CAUSE = """\
def f(cls, exc):
        error = PipelineError(READ_INTERRUPTED_MSG)
        error.__cause__ = exc
        return cls(error=error)
"""

RUN_OUTPUT = """\
def f(self):
        if not isinstance(output := self.output, AsyncIterator):
            raise TypeError("the run's output must be an async iterator")

        return output
"""

PORT_CLOSABLE = """\
def f(envelopes, key, run):
        if not isinstance(envelopes, AsyncClosable):
            raise TypeError(f"port {key!r} must be closable")

        run.add(envelopes)
"""

FILE_TARGET = """\
def f(prepared):
        if not isinstance(prepared.target, FileTarget):
            raise TypeError("_FileWriteSession requires a File target")
"""

SPLIT_COUNT = """\
def f(splits):
        if not isinstance(splits, int) or isinstance(splits, bool):
            msg = f"a split count must be an integer, got {splits!r}"
            raise InvalidPipelineError(msg)
"""

CONFIG_INT = """\
def f(value, what, expected):
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{what} must be {expected}, got {value!r}")
"""

GUARD_NUMBER = """\
def f(value, what):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{what} must be a number, got {value!r}")
"""

TAKE_FIRST = """\
def _take_first(results):
    iterator = iter(results)

    try:
        for item in iterator:
            yield item
            break
    finally:
        if isinstance(iterator, Generator):
            iterator.close()
"""

ATAKE_FIRST = """\
async def _atake_first(results):
    iterator = aiter(results)

    try:
        async for item in iterator:
            yield item
            break
    finally:
        if isinstance(iterator, AsyncGenerator):
            await iterator.aclose()
"""

DRAIN = """\
async def drain(feed, results):
        items = aiter(feed)

        try:
            async for item in items:
                await results.send(item)
        finally:
            if (aclose := getattr(items, "aclose", None)) is not None:
                await aclose()
"""

RGLOB = """\
def _clean():
    for pattern in ("*.pyc", "*.pyo", "*~"):
        for path in ROOT_DIR.rglob(pattern):
            path.unlink(missing_ok=True)
"""

GLOB = """\
def _clean():
    for pattern in ("*.egg-info", "src/*.egg-info"):
        for path in glob(str(ROOT_DIR / pattern)):
            shutil.rmtree(path, ignore_errors=True)
"""

BOUND_NAMES = """\
def _gen_bound_names(targets, node):
                for target in targets:
                    for name in ast.walk(target):
                        if isinstance(name, ast.Name):
                            yield (name.id, node)
"""

AUTO_CLOSE = """\
def __next__(self, primary):
            try:
                self.close()
            except Exception as failure:  # noqa: BLE001 (noted on the primary)
                log_failures("closing the stream", failure, primary=primary)
"""

ACLOSE_SITE = """\
async def f(closer, error):
    try:
        await maybe_async(closer)
    except Exception as failure:  # noqa: BLE001 (noted on the primary or re-raised)
        cancelled = isinstance(error, get_cancelled_exc_class())
        primary = None if cancelled else error
        raise_failures("closing the stream", failure, primary=primary)
"""

THAWED = """\
def f(items):
    thawed = (
        thaw(require_mapping(item, what="item", error=TypeError)) for item in items
    )
"""

LIMIT_SITE = """\
async def async_map(limit):
    if limit < 0:
        raise ValueError("limit cannot be negative")
"""

CLOSE_NOTING_SITE = """\
def f(close, msg, primary):
    try:
        close()
    except Exception as failure:
        raise_failures(msg, failure, primary=primary)
"""

AMAP_SITE = """\
async def f(b, acquire):
    return {s: await acquire(r) for s, r in b.items()}
"""

NESTED_OUTER = """\
def f(xs, g):
    for a in xs:
        for b in g(a):
            print(a, b)
"""

WITH_CLOSING = """\
def f(x):
    with maybe_closing(iter(x)) as it:
        print(it)
"""

CLOSE_AND_LOG = """\
def f(src):
    it = iter(src)

    try:
        consume(it)
    finally:
        if isinstance(it, Generator):
            it.close()

        logger.debug("closed")
"""

CLOSE_UNBOUND = """\
def f(src):
    it = iter(src)
    log = []

    try:
        consume(it, log)
    finally:
        if isinstance(it, Generator):
            it.close()
"""

REUSE_OK = """\
def f(xs):
    return (x for x in xs if x is not None)  # reuse-ok: gen_non_null
"""

CASES = [
    pytest.param(
        "riko/cli/_gen_forward_track.py",
        LOCATION,
        (),
        _NON_NULL,
        id="45d9786cf-location",
    ),
    pytest.param(
        "riko/cli/_gen_forward_track.py",
        MILESTONE,
        (),
        _NON_NULL,
        id="45d9786cf-milestone",
    ),
    pytest.param("riko/cli/_planning.py", LANDED, (), _NON_NULL, id="6d6a6447f-landed"),
    pytest.param("riko/cli/_planning.py", STATUSES, (), set(), id="6d6a6447f-statuses"),
    pytest.param(
        "riko/runtime/_workflow_stores.py",
        FIRST_HIT,
        (),
        _NON_NULL,
        id="2c7af98a5-first-hit",
    ),
    pytest.param(
        "riko/base/_tee.py", CAUSE, (), {("with_cause", "idiom")}, id="74792e2e0-cause"
    ),
    # Real require-type hunks no row catches yet; a row that does flips these.
    pytest.param(
        "riko/execution/_async_execution.py",
        RUN_OUTPUT,
        (),
        set(),
        id="run-output-missed",
    ),
    pytest.param(
        "riko/execution/_async_execution.py", PORT_CLOSABLE, (), set(), id="port-missed"
    ),
    pytest.param(
        "riko/runtime/_write_session.py",
        FILE_TARGET,
        (),
        set(),
        id="write-session-missed",
    ),
    pytest.param(
        "riko/bado/itertools.py",
        TAKE_FIRST,
        (),
        {("maybe_closing", "idiom")},
        id="d229b9b92-take-first",
    ),
    pytest.param(
        "riko/bado/itertools.py",
        ATAKE_FIRST,
        (),
        {("maybe_aclosing", "idiom")},
        id="c1d30308d-atake-first",
    ),
    pytest.param(
        "riko/bado/_concurrent.py",
        DRAIN,
        (),
        {("maybe_aclosing", "idiom")},
        id="c1d30308d-drain",
    ),
    pytest.param("riko/cli/_clean.py", RGLOB, (), _CHAIN, id="466a34778-rglob"),
    pytest.param("riko/cli/_clean.py", GLOB, (), set(), id="466a34778-glob"),
    pytest.param(
        "riko/cli/_lint_helpers.py", BOUND_NAMES, (), _CHAIN, id="466a34778-bound-names"
    ),
    pytest.param(
        "riko/base/_tee.py",
        AUTO_CLOSE,
        (("riko/base/_iterutils.py", CLOSE_NOTING),),
        set(),
        id="auto-close",
    ),
    pytest.param(
        "riko/bado/_async_tee.py",
        ACLOSE_SITE,
        (("riko/bado/_aiterutils.py", ACLOSE_NOTING),),
        set(),
        id="aclose",
    ),
    pytest.param(
        "riko/bado/itertools.py",
        LIMIT_SITE,
        (("riko/base/_config.py", REQUIRE_LIMIT),),
        set(),
        id="678aa92de-limit",
    ),
    pytest.param(
        "riko/runtime/_close.py",
        CLOSE_NOTING_SITE,
        (("riko/base/_iterutils.py", CLOSE_NOTING),),
        {("close_noting", "exact")},
        id="synthetic-close-noting",
    ),
    pytest.param(
        "riko/execution/_acquire.py",
        AMAP_SITE,
        (("riko/bado/_util.py", AMAP_VALUES),),
        {("amap_values", "exact")},
        id="synthetic-amap-values",
    ),
    pytest.param(
        "riko/cli/_docs.py", NESTED_OUTER, (), set(), id="synthetic-nested-uses-outer"
    ),
    pytest.param(
        "riko/cli/_docs.py", WITH_CLOSING, (), set(), id="synthetic-with-maybe-closing"
    ),
    pytest.param(
        "riko/cli/_docs.py", CLOSE_AND_LOG, (), set(), id="synthetic-close-and-log"
    ),
    pytest.param(
        "riko/cli/_docs.py", CLOSE_UNBOUND, (), set(), id="synthetic-close-unbound"
    ),
    pytest.param("riko/cli/_docs.py", REUSE_OK, (), set(), id="synthetic-reuse-ok"),
]

ABSENT_CASES = [
    pytest.param(
        "riko/definitions/_pipeline_definition.py",
        SPLIT_COUNT,
        "require_instance",
        id="split-count",
    ),
    pytest.param(
        "riko/base/_config.py", CONFIG_INT, "require_instance", id="config-int"
    ),
    pytest.param(
        "riko/base/_require_guards.py",
        GUARD_NUMBER,
        "require_instance",
        id="guard-number",
    ),
    pytest.param(
        "riko/cli/_docs.py",
        "def f(xs):\n    return filter(None, xs)\n",
        "gen_non_null",
        id="synthetic-filter-none",
    ),
    pytest.param(
        "riko/cli/_docs.py",
        "def f(xs):\n    return [x for x in xs if x]\n",
        "gen_non_null",
        id="synthetic-truthy-list",
    ),
]


@cache
def _get_target_sources() -> tuple[reuse_index.Source, ...]:
    modules = {row.target.rpartition(".")[0] for row in IDIOMS}
    paths = (
        reuse_index.ROOT.joinpath(*module.split(".")).with_suffix(".py")
        for module in sorted(modules)
        if module.startswith("riko.")
    )
    loaded = map(reuse_index.load_source, paths)
    return tuple(source for source in loaded if source is not None)


@cache
def _get_idiom_helpers() -> tuple[reuse_index.Helper, ...]:
    sources = list(_get_target_sources())
    return tuple(gen_idiom_helpers(sources, reuse_index.MIN_SIZE))


def _get_found(
    site_spec: tuple[str, str], *helper_specs: tuple[str, str]
) -> set[tuple[str, str]]:
    site = reuse_index.build_source(*site_spec)
    sources = [reuse_index.build_source(*spec) for spec in helper_specs]
    real = reuse_index.gen_helpers(sources, reuse_index.MIN_SIZE)
    helpers = [*_get_idiom_helpers(), *real]
    bodies = reuse_scan.get_whole_bodies(helpers)
    return {
        (match.helper.name, match.helper.tier)
        for match in reuse_scan.gen_matches(helpers, [site], None, bodies)
    }


@pytest.mark.parametrize(("path", "site", "helpers", "expected"), CASES)
def test_gen_matches_flags_restated_idioms(
    path: str,
    site: str,
    helpers: tuple[tuple[str, str], ...],
    expected: set[tuple[str, str]],
):
    assert _get_found((path, site), *helpers) == expected


@pytest.mark.parametrize(("path", "site", "name"), ABSENT_CASES)
def test_gen_matches_skips_near_idioms(path: str, site: str, name: str):
    assert name not in {found for found, _ in _get_found((path, site))}


def test_gen_matches_finds_no_lead_in_a_thawed_genexp():
    sources = list(_get_target_sources())
    site = reuse_index.build_source("riko/io/_serialization.py", THAWED)
    helpers = [
        *_get_idiom_helpers(),
        *reuse_index.gen_helpers(sources, reuse_index.MIN_SIZE),
    ]
    bodies = reuse_scan.get_whole_bodies(helpers)
    assert not list(reuse_scan.gen_matches(helpers, [site], None, bodies))


def test_gen_idiom_helpers_builds_every_row_above_the_minimum_size():
    helpers = _get_idiom_helpers()
    sizes = [reuse_index.get_size(h.pattern, h.params) for h in helpers]
    assert len(helpers) == len(IDIOMS)
    assert all(size >= reuse_index.MIN_SIZE for size in sizes)
    assert {h.tier for h in helpers} == {"idiom"}
    assert [h.note for h in helpers] == [row.call for row in IDIOMS]


def test_resolve_target_finds_every_riko_target():
    sources = list(_get_target_sources())

    for row in IDIOMS:
        module, _, name = row.target.rpartition(".")

        if module.startswith("riko."):
            found = resolve_target(sources, module, name)
            assert found is not None
            source, node = found
            assert (source.module, node.name) == (module, name)


def test_resolve_target_homes_on_the_implementation_past_overloads():
    helper = next(h for h in _get_idiom_helpers() if h.name == "gen_non_null")
    assert isinstance(helper.node, ast.FunctionDef)
    assert not reuse_index.is_stub(helper.node)


def test_resolve_target_raises_for_a_missing_target():
    with pytest.raises(LookupError, match="does not resolve"):
        resolve_target(list(_get_target_sources()), "riko.base._iterutils", "nope")


def test_resolve_target_skips_a_module_not_scanned():
    assert resolve_target([], "riko.base._iterutils", "gen_non_null") is None


def test_gen_idiom_helpers_follows_restricted_roots():
    example = reuse_index.build_source("examples/demo.py", "def f(x):\n    return x\n")
    iterutils = next(
        s for s in _get_target_sources() if s.module == "riko.base._iterutils"
    )
    names = {h.name for h in gen_idiom_helpers([iterutils], reuse_index.MIN_SIZE)}
    assert not list(gen_idiom_helpers([example], reuse_index.MIN_SIZE))
    assert names == {"gen_non_null", "with_cause", "maybe_closing", "chain"}


def test_gen_idiom_helpers_raises_for_a_scanned_module_missing_its_target():
    stub = reuse_index.build_source(
        "riko/base/_iterutils.py", "def other():\n    pass\n"
    )

    with pytest.raises(LookupError, match="does not resolve"):
        list(gen_idiom_helpers([stub], reuse_index.MIN_SIZE))


def test_is_reachable_lets_a_base_site_use_the_library_row():
    helper = next(h for h in _get_idiom_helpers() if h.name == "chain")
    site = reuse_index.build_source("riko/base/_graph.py", RGLOB)
    assert reuse_index.get_layer(helper.source.module) is None
    assert reuse_index.is_reachable(site, helper)
    assert _get_found(("riko/base/_graph.py", RGLOB)) == _CHAIN
