# Primitive libraries gameplan

> **Scope:** The ideal folder layout for riko's generic primitives: each one sits in a
> seam that can later become a standalone library, so extraction is a directory move
> plus an import rewrite, not a refactor. Nothing is extracted by this plan. It covers
> the inventory, the proposed libraries, the target tree, the import contracts that
> keep each library clean from day one, the decoupling work, and the migration order.
>
> **Ownership boundary.** [dependency-layers.md](dependency-layers.md) owns the package
> layer DAG and the `[tool.importlinter]` contracts. This plan proposes changes to them
> (a new bottom layer and per-library contracts, § 4); once a slice lands, the change
> is recorded there. [bado-anyio-alignment.md](bado-anyio-alignment.md) still owns
> which `bado` helpers AnyIO subsumes, and
> [execution-semantics.md](execution-semantics.md) Appendix A still owns the runtime
> semantics of the async primitives. This plan moves code without changing what it
> does.
>
> **Evidence.** Drafted 2026-12-21. Every coupling edge below was read from the AST
> import graph of the 2026-12-21 tree. `rt` marks a runtime import and `tc` an import
> under `if TYPE_CHECKING:`. Line numbers will drift as the tree moves on, so re-derive
> them before starting a slice.

## Summary

- **Four libraries earn a seam now.** `typekit` (guards, narrowing and small functional
  helpers), `recordkit` (immutable mappings, `DotDict` and canonical encoding), `bado`
  (sync and async stream primitives) and `archlint` (import-architecture contracts).
  These are working names; the naming decision is D6.
- **Three existing libraries absorb code instead of a new library being made.** pygogo
  takes the colorized formatter, meza takes the re-encoder, typed `Objectify` and
  `listize`, and pkutils takes the repository tooling it already has diverged copies
  of (decision D4).
- **Recommended layout: (a), a vendored-library area inside the package**
  (`riko/_lib/<lib>/`). Each library imports only the standard library, its declared
  third-party dependencies and lower libraries. The area becomes a new bottom layer
  below `base`.
- **The coupling is mostly mechanical.** It comes from three patterns:
  - riko exception classes used as default `error=` arguments;
  - `settings` and `Limit` imported from `base/_config.py`;
  - typing aliases imported from `riko.types` under `TYPE_CHECKING`.
- **Biggest payoff first:** the seam and its contracts (slice `seam`), then `typekit`.
  Every other library depends on `typekit`, and it holds most of the edges, with 451
  imported names pointing into it from riko.

## 1. Inventory

The candidates were classified by reading each module's imports and the names it
uses, not by file name. Three classes:

- **generic:** no riko concepts; usable as-is elsewhere;
- **generic-but-coupled:** a generic idea that imports riko types, config, logging or
  exceptions today;
- **riko-domain:** stays in riko.

**Absorb?** says whether meza, mezmorize or pygogo already covers the area. Their
exports were read from the installed wheels (meza 0.48.2, mezmorize 0.33.1,
pygogo 1.3.0). For meza, the local checkout's HEAD on 2026-12-21 was also
checked: its `Objectify` (`meza/fntools.py:119`), `listize` (`:1165`) and `Reencoder`
(`meza/io.py:194`) are still untyped.

### 1.1 `riko/base/`

| Module | Class | Coupling edges | Absorb? |
| --- | --- | --- | --- |
| `_guards.py` (generic shape guards, `isinstance_strict`) | generic-but-coupled | `_config.settings`, used for `lru_cache` sizes, `_guards.py:37` (rt; used at 106, 111, 206, 546); `InvalidPipelineError` `_guards.py:38` (rt; `error=` default at 270, 278, 285, 359, 372; raised at 531); `requests.structures.CaseInsensitiveDict` `_guards.py:34` (rt; 249, 339 — redundant, because it already subclasses `Mapping`); `AnyIterable` `_guards.py:45` (tc); `Func`/`AsyncFunc` `_guards.py:46` (tc); `types.modules.Conf` `_guards.py:47` (tc) | no |
| `_guards.py` (closer half: `SyncClosable`, `AsyncClosable`, `get_*_closer`, `ASYNC_*_MSG`) | generic-but-coupled | `settings`-sized `lru_cache` on `_has_async_closer` (`_guards.py:546`) | no (goes to `bado`) |
| `_require_guards.py` | generic-but-coupled | `InvalidPipelineError` `_require_guards.py:34` (rt; `error=` default at 203, 263, 323, 652, 697, 706, 714, 767, 775, 782, 822, 920, 1008, 1055–1056, 1108; raised at 1310); `DynamicConf` `:42` (tc); `StrLike` `:43` (tc); `Func` `:44` (tc). `require_conf_key` (`:1315`) is riko-domain. Doctests print `riko.exceptions.InvalidPipelineError` (e.g. `:229`, `:233`, `:299`) | no |
| `_typing.py` | generic-but-coupled | `InvalidPipelineError` `_typing.py:33` (rt; `error=` default at 190, 245; doctest `:222`); doctest names `riko.__definitely_missing__` (`:310`) | no |
| `_recordutils.py` | generic | none (attrs, typekit-internal only) | no |
| `_funcutils.py` | generic-but-coupled | `get_logger` `_funcutils.py:6` (rt); `Func` `:12` (tc) | no |
| `_sentinels.py` (`MISSING`) | generic | none | no |
| `_sentinels.py` (`StreamState`) | riko-domain | used by `types/_streams.py:22`, `_dotdict.py:26`, `runtime/_pubsub/_sync.py:12` | — |
| `_iterutils.py` (generic iteration: `gen_instances`, `gen_non_null`, `sort_stably`, `peek`, …) | generic | none | partial: `meza.process.peek(records, n)` has a different contract; keep riko's |
| `_iterutils.py` (failure helpers: `with_cause`, `raise_stored`, `raise_translated`, `log_failures`, `raise_failures`, `raising_*`) | generic-but-coupled | `get_logger` `_iterutils.py:44` (rt; used at 696, 699) | no |
| `_iterutils.py` (lifecycle: `auto_close`, `maybe_closing`, `fan_out`, `imap*`, `flat_map`, `InContext`) | generic-but-coupled | `PipelineError`, `InvalidPipelineError` `_iterutils.py:33` (rt; raised at 533, 1003, 1130); `Closable` `:60` (tc); `AnyIterable` `:61` (tc); `Limit` `:64` (tc); doctest `from riko.ext import auto_close` `:8` | no (goes to `bado`) |
| `_tee.py` | generic-but-coupled | `PipelineError`, `PipelineStateError` `_tee.py:27` (rt; raised at 134, 149, 222, 378); `Limit`, `require_limit` `:26` (rt); doctest `from riko import PipelineError` `:72` | no |
| `_canonical.py` | generic-but-coupled | `IdentityEncodingError`, `CyclicIdentityError` `_canonical.py:26` (rt; raised at 120, 185, 238; caught at 357, 491); `Func` `:36` (tc) | mezmorize could host `repr_cache` (`:449`), but `repr_cache` depends on the canonical encoder; keep them together |
| `_dotdict.py` | generic-but-coupled | `get_logger` `_dotdict.py:16` (rt; used at 127); base class `requests.structures.CaseInsensitiveDict` `:10`, `:198` (rt; a heavy third-party dependency for a mapping); `Item`, `StatefulItem` `:24` (tc); `StreamState` `:26` (tc; the `dictize` overload at `:243` is riko-domain) | meza is the natural home by topic (records), but see D5 |
| `_dateutils.py` (`resolve_tzinfo`, `resolve_tt_tzinfo`, `tt_to_datetime`, the `AwareDT`…`NaiveST` aliases at `:84`–`:87`) | generic-but-coupled | `resolve_tt_tzinfo` reads `TZINFOS` (`_dateutils.py:174`–`:175`), which is built from `pytz.common_timezones` (`:77`); `tt_to_datetime` calls it (`:271`). The canonical encoder's `struct_time` path (`_canonical.py:111`) depends on that table, so digests do too | no |
| `_dateutils.py` (`Deadline`) | generic | none (attrs) | no |
| `_dateutils.py` (`TZINFOS`, `gen_tzinfos`, `load_local_tz`, `get_tzname`, `NOW`/`TODAY`) | generic-but-coupled | `pytz` `_dateutils.py:23` (rt; used at 77) | meza (`meza.convert.to_datetime`) overlaps; deferred with `coercion/_dates.py` |
| `_config.py` (`Limit`, `require_limit`, `require_int`, `as_maxsize`, `get_worker_cnt`) | generic-but-coupled | `get_logger` `_config.py:15` (rt; used only by `Settings` at 208); `build_type_message` `:14` (rt) | no |
| `_config.py` (`Settings`, ports, policy constants) | riko-domain | — | — |
| `_exceptions.py` (`build_type_message`, `get_exc_info`, `ExcInfo`) | generic | `Func` `_exceptions.py:18` (tc) | no |
| `_exceptions.py` (the riko error hierarchy) | riko-domain | — | — |
| `_logging.py` | riko-domain | `DefaultFormatter` (`_logging.py:33`) duplicates `pygogo.formatters.ColorizedFormatter` | **pygogo** absorbs the formatter |
| `_graph.py` | generic | `FrozenDict` `_graph.py:24` (tc) | no; too thin to earn a library (§ 7.1) |
| `_strutils.py` | generic | `RUFF_FORMAT_TIMEOUT` `_strutils.py:11` (rt; `ruff_format` at 206) | `ruff_format` and `get_codegen_note` follow D4 |
| `_paths.py` | riko-domain (repository paths); `is_http_url`/`normalize_url` are generic but tiny | — | no |
| `_api_surface.py`, `_verbs.py`, `_user_agents.py` (generated), `currencies.py`, `locations.py` | riko-domain | — | meza exports `CURRENCIES` (symbols only), which doesn't cover `currencies.py` |

### 1.2 `riko/bado/`

All eight implementation modules are generic in purpose. They are coupled by `settings`,
the default concurrency limit, riko exceptions, the riko logger, and doctests that
import the riko facade.

| Module | Coupling edges |
| --- | --- |
| `_aiterutils.py` | `settings` `_aiterutils.py:34` (rt; `yield_interval` at 67); `resolve_closer` `types._io` `:44` (rt); `Closable` `:59`, `AnyIterable`/`AsyncStreamOf` `:60` (tc); doctests `from riko import alist, as_async, run` and `from riko.ext import aauto_close` (`:14`, `:15`) |
| `_async_tee.py` | `PipelineStateError` `_async_tee.py:17` (rt; raised at 209); shares `TeeLimits` and friends with `base/_tee.py` (`:20`) |
| `_backend.py` | **httpx** `_backend.py:33`, `:117` (rt): `AsyncClient`, `HTTPStatusError`, `TimeoutException`, and `HTTPXResponse` belong to riko's I/O. They share one `try` block with anyio/asyncer, so `is_async` (`:124`) also means "httpx is installed". `Func` `:15` (tc) |
| `_concurrent.py` | `DEF_CONCURRENCY_LIMIT`, `settings` `_concurrent.py:40` (rt; defaults at 589, 779, 853; `shutdown_timeout` at 842, 915); `CancelledCallError` `:41` (rt; at 432); stream aliases `:73` (tc); doctest `from riko import async_map, …` `:16` |
| `_fan_in.py` | `DEF_CONCURRENCY_LIMIT` `_fan_in.py:15` (rt; default at 93); `Limit` `:22` (tc) |
| `_map.py` | `DEF_CONCURRENCY_LIMIT` `_map.py:32` (rt; defaults at 188, 282); `CancelledCallError` `:33` (rt; at 129); `AnyIterable` `:52` (tc); doctest `:13` |
| `_util.py` | `get_logger` `_util.py:31` (rt; used at 182); `Func`/`AsyncFunc` `:50` (tc); doctest `:8` |
| `itertools.py` | `settings` `itertools.py:31` (rt; `yield_interval` at 274); `get_logger` `:32` (rt); doctests `:17`, `:18` |
| `__init__.py` | riko's STABLE facade (`_api_surface.py:4` `BADO`); stays in riko |

### 1.3 `riko/types/` (generic halves)

| Module (symbols) | Class | Coupling edges |
| --- | --- | --- |
| `_wrappers.py` (`Func`, `AsyncFunc`, `_wrappers.py:71–72`) | generic | none (pure `Callable` aliases) |
| `_streams.py` (`StreamOf`, `CascadeOf`, `AsyncStreamOf`, `AsyncCascadeOf`, `ClosableAsyncStream`, `CoroutineObj`, `Leaf`, `AnyIterable`; `_streams.py:58–92`) | generic | none (stdlib typing) |
| `_io.py` (`Closable`, `Closer`, `resolve_closer`, `require_closer`; `_io.py:33–114`) | generic-but-coupled | `InvalidPipelineError` `_io.py:11` (rt; raised at 95, 102) |
| `_io.py` (`resolve_user_agent`, `PathLike`) | riko-domain | `_package.default_user_agent` `:10`, `base._user_agents` `:21`, `types._enums` `:23` |
| `_frozendict.py` (`FrozenDict`, `FrozenJSONDict`, `freeze`, `json_freeze`, `thaw`, converters) | generic-but-coupled | `InvalidPipelineError` `_frozendict.py:19` (rt; raised at 179, 194; `error=` default at 476, 528, 605; doctest `:429`) |
| `_frozendict.py` (`is_conf_rule`, workflow aliases `FrozenConf`…`FrozenWorkflowEdges`) | riko-domain | `RikoNode` `:31`, `Embed` `:33`, `types._workflow` `:34`, `AnyConfRule` `:43` (all tc) |

### 1.4 Other layers

| Module | Class | Coupling edges / reason | Absorb? |
| --- | --- | --- | --- |
| `execution/_pools.py` (`WorkerPool`) | generic | `Deadline` `_pools.py:23`, `gen_instances` `:24` — both move to libraries, so no riko edge remains | no (goes to `bado`) |
| `execution/_resource_acquisition.py` | riko-domain | resource plans `types._resource` `:22` (tc); `thaw` `:13` | — |
| `execution/` (the rest) | riko-domain | — | — |
| `runtime/_pubsub/` | generic-but-coupled, **premature** | `Item` `_types.py:5`; `DuplicateReceiverError`/`ReceiverUnavailableError` `_async.py:18`, `_sync.py:10`; `StreamState` `_sync.py:12` | no |
| `coercion/_objectify.py` | generic-but-coupled | already subclasses `meza.fntools.Objectify` (`_objectify.py:44`, `:47`) to add typing and `Mapping`; `map_keys` `:10`, `is_mapping` `:11` | **meza** absorbs the typed `Objectify` |
| `coercion/_sequences.py` (`listize`, `gen_items`) | generic-but-coupled | `map_values`, `multi_try` `:14`, guards `:15`; riko stream aliases `:22`–`:23` (tc) | **meza** (`meza.fntools.listize(item)` exists, untyped) |
| `coercion/_sequences.py` (`truncate_content`, `Chainable`) | riko-domain | — | — |
| `coercion/_dates.py` | generic-but-coupled, **deferred** | `settings` (cache size) `_dates.py:16`–`:17` (used at 35); `base._dateutils` `:18`; `DateDict` `:31` (tc) | meza overlaps (`meza.convert.to_date`/`to_datetime`) |
| `coercion/cast.py`, `_dataclass.py`, `_dynamic_conf.py`, `_configs.py` (generated) | riko-domain | `CastType`, conf rules, currencies/locations | — |
| `io/_reencode.py` | generic-but-coupled | `ENCODING` (from settings) `_reencode.py:18`; `peek` `:19`; `SyncClosable` `:25`, `FileLike` `:27` (tc) | **meza** — `meza.io.Reencoder` exists; riko's is a lazy rewrite that strips the BOM |
| `io/_filelike.py` (protocols `Readable`, `IOLike`, `BinaryIOLike`) | generic | `AnyStr` `:26` (tc); `Opener` aliases `io._sync.Fetch` `:29` (riko half) | travels with the re-encoder |
| `io/_sync.py`, `io/_async.py` (`Fetch`, openers, `ReplayReader`) | generic-but-coupled, **premature** | `settings.fetch_timeout` defaults (`_sync.py:420`…`:470`, `_async.py:206`, `:353`, `:434`); `resolve_user_agent` (`_sync.py:43`, `_async.py:42`); `repr_cache` `_sync.py:37`; mezmorize `_sync.py:33` | mezmorize stays the cache dependency |
| `io/_serialization.py` | riko-domain | the `Formats` enum `:19`; csv2ofx | — |
| `parsing/documents.py` | generic-but-coupled, **deferred** | `DotDict` `:27`; `io._sync.Fetch`/`ReplayReader` `:34`; `STREAMING_THRESHOLD_BYTES` `:26` | meza overlaps (`read_html`, `read_json`) |
| `parsing/config.py`, `rss/*` | riko-domain | conf parsing; feeds are riko's domain | — |
| `cli/_import_graph.py` | generic-but-coupled | `RikoError` `_import_graph.py:12` (`ImportLintError(RikoError)` at 22) | no |
| `cli/_lint_import_architecture.py` (`SameLayerContract`, `ImportLayers`) | generic-but-coupled | `require_listlike`/`require_mapping` `:19`; `PYPROJECT` `:20`; `cli._gen_blocks.load_pyproject` `:22` | no |
| `cli/_lint_canonical_imports.py`, `cli/_lint_relative_imports.py` | generic | only `cli._import_graph` (`:9`, `:8`) | no |
| `cli/_lint_bounds.py`, `_lint_deps.py`, `_ratchet.py`, `_docstyle.py`, `_lint_rst.py`, `_build.py`, `_release.py`, `_upgrade.py`, `_test.py` | generic-but-coupled | the riko project name, e.g. `_lint_bounds.py:369`, `:376`, `:420` and `[tool.riko.*]` in `_ratchet.py:36`, `:138`. **pkutils already holds diverged copies** of all nine in its unshipped `manage/` directory (e.g. `_docstyle` is 352 lines there vs 997 here) | **pkutils** (D4) |
| `cli/_gen_blocks.py` | generic | `JSONValue` `:21` (tc) | pkutils (D4) |
| `_planning.py`, `_gen_forward_track.py` | generic-but-coupled | riko's gameplan paths (`GAMEPLANS_DIR`, `SEQUENCE_PATH`, `TRACKER_PATH`), its `R`-track rules, `riko.base` guards and `FrozenDict`, `_lint_rst`; every portfolio repo's gameplans already use them | **pkutils** (D4) |
| `cli/_upstream.py`, `_lint_external.py`, `_docs.py` | generic-but-coupled | the engines are generic; the checks, tripwires and doc rules name riko's dependencies and gameplans | pkutils (D4): the engines; riko keeps its checks |
| `cli/_gen_*` (the rest), `_lint_ownership.py`, `_lint_tests.py`, the rest | riko-domain | they name riko paths, tiers, gameplans, execution functions | — |

## 2. Candidate libraries

### 2.1 Library DAG

```text
typekit  <-  recordkit
typekit  <-  bado
typekit  <-  archlint
```

An arrow points from a library to the library it depends on. `recordkit`, `bado` and
`archlint` are independent of each other, so the DAG has no cycles (checked with
`networkx.simple_cycles` over the planned edges). meza, pygogo and pkutils sit outside
riko and depend on none of these libraries. Anything riko upstreams to them must
inline the small helpers it uses today (§ 5, D-meza).

### 2.2 `typekit`

- **Purpose:** runtime type guards, `require_*` narrowing, typing introspection, and
  small functional, iteration and failure helpers for strictly typed Python.
- **Members:**
  - `_guards.py`, from `base/_guards.py` minus the closer half;
  - `_require.py`, from `base/_require_guards.py` minus `require_conf_key`;
  - `_typing.py`, `_records.py` and `_funcs.py`, from `base/_typing.py`,
    `base/_recordutils.py` and `base/_funcutils.py`;
  - `_sentinels.py` (`MISSING`, `MissingType`, `is_missing_type`);
  - `_iter.py` and `_failures.py`, the generic halves of `base/_iterutils.py`;
  - `_bounds.py` (`Limit`, `require_limit`, `require_int`, `as_maxsize`,
    `get_worker_cnt`);
  - `_messages.py` (`build_type_message`, `get_exc_info`);
  - `_types.py` (`Func`, `AsyncFunc`, `AnyIterable`, and `StrLike` from
    `types/_enums.py:21`, which `normalize_strs` takes at `_require_guards.py:1052`);
  - `_errors.py` (new: `GuardError`).
- **Third-party dependencies:** `attrs` (`_guards.py:33`, `_recordutils.py:13`,
  `_require_guards.py:31`) and `typing-extensions` (`_guards.py:35`,
  `_require_guards.py:32`, `_sentinels.py:7`, `_typing.py:31`), plus `more-itertools`
  (`_iterutils.py:31`), because `betwix` uses it. `requests` is dropped (D-requests).
- **Library dependencies:** none.
- **Users outside riko:** any strictly typed (basedpyright or mypy-strict) codebase
  that narrows untyped input. The `require_from_typed_dict`/`require_from_attrs` family
  (`_require_guards.py:257`, `:316`) has no common equivalent. meza, pkutils and the
  riko-site work are the nearest in-house users.
- **Readiness: needs decoupling.** The work is error injection (D-errors), the
  import-time cache size (D-knobs), lib-local loggers (D-log) and moving the type
  aliases down (D-types).

### 2.3 `recordkit`

- **Purpose:** immutable mappings, a case-insensitive dotted-path record, and a
  deterministic canonical encoding with versioned digests for Python values.
- **Members:**
  - `_frozen.py` (the generic half of `types/_frozendict.py`);
  - `_dotdict.py`;
  - `_canonical.py`, including `repr_cache`;
  - `_time.py` (`resolve_tzinfo`, `resolve_tt_tzinfo`, `tt_to_datetime`, which
    `_canonical.py:25` needs);
  - `_errors.py` (`IdentityEncodingError`, `CyclicIdentityError`, `FreezeError`).
- **Third-party dependencies:** `attrs` (`_canonical.py:23`, `_frozendict.py:16`) and
  `typing-extensions` (`_frozendict.py:17`). `requests` is dropped (D-dotdict).
  `pytz` does not come along: only `gen_tzinfos` (`_dateutils.py:77`) uses it, and
  that stays in riko.
- **Library dependencies:** `typekit` (guards in `_canonical.py:27` and
  `_frozendict.py:21`; `map_values` in `_dotdict.py:13`; `sort_stably` in
  `_canonical.py:28`).
- **Users outside riko:** anything that needs stable cache keys or fingerprints across
  processes (`hash()` is randomized), plus attrs users who want
  `eq=canonical_key`-style structural equality that keeps `1` and `True` apart.
  `DotDict` serves scraping and config code.
- **Readiness: needs decoupling.** The work is injecting the timezone table (D-time),
  moving the identity errors (D-errors),
  replacing the `DotDict` base class (D-dotdict) and splitting `StreamState`/`dictize`
  out (D-state).

### 2.4 `bado`

- **Purpose:** sync and async stream primitives:
  - close-on-finish adapters and closer resolution;
  - buffered tees (sync and async);
  - bounded concurrent maps and fan-in;
  - a thread worker pool with deadlines;
  - AnyIO backend guards.
- **Members:**
  - the eight `riko/bado/_*.py` and `itertools.py` implementation modules;
  - `_tee.py` (from `base/_tee.py`) and `_iterutils.py` (the lifecycle half);
  - `_closers.py`, the closer halves of `base/_guards.py` and `types/_io.py`;
  - `_types.py`, the generic stream aliases;
  - `_deadline.py` (`Deadline`) and `_pools.py` (`WorkerPool`);
  - `_errors.py` (new: `StateError`, `BufferError`, `CancelledCallError` bases).
- **Third-party dependencies:** `attrs` (`_util.py:22`, `_tee.py:24`, `_pools.py:21`)
  and `more-itertools` (`_aiterutils.py:32`, `_iterutils.py:31`). The optional `async`
  extra brings `anyio` (`_backend.py:31`, `:87`, `:108`–`:116`) and `asyncer`
  (`_backend.py:32`). **Not httpx** (D-httpx).
- **Library dependencies:** `typekit` (`raise_stored`/`log_failures` in
  `_async_tee.py:18`; `MISSING` in `_concurrent.py:44`; `require_limit` in `_map.py:32`;
  `require_value` in `_util.py:24`; and more).
- **Users outside riko:** AnyIO applications that need bounded-concurrency mapping with
  backpressure. `anyio.itertools` has no worker-pool map
  ([bado-anyio-alignment.md](bado-anyio-alignment.md) § 1). Close-on-finish
  `auto_close`/`aauto_close` and the lag-bounded tees are useful to any iterator
  pipeline.
- **Readiness: needs decoupling.** This library has the most edges: errors,
  `settings` knobs that `docs/FAQ.rst:681`–`:717` documents (`RIKO_YIELD_INTERVAL`,
  `RIKO_SHUTDOWN_TIMEOUT`, `RIKO_STRICT_CHECK_CACHE_SIZE`), the default
  concurrency limit, httpx, and doctests.

### 2.5 `archlint`

- **Purpose:** static import-architecture checks: an AST import graph that records
  `TYPE_CHECKING` edges, plus import-linter contract types. The contract types are
  same-layer-private-only, canonical-import, explicit-relative-import, and the new
  lib-manifest contract (§ 4.2).
- **Members:** `_graph.py` (from `cli/_import_graph.py`), `_contracts.py`
  (`SameLayerContract` and `ImportLayers`, from `cli/_lint_import_architecture.py`),
  `_canonical.py`, `_relative.py`, and `_manifest_contract.py` (new).
- **Third-party dependencies:** `import-linter`
  (`_lint_import_architecture.py:32`–`:35`), `grimp` (`:27`, tc) and `attrs` (`:17`).
  These are **lint-group** dependencies, not runtime ones.
- **Library dependencies:** `typekit` (`require_listlike`/`require_mapping` at `:19`).
  It could inline them and depend on nothing; prefer the dependency, since `typekit`
  is extracted first anyway.
- **Users outside riko:** any repository with an import-linter layer DAG. The
  same-layer and canonical-import rules are not in import-linter. pkutils, meza and
  riko-site are the first in-house users.
- **Readiness: ready after one small decoupling** (D-archlint). It is also the library
  that enforces the others, so it should move early.

### 2.6 Absorbed by existing libraries

| Library | Takes | Evidence |
| --- | --- | --- |
| pygogo | riko's colorized formatter (`base/_logging.py:33`); riko keeps the `Gogo("riko")` setup | `pygogo.formatters.ColorizedFormatter` (`pygogo/formatters.py:359`) already does this |
| meza | the typed `Objectify` (`coercion/_objectify.py:47`), the typed `listize`/`gen_items` (`coercion/_sequences.py:28`, `:89`), the re-encoder (`io/_reencode.py`) and its file-like protocols | riko already subclasses meza's `Objectify`; `meza.fntools.listize` and `meza.io.Reencoder` exist untyped |
| pkutils | the repository tooling (bounds, deps, ratchet, docstyle, RST, build, release, upgrade, test, marked blocks) | `~/…/pkutils/manage/` holds diverged copies, but pkutils ships only `module-name = "pkutils"` (its `pyproject.toml:93`), so nothing is shared yet. Decision D4 |
| mezmorize | nothing now | `repr_cache` is keyed by the canonical encoder; moving it alone would make mezmorize depend on `recordkit` |

## 3. Ideal layout

### 3.1 Recommendation: (a), libraries inside the package

Each future library lives at `riko/_lib/<lib>/` as an ordinary private subpackage:

- **Inside a library:** modules import each other relatively, and import other
  libraries through their package roots (`from ..typekit import require_mapping`).
- **From riko:** riko imports a library only through its root, never a private module
  (`from .._lib.bado import auto_close`).
- **At extraction:** `git mv riko/_lib/bado` to the new repository's `src/bado`, and
  `git mv tests/libs/bado` to its `tests/`. Then rewrite one import prefix in riko:
  `from .._lib.bado import` becomes `from bado import`. No module inside the library
  changes.

Why (a) wins on riko's own constraints:

- **Packaging stays one wheel.** `pyproject.toml:650–651` builds `module-name = "riko"`
  with `module-root = ""`, so `riko/_lib/**` ships automatically. No other distribution
  has to be released before riko can release. Under (b), every riko release first
  needs N libraries on PyPI, which is extraction, not preparation.
- **The public API doesn't move.**
  - The STABLE `riko.bado` names (`_api_surface.py:4`) and `riko.io` names (`:21`)
    keep their paths: `riko/bado/__init__.py` stays riko's facade and binds riko's
    settings and errors onto the library (D-knobs).
  - `riko.ext`'s `auto_close`/`aauto_close` (`ext/__init__.py:14`–`:15`) re-export
    from the library root.
  - `riko.exceptions` keeps every class.
- **Generated files and linters change least.**
  - `base/_paths.py` keeps pointing codegen at the same files.
  - The canonical-import lint (`cli/_lint_canonical_imports.py:30`) treats a
    `riko._lib.<lib>` root as a definition boundary, which is one rule change.
  - The layer contracts gain one bottom layer.
  - The tier indexes gain one tier (§ 4.3).
- **Type checking keeps one configuration.** basedpyright and `--verify-types` see one
  package and one baseline. Under (b), each library needs its own `py.typed`, its own
  verifytypes run and its own baseline, before anyone outside uses it.
- **The dev loop doesn't change.** It stays `uv run --active --no-sync`, with no
  workspace re-sync or editable rebuild per member.

Why the alternatives fall short:

- **(b) uv workspace** (`packages/<pkg>/src/<pkg>`, riko depending on the members):
  - It gives the truest separation: per-package `pyproject.toml` dependencies that
    deptry can check, and real import names.
  - But it forces a publishing decision now. A riko wheel can't depend on unpublished
    workspace members, and `uv_build` builds one module per distribution, so vendoring
    them back means build-backend workarounds.
  - It also multiplies CI legs, tox environments, verifytypes runs, version bumps and
    changelogs before any outside user exists. That is § 7.3's cost, paid early.
  - It is the right shape for the extraction step itself, library by library.
- **(c) only tighter contracts on today's layers:**
  - It is cheapest today, but generic and riko code stay interleaved inside files.
    `base/_iterutils.py` mixes three future homes, and `base/_guards.py`,
    `types/_io.py`, `types/_streams.py` and `types/_frozendict.py` each mix two.
  - Contracts can't separate symbols within one module, so extraction later would
    still be the refactor this plan exists to avoid.
  - It also leaves `TYPE_CHECKING` edges unchecked, because
    `exclude_type_checking_imports` is global (import-linter 2.17), and many coupling
    edges are `tc`.

Criteria table:

| Criterion | (a) `riko/_lib/` | (b) workspace | (c) contracts only |
| --- | --- | --- | --- |
| Extraction cost later | `git mv` + one-prefix rewrite | lowest (already separate) | high: split files then move |
| Public API / `riko.__init__` | unchanged; facades re-export | unchanged, but runtime dependencies grow | unchanged |
| Generated files and `riko/cli` linters | one new layer, one canonical-lint rule, one tier | `root_packages` list, per-package codegen paths, tier per package | none |
| Test layout | `tests/libs/<lib>/` moves with the library | per-package `tests/` | stays mixed |
| Type checking | one config and baseline | N configs, N verifytypes runs | one |
| Packaging and wheel | one wheel, `riko/_lib/` included | N distributions to release first | one wheel |
| Dev loop | unchanged | workspace sync per member | unchanged |

### 3.2 Target tree

```text
riko/
├── __init__.py               # stable facade (unchanged)
├── _package.py
├── exceptions.py             # facade; riko errors subclass the library bases (D-errors)
├── _lib/                     # NEW bottom layer: future standalone libraries
│   ├── __init__.py           # empty; no re-exports
│   ├── typekit/
│   │   ├── __init__.py       # the library's public API
│   │   ├── _manifest.toml    # declared third-party deps + library deps (§ 4.4)
│   │   ├── _errors.py  _types.py  _guards.py  _require.py  _typing.py
│   │   ├── _records.py  _funcs.py  _sentinels.py  _iter.py  _failures.py
│   │   └── _bounds.py  _messages.py
│   ├── recordkit/
│   │   ├── __init__.py  _manifest.toml  _errors.py
│   │   └── _frozen.py  _dotdict.py  _canonical.py  _time.py
│   ├── bado/
│   │   ├── __init__.py  _manifest.toml  _errors.py  _types.py
│   │   ├── _backend.py  _closers.py  _iterutils.py  _tee.py  _async_tee.py
│   │   ├── _aiterutils.py  _map.py  _concurrent.py  _fan_in.py  _util.py
│   │   └── itertools.py  _deadline.py  _pools.py
│   └── archlint/
│       ├── __init__.py  _manifest.toml
│       └── _graph.py  _contracts.py  _canonical.py  _relative.py  _manifest_contract.py
├── base/                     # riko policy: settings, riko errors, paths, logging,
│   │                         # graph, strings, API surface, verbs, data tables, and
│   │                         # the binding modules (_guards.py, _require_guards.py)
├── types/  coercion/  definitions/  io/  parsing/  rss/
├── execution/  runtime/  modules/  ext/  cli/
└── bado/__init__.py          # STABLE facade over riko._lib.bado (D-knobs)
tests/
├── libs/                     # NEW tier: one directory per library, moves with it
│   ├── typekit/  recordkit/  bado/  archlint/
├── public/  internal/  functional/  typing/
```

`riko/bado/` keeps only its `__init__.py`. The public `riko.bado.itertools` module
(the doctest `bado/itertools.py:18` imports it) stays as a one-line facade
re-exporting the library module. That is the one re-export shim the public paths need.

### 3.3 Module mapping

The table lists every current module. Rows marked "unchanged" are grouped by
directory. Where a module is split, each part gets its own row naming the symbols it
holds.

| Old path | New path | Lib |
| --- | --- | --- |
| `riko/bado/__init__.py` | `riko/bado/__init__.py` (stable facade binding riko settings and errors onto the lib) | riko |
| `riko/bado/_aiterutils.py` | `riko/_lib/bado/_aiterutils.py` | bado |
| `riko/bado/_async_tee.py` | `riko/_lib/bado/_async_tee.py` | bado |
| `riko/bado/_backend.py` (`AsyncClient`, `HTTPStatusError`, `HTTPXResponse`, `TimeoutException`) | `riko/io/_http_backend.py` | riko |
| `riko/bado/_backend.py` (the rest) | `riko/_lib/bado/_backend.py` | bado |
| `riko/bado/_concurrent.py` | `riko/_lib/bado/_concurrent.py` | bado |
| `riko/bado/_fan_in.py` | `riko/_lib/bado/_fan_in.py` | bado |
| `riko/bado/_map.py` | `riko/_lib/bado/_map.py` | bado |
| `riko/bado/_util.py` | `riko/_lib/bado/_util.py` | bado |
| `riko/bado/itertools.py` | `riko/_lib/bado/itertools.py` | bado |
| *(new at the old path)* | `riko/bado/itertools.py`: a one-line re-export facade for the public module | riko |
| `riko/base/_canonical.py` | `riko/_lib/recordkit/_canonical.py` | recordkit |
| `riko/base/_config.py` (`Limit`, `as_maxsize`, `get_worker_cnt`, `require_int`, `require_limit`) | `riko/_lib/typekit/_bounds.py` | typekit |
| `riko/base/_config.py` (the rest) | `riko/base/_config.py` | riko |
| `riko/base/_dateutils.py` (`AwareDT`, `AwareST`, `NaiveDT`, `NaiveST`, `resolve_tt_tzinfo`, `resolve_tzinfo`, `tt_to_datetime`) | `riko/_lib/recordkit/_time.py` | recordkit |
| `riko/base/_dateutils.py` (`Deadline`) | `riko/_lib/bado/_deadline.py` | bado |
| `riko/base/_dateutils.py` (the rest) | `riko/base/_dateutils.py` | riko |
| `riko/base/_dotdict.py` | `riko/_lib/recordkit/_dotdict.py` | recordkit |
| `riko/base/_exceptions.py` (`ExcInfo`, `build_type_message`, `get_exc_info`) | `riko/_lib/typekit/_messages.py` | typekit |
| `riko/base/_exceptions.py` (the rest) | `riko/base/_exceptions.py` | riko |
| `riko/base/_funcutils.py` | `riko/_lib/typekit/_funcs.py` | typekit |
| `riko/base/_guards.py` (`ASYNC_CLEANUP_MSG`, `ASYNC_CLOSER_MSG`, `AsyncClosable`, `SyncClosable`, `get_async_closer`, `get_sync_closer`) | `riko/_lib/bado/_closers.py` | bado |
| `riko/base/_guards.py` (the rest) | `riko/_lib/typekit/_guards.py` | typekit |
| `riko/base/_iterutils.py` (`betwix`, `gen_instances`, `gen_mismatches`, `gen_nested_mappings`, `gen_non_null`, `peek`, `sort_stably`, `unzip`) | `riko/_lib/typekit/_iter.py` | typekit |
| `riko/base/_iterutils.py` (`log_failures`, `raise_failures`, `raise_stored`, `raise_translated`, `raising_first_failure`, `raising_lone_failure`, `with_cause`) | `riko/_lib/typekit/_failures.py` | typekit |
| `riko/base/_iterutils.py` (the rest) | `riko/_lib/bado/_iterutils.py` | bado |
| `riko/base/_logging.py` | `riko/base/_logging.py` (formatter replaced by pygogo's) | riko |
| `riko/base/_recordutils.py` | `riko/_lib/typekit/_records.py` | typekit |
| `riko/base/_require_guards.py` (`require_conf_key`) | `riko/base/_require_guards.py` | riko |
| `riko/base/_require_guards.py` (the rest) | `riko/_lib/typekit/_require.py` | typekit |
| `riko/base/_sentinels.py` (`StreamState`) | `riko/types/_streams.py` | riko |
| `riko/base/_sentinels.py` (the rest) | `riko/_lib/typekit/_sentinels.py` | typekit |
| `riko/base/_strutils.py` | `riko/base/_strutils.py` (`ruff_format`/`get_codegen_note` follow the dev-tooling decision) | riko |
| `riko/base/_tee.py` | `riko/_lib/bado/_tee.py` | bado |
| `riko/base/_typing.py` | `riko/_lib/typekit/_typing.py` | typekit |
| `riko/cli/_build.py` | `riko/cli/_build.py` until pkutils ships it (dev-tooling decision) | pkutils |
| `riko/cli/_docstyle.py` | `riko/cli/_docstyle.py` until pkutils ships it (dev-tooling decision) | pkutils |
| `riko/cli/_gen_blocks.py` | `riko/cli/_gen_blocks.py` until pkutils ships it (dev-tooling decision) | pkutils |
| `riko/cli/_import_graph.py` | `riko/_lib/archlint/_graph.py` | archlint |
| `riko/cli/_lint_bounds.py` | `riko/cli/_lint_bounds.py` until pkutils ships it (dev-tooling decision) | pkutils |
| `riko/cli/_lint_canonical_imports.py` | `riko/_lib/archlint/_canonical.py` | archlint |
| `riko/cli/_lint_deps.py` | `riko/cli/_lint_deps.py` until pkutils ships it (dev-tooling decision) | pkutils |
| `riko/cli/_lint_import_architecture.py` | `riko/_lib/archlint/_contracts.py` | archlint |
| `riko/cli/_lint_relative_imports.py` | `riko/_lib/archlint/_relative.py` | archlint |
| `riko/cli/_lint_rst.py` | `riko/cli/_lint_rst.py` until pkutils ships it (dev-tooling decision) | pkutils |
| `riko/cli/_ratchet.py` | `riko/cli/_ratchet.py` until pkutils ships it (dev-tooling decision) | pkutils |
| `riko/cli/_release.py` | `riko/cli/_release.py` until pkutils ships it (dev-tooling decision) | pkutils |
| `riko/cli/_test.py` | `riko/cli/_test.py` until pkutils ships it (dev-tooling decision) | pkutils |
| `riko/cli/_upgrade.py` | `riko/cli/_upgrade.py` until pkutils ships it (dev-tooling decision) | pkutils |
| `riko/cli/_planning.py`, `riko/cli/_gen_forward_track.py`, `_docs/forward-track/`, `_docs/forward-track.schema.json` | unchanged until pkutils ships its planning command | pkutils |
| `riko/coercion/_dates.py` | `riko/coercion/_dates.py` (meza candidate, deferred) | riko |
| `riko/coercion/_objectify.py` | `meza.fntools (upstream); riko/coercion/_objectify.py until the floor` | meza |
| `riko/coercion/_sequences.py` (`gen_items`, `listize`) | `meza.fntools (upstream)` | meza |
| `riko/coercion/_sequences.py` (the rest) | `riko/coercion/_sequences.py` | riko |
| `riko/execution/_pools.py` | `riko/_lib/bado/_pools.py` | bado |
| `riko/io/_filelike.py` | `riko/io/_filelike.py` (protocols travel with the re-encoder if meza takes it) | riko |
| `riko/io/_reencode.py` | `meza.io (upstream); riko/io/_reencode.py until the floor` | meza |
| `riko/parsing/documents.py` | `riko/parsing/documents.py` (meza candidate, deferred) | riko |
| `riko/types/_frozendict.py` (`Freezer`, `FrozenDict`, `FrozenJSON`, `FrozenJSONDict`, `FrozenSetMapping`, `FrozenValue`, `JSONValue`, `MappingConverter`, `OptionalMappingConverter`, `OptionalTypeConverter`, `TypeConverter`, `freeze`, `instances_freezer`, `json_freeze`, `mapping_converter`, `normalize_mapping`, `optional_mapping_converter`, `thaw`) | `riko/_lib/recordkit/_frozen.py` | recordkit |
| `riko/types/_frozendict.py` (the rest) | `riko/types/_frozendict.py` | riko |
| `riko/types/_io.py` (`Closable`, `Closer`, `require_closer`, `resolve_closer`) | `riko/_lib/bado/_closers.py` | bado |
| `riko/types/_io.py` (the rest) | `riko/types/_io.py` | riko |
| `riko/types/_streams.py` (`AsyncCascadeOf`, `AsyncStreamOf`, `CascadeOf`, `ClosableAsyncStream`, `CoroutineObj`, `Leaf`, `StreamOf`) | `riko/_lib/bado/_types.py` | bado |
| `riko/types/_streams.py` (`AnyIterable`) | `riko/_lib/typekit/_types.py` | typekit |
| `riko/types/_streams.py` (the rest) | `riko/types/_streams.py` | riko |
| `riko/types/_wrappers.py` (`AsyncFunc`, `Func`) | `riko/_lib/typekit/_types.py` | typekit |
| `riko/types/_enums.py` (`StrLike`) | `riko/_lib/typekit/_types.py` | typekit |
| `riko/types/_wrappers.py` (the rest) | `riko/types/_wrappers.py` | riko |
| `riko/definitions/**` (15 modules) | unchanged | riko |
| `riko/ext/**` (5 modules) | unchanged | riko |
| `riko/modules/**` (63 modules) | unchanged | riko |
| *(new)* | `riko/_lib/__init__.py`, one `__init__.py` + `_manifest.toml` per lib | — |
| *(new)* | `riko/_lib/archlint/_manifest_contract.py` (lib-manifest contract) | archlint |
| *(new role)* | `riko/base/_guards.py`, `riko/base/_require_guards.py` become binding modules (riko defaults bound onto the `typekit` policy) | riko |
| `riko/`: `__init__.py`, `exceptions.py` | unchanged | riko |
| `riko/_package.py` | `riko/_package.py`; its metadata reading follows the dev-tooling decision | riko |
| `riko/base/`: `__init__.py`, `_api_surface.py`, `_graph.py`, `_paths.py`, `_user_agents.py`, `_verbs.py`, `currencies.py`, `locations.py` | unchanged | riko |
| `riko/cli/`: `__init__.py`, `_codegen.py`, `_document.py`, `_gen_api_surface.py`, `_gen_config.py`, `_gen_names.py`, `_gen_planning.py`, `_gen_tier_index.py`, `_gen_user_agents.py`, `_gen_verbs.py`, `_import_commands.py`, `_lint.py`, `_lint_basenames.py`, `_lint_bindings.py`, `_lint_helpers.py`, `_lint_literals.py`, `_lint_ownership.py`, `_lint_terms.py`, `_lint_tests.py`, `_lint_typing.py`, `_logging.py`, `_shipped_text.py`, `benchmark.py`, `build_workflow.py`, `compile.py`, `manage.py`, `runpipe.py` | unchanged | riko |
| `riko/coercion/`: `__init__.py`, `_configs.py`, `_dataclass.py`, `_dynamic_conf.py`, `cast.py` | unchanged | riko |
| `riko/execution/`: `__init__.py`, `_adapt.py`, `_async_execution.py`, `_concurrency.py`, `_driver.py`, `_execution.py`, `_prepared.py`, `_provenance.py`, `_resource_acquisition.py`, `_resource_view.py`, `_sync_execution.py` | unchanged | riko |
| `riko/io/`: `__init__.py`, `_async.py`, `_serialization.py`, `_sync.py` | unchanged | riko |
| `riko/parsing/`: `__init__.py`, `config.py` | unchanged | riko |
| `riko/rss/`: `__init__.py`, `discovery.py`, `feeds.py` | unchanged | riko |
| `riko/runtime/`: `__init__.py`, `_compile.py`, `_export.py`, `_importutils.py`, `_module_registry.py`, `_pipeline.py`, `_registrations.py`, `_registry.py`, `_resolver.py`, `_run.py`, `_target_registry.py`, `_workflow_pipes.py`, `_workflow_resolver.py`, `_workflow_stores.py`, `_write_session.py` | unchanged | riko |
| `riko/runtime/_pubsub/`: `__init__.py`, `_async.py`, `_sync.py`, `_types.py` | unchanged | riko |
| `riko/types/`: `__init__.py`, `_enums.py` (the rest), `_events.py`, `_feed.py`, `_geo.py`, `_module_ids.py`, `_options.py`, `_pipedef.py`, `_resource.py`, `_rss.py`, `_scalars.py`, `_target_protocols.py`, `_values.py`, `_workflow.py`, `modules.py` | unchanged | riko |

Two kinds of riko module keep their path although their implementation moves:

- **Binding modules.** `riko/base/_guards.py` and `riko/base/_require_guards.py` stay
  riko modules, holding riko-bound names (D-errors). Their 223 imported names don't
  change.
- **Facades.** `riko/bado/__init__.py`, `riko/ext/__init__.py` and
  `riko/exceptions.py` re-export from library roots.

## 4. Enforcement

Two kinds of stanza:

- **Interim ratchets (§ 4.0)** guard today's paths from slice `seam` on.
- **Target contracts (§ 4.1)** guard `riko/_lib/`.

import-linter refuses a layer that names a missing module (checked: "Missing layer
'riko._lib': module riko._lib does not exist"). So `seam` creates `riko/_lib/` and an
empty `__init__.py` for each library, which makes every target contract live from that
commit.

### 4.0 Interim ratchets on today's paths

One `forbidden` contract per future library:

- **Sources:** the modules that will move into the library.
- **Forbidden:** every riko module outside the seams the library may use.
- **`ignore_imports`:** the runtime edges that exist today.

import-linter's default `unmatched_ignore_imports_alerting = "error"` makes this a
ratchet: removing a coupling edge without deleting its `ignore_imports` line fails, and
adding a new one fails too.

A dry run of all four (`lint-imports <scratch config>` on the 2026-12-21 tree) returned
"4 kept, 0 broken" with 7, 4, 14 and 3 ignored edges. The `bado` stanza:

```toml
[[tool.importlinter.contracts]]
name = "future bado imports no riko outside its seam (ratchet)"
type = "forbidden"
source_modules = [
    "riko.bado._aiterutils", "riko.bado._async_tee", "riko.bado._backend",
    "riko.bado._concurrent", "riko.bado._fan_in", "riko.bado._map", "riko.bado._util",
    "riko.bado.itertools", "riko.base._tee", "riko.execution._pools",
]
forbidden_modules = [
    "riko._package", "riko.exceptions", "riko.cli", "riko.coercion",
    "riko.definitions", "riko.ext", "riko.io", "riko.modules", "riko.parsing",
    "riko.rss", "riko.runtime", "riko.types",
    # base modules outside the typekit seam
    "riko.base._api_surface", "riko.base._canonical", "riko.base._config",
    "riko.base._dateutils", "riko.base._dotdict", "riko.base._exceptions",
    "riko.base._graph", "riko.base._logging", "riko.base._paths",
    "riko.base._strutils", "riko.base._user_agents", "riko.base._verbs",
    "riko.base.currencies", "riko.base.locations",
    # execution modules other than _pools
    "riko.execution._adapt", "riko.execution._async_execution",
    "riko.execution._concurrency", "riko.execution._driver",
    "riko.execution._execution", "riko.execution._prepared",
    "riko.execution._provenance", "riko.execution._resource_acquisition",
    "riko.execution._resource_view", "riko.execution._sync_execution",
]
allow_indirect_imports = true
ignore_imports = [
    "riko.bado._aiterutils -> riko.base._config",
    "riko.bado._aiterutils -> riko.types._io",
    "riko.bado._async_tee -> riko.base._exceptions",
    "riko.bado._concurrent -> riko.base._config",
    "riko.bado._concurrent -> riko.base._exceptions",
    "riko.bado._fan_in -> riko.base._config",
    "riko.bado._map -> riko.base._config",
    "riko.bado._map -> riko.base._exceptions",
    "riko.bado._util -> riko.base._logging",
    "riko.bado.itertools -> riko.base._config",
    "riko.bado.itertools -> riko.base._logging",
    "riko.base._tee -> riko.base._config",
    "riko.base._tee -> riko.base._exceptions",
    "riko.execution._pools -> riko.base._dateutils",
]
```

The ratchets have two gaps:

- **Whole modules only.** They can't see within a module, so a split module's riko half
  (e.g. `_iterutils.py`'s lifecycle code under the `typekit` ratchet) is allowed
  whatever its library allows.
- **No `tc` edges.** The global `exclude_type_checking_imports` hides them.

Both gaps close when the code moves and the `lib_manifest` contract takes over. Each
library slice deletes its ratchet stanza.

### 4.1 import-linter stanzas

```toml
[tool.importlinter]
root_package = "riko"
exclude_type_checking_imports = true   # unchanged; tc edges go to the manifest contract
contract_types = [
    "same_layer: riko._lib.archlint.SameLayerContract",
    "lib_manifest: riko._lib.archlint.LibManifestContract",
]

# 1. The vendored libraries are the bottom layer: nothing in riko._lib imports riko.
[[tool.importlinter.contracts]]
name = "Package layer DAG"
type = "layers"
layers = [
    "riko.cli",
    "riko.modules : riko.ext",
    "riko.rss | riko.runtime",
    "riko.parsing | riko.execution",
    "riko.io",
    "riko.bado | riko.coercion | riko.definitions",
    "riko.types",
    "riko.base : riko._package : riko.exceptions",
    "riko._lib",
]

[[tool.importlinter.contracts]]
name = "every top-level package is layered"
type = "layers"
containers = ["riko"]
exhaustive = true
layers = [
    "cli",
    "modules : ext",
    "rss | runtime",
    "parsing | execution",
    "io",
    "bado | coercion | definitions",
    "types",
    "base : _package : exceptions",
    "_lib",
]

# 2. The library DAG: typekit at the bottom; the rest independent of each other.
[[tool.importlinter.contracts]]
name = "library DAG"
type = "layers"
containers = ["riko._lib"]
exhaustive = true
layers = [
    "archlint | bado | recordkit",
    "typekit",
]

# 3. Dev-only tooling stays out of the runtime import graph.
[[tool.importlinter.contracts]]
name = "only cli imports archlint"
type = "protected"
protected_modules = ["riko._lib.archlint"]
allowed_importers = ["riko.cli"]

# 4. Per-library manifests: third-party allowlist, tc edges, private-module access.
[[tool.importlinter.contracts]]
name = "libraries import only their declared dependencies"
type = "lib_manifest"
container = "riko._lib"
```

Notes, checked against the import-linter 2.17 docs:

- A layers contract only bans upward runtime edges. `TYPE_CHECKING` exclusion is a
  top-level option only, so stanzas 1–2 can't see a `tc` import from a library into
  riko. That is the first job of the custom contract.
- `forbidden` can ban external packages only with `include_external_packages = true`,
  and it is a denylist. "A library imports only what it declares" is an allowlist,
  which no built-in contract expresses. Hence `lib_manifest`.
- Wildcards must replace a whole module name (the grimp docs at
  `grimp/application/graph.py:79`), so `riko._lib.bado._*` is not valid. "riko imports
  a library only through its root" can't be a `protected` stanza either. It is the
  third job of `lib_manifest`.
- The existing forbidden contract "only cli imports the api facade" gains
  `"riko._lib.**"` in its `source_modules`.

### 4.2 The `lib_manifest` contract

The contract lives in `archlint/_manifest_contract.py` and is a sibling of
`SameLayerContract`. It builds its graph with `archlint._graph.collect_imports`,
which already tells `tc` from `rt` (`cli/_import_graph.py:145`, `:158`), so it doesn't
depend on the global exclusion. For each `riko/_lib/<lib>/` it fails on:

1. any import, `rt` or `tc`, whose target is `riko.*` outside `riko._lib`;
2. any import of another library that isn't in the manifest's `libs`, or that names
   its private module (`riko._lib.typekit._guards`) instead of its root;
3. any third-party top-level import not in the manifest's `requires` (or `optional`,
   which must sit in a `try`/`except ImportError` guard; `cli/_lint_deps.py:75`
   already detects that shape);
4. any riko module outside `riko._lib` importing a library's private module.

It also checks the declared set against the riko root:

- every name in `requires`, plus every library's `optional`, must appear in riko's
  `[project.dependencies]`, `[project.optional-dependencies]` or, for `archlint`, the
  `lint` group;
- the manifest's floors may not be lower than riko's.

Doctests are code, so the contract also scans each library's docstring `>>>` lines for
`riko` imports. That closes the doctest coupling edges (§ 5, D-doctests) for good.

### 4.3 Test layout

- **New tier:** `tests/libs/<lib>/test_*.py`. Each test file imports only from the
  library root, the standard library, pytest, and its own
  `tests/libs/<lib>/_helpers.py`.
- **Doctests:** they stay in the library modules and move with them.
- **The `lib_manifest` contract covers the tests too.** It treats
  `tests/libs/<lib>/` as part of the library for rule 1, so a library test can't import
  `tests/__init__.py`'s `async_test` or `tests/_streams.py`.
- **Async test helper:** the one async-test helper the library suites need gets a copy
  in `tests/libs/_async.py`, which moves to each library at extraction.
- **Splitting existing tests:** current tests split along the same seam:
  - `tests/internal/test_tee.py` and `test_fan_in.py` move almost whole.
  - `test_stream_helpers.py` splits. Its `Pipeline`, `dispatcher` and `_PipelineStream`
    cases (imports at `:61`–`:65`) stay in `internal`.
  - `test_values.py` splits along the `typekit`/`recordkit`/riko lines. `TestGraph`,
    `TestLoadSettings`, `TestCastValue` and the like stay.
- **Tooling changes:**
  - `TIER_SUMMARIES` (`cli/_gen_tier_index.py:30`) gains `"libs"`.
  - The index generator (`:138`–`:140`) writes one index per library directory instead
    of per tier.
  - `cli/_lint_tests.py` learns that `libs` nests one level deeper.
  - The overlap rule in `tests/__init__.py` applies across `libs` and `internal` as it
    does today.

### 4.4 Per-library dependency declaration

Each library carries `riko/_lib/<lib>/_manifest.toml`, a pyproject fragment shaped so
it becomes the new repository's `[project]` table unchanged:

```toml
# riko/_lib/bado/_manifest.toml
name = "bado"
requires = ["attrs>=26.1.0", "more-itertools>=11.0.0"]
optional = { async = ["anyio>=4.15.0", "asyncer>=0.0.18"] }
libs = ["typekit"]
```

The `lib_manifest` contract reads it (§ 4.2).

`manage lint --deps` is the deptry stage plus `cli/_lint_deps.py`. It gains a check
that the union of manifests plus riko's own imports equals riko's declared
dependencies, so deptry's "unused dependency" result stays meaningful once an import
moves into a library.

Per-library dependency groups (`[dependency-groups] bado = […]`) were rejected. They
duplicate `[project.dependencies]` without stating ownership, and uv would install
them into the one dev environment anyway.

## 5. Decoupling work

Ordered so each step lands green: no step needs a later one. Steps marked † are pure
moves within riko that can land before the `seam` slice.

- **D-types† — move the generic aliases down.**
  - `Func` and `AsyncFunc` go to `typekit/_types.py`. `types/_wrappers.py:71–72`
    becomes re-exports for the TYPES surface, and riko internals import from the
    library.
  - `AnyIterable` goes there too; it is pure typing (`types/_streams.py:92`).
  - The stream aliases at `types/_streams.py:58–89` go to `bado/_types.py`.
  - This clears the `tc` edges: `_guards.py:45`–`:46`, `_require_guards.py:44`,
    `_funcutils.py:12`, `_canonical.py:36`, `_exceptions.py:18`, `_iterutils.py:61`,
    `_aiterutils.py:60`, `_concurrent.py:73`, `_map.py:52`, `_util.py:50`,
    `_backend.py:15`.
  - The remaining library-bound `tc` edges are dropped rather than moved, because each
    feeds a riko-domain overload or parameter that stays in riko:
    `_guards.py:47` (`Conf`), `_require_guards.py:42`–`:43` (`DynamicConf`, `StrLike`)
    and `_graph.py:24`.
- **D-requests† — drop `CaseInsensitiveDict` from the guards.** `_guards.py:34`, `:249`,
  `:339`. `requests.structures.CaseInsensitiveDict` already subclasses
  `collections.abc.Mapping` (checked: `issubclass(...) is True`), so the guards' answers
  don't change. Locked by the existing `is_mapping`/`is_listlike` tests.
- **D-log† — library-local loggers.** Replace `get_logger` with stdlib
  `logging.getLogger(__name__)` at `_funcutils.py:6`, `_iterutils.py:44`,
  `_dotdict.py:16`, `bado/_util.py:31` and `bado/itertools.py:32`. Inside the package,
  `riko._lib.*` loggers are children of the `riko` logger in the stdlib hierarchy, so
  riko's pygogo handlers (`_logging.py:50`) still format them. After extraction, riko's
  `_logging.py` attaches its handler to each library's logger by name. In
  `_funcutils.py` just drop the logger: it binds one at `:14` and never calls it.
- **D-bounds† — split `_config.py`.** `Limit`, `require_limit`, `require_int`,
  `as_maxsize` and `get_worker_cnt` (`_config.py:23`, `:47`–`:162`) move to
  `typekit/_bounds.py`. `_config.py` imports them back for `Settings`. The
  `get_logger` edge (`:15`) stays with `Settings`.
- **D-state† — `StreamState` to riko types.**
  - `_sentinels.py:25` moves to `types/_streams.py`, beside `StatefulItem`.
  - The `DotDict.dictize(StatefulItem)` overload (`_dotdict.py:243`) moves to a riko
    helper next to `StatefulItem`; the library keeps the generic overloads.
  - Clears `_dotdict.py:24` and `:26`.
- **D-closers† — split the closers out.** The closer half of `_guards.py:56–60` and
  `:537`–`:622`, plus `types/_io.py:33`–`:164` (minus `resolve_user_agent`), becomes one
  module that `bado` will own. Clears `_iterutils.py:34`, `:60`, `_aiterutils.py:44`
  and `_reencode.py:25`.
- **D-errors — inject riko's exceptions instead of importing them.** This one depends
  on decision D1. With the recommended option, policy objects:
  - `typekit` defines `GuardError(TypeError, ValueError)`. Its guards become methods of
    an attrs `Guards` policy (`error`, `strict_check_cache_size`), with module-level
    names bound to a default instance for outside users.
  - `riko/base/_guards.py` and `_require_guards.py` become binding modules:
    `_GUARDS = Guards(error=InvalidPipelineError, strict_check_cache_size=settings.…)`
    and `require_mapping = _GUARDS.require_mapping`. Bound methods keep their
    overloads, and the 223 imported names that point at these two modules don't change.
  - One overload is riko-domain: `require_mapping(value: Conf | None) -> Conf`
    (`_guards.py:264`–`:272`). The binding module keeps it as a small typed riko
    wrapper; the library's overloads stay generic.
  - `bado` defines `StateError`, `BufferError` and `CancelledCallError`.
    `Tee`/`AsyncTee` take `state_error=`/`buffer_error=` constructor parameters, and
    `async_map` and friends take `cancelled_error=`.
  - riko passes its classes where it builds a tee (`execution/_sync_execution.py:902`,
    `:990`; `execution/_async_execution.py:744`, `:1030`, `:1124`;
    `modules/split.py:115`, `:171`) and in the `riko.bado` facade. The tee that
    `bado/_concurrent.py:167` builds inside the library takes the errors from its
    caller's `cancelled_error=`/`state_error=`.
  - `recordkit` raises its own identity and freeze errors. riko's
    `IdentityEncodingError`/`CyclicIdentityError` are re-parented onto them
    (`class IdentityEncodingError(IdentityError, recordkit.IdentityEncodingError)`), so
    an `except` on either name still catches them.
  - Clears `_guards.py:38`, `_require_guards.py:34`, `_typing.py:33`,
    `_iterutils.py:33`, `_tee.py:27`, `_async_tee.py:17`, `_concurrent.py:41`,
    `_map.py:33`, `_canonical.py:26`, `_frozendict.py:19` and `types/_io.py:11`.
- **D-knobs — settings arrive as parameters.**
  - Library functions default to library constants.
  - riko's policy instance owns the `lru_cache`s, so `RIKO_STRICT_CHECK_CACHE_SIZE`
    (`docs/FAQ.rst:716`) keeps working. That clears `_guards.py:37`, `:106`, `:111`,
    `:206`.
  - The closer cache (`_has_async_closer`, `_guards.py:546`) moves to `bado` with the
    closers. The closer functions become methods of a small `bado` `Closers` policy
    (`strict_check_cache_size`), which riko binds the same way as the guards, so the
    setting reaches both caches without global state.
  - `yield_interval` (`_aiterutils.py:67`, `itertools.py:274`) and `shutdown_timeout`
    (`_concurrent.py:842`, `:915`) become keyword parameters.
  - The default concurrency limit moves from def-time `DEF_CONCURRENCY_LIMIT`
    (`_concurrent.py:589`, `:779`, `:853`; `_map.py:188`, `:282`; `_fan_in.py:93`) to
    `limit: Limit | MissingType = MISSING`, resolved against the library default. That
    is the same `resolve_default` pattern `_funcutils.py:414` already provides.
  - `riko/bado/__init__.py` defines the STABLE names as riko functions that pass
    `settings.*`. `RIKO_CONCURRENCY_LIMIT` and `RIKO_YIELD_INTERVAL` keep governing
    `riko.bado.async_map` and the rest.
  - Clears `_aiterutils.py:34`, `_concurrent.py:40`, `_fan_in.py:15`, `_map.py:32` and
    `itertools.py:31`.
- **D-httpx — move HTTP out of the backend.**
  - `AsyncClient`, `HTTPStatusError`, `TimeoutException` and `HTTPXResponse`
    (`_backend.py:33`, `:117`) move to `riko/io/_http_backend.py`, with their own
    `try` block.
  - The library's `is_async` means "anyio and asyncer are installed".
  - `riko.bado.is_async` stays `bado.is_async and io.has_httpx`, so the public meaning
    of "the async extra is installed" doesn't change.
- **D-dotdict — own case-insensitive base.**
  - Replace `CaseInsensitiveDict` as `DotDict`'s base (`_dotdict.py:10`, `:198`) with
    a ~60-line `MutableMapping` keyed by `casefold()`.
  - Its tuned fast paths made it about 64% faster. Gate the change on the
    performance harness ([performance.md](performance.md)) at parity or better.
- **D-doctests — library doctests import the library.**
  - Rewrite `from riko import …` and `from riko.ext import …` in library docstrings
    (`_aiterutils.py:14`–`:15`, `_concurrent.py:16`, `_map.py:13`, `_util.py:8`,
    `itertools.py:17`–`:18`, `_iterutils.py:8`, `_tee.py:72`).
  - Rewrite expected output that names `riko.exceptions.*` (`_require_guards.py:229`
    and the like, `_typing.py:222`, `_frozendict.py:429`, `_map.py:122`) to the
    library error.
  - The riko-facing behavior keeps an owner in the `tests/public` and riko doctests
    that exercise the bound names.
- **D-frozen — split `types/_frozendict.py`.** The generic half goes to
  `recordkit/_frozen.py`. `is_conf_rule` (`:86`) and the workflow aliases (`:62`–`:73`)
  stay, built from the library's `FrozenDict`. Clears `:31`, `:33`, `:34`, `:43`.
- **D-time — keep digests stable without pytz in `recordkit`.** `resolve_tt_tzinfo`
  takes a `tzinfos: Mapping[str, tzinfo]` parameter (default empty) instead of
  reading `TZINFOS`.
  - The canonical encoder's `struct_time` path gets riko's table through the identity
    domain riko configures. `TZINFOS`, `gen_tzinfos` and pytz stay in riko.
  - Gate: a digest-parity test over `struct_time` values with zone abbreviations, run
    before and after. If any digest moves, `IDENTITY_FORMAT_VERSION`
    (`_canonical.py:45`) must bump; that is why the table is injected rather than
    regenerated.
- **D-archlint — decouple the import lints.**
  - `ImportLintError` stops subclassing `RikoError` (`cli/_import_graph.py:12`, `:22`).
  - `load_import_layers` takes the parsed pyproject mapping instead of reading
    `PYPROJECT` through `cli._gen_blocks.load_pyproject`
    (`_lint_import_architecture.py:20`, `:22`).
  - `riko/cli/_import_commands.py` keeps the click glue.
- **D-meza — prepare the upstreams.**
  - `io/_reencode.py` inlines `peek` (`:19`) and takes `encoding=` instead of `ENCODING`
    (`:18`). The file-like protocols travel with it.
  - `_objectify.py` and `listize` inline `map_keys`/`is_mapping`/`multi_try`, since
    meza must not depend on `typekit`.
  - riko keeps its copies until meza's floor includes them. Each upstream gets a row
    in the [upstream-fixes.md](upstream-fixes.md) ledger, whose `manage upstream` check
    flags when the floor can rise.

## 6. Migration sequence

Each slice keeps `manage lint --all` and the suite green and moves one seam. The slice
ids match `primitive-libs.toml`.

1. **seam** — the biggest payoff, and nothing moves.
   - Add the interim ratchets (§ 4.0). Create `riko/_lib/` with one empty package per
     library, and add the stanzas from § 4.1.
   - Add `LibManifestContract` while it still lives in `riko/cli`; it moves with
     `archlint`.
   - Add the `libs` tier and the manifest/deps check.
   - Land all † steps (D-types, D-requests, D-log, D-bounds, D-state, D-closers). They
     shrink the coupling list with no new paths.
2. **typekit** — D-errors (the guards half), D-knobs (the strict-check cache), and the
   move.
   - riko's binding modules keep every import site.
   - Mechanical rewrite: `base/_funcutils.py`, `_typing.py`, `_recordutils.py`,
     `_sentinels.py` and the generic iteration and failure helpers are re-imported from
     the library root at their remaining ~230 riko import sites. Use a scripted
     rewrite. Imports stay ruff-owned: the script never sorts them.
3. **archlint** — D-archlint and the move. From here, the contract that guards the
   libraries lives in one of them.
4. **recordkit** — D-time (behind the digest-parity gate), D-dotdict (behind the
   performance gate), D-frozen, the
   identity-error re-parenting, and the move.
5. **bado** — D-httpx, D-knobs, the `bado` errors, D-doctests, the tees and
   `WorkerPool`, and the move. `riko/bado/__init__.py` becomes the binding facade, and
   `riko/bado/itertools.py` a one-line re-export.
6. **absorb-pygogo** — use `pygogo.formatters.ColorizedFormatter`. This is independent
   and can land any time.
7. **absorb-meza** — D-meza, then upstream PRs to meza. riko switches when the floor
   rises.
8. **dev-tooling** — deferred until pkutils v4 is on PyPI (D4).
9. **unpublish-manage** — independent; can land any time.

**Public paths and shims:**

- No STABLE, EXTENSION or TYPES name changes its import path. The facades
  (`riko/__init__.py`, `riko/bado/__init__.py`, `riko/bado/itertools.py`,
  `riko/ext/__init__.py`, `riko/types/__init__.py`, `riko/exceptions.py`) re-export or
  bind.
- A changelog entry is needed only where behavior a user can observe changes:
  - **Library-raised errors from outside riko's bindings.** None are reachable through
    supported names once the bindings are in place. If D1 goes another way, that
    becomes a "Changed" bullet.
  - **The re-parented identity errors** gain a base class. That is additive, so no
    bullet is needed unless the errors are documented as leaf classes.
  - **`riko.bado.is_async` semantics.** Unchanged by design (D-httpx).
- Private paths (`riko.base._guards`, `riko.bado._map`, …) are not SemVer surface
  (CLAUDE.md, API Tiers), so they get no shims.

**Cheap path, if the ideal can't be afforded yet.** Land `seam` and stop: the
interim ratchets (§ 4.0), the empty `riko/_lib/` packages, and the † steps. That alone
turns every remaining runtime coupling edge into a named `ignore_imports` line that
can only shrink, and it costs no public or private path changes.

**Defer (premature now):**

- `Fetch`/openers as a fetch library: it is coupled to user agents and `settings`, and
  the second consumer would be riko-site.
- `parsing/documents.py` as a document-parsing library or a meza absorption.
- `coercion/_dates.py`.
- `runtime/_pubsub/`: 350 lines with one consumer.
- `base/_graph.py`: a thin networkx wrapper.

Each is generic in idea, but none clears the bar in § 7.1 today.

## 7. Risks and open questions

### 7.1 Over-splitting, and the bar to earn a library

A primitive earns its own library only when all of these hold:

- **A second consumer exists or is scheduled:** a named repository (meza, pkutils,
  riko-site, another nerevu project), not "plausibly".
- **The contract is stable:** no slice in an active gameplan reshapes it.
  [bado-anyio-alignment.md](bado-anyio-alignment.md) still trims `bado` helpers, so
  `bado`'s extraction (not its seam) waits for that plan's open slices.
- **It has at least ~500 lines or a non-obvious invariant** that would otherwise be
  copied badly: canonical encoding, bounded tees, same-layer contracts.
- **Its dependencies are a strict subset of riko's,** and it pulls in nothing riko
  doesn't already ship.
- **No existing library of the user's covers the topic.** If one does, it absorbs
  instead (§ 2.6).

`typekit`, `recordkit`, `bado` and `archlint` clear this bar for a *seam*. Only
`archlint` (pkutils, meza and riko-site all run import-linter) and `typekit` clear it
for *extraction* today.

### 7.2 Circularity

The DAG in § 2.1 is acyclic, and the "library DAG" contract (§ 4.1) keeps it that way.
The live risk is upward pressure: a `bado` primitive wanting a `recordkit` value type.
The rule is the one riko already applies to its layers: move the shared contract down
into `typekit` or split the type. Never add a sibling edge.

### 7.3 Versioning cost

Each extracted library adds a repository, a release train, a changelog, a CI matrix,
and a floor that riko must raise. Mitigations:

- Extract one library at a time.
- Keep riko's floor on each library at the version riko's own lock resolves.
- Track floors with the existing `lint --bounds` and `manage upstream`.
- Release libraries only when riko needs a change in them. A seam inside the package
  has none of these costs, which is why this plan stops at the seam.

### 7.4 Other risks

- **Binding modules drift from the library API.** Mitigation: a codegen drift check
  that lists the library's public names against the riko binding names, generated like
  the API surface blocks.
- **Overloads through bound methods.** basedpyright keeps the overloads of an
  overloaded method when it is accessed on an instance. Confirm on two guards
  (`require_mapping`, `require_listlike`) before converting the rest.
- **Performance.** Guard calls pick up one attribute lookup. `DotDict` changes its base
  class. Gate both on the benchmark harness.

## Decisions

**D1 — How riko's exceptions and settings reach library code.**

- (A) **Policy objects plus riko binding modules** (recommended): typed, no global
  state, and riko import sites don't change. The guards become methods.
- (B) Explicit `error=`/`limit=` at every riko call site: the library stays plain
  functions, but there are about 180 noisy call sites, and riko defaults are no longer
  one-place.
- (C) Process-global `configure()` hooks: the smallest diff, but after extraction one
  consumer's configuration leaks into every other library user in the process.

**D2 — Where the libraries live before extraction.**

- (a) `riko/_lib/<lib>/` (recommended).
- (b) A uv workspace: it forces publishing now.
- (c) Contracts only: it can't separate mixed files.

**D3 — When to start.** Slice `seam` is scheduled after M1 in the TOML.

- (A) After M1 (recommended): about 780 imported names are rewritten across slices
  2–5, and parity work shouldn't rebase across that.
- (B) Now: the † steps only.
- (C) After M2.

**D4 — Repository tooling (`_lint_bounds`, `_lint_deps`, `_ratchet`, `_docstyle`,
`_lint_rst`, `_build`, `_release`, `_upgrade`, `_test`, `_gen_blocks`).**

- (A) pkutils ships a `pkutils.manage` subpackage behind a `manage` extra (recommended).
  It is packaging tooling by topic, and pkutils already carries diverged copies.
- (B) A new `archlint` sibling library for repository tooling.
- (C) Keep both copies and accept the drift.

Settled 2026-12-18 as (A), by pkutils' shared dev-tools design (pkutils
`.claude/handoff/design.md`): pkutils v4 is the package, with the CLI's dependencies in
a `cli` extra, and riko is third in its adoption order.

**D5 — `DotDict`'s home.**

- (A) `recordkit` (recommended): it shares `typekit` with `FrozenDict` and the canonical
  encoder, and it is on riko's hot path, so its release cadence matters.
- (B) meza: meza is the records library by topic, but meza would then need `typekit` or
  inlined guards.

**D6 — Library names.** `typekit`, `recordkit`, `bado` and `archlint` are working
names.

- (A) Keep `bado` (recommended): it is riko's existing async namespace, so the facade
  name and the library name stay the same. Check the PyPI names for the other three
  before the first extraction.
- (B) Pick house-style names now (as with meza, mezmorize and pygogo) so the
  `riko/_lib/` directories never need renaming.

## Slices

<!-- planning-slices: Generated by `manage codegen --planning`. Do not edit manually. -->
| Slice | Lands with | Status |
| --- | --- | --- |
| [seam · Library seam and contracts](#slices) |  | Planned |
| [typekit · typekit library](#slices) |  | Planned |
| [archlint · archlint library](#slices) |  | Planned |
| [recordkit · recordkit library](#slices) |  | Planned |
| [bado · bado library](#slices) |  | Planned |
| [absorb-pygogo · Use pygogo's colorized formatter](#slices) |  | Planned |
| [absorb-meza · Upstream the typed records helpers to meza](#slices) |  | Planned |
| [dev-tooling · Shared repository tooling](#slices) |  | Deferred |
| [unpublish-manage · Stop publishing `manage`](#slices) |  | Planned |
<!-- /planning-slices -->

**seam: Library seam and contracts.** Add the interim ratchets on today's paths (§ 4.0),
create `riko/_lib/` with an empty package per library, add the layer, library-DAG,
protected and `lib_manifest` contracts (§ 4.1–4.2), add the `libs` test tier (§ 4.3),
and land the † decoupling steps (D-types, D-requests, D-log, D-bounds, D-state,
D-closers).

**typekit: typekit library.** Policy-object guards with injected errors and cache
sizes, the binding modules in `riko/base/`, and the move to `riko/_lib/typekit/`.

**archlint: archlint library.** Decouple the import graph and contracts from riko's
errors and paths, and move them, with the manifest contract, to `riko/_lib/archlint/`.

**recordkit: recordkit library.** `DotDict` on its own case-insensitive base (behind the
performance gate), the generic half of `types/_frozendict.py`, the canonical encoder
with re-parented identity errors, and the move.

**bado: bado library.** HTTP out of the backend, settings as parameters behind the
`riko.bado` facade, library errors for the tees and maps, library doctests, and the move
with the tees, closers and `WorkerPool`.

**absorb-pygogo: Use pygogo's colorized formatter.** Replace `DefaultFormatter` in
`riko/base/_logging.py` with `pygogo.formatters.ColorizedFormatter`.

**absorb-meza: Upstream the typed records helpers to meza.** Decouple and upstream the
typed `Objectify`, `listize`/`gen_items` and the re-encoder. riko switches once its meza
floor includes them.

**dev-tooling: Shared repository tooling.** Converge riko's and pkutils' diverged
repository tooling into one shipped home, per decision D4 and pkutils' gameplan
(`_docs/gameplans/modernization.md`, M3, which supersedes its 2026-12-18 shared
dev-tools design). The generic modules (the nine in § 1.4 plus `_gen_blocks.py`) move
into pkutils v4, and so do the planning loader (`_planning.py`) and the forward-track
builder (`_gen_forward_track.py`, with its template, style sheet and schema), which
every portfolio repo's gameplans already use; their Python 3.12 syntax (3 type aliases
and 3 generics) rewritten for its 3.11 floor; riko keeps its 3.12 floor. The engines of
`_upstream.py` (defect checks reporting `present`, `fixed`, `error` or `skipped`),
`_lint_external.py` (GitHub tripwires) and `_docs.py` (internal-docs lint) move too;
riko keeps its own checks, tripwires and doc rules. pkutils also gains a runtime
metadata helper generalizing `_package.py`'s `PACKAGE_INFO` and `default_user_agent`;
whether riko switches to it, which would make pkutils a runtime dependency, is decided
when this slice starts. `codegen`, riko's upstream checks and riko's own lint checks
move to a dev-only group outside `riko/`, merged into `manage` through `[tool.pkutils]`
`commands`; `pkutils[cli]` joins the `dev` group, and the change that adds it also drops
riko's own `manage` entry point (two distributions declaring it share one `bin/manage`).
riko's `[tool.pkutils]` table sets `sources`, `strict` (pylint), `types` (basedpyright)
and `commands`. Where the repo-local commands live (a dev-only module or local package)
is decided before mezmorize, second in the adoption order, adopts. `upgrade --daily`'s
hold-back window (uv's `exclude-newer`) does not cover pkutils, so a new pkutils release
reaches riko's gates the day it ships. Deferred until pkutils v4 is on PyPI; no issue
tracks that yet for a `waits_for`.

**unpublish-manage: Stop publishing `manage`.** riko's wheel ships a `manage` console
script (`riko.cli.manage:manager`), the same pattern that broke mezmorize's published
`manage` (fixed in its 0.33.1), and it collides with mezmorize's script in some install
orders. Drop it from `[project.scripts]`; maintainers run `python -m riko.cli.manage`
until dev-tooling replaces it.
