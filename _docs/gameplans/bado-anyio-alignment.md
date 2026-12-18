# bado ↔ AnyIO alignment gameplan

> **Scope:** A refinement sliced under § Slices below; touches the P7 (true
> async streaming) and P10 (bounded parallelism/backpressure) as-built primitives
> without changing their contract. Purely a cleanup plan: trim `bado` helpers that AnyIO
> 4.14 now subsumes, measured through the harness [performance.md](performance.md) owns
> before any primitive changes.
>
> **Prerequisite:** AnyIO **4.14** (task return handles, `anyio.functools.reduce`, async
> `itertools`). Met: the `async` extra's floor is `anyio>=4.15.0`, so the replacements
> below are actionable.
>
> **Provenance.** Folded in from the untracked `_docs/async_eval.md` scratch analysis.
>
> **Ownership boundary.** [execution-semantics.md](execution-semantics.md) Appendix A
> owns the *runtime semantics* of the async primitives
> (`async_map`/`async_map_stream`/`_start_pool`/`HostedStream` — bounded
> concurrency, ordering, shared budgets, backpressure). [performance.md](performance.md)
> owns the benchmark harness, the historical regression runner, and the profiler
> methodology. **This** gameplan owns only the *AnyIO-version alignment audit* (which
> `bado` helpers to remove/replace/keep) and how a measurement gates a helper
> replacement (§3, §4). It changes no primitive contract.

## Trio pipelines (deferred)

Asyncio is the supported pipeline backend (user, 2026-12-16); the `riko.bado`
primitives stay Trio-compatible, and backend-specific code stays in
`riko/bado/_backend.py`. The seam is `create_task` (an alias of `asyncio.create_task`)
and `get_task_context` (`asyncio.current_task`), whose Trio forms are
`trio.lowlevel.spawn_system_task(context=)` and `trio.lowlevel.current_task().context`.
`require_asyncio`, which async executions call at entry, is the guard to remove once
Trio is supported. Trio parity must cover cancellation, resource lifetimes, context
propagation, cross-task close, early termination, and unwind deadlines. No Trio CI and
no generic task-handle abstraction until Trio pipelines are scheduled; no slice yet.

## 1. AnyIO 4.14 — what changed the calculus

Three additions make several older `bado` compatibility helpers reconsiderable:

* **Task return handles** — `TaskGroup.start_soon()` returns a `TaskHandle`, and
  `TaskGroup.create_task()` returns a handle whose `.return_value` can be retrieved
  after the group exits. Removes hand-rolled index/collector bookkeeping.
* **`anyio.functools.reduce(func, iterable, initial)`** — accepts sync **and** async
  iterables; expects an **async** reducer.
* **A substantial async `itertools`** (`starmap`, `batched`, `chain`, `islice`, `tee`,
  …) that increasingly accepts both sync and async iterables — but **no**
  bounded-concurrency worker-pool equivalent of Riko's `async_map`.

## 2. Helper audit (all confirmed present in the current tree)

Split into **remove/replace now**, **reconsider**, **keep**. Locations: `_util.py` =
`riko/bado/_util.py`, `itertools.py` = `riko/bado/itertools.py`, `_pools.py` =
`riko/bado/_concurrent.py`.

| Helper | Where | Recommendation | Priority | Why |
|---|---|---|---|---|
| `async_partial` | `_util.py` | **Keep** | — | An alias of `maybe_async.partial`, the deferred-call form of `maybe_async`. Kept 2026-12-16 with no production callers, after the per-item keyword partials in `riko/execution/_prepared.py` became direct `maybe_async` calls; `maybe_async.partial` itself still has callers. |
| `gather_results` | `_util.py` | **Deleted** (2026-12-16) | — | No production caller; its test callers use AnyIO 4.15's `gather`, which keeps `None` results in place ([correctness-audit **R7**](correctness-audit.md#8-open-defect-register--features-branch-audit)). |
| `async_json` | `riko/io/_async.py` | **Deleted** (2026-12-16) | — | It decoded synchronously anyway; its one caller (`exchangerate.py`) calls `r.json()`. If payloads ever get large, `await anyio.to_thread.run_sync(r.json)`. |
| `async_reduce` | `itertools.py` | **Deleted** (2026-12-16) | — | Neither caller needed a reducer that may be sync or async. `regex`'s reducer is async, so it calls `anyio.functools.reduce` (`areduce` in `riko/bado/_backend.py`; 103 against 399 ns per step over 1000 items, 233 against 471 over 3, AnyIO 4.16). `sort`'s reducer is sync, so it calls `coop_reduce`, which adds a checkpoint between sort passes. |
| `maybe_deferred` | `_util.py` | **Renamed → `maybe_async`** (done 2026-10-10) | medium-high | Semantics are useful (one API over sync+async callbacks; used by module/decorator machinery) but `deferred` is dead Twisted vocabulary (Twisted gone since v0.72). Rename the private primitive; keep behavior. |
| `async_return` | `_util.py` | **Deprecation candidate** | medium | **In the stable public `__all__`** (`riko/__init__.py`) → SemVer-guaranteed. `async def f(): return value` already does this. Next-major deprecation, not a patch; keep a private `_async_identity` if internally needed. |
| `coop_reduce` | `itertools.py` | **Keep** | low | Distinct semantics: sync reducer that yields to the event loop once `RIKO_YIELD_INTERVAL` (1 ms) passes without a yield (2026-12-16; it yielded after every step before, about 15 µs per step). Real consumers (`rename`, `regex`, `sort`, `refind`, `strfind`, `strreplace`, `strtransform`). AnyIO `reduce` wants an awaitable reducer — not a drop-in. |
| `async_iter` | `itertools.py` | **Reduce usage, keep** | low | AnyIO itertools increasingly take sync iterables, cutting adapter need — but Riko's `cooperative=True` (scheduler checkpoints) is a real feature. Shift the model from "convert every sync iterable" to "adapt only when an API needs `AsyncIterable` or cooperative iteration." |
| `async_map`, `async_map_stream` (ordered or not), `async_flat_map_unordered`, `_start_pool`, `HostedStream` | `_map.py` (`async_map`), `_concurrent.py` | **Keep** | — | Encode Riko's concurrency/ordering/shared-budget/streaming/backpressure semantics on top of AnyIO primitives (`create_memory_object_stream`, `create_task_group`) — the layering AnyIO itself recommends, not a reinvention. `async_map` runs its calls through AnyIO 4.15's `amap` (2026-12-16); `aislice` slices with `anyio.itertools.islice`; `_gen_batches` stays until `batched` takes `math.inf` and closes its source ([upstream fixes](upstream-fixes.md#anyio), anyio §2). `async_merge` removed 2026-12-15: no caller. |
| `amap` | `itertools.py` | **Keep** | — | Lazy one-iterable `map` over an async source that closes the source once it is exhausted, closed, or fails. `anyio.itertools` has `starmap` (tuple-splatting) but no plain `map`. Replaced three hand-written per-item loops 1:1 with no added generator layer (A/B bench flat, 2026-11-12). |
| `async_flatten` | `itertools.py` | **Keep** | — | Flattens a concurrent mapper's batches and closes the mapper with it, by delegating to riko's `async_chain.from_iterable` (`riko/bado/_aiterutils.py`). AnyIO's `chain.from_iterable` accepts a stream of iterables, but leaves the batch it is reading open on an early exit, close, or failure (the defect in [upstream fixes](upstream-fixes.md#anyio), anyio §1). Exported from `riko.bado.itertools`; since R7.fan-in C6 (2026-12-13) no riko helper calls it: the source-order `async_flat_map`, which `AsyncExecution._abuild_envelope_stream` and the async processor wrapper call, yields each item's stream itself (an unordered run's `_abuild_envelope_stream` calls `async_flat_map_unordered` instead, which builds a `HostedStream` whose pool runs in a task its required `start_soon` starts: the execution's driver task). |
| `AsyncTee` | `riko/bado/_async_tee.py` | **Keep** | — | Shares one async iterator among branches pulled in any order, with a bounded lag buffer. AnyIO 4.16's `anyio.itertools.tee` takes no buffer bound and its branches have no `aclose`. |
| `alist`, `materialize` | `itertools.py` | **Keep** | — | Drain a sync **or** async iterable (to a list / a sync iterator). AnyIO has no collector. |
| `aiter_sentinel` | `itertools.py` | **Keep** | — | Two-argument `iter` for an async `func`, sentinel matched by type. No AnyIO counterpart. |
| `auto_close`, `aauto_close` | `riko/base/_iterutils.py`, `itertools.py` | **Keep** | — | Deferred-consumption close of a stream plus extra closables, close-once, `ResourceWarning` on a leaked resource (not a generator). `contextlib.aclosing` (AnyIO has none) only covers scoped use. |

Already-AnyIO, no action: `Path`, `async_sleep`, task groups, memory streams,
`CapacityLimiter`, `Semaphore`.

## 2b. Missing async helpers (sync/async parity gaps)

The audit above covers helpers that *exist*. These are capabilities riko's I/O layer is
missing — one a sync/async parity gap, one absent from both paths.

| Gap | Sync today | Async today | Priority |
|---|---|---|---|
| **`async_memoize`** | `_io.build_opener(memoize=True)` wraps the opener in `mezmorize.memoize`; reachable via `Fetch(url, memoize=...)` and the `memoize` conf key | `bado/io.async_url_read`/`async_url_open` take no `memoize`; the key is accepted and dropped | high |
| **`throttle`** | not implemented | not implemented (the removed `delay` was a pre-fetch sleep, not throttling) | medium |

### `async_memoize`

`memoize` is declared in the `Defaults` TypedDict, in `ExchangeRateConf`, and is
exercised by `fetch`'s own doctest — but only the sync path honors it. An async pipeline
that re-fetches the same url pays full cost every time, with no warning.

The sync path is broken too (2026-10-31 sibling audit). `fetch.parser` forwards only
`encoding`, so the `fetch` module ignores `memoize` in both modes. A direct sync
text-mode `Fetch(url, memoize=True)` for a local or `urlopen` URL raises
`TypeError: cannot pickle 'TextIOWrapper'` and leaks the opener's `SpooledTemporaryFile`
(HTTP text memoize works through `StringIO(r.text)`), and the cache key is the URL
alone, so a text fetch after a binary fetch of the same URL returns bytes. Tripwire:
`tests/internal/test_io.py::TestFetch::test_memoized_text_fetch_after_binary_reads_text`.

Design notes:

* The cache belongs at the **fetch** boundary (`async_url_read`/`async_url_open`), not
  in each module, so every async source inherits it the way sync sources inherit
  `build_opener`'s.
* `mezmorize` is sync-only and is already slated for replacement — see
  [rdp-connect.md](rdp-connect.md) § Milestone 10. **Do these together**: whatever
  replaces `mezmorize` should be async-aware from the start rather than growing a
  second, divergent cache.
* Keyed on the resolved url plus the arguments that change the payload (`params`,
  `encoding`); `repr_cache` in `riko/base/_canonical.py` already solves the
  unhashable-argument problem by keying on `canonical_bytes` and bypassing values that
  cannot be encoded.
* Needs an eviction/TTL story that sync memoization currently ducks — a long-lived async
  service is the likely consumer, unlike a one-shot sync script.
* Separate the cache TTL from the network timeout. `build_opener` forwards the same
  `**kwargs` to the opener and to `mezmorize.memoize(**kwargs)`, so one `timeout` sets
  both the `urlopen` timeout and the cache entry lifetime (`riko/io/_sync.py`
  `Fetch.__init__` TODO).
* Bound the opener memo. `build_opener` is `@repr_cache`-memoized, an unbounded store
  keyed on the forwarded `**kwargs`, and each `memoize=True` entry builds its own
  mezmorize cache. Every caller passes conf-level kwargs today, so it cannot grow per
  item (2026-10-29 unboundedness audit, latent, no tripwire); keep it that way, or bound
  the store, when the cache moves to the fetch boundary.

### `throttle`

Rate limiting has no implementation on either path. `delay` — removed as of this note —
looked like throttling but was a fixed `await async_sleep(delay)` *before* each fetch,
so under `async_map`/`AsyncCollection` with `connections=N` all N sleep concurrently and
then fire together. It spaced requests only at `connections=1`.

Design notes:

* Belongs alongside `connections` as a **collection/limiter-level** concern, not a
  per-fetch conf key — concurrency and rate are the two axes of the same budget.
* AnyIO `CapacityLimiter` bounds concurrency but not *rate*; a token bucket over
  `anyio.sleep` is the usual shape, and it must be **shared** across the task group to
  mean anything (the same reason `async_map`'s `budget` semaphore is shared).
* Per-host rather than global is what polite crawling actually needs; a single global
  rate is the easy case and probably the right first step.
* Interacts with retry/backoff in [execution-semantics.md](execution-semantics.md) — a
  429 handler and a throttle want the same limiter, so design them together rather than
  bolting a sleep onto the fetch.

## 2c. Encoding-resolution precedence (sync/async parity)

Four paths decode the same bytes four different ways
([correctness-audit **R15**](correctness-audit.md#8-open-defect-register--features-branch-audit)):

| Path | Uses | Ignores |
|---|---|---|
| sync `_io.opener` | `r.encoding or encoding` | — |
| `async_url_open` (HTTP) | `NamedTextIOWrapper(BytesIO(data), encoding=encoding)` | the HTTP charset |
| `async_url_read` (HTTP) | `response.text` (httpx's own charset guess) | its explicit `encoding` argument |
| `fetchpage.async_parser` | `io.async_url_read(url)` | `objconf.encoding` entirely |

So the same feed can come back mojibake under `async_pipe` and clean under `pipe` — the
`C12` shape in [correctness-audit § 3](correctness-audit.md#c12--syncasync-divergence).

Resolve it once, in `bado/io.py`, with a single documented precedence:

```text
explicit configured encoding  ->  response charset  ->  ENCODING default (utf-8)
```

Notes:

* The order deliberately puts the caller **above** the server: a configured `encoding`
  exists precisely because the server's `Content-Type` was wrong. Sync's
  `r.encoding or encoding` has it backwards and should move to the same helper.
* One helper (`resolve_encoding(explicit, charset)`) shared by `async_url_open`,
  `async_url_read`, and `_io.opener` — the divergence is a missing argument, not a
  different algorithm, so a second copy would drift again. It replaces
  `riko/io/_sync.py::get_response_encoding` (declared charset, else `def_encoding`),
  which keeps its off-table `get_` name until then rather than being renamed twice.
* `fetchpage` (and any other async source that reads `objconf.encoding`) has to forward
  it; grep for `async_url_read(` / `async_url_open(` call sites when this lands.
* Do this **with** `async_memoize` (§ 2b): encoding is part of the cache key, so both
  changes touch the same signature.
* Self-describing documents add a link to the chain: an XML declaration or HTML
  `<meta charset>` should win over the default (but not over an explicit `encoding`).
  `fetchdata` decodes XML/HTML as text with the configured encoding, so a latin-1 or
  UTF-16 document raises `UnicodeDecodeError` in both modes; reading those formats as
  bytes lets the parser honor the declaration. That needs an explicit `encoding` to be
  distinguishable from the `ENCODING` default first (the `Defaults` merge erases the
  difference today). Tripwire:
  `tests/public/test_fetch_modules.py::TestFetchdata::test_declared_encoding_is_honored`.
  JSON joins the chain: its byte order mark (stdlib auto-detection of UTF-8/16/32) is
  its declaration tier, and with a non-UTF-8 default `fetchdata` now reads JSON as text
  and loses that detection. Tripwire:
  `tests/public/test_fetch_modules.py::TestFetchdata::test_json_byte_order_mark_beats_a_non_utf8_default`.
* Line-ending translation is part of decode parity. `async_url_open` decodes through
  `TextIOWrapper` with universal newlines (`\r` and `\r\n` become `\n`); the sync
  `Reencoder` translates only when the source contains no `\n` at all, so
  `b"abc\rdef\n"` reads `'abc\ndef\n'` async and `'abc\rdef\n'` sync. Pick one policy
  (translate everywhere, or `newline=""` everywhere) in the same shared decode helper.
  Tripwire:
  `tests/internal/test_io.py::TestAsyncUrlOpen::test_sync_and_async_decode_line_endings_alike`.

## 3. The replacement decision rule

Do **not** require the AnyIO version to be faster. Replace a `bado` helper when **all**
hold:

1. AnyIO now provides the same semantics;
2. cancellation/exception behavior is at least as good;
3. Riko needs no compatibility behavior AnyIO lacks;
4. benchmark performance is not materially worse;
5. the replacement deletes meaningful Riko code/tests.

So `Riko 41.2 µs` vs `AnyIO 42.0 µs` can still favor AnyIO if it removes 60 lines of
concurrency machinery — but `Riko 40 µs` vs `AnyIO 30 µs` does **not** justify replacing
`_start_pool` if the AnyIO version loses backpressure or nested-budget semantics.

## 4. Measuring a helper replacement

**Benchmark first, profile second.** A profiler shows where time goes; an A/B benchmark
shows whether swapping a Riko abstraction for an AnyIO primitive actually helps. The
harness and its audit (the fetch group simulates no latency, so async has nothing to win
against until the latency fixture lands), the matrix design, and the profiler choices
are owned by [performance.md](performance.md) §2 and §4; this section keeps only what
the helper audit adds.

**Instrument `_start_pool` instead of only CPU-profiling it** — AnyIO memory streams
expose `.statistics()`:

```text
current_buffer_used, tasks_waiting_send, tasks_waiting_receive
```

Buffer full + `tasks_waiting_send` high ⇒ consumer-bound; buffer empty +
`tasks_waiting_receive` high ⇒ producer/I/O-bound. Far more actionable than
"`await result_recv.receive()` took 70% of wall time."

## 5. Sequenced first changes

1. ~~**Delete `async_partial`.**~~ Kept 2026-11-02 as `maybe_async`'s deferred-call form
   (see its table row).
2. ~~**Delete or rewrite `gather_results`**~~ **Deleted 2026-12-16**; tests use
   AnyIO's `gather`.
3. ~~**Delete `async_json`**~~ **Deleted 2026-12-16**; `exchangerate` calls
   `response.json()` directly.
4. ~~**Audit `async_reduce` callers**~~ **Done 2026-12-16**: `regex` calls
   `anyio.functools.reduce`, `sort` calls `coop_reduce`, and `async_reduce` is deleted.
5. ~~Rename `maybe_deferred` → `maybe_await`/`invoke`~~
   **Done 2026-10-10 as `maybe_async`** (after discord.py's `maybe_coroutine`;
   "coroutine" is reserved in riko). No `a` prefix: it has no sync twin. `as_awaitable`
   (the value-taking form) keeps its name.
6. **Mark `async_return`** a next-major deprecation candidate (stable public API).
7. **Leave** `coop_reduce`, `async_map*`, `_start_pool` alone for AnyIO alignment
   unless profiling shows a real problem (`async_merge` removed 2026-12-15: no
   caller). The async-context-manager reshape of `async_map_stream` is a separate
   lifetime decision
   ([execution-semantics.md Appendix A](execution-semantics.md#concurrent-map-and-merge-streams))
   that rides R7.fan-in.
8. **Repair the benchmark harness** ([performance.md](performance.md) §2 — the missing
   latency fixture) before using it to justify any of the above.

The first three remove abstractions **without losing Riko-specific functionality**;
`async_map*`/`_start_pool` are exactly where Riko *should* own an abstraction over
AnyIO.

## 6. Relationship to the P-track

* **Sliced** under § Slices: each open step and gap is one slice, scheduled behind what
  it waits on or deferred with a revival condition.
* **`async_return` deprecation is SemVer-gated** (stable surface) → schedule with the
  pre-1.0 surface removals in [release-readiness.md](release-readiness.md) and the
  migration-shim log tracked in [PHASE_CHECKLISTS.md](../PHASE_CHECKLISTS.md), not a
  patch release.
* **Live status** (done/next/suite count) lives only in the
  [PHASE_CHECKLISTS.md](../PHASE_CHECKLISTS.md) tracker — do not restate it here.

## Slices

<!-- planning-slices: Generated by `manage codegen --planning`. Do not edit manually. -->
| Slice | Lands with | Status |
| --- | --- | --- |
| [helper-trim · Trim the subsumed helpers](#slices) |  | Complete |
| [reduce-audit · Audit the async reducers](#slices) |  | Complete |
| [encoding-parity · One encoding precedence](#slices) |  | Planned |
| [async-memoize · Async-aware response cache](#slices) |  | Planned |
| [async-return-deprecation · Deprecate async_return](#slices) |  | Planned |
| [throttle · Shared request throttle](#slices) |  | Deferred |
<!-- /planning-slices -->

**helper-trim: Trim the subsumed helpers.** Steps 2 and 3: delete `gather_results` (no
production caller), and inline `async_json` as `r.json()` in `exchangerate`. Both done
2026-12-16. It runs ahead of planning-data.runtime-tomls, beside the other helper
substitutions (`async_map` on `amap`, `aislice` on `islice`; 2026-12-16).

**reduce-audit: Audit the async reducers.** Step 4: decide whether `sort` and `regex`
can delegate `async_reduce` to `anyio.functools.reduce`. It runs with helper-trim, ahead
of planning-data.runtime-tomls, and is measured with an A/B bench like the other helper
substitutions rather than waiting for the harness repair (step 8). Done 2026-12-16:
neither needed a reducer that may be sync or async, so `async_reduce` is deleted (its
table row has the numbers).

**encoding-parity: One encoding precedence.** §2c: the sync and async fetch paths
resolve a response's encoding by the same precedence, so a feed decodes the same under
`pipe` and `async_pipe`. It waits for R7.fan-in, whose close-ownership work reshapes
`riko/bado` first.

**async-memoize: Async-aware response cache.** §2b: one cache at the fetch boundary that
both paths honor, built with whatever replaces `mezmorize` in rdp-connect.md § Milestone
10. Rdp-connect has no planning TOML yet, so this waits on planning-data.runtime-tomls,
which gives that replacement a slice to point at.

**async-return-deprecation: Deprecate async_return.** Step 6: `async_return` is on the
stable surface, so its deprecation is scheduled with the pre-1.0 surface removals in
release-readiness.md. Release-readiness has no planning TOML yet, so this waits on
planning-data.release-tomls.

**throttle: Shared request throttle.** §2b: a shared rate limit beside `connections`.
Unscheduled: it revives when retry and backoff for rate-limited (429) responses are
designed, since the two want one limiter.
