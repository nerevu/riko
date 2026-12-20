# Riko Implemented Runtime (as-built)

This is the **as-built companion**: what **ships today** and where it lives, verified
against the code. It documents both stable core sections (from
[RUNTIME_CONTRACT.md](RUNTIME_CONTRACT.md)) and the shipped parts of feature topics
(owned by gameplans). Whether and when a phase or slice landed lives in the planning
TOML (`gameplans/*.toml`), shown in [PHASE_CHECKLISTS.md](PHASE_CHECKLISTS.md); the
**Implemented**/**Partial** notes still on some sections predate that and go when this
file is generated (implementation-sequence.md, planning-data step 3). Find any `§N` via
the [ROADMAP §-index](ROADMAP.md#index).

> **Provenance.** These are shipped facts, not aspirations. If code and this document
> disagree, the code is authoritative and this document is the bug. Planned semantics
> live in their owning gameplans; [ROADMAP.md](ROADMAP.md) routes to those owners.

## Index

- [0. Architectural direction](#0-architectural-direction)
- [1. Product layers — Riko Core](#1-product-layers--riko-core)
- [2. Core item and stream types](#2-core-item-and-stream-types)
- [3. Pipe behavior](#3-pipe-behavior)
- [6. Async execution and backpressure](#6-async-execution-and-backpressure)
- [7. Timeout](#7-timeout)
- [8. Union](#8-union)
- [9. Exit codes](#9-exit-codes)
- [Logging](#logging)
- [13. Filter semantics](#13-filter-semantics)
- [14. Sort keys and feed dates](#14-sort-keys-and-feed-dates)
- [23. AnyIO runtime](#23-anyio-runtime)
- [24. Module discovery](#24-module-discovery)
- [Subscription lifecycle — `subscribe` / `publish`](#subscription-lifecycle--subscribe--publish)
- [Workflow graph index](#workflow-graph-index)
- [Canonical value encoder](#canonical-value-encoder)
- [Workflow v2 serialization — `Workflow.serialize` / `Workflow.parse`](#workflow-v2-serialization--workflowserialize--workflowparse)
- [25. Conversion — export converters](#25-conversion--export-converters)
- [Private execution runtime — `SyncExecution` / `AsyncExecution`](#private-execution-runtime--syncexecution--asyncexecution)
- [Callable nodes — `Pipeline.map`](#callable-nodes--pipelinemap)
- [Write sessions — private seam awaiting `WriteNode`](#write-sessions--private-seam-awaiting-writenode)

---

## 0. Architectural direction

> **Partial.** Direction beyond what ships (callable pipes, batches, schema/state, RDP,
> Connect) is [roadmap](ROADMAP.md).

Riko retains its item-oriented pipeline model. Already shipping from the architectural
direction:

- lazy asynchronous iteration
- bounded concurrency and backpressure
- synchronous/asynchronous parity for the built-in modules

Not yet shipped (see ROADMAP §0): callable `map`/`flat_map` pipes, logical record
batches, explicit schema/state handling, the Riko Data Protocol, and the Connect
orchestration layer.

## 1. Product layers — Riko Core

> **Partial.** Riko Connect (orchestration) is not started →
> [rdp-connect.md](gameplans/rdp-connect.md).

**Riko Core** ships the following of its layer:

- synchronous and asynchronous pipelines
- built-in modules
- stream and Feed processing
- meza-backed export converters (see [§25](#25-conversion--export-converters))

Not yet shipped in Core: callable pipes, logical batches, schema projection, and
error/disposition callbacks and sinks. **Riko Connect** is not started.

## 2. Core item and stream types

> **Implemented.** Minor: removing legacy async-chaining materialization →
> [execution-semantics.md](gameplans/execution-semantics.md).

The core item and stream types exist as described, in `riko/types/_streams.py`:

`Stream` and `AsyncStream` differ by iteration mechanism, not by whether the source is
finite or live.

- `Stream` is synchronous iteration.
- `AsyncStream` is asynchronous iteration.
- Boundedness is **not** a declared `DecorationOptions` field yet
  (`DecorationOptions.boundedness` / `require_bounded` are planned —
  [execution-semantics.md §5](gameplans/execution-semantics.md#5-execution-characteristics));
  the bound that ships is behavioral, in the §6 async primitives.

The public `Feed` union (sync or async items) is:

```python
type AnyIterable[T] = Iterable[T] | AsyncIterable[T]
type Feed = AnyIterable[Item]
```

`Feed` may therefore be a synchronous or asynchronous item source; `AsyncItems`
(`AsyncIterable[Item]`) is the asynchronous iterable type. The private generic
`AnyIterable[T]` (`riko/types/_streams.py`) names the same union for non-item values;
the `riko.bado` primitives (`as_async`, `async_map_stream`), the execution seed/source
shapes, and `is_streamlike` use it instead of spelling the union out.

Each asynchronous execution resolves the source once and normalizes it to
`AsyncIterator[Item]`. `Awaitable[Items]` sources are awaited. `AsyncItems` passed
directly to an async operator now flows through the wrapper as an `AsyncIterator[Item]`
(via `operator.anormalize_input` + async-aware `operator.setup`), so composer operators
(e.g. `timeout`) consume it lazily via `async for` and can bound an infinite `Feed`; the
`AsyncPipe` collection path buffered non-Feed-native parsers at the
`_materialize_legacy_source` seam until the move to `Pipeline` removed it (2026-10-02).

**Tees (R7.tee, sync and async).** `Tee` (`riko/base/_tee.py`) and `AsyncTee`
(`riko/bado/_async_tee.py`) wrap their source in `auto_close`/`aauto_close`, each of
which claims its close with one atomic pop of a one-item list, and share one lifecycle
state (`_TeeState`: idle, reading, done, closed). Every upstream read publishes one
`TeeRead` (`from_buffer` for an overflow, `from_interrupt` for a read cut short,
`from_item` for an item, copied per sibling when isolating) that `deliver` applies to
the branch buffers; the reader re-reads the live sibling set after the read, so a branch
closed mid-read gets no copy, and publishes before closing the source. An unhosted tee's
wrapper closes the source on any failed or cancelled read (unshielded, noting a close
failure on the read error through `close_noting`/`aclose_noting`, but raising it over a
cancellation), so the tee's own close after a read that carries an error repeats it
harmlessly there and is the real close only for an overflow or a failed copy.
`fail(error)` fails every branch from outside a read with a discarding `TeeRead`;
`_deliver` drops any read once the tee has an error, so the first error wins and a read
in flight delivers nothing. Neither tee shields its source close. `require_idle`,
`is_buffered`, and `log_failures` are plain helpers both tees call (no base class). Each
tee ends a branch from `_require_buffer` (`StopIteration` / `StopAsyncIteration`) and
claims the reading branch by setting `_advancer` (`Tee._pull` under its lock,
`AsyncTee._apull` with no await between the check and the claim; `AsyncTee` keeps no
lock), computing the lag there. Both tees defer a close requested during a read to the
advancer, which closes the source after its read (`Tee._advance`, `AsyncTee._aadvance`);
a cancelled async waiter closes nothing. A sync `Tee`'s advancer passes a close failure
to the tee's `on_failure` hook: each execution passes `_record_failure`, which adds it
to the cleanup errors, so the run raises it when it ends; with no hook it is logged. An
unhosted `AsyncTee`'s advancer raises a close failure from its own read, which always
has a live awaiter (2026-12-14). Given a `start_soon` (R7.fan-in C4/C5), `AsyncTee` has
one reader task (`_serve_reads`) that the first read starts and each later read wakes,
with no read-ahead; readers await its published result, so a reader cancelled mid-read
only stops waiting and the read still reaches every branch. The same task closes the
source, unshielded, when the source ends or fails or the tee closes, so the source sees
one task and one context across its reads and its close; a hosted tee never defers its
close. Its `aclose` closes in place when nothing was read, wakes an idle reader to close
the source uncancelled, and with a read in flight stops the reader and waits for it. A
close failure in the reader is held and raised once from `aclose` unless a read failed,
when it is noted on the read error (a cancellation is never that primary); a reader that
cannot start publishes an empty read and re-raises. The async execution passes its
driver's `start_soon` only under a concurrency above 1. Under it, an async seed is read
through a one-branch hosted tee, and a worker pool reads its source through one too
(`_build_reads`, `riko/bado/_concurrent.py`), so a seed that holds a cancel scope
across a `yield` is read and closed in one task. A started, unclosed sync or
async tee closes its source when collected and warns `ResourceWarning` only when that
source holds a resource (see `auto_close` below).

Per-fetch source bodies are **eager-read, lazy-parse** under async iteration:
`async_url_open` buffers the full response (`response.content` / `Path.read_bytes`) into
a `BytesIO` before parsing, so there is no read-time backpressure. Streaming parsers
pair `await async_url_open(...)` with `auto_close` (`riko/base/_iterutils.py`,
close-on-iteration), never `async with`. `auto_close`/`aauto_close` are twin close-once
classes that look up each value's closer once, when built. `auto_close` refuses a value
whose only close is async unless it is given a `bridge` that runs the close on an event
loop (an async run's sync splitter passes `syncify`, as its take runs on a worker), and
`maybe_closing` refuses the same value. A close before the first read still releases the
file; one read from, then collected unclosed, closes (the async one cannot await) and
warns `ResourceWarning` only when a value it closes is a resource (`has_open_resource`:
anything with `close`/`aclose` other than a generator or another wrapper), as an
abandoned generator stays silent. When a `maybe_closing` block fails and the close fails
too, the block's error propagates with the close failure noted on it (`raise_failures`).
The sync processor closes the parser's output with `maybe_closing`; the sync and async
operators and the async processor wrap their result in `auto_close` and close the stream
built from it, and `async_flatten` closes the batch it is reading, so closing a pipe's
output early reaches the file, sync or async, without a finalizer warning. They never
close their input: a source the caller still holds stays open (see
`feed-native-streaming.md` § 11). Incremental `httpx.stream()` body reads and
`AsyncClient` reuse are **Partial** (not implemented). Sync `Fetch` differs — its
non-memoized path streams `r.raw` incrementally.

Every URL fetch is bounded by `settings.fetch_timeout` (`RIKO_FETCH_TIMEOUT`, 30 s): the
sync `opener` family (`riko/io/_sync.py`) passes it to `requests.get` as the per-request
timeout, and `async_url_open`/`async_url_read` (`riko/io/_async.py`) pass it to
`async_get` (`riko/io/_async.py`). Sync and async read `0` or `inf` as no timeout
(`None` to the client). A stalled server raises `requests.exceptions.Timeout` (sync) or
`httpx.TimeoutException` (async, re-exported as `TimeoutException` from
`riko/bado/_backend.py` so tests need no direct `httpx` import).

A 4xx or 5xx response raises in both modes: `requests.HTTPError` (sync) or
`httpx.HTTPStatusError` (async, from `raise_for_status` in `async_get`; re-exported as
`HTTPStatusError` from `riko/bado/_backend.py`, `None` without the async extra). The
sync `opener` registers its response's `close` on an `ExitStack` as soon as the response
is acquired. Any later failure (status check, body read, buffering, decode) closes it; a
memoized open closes it once the body is copied; a lazy open hands it to the returned
stream (the reencoder's `closable`, the bare `addinfourl`, or `r.raw`). A missing
`Content-Type` is `None` in both modes, never `""`.

Every HTTP request sends the `User-Agent` that `resolve_user_agent`
(`riko/types/_io.py`) picks: `riko/<version>` from `default_user_agent`
(`riko/_package.py`) when unset or `UserAgent.DEFAULT`; a fresh draw per request from
the generated `DESKTOP_USER_AGENTS`/`MOBILE_USER_AGENTS` pools
(`riko/base/_user_agents.py`) for `DESKTOP`/`MOBILE`, or from both for `RANDOM`;
otherwise the custom string, checked by `require_custom_user_agent`. The header reaches
the sync `requests.get` call, the `urlopen` `Request` for local URLs, and the
`AsyncClient` in `async_get`; local file reads ignore it. The ten HTTP-fetching modules
pass their `user_agent` conf through. `manage codegen --user-agents`
(`riko/cli/_gen_user_agents.py`) fills each pool with the 20 agents of that device type
with the highest total share across fake-useragent's duplicate records
(`Counter.most_common` over shares counted in integer billionths of a percent, ties in
data order).

`coop_reduce` (`riko/bado/itertools.py`) and cooperative `async_iter`/`as_async`
(`_gen_paced` in `riko/bado/_aiterutils.py`, used by the `timeout` module) read
`settings.yield_interval` (`RIKO_YIELD_INTERVAL`, default `0.001` s): before each step
or item they compare `monotonic()` with their last yield and call `checkpoint()` once
the interval has passed, so a run never yields after its last step and `0` yields
before every step. `regex` reduces with `anyio.functools.reduce` (`areduce` in
`riko/bado/_backend.py`) since its reducer is async; `sort` uses `coop_reduce`.

`RIKO_*` overrides are read once by `load_settings` (`riko/base/_config.py`) into the
frozen `Settings`. `_env_int` takes an optional `minimum` (`RIKO_CONCURRENCY_LIMIT` and
`RIKO_DISCOVERY_TIMEOUT` ≥ 1; `RIKO_NODE_THREADS` ≥ 0; `RIKO_STREAMING_THRESHOLD_MIB`, a
finite float ≥ 0, becomes the byte constant `STREAMING_THRESHOLD_BYTES`);
`_env_bound` reads a whole number or `inf` (no bound) with a required `minimum`
(`RIKO_BRANCH_BUFFER`, default 1024, `RIKO_ITEM_THREAD_LIMIT`, default 40, and the
four `*_CACHE_SIZE` bounds ≥ 1 or `inf`;
`0` is never an alias for unbounded, and `as_maxsize` turns `inf` into the `lru_cache`
`maxsize=None`); `_env_float` rejects negative and NaN values, and with `positive` also
rejects `0` (`RIKO_FETCH_TIMEOUT`); `_env_encoding`
rejects an encoding `codecs.lookup` does not know. A malformed or out-of-range value
logs a warning and keeps the default, so a bad environment never fails a later run.

Temporary paths: `get_temp_path` (`riko/io/_sync.py`) is a context manager yielding a
`Path` that does not exist yet inside a fresh temporary directory, removed on exit
unless `delete=False`; `async_get_temp_path` (`riko/io/_async.py`) is its async twin.
`get_temp_file` keeps returning an open named temporary file.

Sync text decoding goes through `riko/io/_reencode.py`: callers build a
`TextReencoder` (decoding) or a `BytesReencoder` (re-encoding) over the abstract
`Reencoder` base, whose `join_char` is the empty value of its output type. An empty
source reads as empty. A decoded source whose raw first line does not end in the encoded
platform newline (a single unterminated line, carriage-return-only endings, or a
multi-byte newline encoding such as UTF-16, whose `\n` byte falls mid-character) is
re-split lazily by `_gen_lines`: decoded chunks are buffered and split at every
`\r\n`/`\r`/`\n` (`LINE_BREAKS`), a trailing `\r` is held for the next chunk, every line
but the last gets the platform newline, and an empty last line is dropped, so `read()`,
`read(n)`, `readline`, and iteration agree; iterating or calling `bytes()` after
`read(n)` resumes with the rest of the current line. Any other source passes through
untranslated, so a `\r` beside a `\n` stays raw on the sync path while async
`TextIOWrapper` translates it (owned by
[bado-anyio § 2c](gameplans/bado-anyio-alignment.md#2c-encoding-resolution-precedence-syncasync-parity)).
Re-encoding to bytes passes the encoded stream through unsplit. `remove_BOM=True` strips
one `U+FEFF` from the decoded text (`gen_without_bom`, first non-empty chunk) rather
than the raw bytes, so it works for any codec. Decode errors surface on read; a failure
while the reencoder is opening closes its source or `closable`.

**Typing boundary.** Parser outputs are generic over `ItemOrValue`. Processor and
operator wrappers remain `Stream` / `AsyncStream` at the public boundary; splitters are
the structural exception and return cascades. Broader `StreamOrValueStream`-style types
remain internal implementation scaffolding rather than public pipe output contracts.

**Shared value helpers (2026-10-15).** `resolve_cast_type` (`riko/coercion/cast.py`) is
the one owner of the unknown-cast-type fallback: `None`/`""` resolve to `CastType.PASS`
silently, an unknown name logs one warning and resolves to `PASS`; `cast_value`, the
decorator caster builder, the sort key builder (`def_itemgetter`, which treats `PASS` as
no casting so a sort rule never warns per item), and `resolve_conf`'s typed values all
call it. `DotDict` (`riko/base/_dotdict.py`, below every layer that reads items or
configuration) is literal: `[]`, `in`, and `get` share one lookup that answers a stored
key from the casefolded store and only then walks a dotted path through nested mappings
(case-insensitively) and lists or tuples (an all-digit path indexes), without
constructing nested `DotDict`s; `set`/`delete` write a dotted path the same way (any
other path at a list or tuple warns and leaves it unchanged) and every other write is
literal; `match_key` returns the stored spelling for every mapping kind. Its store is a
plain `dict` (not the `OrderedDict` `CaseInsensitiveDict` declares), built in one step
by `_build_store`, which `__init__` and `update` share: `None`, then an exact `dict`
(inline, before any call), then another `DotDict` (its store copied), then one
`is_mapping`, then an iterable of pairs, then any other object through its `keys()` and
`__getitem__` (the `dict.update` protocol; an object with neither raises). `is_mapping`
(`riko/base/_guards.py`) answers `dict` first, rejects common non-mapping types by exact
type through `_NON_MAPPING_TYPES`, and only then pays the
`CaseInsensitiveDict`/`Mapping` ABC check (2026-12-04: test-suite mean 278 → 210 ns per
call). Configuration (typed values, terminal references, subkeys) is interpreted only by
`resolve_conf`. Its keys are lowercased once per prepared module by `normalize_conf`
(`riko/parsing/config.py`), whose `NormalizedConf` result is the only type
`resolve_conf` and `conf_is_dynamic` accept; execution planning and workflow loading
read conf through `DotDict`, and `parse_pipedef` rejects non-string conf keys with
`InvalidPipelineError`. Both `normalize_conf` and a `ModuleNode`'s conf freeze fold keys
through one walk, `normalize_conf_case` (`riko/types/modules.py`): keys that lowercase
alike collapse to the last, a type/value argument's literal `value` stays as given, and
a frozen conf keeps the winning key's spelling, so its serialized copy, which sorts
keys, reads the same value (a conf with no such keys is frozen once and reused);
`prepare` merges conf over the module defaults case-insensitively (last key wins) into
plain data, and rejects a non-string key with `TypeError`. `alist` and `materialize`
(`riko/bado/itertools.py`, on the stable surface) collect any (a)sync iterable through
`as_async`, into a list and an iterator. The item/value aliases live in
`riko/types/_values.py`; `Context` has no `verbose` field (verbosity is the `riko`
logger's level); `truncate_content` (`riko/coercion/_sequences.py`) shortens `bytes`
like `str`.

## 3. Pipe behavior

> **Partial.** Remaining lazy-Feed-chaining gaps →
> [execution-semantics.md](gameplans/execution-semantics.md).

### Pipeline iteration

`SyncPipe`/`AsyncPipe`/`SyncCollection`/`AsyncCollection` and `PipeState` were deleted
at v1-cutover step 4 (2026-10-02, `69b8bec6`). `Pipeline` is the one shipped execution
surface and is a reusable definition that stores no items: each run (`pipeline(items)`,
`items | pipeline`, `pipeline.open(items)`, or `iter(pipeline)` / `aiter(pipeline)` for
a self-starting pipeline) builds an execution plan and runs it inside a fresh one-shot
`SyncExecution` / `AsyncExecution` that closes the run's resources when the run ends.

```python
for item in pipeline(items):
    ...

async with pipeline.open(items) as stream:
    async for item in stream:
        ...
```

Both executions stream: sync iteration pulls lazily; async iteration streams items as
the plan yields them. The old `parallel`/`workers`/`threads`/`pool` arguments are
replaced by `Pipeline.with_execution(executor=, concurrency=, ordered=)` (since
2026-10-03; see the private execution runtime section below), which consumes the pool
mechanics in `riko/execution/_pools.py`. `with_execution(strict=, overrides=)` records
splitter strictness and per-run setting overrides (only `branch_buffer`, merged into the
current ones) on `ExecutionSettings`. Since R7.fan-in C2, every tee site a run builds
(explicit splitters, shared-port fan-out, and the `split` module's own tee, reached
through `ExecutionExtras.tee_limits`, delivered only to the built-in `split` (marked by
the private `takes_tee`), which also receives `tee_start_soon`, the async execution's
hosted tee read under a concurrency above 1) takes `ExecutionSettings.tee_limits`, a
`TeeLimits(buffer, strict)` (`riko/base/_tee.py`). A strict tee reads upstream before
reporting an overflow, and a strict run checks each splitter port's item count against
its input (`_wrap`/`_awrap`, like `zip(strict=True)`); a mismatch fails the splitter's
input tee with the error, so every port raises it at its next read. `Pipeline.map(func)`
replaces `SyncPipe(Transforms.UDF, func=…)` (a `Pipeline`'s `options` are JSON-native,
so `udf`'s callable `func` cannot ride on them). The `subscribe`/`publish` and `split`
conveniences have no replacement yet.

A consumed, closed, or failed stream (`riko/runtime/_run.py` `_PipelineStream`, a
`_RunState` of unstarted/open/reading/closed) behaves like an exhausted Python generator
(2026-10-26): another `for` yields nothing and `next(stream, default)` returns the
default. Mixing sync and async iteration raises `PipelineStateError`, and so does a read
or close while another read is in progress (2026-12-03). A run enters the
`_open_run`/`_aopen_run` context managers through an `ExitStack`/`AsyncExitStack`; they
close the seed when planning fails, an execution closes a seed it has not opened yet
when the run fails to start after planning, and a run closed before its first read
closes its seed too; on each of these paths a native coroutine seed closes unrun
(`closing_unopened_seed` in `riko/execution/_execution.py`). `open()` starts the run on
entering the block and passes the block's error to the stack, so a failed cleanup is
noted on that error. Pinned by `TestPipelineStream` in
`tests/public/test_pipeline_stream.py` and the close matrices in
`tests/internal/test_plan_closes.py` and `tests/internal/test_seed_closes.py`.

### Feed reuse

The asynchronous half of `Feed` (`AsyncItems`) behaves like ordinary async iterators.
Riko does **not** detect consumed async iterables, recreate them automatically, or raise
a custom consumed-state exception — the underlying `StopAsyncIteration` behavior is
authoritative. Synchronous `Items` retain their ordinary iterable semantics.

## 6. Async execution and backpressure

> **Partial.** Reorder-buffer indexing, `ordered=False` fix, cancellation/cleanup →
> [execution-semantics.md §6](gameplans/execution-semantics.md#6-async-execution-and-backpressure).

Async mapping uses **bounded worker concurrency**: it does not create one task per
source item, materialize the entire source, or permit unbounded result buffering.
Order-preserving streaming ships through `async_map_stream` (`ordered=True`, the
default; `riko/bado/_concurrent.py`). Async ordering currently uses batched windows
rather than a true indexed reorder buffer: `async_map_stream(ordered=True)` maps each
window on one pool-hosted worker (so any task may close it), while an ordered
`async_flat_map` reads each item in a task of its own, and a direct async pipe call
maps its items through the `gen_windows` generator (`riko/bado/_map.py`).
`async_flat_map_unordered` builds a `HostedStream`, which runs its pool in a task
started by the required `start_soon` it is given (in a run, the execution's driver
task; described under
`riko/execution/` below). The sync pool keeps order with a sliding `Executor.submit`
look-ahead window (`gen_ordered_map` behind `flat_map`, `riko/base/_iterutils.py`).
Since R7.fan-in C6 (2026-12-13) both flat maps stream the results of each item. An
ordered `async_flat_map` opens a window of up to `limit` items' streams and reads each
first result, then yields each stream in turn, pulling the rest as the consumer reads.
`async_flat_map_unordered`'s pool drains each item's stream, so results interleave
across items. A `budget` slot is held across one pull of one item's stream, never while
a result waits for the consumer.

`async_map` caps calls in flight at `limit` (default `DEF_CONCURRENCY_LIMIT`), takes
`math.inf` for no limit, and rejects `limit=0` like the streaming variants (which take a
fixed worker count of at least 1); it preserves legitimate `None` results. Eager
materialization is by design, with the streaming variants above as the bounded
alternative.

A mapped call or pool source read cancelled by something other than an enclosing scope
(say, it awaited a cancelled future) raises `CancelledCallError` rather than ending its
task group as if the stream had finished: `raising_cancelled_call`
(`riko/bado/_map.py`) guards the call and every pool source read. The in-task
`_gen_batches` read behind an ordered `async_flat_map` stays unguarded, since it still
reads in the consumer's task; the hosted sliding-window ordered map (R7.ordered-window)
owns the fix. `async_map_stream` opens its source through `_open_source`, which also
closes a source that is not its own iterator once the block exits. An unordered flat
map's worker closes each item stream it reads in its own task, shielded until the close
deadline, so the stream's own cleanup runs whole. An unlimited (`math.inf`)
unordered pool checkpoints after starting each call, so calls run while the feeder is
still reading.

## 7. Timeout

> **Partial.** `idle`/`item` modes + `on_timeout` policy →
> [execution-semantics.md §7](gameplans/execution-semantics.md#7-timeout).

Lifetime (`total`) timeout ships for both sync and async through `TimeoutIterator`
(`riko/modules/timeout.py`). The sync `TimeoutIterator` wraps the upstream read so a
blocked read cannot overrun the deadline; async `timeout=0` means "no timeout" (matching
sync). Full async `anext` cancellation remains partial.

## 8. Union

> **Partial.** The user-facing concurrent `merge` operator →
> [execution-semantics.md §8](gameplans/execution-semantics.md#8-union-and-merge).

`union` ships (`riko/modules/union.py`) as deterministic sequential concatenation
implemented with `itertools.chain`:

```text
primary
→ other 1
→ other 2
```

`Pipeline.union(*others)` (`PipelineDefinition.union`,
`riko/definitions/_pipeline_definition.py`) merges pipelines through
`Workflow.with_union` (`riko/definitions/_workflow_definition.py`): one new `union` node
reads each default output in turn, other nodes are renamed `<name>-<occurrence>` as `|`
does, and a `split` with its upstream nodes, present unchanged in both, is kept once so
the branches of one split read their source once. The merged pipeline keeps the
receiver's execution settings; an operand with other settings, inputs, or a test flag is
refused. Since union yields its inputs in turn, later split branches buffer up to
`RIKO_BRANCH_BUFFER` items and a longer stream raises `PipelineError`; an async run's
concurrent fan-in overlaps the branches' first reads but does not bound that lag.

The user-facing `merge` operator is not yet built (`async_merge` removed 2026-12-15: no
caller).

## 9. Exit codes

> **Partial.** The `RunStatus` enum + formal 4-code scheme are planned (no gameplan
> yet).

The CLI returns process exit codes (`riko/cli/manage.py`). The `RunStatus` enum and the
formal 4-code completed/failed/usage/partial scheme are not yet implemented.

## Logging

riko has one pygogo configuration: `Gogo("riko")` in `riko/base/_logging.py`, with both
its low and high handlers on stderr. Each module takes `get_logger(__name__)`, a
`riko.<module path>` child left at `NOTSET`, so every riko logger inherits the `riko`
parent's level. `set_log_level` is the one knob; the default WARNING is applied when
`riko.base._logging` is imported, so the console scripts need no setup.
`manage -v`/`-vv`/`-q` map to INFO/DEBUG/ERROR through `resolve_log_level` in
`riko/cli/_logging.py`, which also holds the `manage` uncaught-exception hook.

## 13. Filter semantics

> **Partial.** Drop-policy / disposition semantics →
> [execution-semantics.md §13](gameplans/execution-semantics.md#13-filter-semantics).

`filter` ships `permit` / `combine` / `stop` semantics (`riko/modules/filter.py`). Each
rule's `op` is validated once at prep; missing operands are then treated as `None` and
the comparison is skipped. Drop-policy and disposition semantics are absent.

## 14. Sort keys and feed dates

`sort` builds its key with `build_sort_key` (`riko/modules/_sortutils.py`): a
`(present, value)` pair whose `value` comes from `def_itemgetter`. An item lacking the
field is `present=False`, so it is never compared with real values and groups first
ascending / last descending for every rule `type`. A rule `default` substitutes for the
missing field before casting and counts as present, so the item sorts among the rest.
`SORT_FILLER` (`-inf`) remains only for a present value that cannot be cast under the
`float`/`decimal`/date types; `int`/`bool` uncastables take the cast default and `text`
keeps the raw string. `def_itemgetter` keeps its scalar contract because `group_by`
(`count`/`sum`/`regex`) stringifies its result.

A rule without a `type` sorts as `decimal` only when every present value (and the rule's
`default`) casts to a finite number; one text or non-finite value makes the whole rule
sort as text, so mixed values never interleave numeric and lexical order.

`datebuilder` emits a `DateDict` (`riko/types/_scalars.py`, a member of the `Item`
union) built by `datetime_to_datedict` (`riko/coercion/_dates.py`) straight from the
aware datetime, never through a `struct_time` (which loses unnamed offsets, DST folds,
and maps ambiguous abbreviations to the wrong zone). `timezone` is a slashed IANA name,
`"UTC"`, or `"UTC±HH:MM[:SS]"`; a slashless legacy zone (`EST`) falls back to its
offset. Only `utime` and `utc_offset` are read back (`datedict_to_datetime`), so the
part fields cannot move the moment. `is_datedict` accepts exactly the `DateDict` keys,
integer `utime`/`utc_offset`, and a valid `timezone` label; `cast_datetime` branches on
it, and an untyped `sort` rule keys a date dict by `utime`. `datebuilder`'s `OPTS` set
`"emit": False` because processors default `emit` to `is_mapping`, which would replace
the item with the dict.

Feed entries resolve dates through `resolve_date` (`riko/rss/feeds.py`): the first
usable value among the parser's `*_parsed` key and the raw string, parsed by
`resolve_aware_datetime` when it is a string. A key is read only when the entry carries
it (so `feedparser`'s deprecated `updated`→`published` fallback is never triggered), a
blank string is skipped, and a string riko cannot parse is skipped with a warning so the
next key is tried; the result is `None` only when no key yields a date. `feedparser`
leaves `published_parsed=None` for formats such as `May 11, 2012 10:01:00 EST`, which
`fastfeedparser` parses itself, so the two parsers now yield the same `struct_time`.
`updated` falls back to the published keys.

Feed parsing goes through `riko/parsing/documents.py::parse_feed`: with `fastfeedparser`
installed it reads a file source into memory first (it accepts only text or bytes);
otherwise `feedparser` receives the open file and reads it itself, so riko never reads
the feed twice. Its result is typed by the `ParsedFeed` protocol (`riko/types/_rss.py`)
with no cast: the local `typings/feedparser/` stub types `entries` (and its `items`
alias) as `ParserRSSEntry`, whose TypedDicts follow what both parsers emit (`link` and
every author/enclosure key optional; an enclosure carries feedparser's `href` with a
text `length` or fastfeedparser's `url` with an int). `parse_rss` (`riko/rss/feeds.py`)
closes the fetched file in a `finally` around `parse_feed`, so a parse error never leaks
it.

JSON in `any2dict` takes one of two branches with the same results. A binary stream (a
`Fetch` is read through its file; `is_binary_io_like` in `riko/io/_filelike.py` tells
bytes from text) streams through native `ijson` when it cannot seek, such as a sync HTTP
body (`async_url_open` buffers the body into a seekable `BytesIO`, so an async fetch
streams only by size), or when at least `STREAMING_THRESHOLD_BYTES` bytes remain
(`_get_ijson_source`, default 8 MiB); everything else is parsed in memory (by `jiter`
when the `perf` extra installs it, falling back to stdlib `json` for whatever `jiter`
rejects, so both give identical results; `_parse_json_document`) and read with
`DotDict.get(path, MISSING)` (`_get_json_value`, which treats a non-mapping document as
missing under a path). The streamed branch walks parse events in
`_gen_streamed_records`, matching each `path` key against `map_key` events by casefold
(as `DotDict` does), so a caller-written `.item` is a missing key as in memory. It then
rewinds through `riko/io/_sync.py::ReplayReader` (a seekable source seeks back; a
forward-only one spools only the bytes read before the match) and calls `ijson.items`
once on the file with the found key's spelling, appending `.item` for an array. This
keeps the native backend's speed. A missing path or a scalar logs a warning and yields
nothing in both branches; malformed JSON logs an error. Known differences: with keys
that differ only in case, the streamed branch takes the first and `DotDict` the last
([dotdict-parsing.md](gameplans/dotdict-parsing.md#known-instance-keys-that-differ-only-in-case-resolve-to-different-duplicates)).
A path running past a scalar is missing in both branches
([dotdict-parsing.md](gameplans/dotdict-parsing.md#known-instance-a-path-past-a-scalar-returns-the-scalar)).

Without `lxml` (the `perf` extra), `xml2etree` parses XML with the standard-library
parser and HTML with `html5lib`, and the module's
`etree`/`html`/`html5parser`/`XML_PARSER` names are `None`.

## 23. AnyIO runtime

> **Partial.** Protocol adapters + the `asyncioreactor` escape hatch →
> [twisted-protocol-servers.md](gameplans/twisted-protocol-servers.md).

AnyIO is the **sole** async runtime (`riko/bado/__init__.py`); backend selection is
purely "does `anyio` import?" (`backend = "empty" if run is None else "anyio"`). There
is **no Twisted** anywhere in the code and **no `RIKO_ASYNC_BACKEND` env var**.
`AsyncItems` is the async items type, while `Feed = Items | AsyncItems` is the
sync-or-async items union. Async iteration is pull-based (`__anext__` awaited by the
consumer).

Runtime and protocol layers are orthogonal: network protocol support is a read/write
adapter concern, not a core-runtime concern. That adapter design (asyncio-native
libraries; the Twisted `asyncioreactor` escape hatch for server roles) is roadmap, in
ROADMAP §23.

`async_chain` (`riko/bado/_aiterutils.py`) is riko's own, not anyio's `chain`: closing
it closes the iterable it is reading and its outer iterable (anyio's leaves the inner
one to the async-generator finalizer; `_docs/gameplans/upstream-fixes.md` anyio 1).
`async_chain.from_iterable` reads a lazy or async outer one element at a time.

## 24. Module discovery

Module discovery is the derived catalog. `list_modules()` / `list_module_metadata()`
(defined in `riko/modules/_metadata.py`, re-exported from the stable `riko` surface;
both take the same filters) discover built-in pipes via `pkgutil` and read
`ModuleMetadata` off the decorator-set wrapper attributes (`type`, `subtype`, `subtypes`
as a `frozenset`, `pollable`); subtype is derived (see `get_module_subtypes` in
`riko/modules/_derive.py`). The catalog is derived, not declared. Since P8
`list_module_metadata` lists the union of built-in and registry (runtime-registered +
entry-point) names, reading each through `get_module_metadata` once, so extension
modules are discoverable too and a registered override shadows its built-in. The
generated module names and ids read the built-ins alone (`gen_module_catalog`), so an
override never changes them. Unqualified names are reserved for built-ins; dotted
namespaces for extensions.

**Typed discovery.** `list_modules(*, type, subtype, category)` and
`describe_module(name) -> ModuleDefinition | None` (both in `riko/modules/_metadata.py`,
both on the stable `riko` surface) give filtered runtime truth.
**The three filter axes are all lowercase `Literal` strings, not enums** —
`ModuleType = Literal["operator","processor","splitter"]`, `ModuleSubtype`, and
`ModuleCategory = Literal["source","transform","sink"]` (the `ModuleMetadata.category`
value) — so `list_modules(category="sink")` → `["write"]`. These are a
**separate axis** from the discovery-tree identifier enums
(`Modules`/`Sources`/`Transforms`/`Sinks`, whose member `.value` is the module id, for
`Pipeline.from_module(...)`/`|` chaining): don't confuse them. In particular
`category="Sinks"` (the bucket class name) returns `[]` — the value is `"sink"`,
lowercase singular. (The codegen maps the three category strings to the plural bucket
**class** names via `_CANONICAL` =
`{"source": "Sources", "transform": "Transforms", "sink": "Sinks"}`.)
The `ModuleMetadata.category` property (`riko/types/modules.py`) buckets each module
by **data-flow capability only**. `SINK_NAMES` (`{"output","write"}`) is the
*criterion*, not the membership: a module is a `Sink` iff its name is in that set. The
one built-in match is the `write` module (`riko/modules/write.py`) — a pass-through
operator that serializes the stream to `conf['dest']` via a `Formats` converter and
yields items unchanged (`Modules.WRITE`/`Sinks.WRITE`). It is **not lazy** — serializing
needs the whole stream, so `parser`/`async_parser` do `items = list(stream)` and the
pass-through replays that list (contract §2/§3 streaming does not hold through a
`write`). `output` stays unmatched (compiler-local passthrough node, not a
`riko/modules/*.py` pipe). `write` is the in-pipeline counterpart of the one-shot
`Formats`/`export` surface (see §25); it is distinct from the private write-session
architecture (see § Write sessions), and is the module removed at the R5C clean-break
once `Pipeline.write()` / `WriteNode` lands. `riko.ext.codegen` generates the
byte-stable `riko/modules/_names.py`: the flat `Modules` namespace (every pipe, aliasing
bucket members so `Modules.FILTER is Transforms.FILTER`) +
`Sources`/`Transforms`/`Sinks` bucket enums (member `.value` = canonical id; collisions
raise). Regenerate with `manage codegen --names` (drift guard
`test_generated_names_match`). Re-exported from `riko`, **not** `riko.modules`. A
module's **provider** is its namespace, derived from the name (`ModuleMetadata.provider`
/ `get_module_provider` in `riko/types/modules.py`: the first dotted segment,
`BUILTIN_PROVIDER` = `"riko"` when unqualified). `NameEntry` (`riko/ext/codegen.py`)
derives `provider`/`class_name`/`member`/`alias` from its name and category: built-ins
group by category into the bucket classes; a provider's modules form one class per
provider whose members drop the prefix (`Example.LOOKUP`), and the flat `Modules` alias
keeps the full name (`Modules.EXAMPLE_LOOKUP = Example.LOOKUP`). Provider classes come
from the plugin's own codegen run, never riko's `_names.py`; `list_modules(provider=)`
filters by provider.

## Feed link discovery

`riko/rss/discovery.py` finds the feeds a page advertises in its `LINK` tags.
`RSSLinkParser` accepts a link whose `type` equals a link type or ends with `/` plus one
(so `xml` matches `application/xml` but not `…+xml` types such as OpenSearch
descriptions); its default types are `FEED_LINK_TYPES`, every `FeedType` member in
declaration order (RSS, Atom, RDF, JSON Feed, `text/xml`, `xml`). A given `link_type`
(a `FeedType`, any string, or several in order) replaces the default, and with
`auto_sort` the results follow its order. The loaders pass the page URL as the base, so
relative hrefs resolve against it. `feedautodiscovery` exposes this as its `link_type`
conf key.

## Module registry & pipe resolution

The runtime→compiler resolution coupling is inverted behind three **compiler-free**
layers sharing one overloaded `require(name, is_async)` contract
(`riko/types/_wrappers.py::Resolver`): `ModuleRegistry`
(`riko/runtime/_module_registry.py`, re-exported via `riko/ext/modules.py` and
`riko.ext`; built-ins lazy per name, runtime `register_module` (scoped by
`temporary_registrations`), entry points under `[project.entry-points."riko.modules"]`;
precedence runtime → entry-point → built-in; `get_module_metadata` consults the registry
before the built-in package, so a registered module's metadata shadows a built-in of the
same name as `list_modules` does), `WorkflowResolver`
(`riko/runtime/_workflow_resolver.py`) + injectable workflow stores
(`riko/runtime/_workflow_stores.py`): every store is a `WorkflowStore[T]` protocol
(`load(name) -> T | None`); `ModuleStore = WorkflowStore[ResolvedWorkflow]`
(`PackageStore`, `MappingStore`, `CompositeStore`) and `DirectoryStore` is a
`DocumentStore` (`WorkflowStore[Workflow]`) that parses the bytes of each workflow
document (`WorkflowDocument`), read from `<id>.json` exactly as written, with
`Workflow.parse(document, shape="v2")`, which `load_workflow` returns (a miss raises
`UnsupportedWorkflowError` naming the reason; `DirectoryStore.load` treats only
`FileNotFoundError`, or an id containing a path separator or equal to `.`/`..`, as a
miss). Stores take
only `pipe_<id>` names: every resolver entry point (`load`, `load_workflow`, `require`,
`require_interfaces`) normalizes only the `pipe:<id>` alias prefix to `pipe_<id>` and
passes the id on unchanged; `PackageStore` alone maps an id to a module name with
`pythonise` (a result that is not an identifier is a miss). Both
`is_compatible` checks use `is_pipe_id` (`riko/types/_pipedef.py`, prefixes
`PIPE_ID_PREFIXES` in `riko/base/_config.py`). A stored-workflow miss raises
`UnsupportedWorkflowError`, a built-in miss `UnsupportedModuleError`; both carry
`reason`. `ResolvedWorkflow` and `WorkflowModule` (`riko/types/_workflow.py`) are
`NewType`s so type checkers show their names. `WorkflowModule` is defined by shape
(source defining `pipe`/`async_pipe` over an item, a stream, or nothing, plus
`context`), so hand-written `pyworkflows` modules qualify, but only `compile_workflow`
wraps the type. The pipes `build_workflow_pipes` returns only run (a `mode=` keyword
raises `RemovedOptionError`, a `TypeError` naming the stored workflow's `pipe_<id>`);
`@workflow` stamps them with the workflow's input schemas and dependency names
(`Workflow.dependencies`: node and loop-embed module names), which `describe_module`
reads through `ModuleDefinition.input_schemas`/`.dependencies`; the hand-written probes
declare the same through `@workflow(input_schemas=, dependencies=)`. An undecorated pipe
a package store supplies is tagged `"transformer"` on lookup, `@workflow`'s default.
Producers wrap (`compile_workflow`, `PackageStore.load`, `MappingStore`, the
document-module builder) while inputs stay wide (`MappingStore` takes plain
`types.ModuleType`s). `PackageStore` accepts a package or its import path and imports it
at construction (`ModuleNotFoundError` for a bad path, `ValueError` for a plain module);
its lookups use `import_or_else(..., strict=True)`, so only the `pipe_<id>` module
itself may be missing (`import_or_else` also re-raises a `ModuleNotFoundError` that
names no module). Core ships no locations; a
`register(*, module_store, document_store, replace=False)` / `reset()` lifecycle mirrors
the registry idiom — the process-global is shared by reference, so in-place mutation
reaches the façade and test imports at once), and the `ResolverDispatcher` façade
(`riko/runtime/_resolver.py`) doing one symmetric dispatch. Stored-workflow lookup
resolves through the façade (`dispatcher.require`); the v1 compiler's `resolve_module`
delegate was deleted with it at cutover step 5 (2026-10-03). Workflow modules expose a
stable `pipe`/`async_pipe` entry, so a stored workflow resolves exactly like a built-in.
`WorkflowResolver.load` walks a stored workflow's node names, loop embeds, and declared
`dependencies` before returning it and raises `InvalidPipelineError` (naming the cycle
and pointing to `loop`) when one reaches itself; acyclic names are memoized until
`register`/`reset`. The check is static, so self-recursion that would end on its own is
refused too (user ruling 2026-10-29). External packages add modules with
**no core edit** (`examples/riko-example-ext/`). The module registry and a private
target registry (`riko/runtime/_target_registry.py`, built-in `FileTarget`, entry points
under `riko.targets`) share a generic `Registry[T]` base (`riko/runtime/_registry.py`) —
one three-tier runtime → entry-point → built-in lifetime, each keyed by a per-domain
`_key` hook (module `name`, target `backend`). `ModuleDefinition`
(`riko/definitions/_module_definition.py`) is a keyword-only frozen attrs class holding
plain data: `declared_name` holds the name as given (constructor keyword `name=`),
`name` is the derived registry key (declared name, else a non-generic pipe `__name__`),
and `sync_pipe`/`async_pipe`/`description` are stored as passed.
`ModuleDefinition.from_module(module, *, name="", description=None)` reads a module's
`pipe`/`async_pipe`, the last part of its `__name__` (the declared name unless `name` is
given), and its docstring summary once, so the record never references the module and
mutating it afterwards never changes a definition; the registry builds a bare
entry-point module with `from_module(obj, name=ep.name)`. An entry-point definition with
no declared name takes the entry-point key; a declared one must match it. A runtime
`register` of a built-in or entry-point name raises unless `replace=True`. Entry-point
discovery is cached per `reset()` (`_scanned` → `_entry_points`/`_collisions` cached
properties); two distinct entry points declaring one name in a group raise `ValueError`
naming both distributions when that name is resolved (`Registry._load_entry_point`),
while an identical entry point listed twice (an editable install) dedupes and other
names stay resolvable. A registered `WorkflowDocument` directory resolves by name:
`WorkflowResolver` (given the dispatcher via `register_dispatcher` in `_resolver.py`)
builds the document's `pipe`/`async_pipe` with `build_workflow_pipes`, after the module
store. `WorkflowResolver.load` then refuses a stored workflow that reaches itself:
starting from the loaded module, it walks the `pipe_<id>` names in each reachable module
pipe's declared `dependencies` into a local graph (re-derived per load; only built
document modules are cached, a cached one answers its own dependencies, and a cache hit
is served without rechecking it) and raises `InvalidPipelineError` naming the cycle from
`get_cycle` (`riko/base/_graph.py`, `nx.find_cycle`). The target registry stores target
classes keyed by `backend` and resolves a `Backends` to its target class. The target
vocabulary (base `Target` + `SupportsRead`/`SupportsWrite`/`SupportsActions`,
`WriteCapabilities`, `FileTarget`, `TargetRegistry`, `register_target`) is on the
extension surface (`riko.ext`); the `Backends` enum is on the stable `riko` surface
alongside `Formats`. Workflow-store registration is on `riko.ext` too:
`register_workflow_store(*, package, directory, replace=False)` (`package` is a package
or its import path; primitives only — the store classes and `WorkflowResolver` stay
private per `PRIVATE_RESOLUTION`), with `temporary_registrations` (one scope that
restores the module, target, and workflow-store registrations on exit; it replaced the
three `reset_*` functions and, like `warnings.catch_warnings`, is not thread-safe) in
each group, all on `riko.ext` (grouped in `riko/ext/modules.py`, `riko/ext/targets.py`,
and `riko/ext/workflows.py`). P9A discoverability (generated `Modules` tree,
`list_modules`/`describe_module`) shipped — see §24 above.

**Pipe authoring:** the `processor`/`operator`/`splitter` decorators infer `is_async`
(`riko/modules/_decorators.py::_resolve_is_async`) — from an `async def` or the
conventional `async_pipe` name — so authors rarely pass it. Explicit `is_async=True` is
needed only where the name signal can't reach the type checker: a sync async-interface
callable not named `async_pipe` (e.g. a lambda), or a sync `def async_pipe` handed to a
typed API such as `ModuleDefinition(async_pipe=…)`. A function named `pipe` that
resolves async raises `TypeError`. The typed `__call__` overloads track the `async def`
case (`@operator()` on a coroutine is statically async). Tests:
`tests/internal/test_modules.py`. The bare form (`@processor` with no parentheses) is
handled by `Module.__new__`: a lone callable argument returns `cls()(fn)`, so it wraps
exactly as the option-free called form; a callable plus options raises `TypeError`; a
no-argument `cls.__new__(cls)` (pickle/copy) still returns an instance. Per-subclass
`__new__` overloads type the bare form as the wrapper and the called form as the
decorator instance.

**Fluent surface:** value-taking chaining — `pipeline | "name"`,
`pipeline | other_pipeline` (associative composition), `items | Pipeline(...)`, and
`.pipe()` — plus the `ModuleName` `StrEnum` base (`riko/types/_enums.py`) and
`normalize_module_name` (`riko/definitions/_module_definition.py`); a name may be a
`str` or `ModuleName` member anywhere, normalized to its canonical string at the
boundary; the `Resolver`/`Dispatcher` protocols (`riko/types/_wrappers.py`) and their
implementations take `ModuleNameLike`, so registry errors carry the plain string. The
generated `Modules` tree (P9A) shipped — `pipeline | Transforms.FILTER`
resolves identically to `pipeline.filter()`; see §24.

## Workflow graph index

`Workflow.index` interprets a `Workflow`'s edges into one immutable `WorkflowIndex`
(`riko/types/_workflow.py`). Edge-level `edges`/`incoming`/`outgoing` keep full port
identity in the v2 grammar (`out`; `in`/`in:N`/named value ports); node-level
`order`/`upstream`/`downstream`/`roots`/`leaves`/`outputs`/`required` carry scheduling
facts (`leaves` is derived from `downstream`; `outputs` are the workflow's named
outputs; `required` maps each output to its node plus everything upstream, in `order`;
`cyclic` names the nodes a cycle passes through). The index derives and freezes itself:
`WorkflowIndex` takes only node ids, `WorkflowEdge`s (`Workflow.graph_edges`), and the
named-output `Endpoint`s (converted with `tuple`/`FrozenDict`, the `Workflow` converter
pattern); every other attribute is a `functools.cached_property` derived on first use,
so even a hand-built index is internally consistent. `OutputRef` is gone — outputs are
plain `Endpoint`s. `order` comes from `topological_sort` (`riko/base/_graph.py`):
one-node groups in `graphlib` order for an acyclic graph, strongly connected components
for a cyclic one; `cyclic` is `cyclic_nodes` over those groups (every multi-node or
self-looping component), and `leaves` uses the same `leaves` helper as
`normalize_workflow`'s lone-leaf default output (both build the graph with
`edges_to_graph`, keeping edge-less nodes; normalization counts stream edges only). It
is the one topology interpretation: `Workflow.validate()` rejects a non-empty `cyclic`,
and `ExecutionPlan.from_workflow` (`riko/execution/_prepared.py`) and the sync/async
executions read the same index instead of rescanning edges. Structure pinned by
`tests/public/test_workflow.py::TestWorkflow::test_workflow_index_orders_and_indexes`.

> The index's v1 indexer (`parse_pipe_def`/`_index_pipe_def`, with `_OUTPUT` as a node,
> verbatim legacy ports, and dropped orphans) was deleted at cutover step 5
> (2026-10-03); those deltas are resolved at the Workflow v2 boundary
> (`parse_pipedef` → `normalize_workflow` → `validate`), not in the index. Execution
> concepts never move onto it. See
> [extensibility §3.11](gameplans/extensibility.md#311-reuse-of-the-shipped-graph-index).

## Canonical value encoder

The single deterministic value-freezing/encoding system that durable checkpoint
identity, per-item generation, idempotency, and semantic fingerprints share — no
consumer invents its own hashing. Lives in `riko/base/_canonical.py` (PRIVATE);
it superseded the `_to_hashable()` machinery.

`canonicalize(obj)` canonicalizes a value into a JSON-safe tagged `CanonicalValue`,
distinguishing types Python conflates (`bool` before `int`; `int`/`float`/`Decimal`;
`list` vs `tuple`; `set` vs `frozenset`; `datetime` before `date`; enums before their
scalar bases) and handling `bytes`, `PurePath` (flavor-preserving), `UUID`, mappings,
sets, and both dataclasses and attrs classes (a shared representation-independent
`record` tag keyed by type id, so swapping a type between `@dataclass` and
`attrs @define` leaves its digest unchanged). Mappings and sets are order-independent
and sort by canonical encoded key (heterogeneous keys included); naive datetimes take a
UTC fallback and aware ones normalize to UTC via the existing `resolve_aware_datetime`;
`struct_time` stays distinct from `datetime`; `-0.0` canonicalizes with `+0.0` (and any
Decimal zero with `Decimal(0)`), and
infinities/NaN carry stable tags. Cyclic structures raise `CyclicIdentityError`;
unsupported values raise `IdentityEncodingError` (both under the new `IdentityError`
branch of the `RikoError` tree). `canonical_key(value)` never raises: it returns the
canonical bytes; a value holding a lone surrogate keys on the same canonical text
encoded with `surrogatepass` (never valid UTF-8, so it cannot equal real canonical
bytes), and only an unsupported or cyclic value keys on its `id()`. Aware datetimes past
UTC's year range encode with an expanded ISO year (`0000`, `10000`).
Definition fields that hold user values (node `conf`/`embed`/`kwargs`/`params`/`policy`,
`Workflow.input_schemas`) compare through it with attrs `eq=canonical_key`, so `1` and
`True` stay unequal (2026-12-03).

`canonical_json(canonicalize(obj))` (via `canonical_bytes`) emits fixed UTF-8 JSON v1
with no insignificant whitespace, and `digest(obj, domain)` returns a 32-character
lowercase BLAKE2b-128 hex string, domain/version-separated by the fixed `IdentityDomain`
(`fingerprint`/`generation`/`idempotency`/`state-key`) and `IDENTITY_FORMAT_VERSION`
folded into the hashed bytes but not the returned text. `repr_cache` now keys
process-local memoization on `canonical_bytes` (an all-scalar call keys on a type-tagged
native tuple instead, since a canonical key costs ~6 µs to build, more than the work
most cached calls do), bypassing values that cannot be encoded, so the reversible
`_from_hashable` reconstruction machinery was removed. `_parse_date_cached`
(`riko/coercion/_dates.py`) is bounded by `settings.parsed_date_cache_size`
(`RIKO_PARSED_DATE_CACHE_SIZE`): it is fed one entry per distinct item date, so an
unbounded cache grew with the stream. A failed parse is cached as its error, and each
hit raises a fresh copy, so tracebacks and notes never accumulate on the cached object.
A `Workflow` compiles each input schema once per instance (its `_compiled_input_schemas`
view, a `CompiledInputSchemas` record, public via `riko.ext`) and runs its validation
once per instance (the cached `is_valid`), so a plan's build, input resolution, and
`with_inputs` revalidation compile each schema once. `NonNullHashable`/`Hashable`
(`riko/types/_scalars.py`) are the aligned static contracts.
`Context(identity_encoder=...)` backend selection is deferred (R3-adjacent); the stdlib
encoder is the reference. Tests: `tests/internal/test_values.py` (golden canonical
bytes + golden digests + rule matrix) plus module doctests.

## `Workflow` v2 model

The structural v2 vocabulary (no execution runtime yet — R4B executes it). Pure
contracts live in `riko/types/_workflow.py` (`Endpoint`, the frozen `PortEdge` base with
its `(node, port)` `port` property, the `NodeFamily`/`EdgeFamily`/`PortDirection`
discriminant literals, `InputRef`, the `parse_port` grammar helper, and the `Raw*`
TypedDicts); the immutable model lives in `riko/definitions/` — the closed node union
`ModuleNode`/`ReadNode`/`WriteNode`/`CacheNode`/`ActionNode`/`SubscribeNode` and the
edge families `StreamEdge`/`PublishEdge` in `_nodes.py`, the `Workflow` envelope in
`_workflow_definition.py`, and the generic `PipelineDefinition[T_co]` in
`_pipeline_definition.py`, which owns every pipeline field and composition method
(settings/context/write derive `Self`; chaining by module name returns
`PipelineDefinition[Item]`, `map[R]` and `|` with a pipeline retype to the last node's
item type). The runnable STABLE `Pipeline` is its subclass in
`riko/runtime/_pipeline.py`, adding the run entry points and re-typing the chaining
methods to return `Pipeline[...]`, so no definition imports upward (the architecture
lint fails function-local upward imports too).

The node/edge model, `Endpoint`, and `Workflow` are all `attrs @define(frozen, slots)`
classes. The six node families share a public **`RikoNode`** base
(`id`/`name`/`resources`/`label` + a `family` `ClassVar` discriminant) and
**self-normalize through `field(converter=…)`**: each field resolves its enum
(`Backends`/`Formats`/`WriteMode` via `require_enum`), normalizes resource bindings, or
freezes its `conf`/`policy`/`params` mapping — so constructing a node *is*
canonicalizing it, and no separate builder is required.
`ReadNode`/`WriteNode`/`ActionNode` carry declarative
`backend`/`fmt`/`mode`/`keys`/`dest`/`params` intent only (no live resource or write
session). `Workflow`'s converters take `nodes` as an iterable of `RikoNode`s and key
them by id (rejecting a mapping or a repeated id, so a node can never sit under the
wrong key), require and freeze the `outputs`/`input_schemas` mappings (`FrozenDict`,
`json_freeze` for `input_schemas`, whose input names must be strings; schema validity is
checked lazily by `validate_input_schemas`, parse, and plan), and normalize
`edges`/`resources`; it also owns its own structural checks (see R4A.3). Omitted
`Workflow` fields take module-level `_EMPTY_*` defaults; an explicit `None` raises for
every field (attrs applies the default before the converter, so a `None` reaching a
converter was passed explicitly; `nodes_converter` passes its own `_EMPTY_NODES` default
through by identity, and `resources` checks `require_strlike` before `normalize_strs`).
Converter helpers advertise their input type statically:
`narrow_from_require`/`narrow_def_from_require` take a keyword-only `accepted` type
form, and a bound class (`InstanceRequire[T, R]`, `cls: type[R]`) infers the result for
`require_instance`; `def_from_require`'s overloads carry the
`TypeRequire`/`InstanceRequire` narrowing while its body calls
`require(*args, value, ...)` (protocols that differ only in `__call__` cannot be told
apart at runtime). `isinstance_strict` returns `TypeIs[P]`; a built-in method descriptor
is bound before its signature is compared (Python 3.13+ gives a generator's
`close`/`aclose` a `(self, /)` signature; 3.12 gives none), and a callable method whose
signature `inspect` cannot read counts as compatible, so the closable guards in
`riko/types/_io.py` accept generators. A value whose type and instance `__dict__` lack a
protocol member is refused before the runtime protocol check, as `getattr_static` would.
When a value's protocol methods come from its type alone (`is_type_bound`: no instance
`__dict__`, no `__getattr__`, none of the names a slot), the verdict and the type-level
half of that test are cached per type, so a per-item `maybe_closing` check costs about 2
µs. A `Resource` riko closes still refuses a generator object given without `cleanup`,
with an error pointing to `Resource.from_lifecycle`. `require_from_form(form)` builds a
guard for any type form: it flattens aliases, unions, and `Annotated` with
`gen_union_members` (`riko/base/_typing.py`, shared with return-kind inference), sends a
lone class to `require_instance` and a lone TypedDict to `require_from_typed_dict`,
accepts a union member by `isinstance` (any mapping matches a TypedDict member, keys
unchecked), accepts a `Literal` arm's values by type and equality (so `True` never
passes for `1`; a pure `Literal` raises `require_enum`-style "Expected one of"), and
raises `TypeError` for any other form when the guard is built. `CallOptions.count` and
`fromdict`'s `Literal` fields both validate through it. `require_from_typed_dict` and
`require_from_attrs` both reduce to `require_from_keys(required, allowed)`; in both,
`exclude=` forbids a key. Only `require_from_attrs` takes `not_required=` (it returns a
plain `dict[str, object]`); a key a TypedDict guard may see omitted is `NotRequired` in
the TypedDict itself, so the returned TypedDict promises exactly the keys the guard
checked. The conf contracts' guards (`require_module_conf`, `require_conf`) live beside
them in `riko/types/modules.py`, off `__all__`. Mapping fields use one converter
callable, never a converter list: pyright types the generated `__init__` parameter from
a single converter's argument but falls back to the field annotation for a list. The
helpers live in `riko/types/_frozendict.py`: `mapping_converter` (required — `None` or a
non-mapping raises, `error=` selectable) and `optional_mapping_converter` (`None` →
empty) wrap a freezer, `json_freeze` for JSON fields or `instances_freezer(cls, what)`
for `nodes`/`outputs`, `ExecutionPlan.modules`/`embeds`, and `Context.resources`
(`error=TypeError`). Their optional positional `accepted` type form only sets the static
input type (e.g. `ConfInput` keeps the conf vocabulary visible while the stored
`FrozenConf` is `FrozenDict[str, FrozenJSON]`); the runtime check is the freezer's.
`ModuleNode.options` is the exception: it stores the typed `CallOptions` record (below).
`RikoNode.resources` takes `ResourcesLike` through the single `binding_converter`, which
runs `require_binding` (beside it in `riko/definitions/_nodes.py`): it returns the
normalized `FrozenDict` alias→Context-name binding and rejects non-string/empty names
and repeated aliases. `Workflow.edges` requires `PortEdge` instances,
`Endpoint`/`PortEdge`/`RikoNode.id` validate their fields,
`PipelineDefinition.context`/`settings` raise `TypeError` on a wrong type, and
`ExecutionPlan` takes only what the `Workflow` cannot supply — `modules` (one
`ResolvedModule` per node id) and `embeds` (one per loop embed) — derives `index` at
init and `nodes` (the `PreparedNode` views) as a `cached_property`;
`ExecutionPlan.validate()`, run from `__attrs_post_init__`, raises
`InvalidPipelineError` at construction for a non-module node or when either key set does
not match the workflow. `ModuleNode.embed` still uses a converter list until R9 settles
its value type. `ExecutionPlan.inputs` is set only by `plan.with_inputs(values)`, which
substitutes each `{"input": name}` reference in the module and embed confs (reusing each
resolved module whose conf refers to no input) and records the values it used; a run
whose resolved inputs are `None` keeps the plan as built; the execution resolves and
validates those values from its `Context` first, and a plan already built from values
keeps them over the `Context`'s. Field introspection uses
`riko.base._recordutils.field_names` (attrs-or-dataclass field names *including*
`ClassVar` discriminants like `family`, which `attrs.fields`/`dataclasses.fields` both
drop), never `dataclasses.*`; derive variants with `attrs.evolve`. `PipelineDefinition`
(and so `Pipeline`) is an `attrs @define(frozen, slots)` class like the rest of the
model — generic `PipelineDefinition[T_co]` via a defaulted covariant `TypeVar`
(type-parameter defaults need Python 3.13; the floor is 3.12), with its `workflow` field
normalizing `None`/omitted to the empty `Workflow` through the shared
`_optional_workflow` converter, so `Pipeline()` is a valid empty pipeline to compose
onto. The node/edge/`Workflow`/`Endpoint` model is EXTENSION (`riko.ext`). Tests:
`tests/public/test_workflow.py` plus module doctests. Forward order and the clean-break
deletion ledger: [implementation-sequence.md](gameplans/implementation-sequence.md) R4A.

`Workflow` loads and saves itself: `Workflow.parse(document, *, shape=None)` reads a
`WorkflowDocument`, a `PipeDag`, or a `PipeDef` (bytes, text, or a mapping; the shape is
detected unless `shape` pins a `DocumentShape`) and validates the result,
`Workflow.load(path)` reads a file and parses it the same way, and `flow.serialize()`
emits the byte-stable `WorkflowDocument`, so `Workflow.parse(flow.serialize()) == flow`.
`Workflow` and `Pipeline` print a compact repr
(`Workflow(fetch-1 -> sort-1; outputs: default)` for a chain,
`Workflow(nodes: 3, edges: 2; outputs: default)` otherwise, `Workflow(empty)`;
`Pipeline(...)` appends `seed`/`context` when present).

## Workflow v2 normalization — `normalize_workflow`

The single authoring-sugar normalization boundary: `RawWorkflow` in, one `Workflow` out,
so no other subsystem reinterprets shorthand. Lives in `riko/definitions/_normalize.py`
(the data-returning helpers that `Workflow.from_raw` builds the `Workflow` from; the
clean-break placement note superseded the original `riko/workflow/normalize.py` sketch).
The `normalize_workflow` delegate and its `riko.ext.normalize_workflow` export were
removed before release; `Workflow.from_raw` is the entry point.

It is the **structural, contract-free** pass — no `ModuleRegistry`/`TargetRegistry`
lookup. It assigns node ids, dispatches each `RawNode` to its node family, maps legacy
ports to the canonical grammar, rejects the `src`/`tgt` and `from`/`to` edge shorthands,
materializes a `default` output from a lone leaf, and normalizes each input's shorthand
schema to JSON Schema; malformed structure raises `InvalidPipelineError`. Dispatch is
**model-driven**: `_NODE_BUILDERS: Mapping[str, type[RikoNode]]` maps each family to its
node class, `_build_node` splats the authoring fields into that constructor
(`builder(**fields)`), and `require_from_attrs(builder)` validates the keys against the
class's `field_names` — so the attrs node class is the single source of truth for
accepted fields, and the per-field enum/resource/mapping coercion is the node's own
`field(converter=…)` (see R4A.1), not a normalize-local builder. It reuses
`require_binding`, `normalize_strs`, `listize`, and the `is_mapping`/`is_listlike`
guards; legacy ports map through an open-ended `_normalize_port` (`_OTHER<n>`→`in:n`,
`_OUTPUT<n>`→`out:n-1`). Unknown top-level, node, edge, and endpoint fields are already
rejected; the remaining contract-dependent sugar (format inference from a locator,
registered conf/params/target-config validation) are deferred. The authoring grammar is
owned by
[extensibility §3](gameplans/extensibility.md#3-canonical-workflow-v2-specification).

The input is typed `WorkflowLike` (`riko.types`) — the `*Like` union of the precise
`RawWorkflow` `TypedDict` (with `RawNode`/`RawEdge`/`RawEndpoint`) and a loose
`Mapping[str, object]`, so a literal gets editor key-completion while any dict still
passes. The `Raw*` TypedDicts are the one hand-written parallel to the canonical
dataclasses; a drift guard (`tests/internal/test_definitions.py`) derives the expected
key set from each node/edge/ endpoint's `fields()` and fails if authoring omits a field
(modulo the `family` key and the `format` alias), so a new node field cannot silently
drop out of the authoring surface. Tests: `tests/public/test_workflow.py` plus module
doctests.

## Workflow v2 validation — `Workflow.validate()`

Strict structural validation is a **method on the model**, not a standalone function:
`Workflow` owns `validate()` (raises `InvalidPipelineError` on the first violation) and
an `is_valid` cached property (the boolean verdict, so the checks run once; `validate()`
reruns them only to raise for an invalid workflow), backed by the
`ports()`/`endpoints`/`referenced_resources` helpers on the same class. The earlier
standalone `riko/runtime/_validate.py` / `riko.ext.validate_workflow` was removed in the
refactor that moved validation onto the model — there is no separate validation module
or export. It answers "is this a valid graph?", not "can this run here?" — a
structurally valid node whose runtime capability has not landed still passes
(extensibility §3.10).

Checks, all determinable from the `Workflow` alone: unsupported workflow version; empty
node set; node-id disagreeing with its map key; edge and output endpoints referencing a
missing node; more than one `StreamEdge` into one target port; publish/subscribe
edge-family coherence (a `PublishEdge` targets a `SubscribeNode`, a `StreamEdge` does
not); port direction matching the endpoint's role (an edge source and a named output are
`out` ports, an edge target is an `in` port; a port that fails the grammar is reported
as `InvalidPipelineError` rather than `ValueError`); edges forming no cycle (the graph
index's `cyclic` names the nodes on each cycle, so a cyclic document fails here with
those nodes listed); node resource references resolving to declared top-level
`resources`; and a non-empty graph exposing at least one output (closing
`normalize_workflow`'s deferred ambiguous-leaf case). The contract-aware extensibility
§3.9 rules — undeclared ports, fan-in arity, registered module/action/target schema
validation — are **deferred** because the module and target contracts declare no ports
or configuration schemas yet; they land with that metadata. Tests:
`tests/public/test_workflow.py` (builds `Workflow` graphs directly and asserts
`flow.validate()`/`is_valid`) plus module doctests.

## Workflow v2 serialization — `Workflow.serialize` / `Workflow.parse`

Deterministic byte-stable canonical serialization of a `Workflow` and its round-tripping
parser. Lives in `riko/definitions/_serialize.py`
(`serialize_workflow`/`parse_document`); the STABLE entry points are the
`Workflow.serialize`/`Workflow.parse` methods in
`riko/definitions/_workflow_definition.py` (no separate `riko.ext` function forms).

`flow.serialize(*, indent=4)` is a thin
`json.dumps(workflow, cls=WorkflowEncoder, sort_keys=True, indent=indent, ensure_ascii=False)`
(plus a trailing newline; `indent=None` gives the compact `separators=(",", ":")` form)
— with `sort_keys` ordering map keys at every level, the same `Workflow` always yields
identical bytes for golden-fixture comparison; edge order follows the `Workflow` while
the semantic wiring lives in the endpoints, not the array order. `WorkflowEncoder` (a
`json.JSONEncoder`) renders **every** structural and value type: it emits the `Workflow`
envelope and each `RikoNode`/`PortEdge` via **reflection** — `serialize_attrs`
(`riko/base/_recordutils.py`) uses `attrs.asdict(recurse=False)` for the attrs
`Workflow`, nodes, and edges, dropping empties (`_has_value`) while keeping required
keys — and it coerces the remaining structural leaf, `Mapping`/`FrozenDict`→dict (`json`
already writes tuples as arrays and `StrEnum` members as strings). Because node
serialization is field-reflection rather than a per-family branch, a new node field
(e.g. `WriteNode.dest`) serializes automatically with no serializer edit. A node's or
edge's kind serializes as `family`; `RawNode`/`RawEdge` have no `type` key, and a node
that gives one is rejected with a hint naming `name` (the module) and `family` (the
kind). Canonical `conf`/`options`/`policy`/`params`/`embed`/`input_schemas` values are
JSON-native by construction: their field converters freeze them through `json_freeze`
(`riko/types/_frozendict.py`), which rejects `Decimal`, `date`, `set`, `bytes`,
non-finite floats, non-string keys, and any other object, turns lists into tuples, and
builds every mapping as a `FrozenJSONDict`, a `FrozenDict` marker subclass it passes
through untouched (a plain `FrozenDict` is re-walked so permissively frozen values are
still checked); the marker compares, hashes, and canonically encodes like an equal
`FrozenDict`, and only its constructor or the freezer's private `_from_frozen` (a static
check, no runtime one) makes one. The permissive `freeze` (definitions' `inputs`,
factory arguments, plans) freezes only built-in containers and keeps a `FrozenDict`,
named tuple, or any other object as is; `thaw` reverses it. `FrozenDict` is the one
frozen-mapping type for definitions, workflows, plans, and `Context`/`Resource`; as a
frozen slotted attrs class it pickles natively, so process-pool workers receive conf
with no `copyreg` hook. Because it is also an attrs class, structural dispatch tests
`Mapping` before `attrs.has`. The encoder therefore needs no Python-only value branches
and `serialize` uses `allow_nan=False`. `Workflow.parse(data)` reconstructs (and
validates) the `Workflow` by reusing the shared normalization on the loaded JSON (a
`WorkflowDocument` is itself a valid `RawWorkflow`), so
`Workflow.parse(flow.serialize()) == flow` holds by value equality and serialization is
idempotent. A migrated pipe definition (`PipeDef`) serializes with no v1-only structure:
no `_INPUT`/`_OUTPUT`/`wires`/`src`/`tgt` tokens and no `type:"output"` node — the
terminal `_OUTPUT` pseudo-node lives only in top-level `outputs`. Tests:
`tests/public/test_workflow.py` (golden bytes, per-topology round-trip/idempotency,
order-independence, JSON-native nested round-trip by equality, non-JSON-native value
rejection, migrate-emits-no-v1) plus module doctests.

The **CLI v1→v2 cutover** was deferred out of this slice to R4B and has since shipped
there (cutover step 3; see [v1-cutover.md](gameplans/v1-cutover.md)). Every console
script was kept and re-pointed at canonical v2 rather than deleted.
`riko/cli/_document.py` is the shared document front door (`read_document`,
`require_workflow`); `build-workflow` is the one lenient reader (through
`Workflow.parse`), taking a serialized `PipeDag`, a serialized `PipeDef`, or a
`WorkflowDocument` and always emitting a validated `WorkflowDocument` (detection picks
the reader; a `--format` pin is read as given, never re-detected, and a non-list
`wires`/`modules` falls through to the `PipeDag` reader's `InvalidPipelineError`);
`compile-workflow` and `run-pipe` go through `require_workflow` and refuse anything
older. `run-pipe -p <file>.py` calls a `workflow`-stamped `pipe` (`is_subpipe`) with
`Context(test=test)` and any other `pipe` with `test=test` (`build_pipe_kwargs` in
`riko/cli/runpipe.py`), so `-t` reaches `compile-workflow` output while an undecorated
hand-written module still prompts. `run-pipe <id>` searches `./examples` and then the
checkout's `ROOT_DIR / "examples"` (`get_example_dirs` in `riko/cli/runpipe.py`; listed
once when they are the same directory), trying `<id>.py` then `workflows/<id>.json` in
each, so example ids resolve from any directory in a checkout or editable install (the
wheel ships no `examples`). `riko/runtime/_compile.py` is the v2 generator behind STABLE
`compile_workflow`, and `Workflow.parse` replaces `build_pipe_def` as the bare-bones DAG
entry point (its interim STABLE alias `parse_dag` was removed 2026-10-12 as a clean
break). A `PipeDag` module names its module in `name` or the older `type`
(`_migrate_dag_module` in `riko/definitions/_migrate.py` rejects a missing or
disagreeing pair). `Workflow.parse` of a `PipeDef` remains the one-shot offline
conversion path, now reachable from the command line through `build-workflow`. The v1
`PipeDef`/`wires` compiler itself (`compile_pipe_def`, `parse_pipe_def`,
`build_pipeline`, `pypipe*.txt`, `_compile_repr.py`, `riko/types/_pipeline.py`,
`tests/internal/test_compile.py`) was deleted at cutover step 5 (2026-10-03); STABLE
`COMPILE` is now `compile_workflow` alone, and `extract_dependencies` (released name)
has no replacement beyond reading `Workflow` node names.

## Workflow v1→v2 migration — `parse_pipedef`

A one-shot offline conversion of a `PipeDef` (`modules` plus `src`/`tgt` `wires`) into
`Workflow`. Lives in `riko/definitions/_migrate.py` (`parse_pipedef`, which returns a
`RawWorkflow`; the clean-break placement note superseded the original
`riko/workflow/migrate.py` sketch); `Workflow.parse` reaches it for a `PipeDef` (the
`migrate_v1_to_v2` delegate and its `riko.ext` export were removed before release). It
is **not** a live loader — v1 is not a maintained
runtime ingress, so it `logger.warning`s that a `PipeDef` was migrated, then emits v2
only.

It reuses `Workflow.from_raw` for the shared structural pass (port grammar, node
families, id handling, lone-leaf outputs) so only the v1-specific translation lives
here: each module's `type` becomes the node `name`; a v1 `write` module becomes a
`WriteNode` (`backend=file`, `fmt` from `conf.fmt`, mode defaulting to `replace`) rather
than executing the legacy Python module; `src`/`tgt` wire endpoints become canonical
`source`/`target` with `_INPUT`/`_OUTPUT`/`_OTHER<n>` ports mapped (an absent or null
port id takes the default port; `_OTHER1` aliases `_OTHER` as `in:1`); and the terminal
`_OUTPUT` pseudo-node plus its wire are consumed into top-level `outputs.default` and
dropped from the graph (no `type:"output"` node survives). A v1 module's call options
(`emit`/`assign`/`field`/`count`) become the node's `options`, so they never collide
with a module's own `conf` keys (`truncate.count`, `regex.field`); a v1 `loop`'s
`embed: {id, type}` plus its `conf` become the node's `embed = {name, conf}` the loop
runs (a `pipe:`-prefixed type stays verbatim as the name); a module key outside
`PipeModule`'s closed set raises `InvalidPipelineError` (checked by
`require_from_typed_dict(PipeModule)`, the same rule `write` modules always had; a
`write` conf takes `WriteConf`'s keys plus `keys`, which is a `WriteNode` field rather
than write-module conf, via `extra={"keys"}`). `typed_dict_keys`
(`riko/base/_require_guards.py`) reads `Required`/`NotRequired` from each annotation's
source text with `ast`, because CPython 3.12 ignores string-form qualifiers under
postponed annotations; it never evaluates the annotated types, so it needs no
namespaces; a wire target port that is not an identifier is pythonised (`1_URL` →
`_1_URL`) to match how module extras are looked up; fully-uppercase v1 `conf` keys (e.g.
`URL`) are lowercased through the private `_lower_keys` in
`riko/definitions/_migrate.py` so they keep v1's canonical casing. Orphan modules are
**retained** as nodes rather than silently erased — arity/reachability is validation's
call. Malformed structure raises `InvalidPipelineError`; an empty node set is left to
`Workflow.validate()` (the `migrate → normalize → validate` flow of extensibility §3.1).

Shared plumbing is reused, not reinvented: the legacy
`_INPUT`/`_OUTPUT`/`_OTHER`/`output` tokens are `riko/base/_config` constants
(`INPUT_PORT`/`OUTPUT_PORT`/`OTHER_PORT`/`OUTPUT_MODULE`) also consumed by `_normalize`;
the module and edge splits use more-itertools' `partition`. Tests:
`tests/public/test_workflow.py` plus module doctests.

## Subscription lifecycle — `subscribe` / `publish`

> **Partial.** The shipped compatibility behavior and the revised MVP/F5 staging
boundary are documented in
[fanout-topology.md §14](gameplans/fanout-topology.md#14-relationship-to-current-send--receive),
especially [§14.1](gameplans/fanout-topology.md#141-migration-staging-boundary).

**Removed at v1-cutover step 4 (2026-10-02):** the `SyncPipe.subscribe`/`publish`
conveniences went with the class; the hub (`riko/runtime/_pubsub/`) and the
`receive`/`send` modules stay, and the replacement is orchestration-owned
(`Pipeline.subscribe`/`publish` raise `NotImplementedError` until it lands). What
follows records the pair as it shipped.

`SyncPipe` shipped a subscribe/publish pair that hid the pub/sub hub from callers:
`SyncPipe.subscribe(name, func=…, wait=…, maxlen=…)` registers eagerly via
`receive.register_receiver`, so the old `next(receiver)` priming call — which leaked
generator-coroutine mechanics — is gone. `publish` is a single descriptor serving both
bindings: `SyncPipe.publish(source, *names)` on the class and `pipeline.publish(*names)`
on an instance (chaining to `send`).

**The subscribed drain is non-blocking and marker-free.** `subscribe` pins
`conf["max_wait"] = 0`, which makes `receive.parser`'s PENDING branch structurally
unreachable — `total_waited` starts at 0, so an empty queue always takes the stop branch
before the sleep-and-yield branch. Callers never see a `StreamState` marker and nothing
filters the stream. This is sound because the sync backend has no producer/consumer
concurrency: `send` pushes only when the sender pipe is advanced, on the same thread, so
a blocking idle wait could never be satisfied anyway. Per
[release-readiness.md § 2](gameplans/release-readiness.md), blocking is a property of
the `Subscription` rather than of `receive`, so this is the permanent in-process
compatibility default.

The raw `SyncPipe("receive", conf=…)` path is unchanged and still emits PENDING for
interleaved manual stepping. The two behaviors coexist transitionally on the
compatibility surface.

**`func` queues its return value, not the received item.** So `func=archived.append`
yields `None` per item and `func=len` yields an `int`. Those scalar/value results are
deliberately representable by the parser contract:

```python
type OperatorParserOutput[T: ItemOrValue] = T | Iterator[T] | Stream
```

That does **not** widen the public wrapper/pipe boundary: processor and operator wrapper
outputs remain item-stream typed. Broader value-stream shapes used to represent
`emit=True` behavior remain internal implementation scaffolding and are not yet
propagated into the public `Pipe` output contract. The typing change represents the
existing transformation rather than changing it. Final F5 fanout work (R7) keeps the
name `func` but changes **both** modes together to receive-time semantics, where the
callback return is discarded and the received item continues.

**Known lifecycle gap:** `receive.parser` calls `close(name)` on idle expiry as well as
on DONE, and `SyncPubSubHub.close` pops receiver, queue, and id together — so an empty
drain destroys the subscription rather than ending one pass, and the sender's bound id
goes stale. This is intentionally **not** repaired by extending the old DONE/`ids`
mechanism. The compatibility MVP fixes Feed-native incremental async `send`/`receive`;
final F5 replaces the drain with `Publisher`/`Subscription` handles the execution
closes, so cleanup no longer depends on a user drain. The strict xfail
`TestPipelineSubscriptions::test_idle_drain_returns_promptly` in
`tests/public/test_pipeline.py` marks the gap for the replacement.

## 25. Conversion — export converters

> **Partial.** Batch/dataframe path (Arrow/Polars/SQL) →
> [database-transforms.md §25](gameplans/database-transforms.md#25-conversion-and-dataframe-integration).

Meza-backed export converters ship as the typed `Formats` `StrEnum` (stable `riko`
surface, renamed from the earlier `Targets`): `csv` / `geojson` / `json` / `jsonl` /
`ofx` / `qif` — serialized representations only. `CONVERSION_FUNCS`
(`riko/io/_serialization.py`) is keyed by `Formats` members (`jsonl` maps to riko's
`records2json(newline=True)` (`riko/io/_serialization.py`: meza's defaults with a
`CustomEncoder` subclass that writes sets as sorted arrays), not bracket-stripped JSON);
`list_formats()` lists exactly these serialization formats.
`export(items, Formats.JSON)` (or the plain string) serializes; the `list` / `tuple`
collection materializations are accepted only by `export()`
(`ExportType = Formats | Literal["list", "tuple"]`), never by `Formats` or
`list_formats()`, because they are not serialized representations. Drift-guarded by
`TestExportFormats`. This is riko's terminal-output surface, distinct from the discovery
tree's `Sinks` bucket (sink modules, empty for built-ins — see §24) and reused by the
write-session architecture (see § Write sessions), which serializes the same `Formats`
at a destination. Meza owns conversion work. The Batch/dataframe path
(Arrow/Narwhals/Polars/SQL execution representations selected by capability) is
deferred.

## Private execution runtime — `SyncExecution` / `AsyncExecution`

> **Shipped.** The private execution package, its lifetime primitives, execution-local
> resource acquisition, the `EventSink` transport, canonical-workflow preparation
> (`ExecutionPlan.from_workflow` resolves each distinct module name's callables once
> into the `PreparedNode`s that run it), and both the **sync** `iter(pipeline)` and
> **async** `aiter(pipeline)` runners — with multi-input port wiring, resource injection
> the execution closes, and node-level sync/async adaptation (async-only under sync via
> the portal, sync-only under async on a worker) — ship now. The plan is a resolution
> snapshot: it carries no dispatcher and each execution picks native-vs-adapter from the
> pre-resolved callables (`PreparedNode.sync_interface`/`async_interface`, each `None`
> when the mode has no native pipe, in which case the execution adapts the other)
> without re-inspecting the registry. An edge or selected output may read only a port
> its node produces (an ordinary module produces `out`; a splitter produces one port per
> split, `out` through `out:N` where N is one less than its `splits` count); any other
> port raises `InvalidPipelineError` when the plan is built, and splitter nodes run
> through port-keyed dispatch. Sync-under-async and async-under-sync work are both lazy:
> a sync-only node under async execution runs on a worker thread, reads its async inputs
> from there, and hands back one item per `__anext__`; and a loop `embed` that exists
> only as sync or only as async is adapted at execution time into a metadata-preserving
> wrapper matching the host. The fluent authoring surface
> (`Pipeline.from_module(name, conf=…)`, `.pipe()`, attribute chaining, `|`, and
> `items | Pipeline(…)` source seeding) ships now too. `Pipeline.with_execution(...)`
> stores a frozen `ExecutionSettings` (`riko/definitions/_settings.py`; field checks are
> `require_*` guards attached with `validator_from_require` — `ordered` is
> `validator_from_require(require_instance, bool, error=TypeError)`, `concurrency` a
> `def_from_require` converter that also accepts `"auto"` — raising
> `TypeError`/`ValueError` because the values come from Python call sites, and a NaN
> `shutdown_timeout` is rejected); `with_context`/`with_resource` set the run's
> `Context`. `concurrency=None` is sequential even beside an explicit `thread`/`process`
> executor (a one-worker pool, async limit 1); `concurrency="auto"` sizes the sync pool
> with `get_worker_cnt` (cores ×2 for threads) and the async limit from
> `concurrency_limit`. `ExecutionSettings` derives a `SyncPolicy`/`AsyncPolicy`
> (`sync_policy`/`async_policy`): sync maps loopable nodes over one shared pool
> (`WorkerPool` in `riko/execution/_pools.py`, built when the run builds its first
> pooled node; its workers start on the first submit) through `flat_map`
> (`riko/base/_iterutils.py`), with sliding `submit` windows that pull the source no
> further ahead than the pool width. A thread worker runs `_start_stream`, which opens
> an item's stream and reads its first result, and the consumer pulls the rest inline.
> A thread call runs in a copy of the submitting caller's `contextvars` context
> (`WorkerPool.submit`, 2026-12-17), like `asyncio.to_thread`; a process call starts
> from its own;
> unordered, the results of each item stay contiguous, ordered by first result. A
> process worker collects each item's whole output (`run_pickled_item`). A worker
> process that dies fails the run with `BrokenProcessPool`. A `wait=False` shutdown
> returns at once and kills nothing. A waiting shutdown waits only when every
> submitted call finished without being cancelled or failing; otherwise
> it terminates every still-busy worker process, read from the executor's `_processes`,
> and kills any still running when one shared shutdown-timeout deadline passes (an
> infinite timeout joins them unbounded), since `cancel_futures` stops only queued work,
> and waits out busy threads, which cannot be stopped; the execution releases the pool
> before unwinding its exit stack, so no worker outlives a resource. Async maps through
> `async_flat_map` (one task per item in fixed ordered windows; the sliding window waits
> on R7.ordered-window) or `async_flat_map_unordered`'s `HostedStream` (unordered and
> interleaved, hosted by the execution's driver task) under one shared `Semaphore`
> budget, and the process executor is refused under async. Async runs with a concurrency
> above 1 pull fan-in branches concurrently (R7.fan-in C4, below); sync runs pull them
> in turn. Cutover steps 2–5 are done (ordered checklist:
> [v1-cutover.md](gameplans/v1-cutover.md); step 5 deleted the v1 compiler on
> 2026-10-03): the fixture trees hold `WorkflowDocument`s, the console scripts run,
> convert, and generate from canonical v2 through `Workflow.parse`,
> `riko/cli/_document.py`, and `riko/runtime/_compile.py`, and the v1 pipe/collection
> classes were deleted on 2026-10-02 (`69b8bec6`), leaving `riko/runtime/_export.py`
> with `Formats`, `export`, and `list_formats`.

`riko/execution/` (the `execution` layer) hosts the one-shot executions a pipeline run
creates. Each keeps an exit stack and a sync/async bridge as sibling lifetime primitives
rather than deriving one from another. `AsyncExecution` holds no task group in the
consumer's task: a group entered there would sit open across every `yield` of
`Pipeline.__aiter__`, so a bare `break` (finalized later from another task) would cancel
the caller's scope. Its task-bound work runs instead in one execution driver task
(`Driver`, `riko/execution/_driver.py`), a native root task (`create_task`,
`riko/bado/_backend.py`) started lazily by the first async resource entry or hosted task
and run in the contextvars context the execution copied when it was built. Once it runs,
each read of the stream `arun` returns (`_GuardedStream`), and each call that runs user
code while `arun` builds the run (a splitter's cascade take, a sync node's worker trip
in `_take_on_thread`, an awaitable seed), runs inside `Driver.guard()`: when the driver
stops, it cancels those calls and waits for them to leave the run's generators (or for a
worker trip to end) before it unwinds, inside one shielded wait bounded by the shutdown
deadline. The pending call raises the failure that ended the driver, or the closing
error on a clean close; a cancelled call discards whatever it returns or raises late,
though a clean close notes and logs a late error on the closing error. The guard never
starts the driver, and a driver that has begun to stop refuses it. The driver enters and
exits every async resource (`enter_async_context` and lifecycle plans) in its own task,
one entry at a time, so a resource that holds a cancel scope or task group across its
`yield` opens and closes cleanly whichever task closes the execution. It records each
lifecycle acquisition before waking its caller, so acquisition stays at-most-once when
that caller is cancelled after entry. It also hosts leaf tasks beside the resources,
each run in its caller's context. The ordered (default) run path holds no task group
across a `yield` (an ordered concurrent map joins each batch's tasks before yielding).
An `ordered=False` concurrent map is an `async_flat_map_unordered`
(`riko/bado/_concurrent.py`) the execution builds with its driver's `start_soon`; the
`HostedStream` it returns, on its first read, creates its memory-object stream pair and
starts its worker pool in a driver-hosted task under a cancel scope of its own, so a
bare `break`, a timeout, or a close from any task stops the calls without touching the
caller's scopes. Closing an unread map closes its source, and an unread map dropped
unclosed warns nothing. Each pool worker drains one item's stream into an unbuffered
memory stream, so results interleave across items and at most one result per item in
flight waits on the consumer (since R7.fan-in C6; before it, each call's whole batch was
collected and kept contiguous). A worker that stops or fails leaves its item's stream
for the host to close after the pool's task group exits. A pool failure is held on the
stream rather than sent in-band: once the host records it,
the next read raises it, even partway through an item; closing never raises it, since a
call the consumer never read is read-ahead, and a sync run would never have made it. A
failed source close raises from `aclose`. Closing cancels the scope and waits for the
host to finish, and repeats on every call. Shutdown unwinds in order (`Driver._unwind`):
the hosted leaf tasks are cancelled and joined, then the run, stream, and seed closes on
the driver's `work` stack (shielded and bounded by the shutdown deadline, so an awaiting
close finishes after a resource's scope is cancelled; a seed closes in the context of
the task that opened it, `get_task_context` in `riko/bado/_backend.py`, so a seed that
set a context variable can reset it), then the `resources` stack with the caller's
exception (each resource exit and callback shielded until the same deadline, so one
resource's cancelled scope cannot cut another's awaiting cleanup short; a step cut off
at the deadline sets `cancelled_caught`, and a cancellation reaching the unwind
re-raises to the scope that issued it), so no task is inside a stream while another
closes it, no call or open run outlives a resource, and a body error stays primary with
any cleanup failure noted. Concurrent fan-in (R7.fan-in C4): when `async_policy.limit`
is above 1 or `inf`, `AsyncExecution._register_fan_in` gives each input of a
`sequential_inputs` node (`union`, `join`) a branch from `build_fan_in`
(`riko/bado/_fan_in.py`), whose puller tasks the driver hosts. Branches open on their
first read, at most `limit` ahead of the consumer in port order, and a read always opens
its own branch; each puller reads one item ahead through an unbuffered memory-object
stream created at open. A branch whose source ends or fails admits the next; closing a
branch cancels its puller at once and frees its place without opening another. A
speculative branch's read failure raises only when that branch is read, never from its
close. A branch closes its source once in its puller's task, and a close failure raises
from the branch's `aclose`. The hosted flat map and the fan-in branch share one stream
class, `HostedStream` (`riko/bado/_concurrent.py`): the pair made at first read, the
hosted task, the held read and close failures, the read and close rules, and its
once-only source close through `aauto_close` (a cancelled close is not retried and a
second close returns at once, as with Python's async generators; a failed close counts
as done); each supplies only what its task sends. Every hosted task (the hosted flat
map, a pool stream, a fan-in branch, a hosted tee's reader, the driver's leaf host) is
stopped through one `HostedTask` record (`riko/bado/_util.py`). The modules are
unchanged, so output order is too; `concurrency` of `None` or 1 adds no pullers, and
sync runs still read fan-in inputs in turn.

`riko/execution/_adapt.py` holds what the two executions share across the sync/async
boundary: `to_sync(call, stream)` (an async stream re-exposed as a lazy sync iterator;
the sync execution's portal drain and the worker-side upstream reader are the same
function with a different `call`), `to_async(...)` (a sync iterator re-exposed as a lazy
async stream), and the `adapt_embed`/`async_adapt_embed` sync/async loop-embed wrappers.
Given a `context`, `to_async` runs every read and a sync close of the stream in that one
`contextvars.Context` (`InContext` in `riko/base/_iterutils.py`), so a context variable
a sync stream sets in one read stays set, and can be reset, in the next; an async closer
still runs on the event loop outside it. Each caller passes a copy of its own context:
the async execution's per-item sync call (which also opens the stream in it), its
whole-stream sync node (one copy per output stream, since two threads can't share one
context), and the sync execution's `_to_async`; an inline sync seed passes none.

- **`SyncExecution`** runs synchronously behind an `ExitStack`; async-only components
  run through a lazily started `BlockingPortal` (memoized via
  `functools.cached_property`) that is entered onto the exit stack, so shutdown stops
  the portal (joining its tasks) as part of the stack's LIFO unwind. The portal is
  entered before any cleanup it bridges is registered, so it stops after them. Every
  portal close is bounded by the shutdown timeout, and an expiry is recorded as a
  cleanup error.
- **`AsyncExecution`** runs behind two `AsyncExitStack`s its driver task owns (`work`
  for run, stream, and seed closes; `resources` for everything else); blocking sync
  components run on a worker thread. The driver enters a value factory and its cleanup
  as one entry, so a failing sibling resource cancels a pending factory and a value that
  arrives late still gets its cleanup. Shutdown unwinds them in the driver task, and the
  closing task's wait is shielded and bounded by the shutdown timeout (30 s by default,
  `RIKO_SHUTDOWN_TIMEOUT`, `math.inf` for none), so ambient cancellation of the shutdown
  task can never skip cleanup; at expiry the driver keeps unwinding in its own task. An
  execution whose driver never started unwinds both stacks inline in the closing task
  under the same shield and bound. A sync close or
  cleanup the unwind runs on a worker thread is abandoned at expiry
  (`asyncify.using(abandon_on_cancel=True)` in `riko/bado/_util.py`): the unwind records
  the `TimeoutError` and returns, the call finishes on its thread, and an error it
  raises afterwards is logged as a warning. A sync-closable seed closes inline on the
  event loop and is not bounded (strict xfail, owned by R11.lifecycle).
- Closers (R7.fan-in C5; explicit keywords since 2026-12-14): the async execution passes
  `start_soon=_start_closer` to each `aauto_close(..., inline=False)` it builds, to
  `to_async` (adopted streams through `_RunStream.start_closer`), and to
  `_aclose_streams`. `_start_closer` starts a closer with `Driver.start_closer`
  (`riko/execution/_driver.py`), which runs it in the driver's task group (queued until
  an unstarted driver's group is up, refused with `PipelineStateError` once the driver
  has stopped, and awaited by the unwind before the resources exit), wrapped in
  `_arecord_cleanup_error` so it records its own failure, since one that raised would
  fail the driver. A refused closer is skipped and counts as a failed closer. Both
  executions pass `on_failure=_record_failure` to the sync `Tee`s they build and to
  `split` through `ExecutionExtras.tee_on_failure`; a failure recorded after the
  execution has reported its cleanup errors is logged. A sync execution nested in an
  async one passes no `start_soon`. A cancelled `aauto_close.aclose()` starts only the
  worker-run sync closers a cancelled scope cannot start; async and inline closers still
  run in place. Started closers, the unwind steps, and closing an open run or stream
  from `aclose` share one bounded shield (`Driver.run_shielded`): the unwind deadline
  while the driver stops, else the shutdown timeout from the call, and a cut-off sets
  `cancelled_caught` instead of raising, so `stream.aclose()` never raises
  `TimeoutError` itself and the execution reports the shutdown's one `TimeoutError` when
  it exits. A `Tee` a module other than `split` builds gets no hook, so it logs a
  deferred close failure.
- Shutdown order is explicit (stop accepting work → hosted tasks stopped → run and
  stream closes → resources unwound), not generic exit-stack LIFO. The primary
  execution error is threaded into the exit stack's
  `__exit__` / `__aexit__`, so a resource context manager observes, replaces, or
  suppresses it under normal Python semantics and the execution surfaces the returned
  suppression. Plain cleanup callbacks (`callback`, `push_async_callback`, and
  every Riko-registered cleanup built on them) are wrapped so a failure is recorded
  rather than raised, which is what keeps a callback from replacing the primary error;
  an exhausted shutdown timeout (`TimeoutError`) is recorded the same way.
  `_unwind`/`_aunwind` then report them through `raise_failures`
  (`riko/base/_iterutils.py`): with an unsuppressed primary error (or the exception a
  native context manager replaced it with), each cleanup failure is noted on that
  primary and logged, and the primary is raised; with no primary, a lone failure is
  raised bare and several as an `ExceptionGroup`. A `GeneratorExit` from closing a run
  early counts as no primary, so that close raises the failure. A `BaseExceptionGroup`
  (one carrying `KeyboardInterrupt` or cancellation) gets the same notes. Every context
  manager the execution enters (`enter_context`/`enter_async_context`, lifecycle
  resources included) is wrapped in `PassingGeneratorExit`/`AsyncPassingGeneratorExit`
  (`riko/execution/_resource_acquisition.py`): when its exit raises that exact
  `GeneratorExit` back inside an error group, as a task group does, the wrapper strips
  that instance and the exit stack hands the original close to the context managers
  entered before it; anything else in the group still raises. A native replacement
  with no cleanup failures propagates bare. At the `with pipeline.open(...)` boundary a
  failed close replaces the block's own error, as plain Python context managers do.

**Resource acquisition.** `acquire` / `aacquire` resolve a `Resource` at most once
(single-flight, keyed by resource identity); a repeat returns the first value or replays
the first failure. Concurrent first-use of one lazy resource under `aacquire` is
single-flight too — a per-resource in-flight gate makes waiters await and replay the
leader's outcome rather than resolving twice. A `Resource` stores the plan its
constructor classified: `ExternalPlan` / `ValuePlan` / `ValueFactoryPlan` /
`SyncLifecyclePlan` / `AsyncLifecyclePlan` (`riko/types/_resource.py`, private;
`Resource._plan`), built by `build_factory_plan`/`build_lifecycle_plan`. `strategy`
(`ResourceStrategy`), `async_native`, `external`, and `value` derive from it. The
executions `match` on `resource._plan` inside the recorded acquisition (so a failing
factory is replayed like any other outcome); the records are passive data, and
`call_factory`/`build_context_manager` (`riko/execution/_resource_acquisition.py`) thaw
fresh argument copies each time. A generator function's `enter` is a module-level
partial, so the plan pickles. Cleanup rides the exit stack: value → `close`/`aclose`,
value-factory → cleanup callback, lifecycle → context-manager entry. Explicit `cleanup`
is authoritative. The two executions adapt work across sync/async as mirror images,
classifying async-vs-sync with the same predicates (`is_async_callable`, and
`get_sync_closer`/`get_async_closer` in `riko/base/_guards.py`, read through the plan
records' `is_async`). Each execution registers every resource value's close, and a
seed's exit-time close, in one place, `push_closer`/`push_async_closer`, over
`run_bridged`/`maybe_async`/`asyncify` (`riko/bado/_util.py`). Under `SyncExecution`,
async value *production* bridges through the portal, and so does the async cleanup of a
value produced there: an async factory's async or awaitable-returning cleanup, and an
async lifecycle, entered through `portal.wrap_async_context_manager` around
`_PortalLifecycle` so its entry and exit run in one task. A sync factory with an async
cleanup raises `InvalidPipelineError` before the factory runs, an awaitable its sync
cleanup returns raises it at close, and a caller-made value whose only close is async
(`Resource(value)`, a sync-read seed, a native pipe's returned stream, a node stream)
raises it when opened or built, before any item is read (`ASYNC_CLEANUP_MSG`/
`ASYNC_CLOSER_MSG` name the fix). Under `AsyncExecution` every async close is awaited,
and blocking sync work is offloaded to a worker thread: a sync value factory, a
resource's sync cleanup callback, and its value's sync `close()` run on a worker through
`asyncify` (`riko/bado/_util.py`, the unguarded worker seam, because cleanup runs while
the execution is closing, when the guarded `run_sync` would refuse; an awaitable the
sync close returns is then awaited on the loop), a seed's sync close runs inline, a sync
node's returned stream closes on a worker, and a sync context-manager lifecycle is
entered through a `WorkerLifecycle` async wrapper
(`riko/execution/_resource_acquisition.py`), which the execution's driver task enters
and exits, so both `__enter__` and `__exit__` run off-loop with exception info
preserved.

**Resource-model shape.** `Resource` stores `_plan`, `credential`, and `lazy` — no
private subclass hierarchy and no field-pair invariants. `OneShotResource` /
`ReusableResource` remain as user-facing marker types (`reusable` is `isinstance`);
`Resource(value, cleanup=)` builds a `ValuePlan` in its own `__init__` and the
alternate constructors set fields through a private builder. `Resource` itself has no
open/close behavior: the execution's `acquire`/`aacquire` drive its `_plan` and clean up
(closing values through `run_bridged`/`maybe_async`/`asyncify` in
`riko/bado/_util.py`).
`Resource`, `ReusableResource`, and `OneShotResource` are on the stable `riko` surface;
`ResourceStrategy` is on `riko.types`, and the plan records are private (2026-10-28
ruling). A `contextmanager`/`asynccontextmanager` factory is recognized by the
decorator's shared helper code anywhere in its `__wrapped__` chain, so another
`functools.wraps` decorator around a generator function leaves it a generator lifecycle.

**External-resource proof.** `tests/internal/test_execution.py` proves the lifetime
holds a genuinely external resource — a real HTTP client against the loopback server
(`@pytest.mark.simulated_network`), not a synthetic object — under both sync and async
execution, across eager open + cleanup, an async client's lifecycle bridged under sync
execution, and mid-run failure rollback; failure-induced cancellation of
execution-spawned tasks moves to R7 with the task hosting it needs. The foundation
semantics are proven directly: ambient cancellation of the shutdown task still unwinds
resources, a resource context manager receives and can suppress the primary error, a
lone cleanup failure raises bare, concurrent first-use is single-flight, and a sync
factory's async cleanup is rejected before any value is produced, and a bridged async
cleanup that outlives the shutdown timeout is reported at exit. Deferred to
R11.lifecycle: true lazy-open-on-first-use — `lazy=` is recorded but every bound
resource is acquired, used or not — and resource-to-resource dependency ordering.

**EventSink transport.** Each execution holds an `EventSink` with a no-op default
(`riko/execution/_execution.py`); `execution.emit(event)` dispatches opaque event
values. R4B owns dispatch and lifetime only; later phases define the semantic events
they carry (e.g. R5C `WriteResult` / `ActionResult`).

**Preparation and the sync runner.** A `Workflow` is built into an `ExecutionPlan`, then
run:

- `Workflow.index` builds the shared `WorkflowIndex`, its only builder since the v1
  compiler's `_index_pipe_def` was deleted at cutover step 5 (2026-10-03) and
  `Workflow.validate()`'s separate cycle walk folded into it (2026-10-05). Every
  declared node is kept (disconnected nodes retained) and all named outputs preserved.
- `Context` and `Resource` are frozen, slotted attrs classes with `eq=False` (identity
  equality: the execution caches key on `Resource` identity). Field converters freeze
  `inputs` and the plan records' `args` and `kwargs` into `FrozenDict`/tuples (a
  non-mapping `Context` `inputs` raises `TypeError`); the resource plan `thaw`s factory
  arguments into fresh dicts/lists/sets for each call, so a factory sees plain mutable
  values; a `FrozenDict` passes through unchanged, so `attrs.evolve` in
  `Context.replace`/`with_resource` re-freezes nothing. Set-only-internally fields use
  private init aliases (`Context(_resources=...)`) while staying public attributes.
  `Resource` has a hand-written `__init__` that validates the value path and
  stores a `ValuePlan`; the alternate constructors set `_plan`/`credential`/`lazy`
  through `_from_plan`; `Context` accepts only `ReusableResource` values in
  `_resources`.
- One run loop: `run_pipeline`/`arun_pipeline` (`riko/runtime/_run.py`) back `Pipeline`
  iteration, and `build_workflow_pipes` (`riko/runtime/_workflow_pipes.py`) builds on
  them for both generated workflow modules and named `WorkflowDocument`s, which the
  resolver binds to the dispatcher that loaded them. `build_workflow_pipes` tags its
  sync and async pipes `"source"` when the plan's default output starts unseeded
  (`ExecutionPlan.is_self_starting_output`) and `"transformer"` otherwise; declared
  inputs don't affect the tag.
- `ExecutionPlan.from_workflow(flow, dispatcher)` (`riko/execution/_prepared.py`; the
  dispatcher is required — any `Dispatcher`, which runtime's `ResolverDispatcher`
  satisfies) resolves each node's synchronous and asynchronous callables once, then the
  constructor's `ExecutionPlan.validate()` validates the `Workflow` and shares its
  index; the plan pairs each with its graph node into a `PreparedNode` — the graph
  `ModuleNode` plus a `ResolvedModule` (`name`, `conf`, `sync_pipe`/`async_pipe`, either
  `None` when that interface is absent) and, for a loop node, a second `ResolvedModule`
  for its embed (the embed is an implementation, not a graph node, so it carries no
  id/options/resources) — and reads each output's required subgraph from the index
  (`WorkflowIndex.required`, the output node plus its `descendants` over `upstream`,
  derived inside `WorkflowIndex`). The returned `ExecutionPlan` is a resolution
  snapshot: it holds no dispatcher, so a later registry change cannot alter what a built
  plan runs. No node runs and no resource is acquired at build; an unresolved module
  raises `UnsupportedModuleError` and a node family with no runtime raises
  `InvalidPipelineError`.
- Native-wins reads capabilities at build: `ResolverDispatcher.require_interfaces(name)`
  reports the available `pipe` / `async_pipe` interfaces (`ModuleDefinition.interfaces`
  for registered modules, `load_interfaces` for built-ins), and the chosen callables
  come from `resolve`. At run time an execution reads the typed
  `ResolvedModule.sync_pipe`/`async_pipe` slots, running its own mode's callable when
  present and adapting the other's otherwise, touching no registry. A `ResolvedModule`
  whose two callables disagree on `loopable`, `sequential_inputs`, splitter status,
  `type`, `subtype`, or `identity` raises `InvalidPipelineError` (`_is_consistent`),
  so either slot answers for the module.
  Reading the slot rather than the callable needs no cast and works for undecorated
  callables (documented `ModuleDefinition(sync_pipe=plain)` carries no `is_async`).
  `WorkflowResolver.require` tags a stored workflow's interface
  with the `is_async` of the slot it loaded rather than guessing from the callable; the
  `workflow` decorator (`riko/runtime/_workflow_pipes.py`), which tags a copy of a
  hand-written workflow module's pipe and leaves the original untouched, alone defaults
  it from `is_async_callable`/`isasyncgenfunction`. A callable filling both slots is
  rejected at construction, since slot identity could not tell its mode.
- `SyncExecution.run(plan, output="default", *, seed=None)` runs only the selected
  output's dependency subgraph in topological order and returns that output's stream,
  feeding unwired default inputs at one normalization boundary: a node with no default
  (`in`) edge receives the internal one-item default seed unless it has a positional
  (`in:N`) edge, in which case its default input is empty (so `union` with only
  secondary inputs wired never sees the default seed as data); named value ports alone
  do not suppress it (`PreparedNode.takes_default_seed`). Unseeded, every node that
  takes the default seed must be self-starting
  (`ExecutionPlan.require_self_starting_output`, 2026-10-24) — a source module
  (`ResolvedModule.is_source`: declared `subtype == "source"`; missing metadata is not a
  source, a `CallableNode` never is) or a built-in `strconcat`, either one only when its
  configuration has no `subkey` reference and every `terminal` reference, normalized
  like `replacer(name, "")`, names a connected named port
  (`PreparedNode.is_self_starting`, 2026-11-05, tightened for sources 2026-11-06; it
  replaced R4C's graph-position value-feeder rule) — so the default seed never reaches
  output; any other node that takes it raises `InvalidPipelineError` ("requires a
  seed"). Every module node's `options` are applied as call options when the node is
  prepared, and a loop node's pipe receives its embed's `conf`
  (`PreparedNode.embed_or_self_conf`). An adapted node (async-only pipe under sync
  execution) runs through the execution's blocking portal: `_to_sync` pulls the
  async stream one `__anext__` at a time on the portal loop and re-exposes it as a lazy
  sync `Stream`. Its sync inputs (the primary input, named ports, and `others`), and an
  async-only splitter's, are pulled on the run's budgeted node threads rather than on
  the portal loop (`_to_async`; see Node-thread budget below). An async-only node fed by
  another async-only node reads that node's async stream directly on the portal loop
  (`_AsyncNodeOutput`); the thread demand still counts one node thread for each such
  node (the over-count for adjacent holders that are both sync or both async is
  deferred). Delivery is port-keyed: an edge or selected output that reads a port its
  node does not produce (for an ordinary module, anything but `out`) raises
  `InvalidPipelineError` when the plan is built (rows `nondefault-source-output-port` /
  `nondefault-selected-output-port` in
  `tests/internal/test_plan_runs.py::TestPlanRun::test_run_rejects`).
- `AsyncExecution.arun(plan, output="default")` is the async counterpart, returning an
  `AsyncStream`. Native async nodes chain natively; an adapted node (sync-only pipe
  under async execution) runs off the event loop through the bridge and nothing is
  materialized. `_run_sync_node` starts the sync pipe on a worker thread through
  `_run_on_node_thread` (asyncer's `asyncify`) and returns `to_async(...)`, which pulls
  one item per `__anext__` as the consumer demands it; the pipe reads its async primary
  source and every async secondary input (named ports and `others`, both through
  `ExecutionExtras.map_inputs`) lazily from the worker through `anyio.from_thread.run`
  (re-exposed by `riko/bado/_backend.py` as `run_from_thread`). A sync-only node fed by
  another sync-only node reads that node's sync stream directly on its worker thread
  (`_SyncNodeOutput`), with no event-loop round trip per item; the thread demand still
  counts one node thread for each such node (over-count deferred, as under sync
  execution). There are no background tasks and no channels, so backpressure is pure
  demand, an error raises at the pull that hits it after every earlier item has been
  yielded, and abandoning or closing the async stream closes the sync pipe's item stream
  (when it has a `close`) off-loop through the unguarded `asyncify` seam (which still
  works while the execution is shutting down). Async input streams are typed
  `AsyncItems` (`AsyncIterable[Item]`) and outputs `AsyncStream`. *Design note:* the
  earlier plan's "bounded channel" was replaced by this demand-driven pull because
  asyncer offers no iterator bridge and the pull shape needs no task-lifetime
  management; what it gives up — thread affinity across yields, and one item of
  producer/consumer overlap — was never promised by the runtime.
- Loop `embed` is the node field `ModuleNode.embed` (`Embed`: `name`, `conf`, optional
  `id` — a closed key set checked at construction by the field's converter chain against
  the `Embed` TypedDict, an omitted `conf` filled with `{}` first so `Embed.conf` stays
  required for its readers, then deep-frozen; `LoopConf` is deleted and a loop node's
  own `conf` is empty; documents carry a node-level `embed` key only when set;
  `Pipeline.pipe`/`from_module` take `conf=`/`options=`/`embed=` and `|` composition
  copies all three; generated modules render `embed=Embed({...})` through the shared
  `render_value` literal renderer, which keeps conf keys verbatim — no lowercasing), and
  the loop's `emit`/`count`/`assign`/`field` live in `ModuleNode.options` (a
  `CallOptions` record; serialized only when an option is set). The build resolves the
  embed into `PreparedNode.embed` (a `ResolvedModule`) and mode-selects it the same way;
  the loop wrapper is prepared with the node's `options` and the runner forwards
  `embed=<callable>` with each call. The embed is re-selected against
  **whether the host pipe actually runs sync or async**
  (`select_embed(embed, host_is_async=, run_sync=, to_sync=)` in `_adapt.py`, which the
  shared base execution's `_build_extras` calls once, with each execution's own
  async-to-sync drain), so an adapted loop node gets an embed matching
  how it really runs. On adaptation the runner forwards a synthesized wrapper matching
  the host: `adapt_embed(embed, to_sync)` / `async_adapt_embed(embed, run_sync)` copy
  the wrapper's discovery metadata (`name`, `type`, `subtype`, `subtypes`, `pollable`,
  `loopable`) and set `is_async` to match the host, leaving `__wrapped__` unset, so
  `loop_embed_sync`/`loop_embed_async`, `is_subpipe`, and `bind_subpipe` treat the
  adapter as a native embed. An async-only embed under a sync host is drained per item —
  through the portal on the main thread, or through `run_from_thread` when the host pipe
  itself runs on a worker; a sync-only embed under an async host runs per parent item
  off the event loop and returns its results as a list, bounded by the per-parent result
  count. The loop's `count="first"` early-close therefore does not stop a sync-only
  embed under an async host early (accepted; strict-xfail tripwire
  `test_arun_count_first_stays_lazy_for_a_sync_only_embed`), while an async-only embed
  under a sync host stays lazy and closes promptly. Loop stays a registered module —
  there is no `LoopNode` (R9 forbids one).
- Each node's incoming edges are wired by port grammar: bare `in` is the positional
  source, `in:N` ports become the ordered `others=[...]` list, and `in:<name>` ports
  pass as the named stream kwarg.
- A node's declared `{slot: name}` resource binding is injected as a `resources` view
  whose values come from the execution's `acquire`/`aacquire` (single-flight +
  exit-stack cleanup), resolved against the execution's `Context`; a name absent from
  the Context raises before any sibling is acquired. Providing resources into the
  `Pipeline` surface itself is deferred.
- `run_pipeline` / `arun_pipeline(definition, dispatcher, *, seed=None)`
  (`riko/runtime/_run.py`, plain generators) own the execution lifetime
  (`with SyncExecution() as e: yield from e.run(plan, seed=seed)` / the
  `async with AsyncExecution()` analogue), so early close, exhaustion, or failure
  unwinds the input streams and the exit stack.
- **Per-run seeds and `Pipeline.open()`.** `pipeline(seed=None, /)` and
  `seed | pipeline` return a private `_PipelineStream` (`riko/runtime/_run.py`) behind
  the public `riko.types.PipelineStream[T]` protocol: single-use, sync- *and*
  async-iterable, and its own iterator in both modes, so `for x in pipeline(items)`
  keeps the run object alive for the loop and its `__del__` cannot fire mid-iteration.
  It creates the `run_pipeline`/`arun_pipeline` generator on first `iter`/`aiter`; a
  second `iter()` on a sync-started stream returns itself; iterating after close yields
  nothing; iterating in the other colour after starting raises `PipelineStateError`.
  Started and garbage-collected unclosed, it emits a `ResourceWarning` (the `io.FileIO`
  / asyncio event-loop precedent). It is not a context manager: its runtime
  `__enter__`/`__aenter__` raise `TypeError` pointing at `open()`, and the protocol
  omits `__enter__`/`__exit__`/`__aenter__`/`__aexit__` so pyright reports
  `with pipeline(items)` (pyright 1.1.414 does not report a `@deprecated` dunder used
  through `with`). `pipeline.open(seed=None, /)` returns a private `_PipelineRun` behind
  `riko.types.PipelineRun[T]`: `with` yields the stream as an `Iterator[T]`,
  `async with` as an `AsyncIterator[T]`, and block exit closes it in the opening task,
  including on `break`; its exits return whether a resource's lifecycle suppressed the
  block's error, and an async close runs shielded and bounded by `shutdown_timeout`.
  `__iter__`/`__aiter__` are the unseeded run (`iter(self())`). `__ror__` accepts what
  `_is_seed` admits (`is_streamlike` or awaitable, never a `PipelineDefinition`; Python
  tries a subclass right operand's `__ror__` first and a `Pipeline` is iterable), so
  `pipeline_a(items) | pipeline_b` feeds one run into another. A seed of `None` means no
  seed; `Pipeline()(items)` is the identity stream. The seed type is `InputLike`
  (renamed from `SourceLike`). `Pipeline(source=…)`, `PipelineDefinition.source`, and
  `replace(source=)` are deleted (unreleased, no deprecation).
- **A node-less pipeline streams its seed** (2026-10-04; one execution model since
  2026-10-05). A seeded run of a `Pipeline` with no module nodes runs the
  **identity plan**: `ExecutionPlan.from_workflow` accepts a completely empty workflow
  (no nodes, edges, or outputs — `Workflow.is_empty`) without `Workflow.validate()`, and
  `SyncExecution.run(plan, seed=…)` / `AsyncExecution.arun(plan, seed=…)` stream the
  seed unchanged as the plan's `default` output, through the same
  `_open_seed`/`_aopen_seed` boundary a seeded plan uses (awaitables and async iterables
  resolve; a mapping is one record; under sync execution a value that is both sync- and
  async-iterable is read synchronously). `run` always takes a plan (there is no
  `plan=None` path). `ExecutionPlan.require_seed` raises `InvalidPipelineError` for any
  other output name, and for an empty plan without a seed, so an unseeded `Pipeline()`
  still fails `workflow has no nodes`; a node-less workflow that declares outputs or
  edges is not empty and still fails validation.
- **One index per workflow** (2026-10-05). `Workflow.index` is a `cached_property`, so
  `ExecutionPlan.validate()` (which runs `Workflow.validate()`) and the plan's `index`
  share one `WorkflowIndex` (`test_execution_plan_indexes_the_workflow_once`); `evolve`
  yields a fresh workflow with its own cache.
- **`first(seed=None, /, *, default=MISSING)` / `afirst(...)`** read one item and close
  the run before returning (`with self.open(seed)` / `async with self.open(seed)`); with
  no item and no `default` they raise `EmptyPipelineError` (`PipelineError` +
  `LookupError`, exported from `riko`), so a bare `StopIteration` never leaks into an
  enclosing iterator. A bare `break` out of `async for` over an ordered (default)
  `Pipeline` is safe but releases the run only when the abandoned generator is garbage
  collected and warns with a `ResourceWarning`; `async with pipeline.open()` is the
  prompt-release form. Under `ordered=False` each concurrent async map hosts its calls
  in a task the execution's driver starts, so a bare `break` leaves the caller's scopes
  intact there too (both rows of
  `tests/public/test_pipeline_stream.py::TestAsyncPipelineStream::test_bare_break_leaves_the_callers_cancel_scope_intact`).
- **Fluent authoring** derives definitions immutably in the definitions layer, with no
  normalize/runtime import: the canonical constructor takes `(workflow)` — it accepts a
  `Workflow` (or defaults to the empty `Workflow`), raising `TypeError` on any other
  positional value — while the `Pipeline.from_module(name, conf=…)` classmethod seeds
  one `ModuleNode`; `.pipe(name, conf=…)`, attribute chaining (`pipeline.sort(conf=…)` —
  underscore and mapping names raise `AttributeError`), and `|` with a name each mint a
  `<name>-<occurrence>` node id (`Workflow.get_node_id`, the id `normalize_workflow`
  gives an appended node without one; both use `get_free_occurrence`), append the node
  plus a `StreamEdge` from the current default output, and re-point `outputs["default"]`
  (`Workflow.with_nodes`); prior nodes/edges are shared by reference. `a | b` appends
  `b`'s whole workflow (`Workflow.with_workflow`): a clashing `b` id gets the next free
  `<name>-<occurrence>` (so `|` is associative), `a`'s default output feeds `b`'s single
  node with an open default `in` port, and every node field carries over through
  `evolve`. `b`'s context may only add resources (combined by name, a different
  definition under one name raises); its inputs/test flag or non-default execution
  settings raise `InvalidPipelineError`. A function or `(name, conf)` tuple on the right
  raises `TypeError` (the function hint names `.map`), and `stream | "name"` raises a
  compose-first `TypeError` (`_PipelineStream.__or__` returns `NotImplemented`
  otherwise, so `stream | pipeline` still seeds). A run's seed (`pipeline(items)` /
  `items | pipeline`) never touches the definition, so serializing a pipeline never
  captures items; `run(plan, seed=…)` delivers it to one node
  (`ExecutionPlan.require_seed_target`: an open node is one with no edge into its bare
  default `in` port — `WorkflowIndex.is_open`, 2026-10-23; the seed feeds the single
  open node that is not self-starting, else the single open node; otherwise
  `InvalidPipelineError`) while other open nodes take the default seed and must be
  self-starting. The seed is an `InputLike`
  (`ItemLike | AnyIterable[ItemLike | ItemValue] | Awaitable[...]`, an `ItemLike` being
  an `Item` or a read-only mapping, the iterable being any sync/async iterable of
  `ItemLike`s or item values, `riko/types/_streams.py`) opened once per run —
  `SyncExecution._open_seed` awaits an awaitable through the portal and drains an
  async-only stream through it,
  `AsyncExecution._aopen_seed` awaits and wraps, both sharing `listize`
  (`riko/coercion/_sequences.py`: a mapping or primitive is one item, `None` is no item,
  any other iterable is the stream). A seed closes when the run is done reading it (the
  roots adapter over it closes it) or when the execution exits, whichever is first: sync
  and async wrap it once (`auto_close`, which rejects a sync-read seed whose only close
  is async when it is built, before any item is read; `aauto_close`, or
  `to_async(..., inline=True)` for a sync-iterable seed under async) and register that
  close-once wrapper on the exit stack, plus the iterator the seed hands out when it is
  a different object (`call_if_distinct` in `riko/base/_funcutils.py` registers the seed
  only then) — so `Pipeline.__call__`, `__ror__` (`is_streamlike` or awaitable, never a
  `PipelineDefinition`), and the generated module's `pipe(item)` hand the raw value
  through and the helpers below `run` keep their wide `Items`/`Feed` parameters. Sync
  and async runs both register the seed before its iterator, so the iterator closes
  first. A splitter's cascade closes once its streams are taken, and each split branch
  closes once when its port's reader finishes, native or adapted, sync and async alike
  (an async-only splitter under `SyncExecution` reads its inputs through `to_async` over
  sync unwrap readers the run closes, and its branches through `to_sync`). A branch with
  more values than input items drops the extras in sync and async runs alike. A named
  input port may not take a name the module's pipe fills by position
  (`ResolvedModule._positional_names`, `PARSER_POSITIONALS` in
  `riko/types/_wrappers.py`); under async a sync-only splitter reads its named and
  `others` inputs as sync streams. `shutdown_timeout` comes only from
  `ExecutionSettings`. An async `processor` node fed an async stream maps it lazily and
  in order (`async_flat_map` in `riko/modules/_decorators.py`, a bounded ordered
  window) instead of treating the stream object as one item. Closing the node's stream
  (`_AsyncWrapperStream.aclose`) closes that window and its source at once, not at
  garbage collection. Since R7 slice 1 a source port feeding more than one stream edge
  runs: each reader gets its own isolated tee branch (`ExecutionPlan.get_port_demand`),
  and the shape is valid canonical structure under `validate()`. Sparse positional
  inputs (`in` + `in:2`, legacy `_OTHER2`) execute as an ordered `others` list,
  `in:0`/`out:0` are grammar errors in `parse_port`, and per-module fan-in arity waits
  on the module port contracts. Callable `.map`/`.flat_map` are deliberately not shipped
  — callable-pipes owns them; a strict-xfail tripwire in `tests/public/test_pipeline.py`
  flips when they land. Tests: `tests/public/test_pipeline.py` plus seeded-run and
  end-to-end coverage in `tests/internal/test_plan_runs.py`.

**Node-thread budget** (2026-10-16; sync and async runs 2026-11-22). A node the run
adapts holds a worker thread while it pulls its input stream, so a chain of them needs
threads at once. Under `AsyncExecution` the holders are sync-only non-mappable nodes and
sync-only splitters, which run on worker threads; under `SyncExecution` they are
async-only non-mappable nodes and async-only splitters, whose sync inputs are pulled on
worker threads from the portal loop (a root async-only source still pulls the default
seed through one, so it counts; a mapped async-only node pulls on the caller thread and
holds none). All executions on one event loop share one budget (`RIKO_NODE_THREADS`,
default 40; an AnyIO `RunVar` in `riko/execution/_execution.py`, where
`_BaseExecution._reserve_threads` and `_run_on_node_thread` live); a sync run's loop is
its portal loop, and a sync run that never uses the portal reserves nothing. Per-item
sync calls in an async run (`AsyncExecution._run_item_on_thread`) hold no node thread;
they share the loop's item limiter instead (`resolve_item_limiter`, a `CapacityLimiter`
on the `_item_limiters` `RunVar`, sized by `RIKO_ITEM_THREAD_LIMIT`, default 40), kept
apart from AnyIO's default limiter so a call that starts its own worker-thread call
never waits on a thread the item calls hold. Each run reserves its whole demand
(`ExecutionPlan.get_thread_demand(output, *, is_async=False, limit=1)`, holders picked
by `is_thread_holder(is_async=)`: a thread holder scores one plus the most any one input
holds; a node whose module reads its inputs one at a time (`sequential_inputs`, derived
for `union`/`join` by `has_sequential_inputs` in `riko/modules/_derive.py` and stamped
on the wrapper) the sum of its `limit` busiest incoming edges (`heapq.nlargest`; an
async run passes its `async_policy.limit`, so its fan-in pullers are counted, and
`limit=1` is the most any one input holds); other nodes the sum of their inputs) before
reading anything, so runs never hold part of a chain while waiting for the rest. A
holder fed straight by an adjacent holder of the same kind (sync or async)
(`_AsyncNodeOutput`/`_SyncNodeOutput`) reads its input without a worker trip yet still
counts one thread; trimming that over-count is deferred. A sync-only splitter's several
edges into one `union`/`join` count exactly (U + k, since R7.fan-in C6): a source's
first edge costs its demand, and each further edge from a thread-holding splitter costs
one thread. Other diamonds still over-count. A node that runs a stored workflow adds the
threads one of its runs holds (`node_threads`, which `build_workflow_pipes` sets on a
stored workflow's async pipe; read by `PreparedNode.get_nested_threads`, the embed a
`loop` host picks included), times `limit` for a mappable node the run maps items
through (an unseeded stored source runs once); a `math.inf` limit with such a node
raises `InvalidPipelineError`. `_ThreadBudget` is like AnyIO's `CapacityLimiter`, but a
borrower reserves several threads at once, all or none (no AnyIO or stdlib primitive
does): `total_threads`, `available_threads`, and `reserved_threads` per borrower
(2026-12-17), with `acquire_on_behalf_of`/`release_on_behalf_of`. A borrower
(`_Borrower`) is the `TaskInfo` that starts an async run, or a sync run's execution,
since each of its runs starts on a new task; a top-level run holds a
`_TopLevelReservation` for it. A run needing more than the budget, or more than its
borrower's open output streams leave free, raises `InvalidPipelineError`; other
borrowers' runs wait. A run started while another run on the same event loop builds or
reads (the `_enclosing` context variable, set by `lending_threads`), such as a nested
stored workflow, borrows all at once from what that run's reservation has free (its
`limiter`'s `available_tokens`) as a `_NestedReservation`, which lowers that limiter's
`total_tokens` by its count until released (2026-12-17), so the parent's own nodes can't
take them, never waiting there, never falling back to the loop's budget (it raises
`InvalidPipelineError` instead), and keeping its own `CapacityLimiter`. Each event loop
has its own budget: a synchronous run nested inside a sync-only module runs on its own
portal loop, so it never borrows from or waits on the enclosing run's threads. Stream
ownership follows the data (2026-11-23): `auto_close`/`aauto_close` are the only
boundary that makes a foreign closable (a pipe's raw return, a splitter's cascade, a
seed) close-once; every adapter that reads a stream closes it when it ends, early close
and failure included (`to_sync`/`to_async` in `riko/execution/_adapt.py`, the envelope
adapters in `riko/execution/_provenance.py`, `amap`/`async_iter`), and what closes a
stream is a wrapper or a wrapped generator, never a bare generator. `to_sync` is the one
adapter that crosses from async to sync: under `SyncExecution` it reads and closes on
the portal through `run_async`, bounded by the shutdown timeout only while the execution
is closing; under `AsyncExecution` through `syncify`'s awaitable form. `_RunStream` (one
sync, one async) wraps every run's output (`output`, set once) and holds only riko-made
close-once values of its own kind (sync or async): every port stream (`_register_port`),
plus a port read by several readers' tee and branches, a splitter's input tee and
readers, and the streams an adapted node pulls (a value several ports read is closed by
the run). Closing it closes them last built first (so a native async chain never relies
on garbage collection to reach a suspended node stream; after a successful build these
closes are idempotent no-ops, since closing the output closes upstream by construction),
then returns the threads (a sync run's `_RunStream` returns them on the portal loop);
they also return when the output stream ends or fails (even before its first item), and
the execution's exit stack returns any it still holds and closes the streams of any run
whose output the caller left open. A downstream operator that reads with a plain `for`
loop never strands its input, and a node that fails to build still closes the streams
built before it. `manage lint --ownership` and the autouse leak detector in
`conftest.py` (`QUIET_LEAKS` exempts the example doctests and one deliberate leak)
enforce the model. A sync node stream whose only close is async raises
`InvalidPipelineError` when built. A pipe's output, whole-stream or per item, must be
the iterator its type declares; `require_stream`/`require_async_stream`
(`riko/types/_streams.py`) raise `TypeError` for anything else. `AsyncExecution`'s
`_RunStream` also carries the run's resolved context and sync call worker for its nodes,
and closes each value it holds once, last built first, on `_RunStream.aclose`, a failed
build, or execution exit, by awaiting the value's own `aclose`; a sync node's stream
(its `to_async` reader, registered inside the worker trip that calls the node, so an
output nobody reads still closes it) keeps its worker through `aauto_close`'s `inline`;
a sync node on a worker closes its async inputs (`to_sync` readers) as soon as it
finishes, so an upstream source is released before the run ends without being closed
twice. In both modes a closer that fails while a failed build unwinds is recorded as a
cleanup error, so the build error stays primary. Named input ports may not use a name
every module call already takes (the `ExecutionExtras` fields
`others`/`resources`/`embed`, `conf` and `context` from the call signatures, `item`, and
the call options; operators keep `count` as a port because stored workflows wire a count
stream into `truncate`/`tail`, while a processor reserves it because its parser receives
the `count` option); `ExecutionPlan.validate` rejects them rather than letting one
argument overwrite the other. A pipe's closable return value that is not its own
iterator is closed once, after the node stream, in both modes. Duplicate-port and
fan-out checks count `Endpoint.port_key` (the node plus the port's canonical spelling),
so `in:1` and `in:01` are one port.

**Process executor ships each call once** (2026-10-16). `_build_process_call`
(`riko/execution/_concurrency.py`, through `require_process_safe`) pickles a mapped
node's prepared call once; each task carries those bytes and `run_pickled_item`
unpickles them through a
per-worker `lru_cache` keyed by node and bytes (`settings.pickled_call_cache_size`,
`RIKO_PICKLED_CALL_CACHE_SIZE`), so a call is rebuilt once per worker and node rather
than once per item (measured ~22–30% faster per item on a four-worker pool). The process
worker collects the item's whole output and tracks its envelopes there. The thread
executor maps the call directly. `flat_map` starts each item's stream on its worker
(`_start_stream`) and passes a process worker's collected list through as is.

**Prepare once per plan** (2026-10-13). A node's module is prepared once per execution
plan, not once per item: `PreparedNode.sync_interface`/`async_interface` (cached
`SyncInterface`/`AsyncInterface` records, `None` for a mode with no native pipe) call
`ModuleWrapper.prepare(*extras, conf=, **options)` — implemented for every wrapper
kind — and the executions call
`interface.call(item, context=..., **extra)`, supplying only the per-item context and
the secondary input streams, `resources`, or `embed`. The decorators' call records
`_PreparedProcessor`/`_PreparedOperator`/`_PreparedSplitter` share the generic attrs
base `_PreparedCall[M_co]` (the decorator, wrapper, prepared module, and prepared
options, plus derived `field`/`count`/`parser`), which subclasses the `PreparedCall`
protocol. `M_co` is an explicitly covariant `TypeVar` so each decorator's
`call_record: type[_PreparedCall[Module[bool]]]` accepts its subclass: PEP 695 inferred
variance turns invariant when pyright targets 3.13+, where the frozen record gains a
`__replace__` taking `module`. A plain wrapper (a stored-workflow pipe, a sync/async
adapter) is prepared by `prepare_call`/`build_call` (`riko/definitions/_wrapping.py`),
and `stamp_wrapper_meta` attaches a default `prepare`. `PreparedModule`
(`riko/modules/_prepare.py`) is a frozen attrs record of plain values (name, merged
conf, options, extras, defaults; all but the name default) whose `assign`/`emit` (read
from the options), `is_conf_parsed`/`is_dynamic`/`static_conf`/`parsers`/`casters`/
`static_casted` are cached derivations, so it pickles and the process executor ships it.
Dynamic-conf detection sees the node's extras, which `PreparedNode.extras` derives from
its incoming edges (named ports, `others`, `resources`, `embed`). Call options are
typed: `RawCallOptions` (emit/assign/field/count, the `**options` keyword form) and
`ContextOverrides` (inputs/test, mirroring `Context.replace`; `_resolve_context` is
`base.replace(**overrides)`) live in `riko/types/_options.py`, and the decorators derive
their option-name sets from them with `typed_dict_keys`. `RawCallOptions`,
`CallOptions`, and `CallOptionsLike` are on the supported `riko.types` surface.
`ModuleNode.options` stores the frozen attrs `CallOptions` record (each field `| None`,
`None` = unset, type-checked per field at construction; `from_raw` accepts a record or
any mapping; `kwargs` returns the set fields as `RawCallOptions`, which the plan splats
into `build_call` and the serializer/codegen emit). `serialize_attrs` leaves out a
nested record with no set fields, so an option-less node stays byte-stable. A drift test
in `TestRawWorkflowFields` keeps the record's fields and types equal to `RawCallOptions`
(`| None`). Direct wrapper calls share `Module._call_direct`, which still prepares with
every keyword name as a per-item input: a direct call cannot tell an input port named
like a call option (`tail`'s `count`) from the option. A decoration option (`skip_if`,
`ftype`, …) handed to a direct call or to `prepare` raises `TypeError`
(`Module._validate_call_keywords`) instead of being dropped. One precedence nuance: when
a node both sets a call option and receives a secondary input stream under the same name
(e.g. `count`), the stream wins, as it already did on a direct call. Measured:
`Module.prepare` ran 50 times for 50 items before and once per plan after; a 2,000-item
inline `strtransform` run takes ~46 ms. Regressions:
`tests/internal/test_execution_plan.py::TestPreparedCall` and
`tests/internal/test_modules.py::TestPrepare`. A loop's embed is prepared the same way
once per stream: `bind_subpipe` (`riko/modules/_assignment.py`) runs the embed's conf
and call options through `build_call` and calls the prepared call per parent item, so
the embed is no longer re-prepared per parent (2026-10-20; conf-parse memoization in
`riko/parsing/config.py` went with it). Since 2026-11-14 it binds a `RunsItems` call's
`run_item`/`arun_item` positionally when the embed is sync or async like the loop
(`host_is_async`), and keeps the keyword-bound call otherwise.

## Callable nodes — `Pipeline.map`

`PipelineDefinition.map(fn, *, resources, version, identity, **kwargs)` appends a
`CallableNode` (`riko/definitions/_nodes.py`): `fn` (compared by identity), `version`,
`identity` (`IdentityMode` or `None`), and the keyword arguments frozen JSON-native in
`kwargs`. The node is named after `fn.__name__` when that is an identifier, else `map`;
its id comes from `Workflow.get_node_id`. Construction checks that resource aliases are
identifiers and disjoint from the keyword arguments. `identity` takes effect in a run
(R5A): `preserve` (the default when `None`) keeps each item's identity on its result,
and `derive` gives each result a child identity of its input item; `map` refuses
`combine` with `InvalidPipelineError` at definition time, since `fn` sees one item at a
time (`_build_callable_workflow` in `riko/definitions/_pipeline_definition.py`;
`TestPipelineMap::test_map_rejects_combine_identity`). Keyword
arguments reach `fn` frozen, like `ModuleNode.options`/`ActionNode.params`: a list
arrives as a tuple and a dict as a `FrozenDict`.

- **Resolution.** `ExecutionPlan.from_workflow` resolves every callable node to the
  built-in `udf` module through the dispatcher (`_resolve_callable` in
  `riko/execution/_prepared.py`), so the node's flags (`loopable`) and interface
  selection (`SyncInterface`/`AsyncInterface`) are `udf`'s. Plan validation and
  `PreparedNode` use `Workflow.runnable_nodes` and `require_runnable_only("execution")`;
  code generation refuses callable nodes through `normalize_workflow`, which has no
  document form for them.
- **Adapter preparation.** `udf`'s parser is not called. `PreparedNode._build_native`
  builds two prepared calls:
  `call = partial(_gen_stream_results | _agen_stream_results, fn, kwargs)` for the
  stream path and
  `item_call = partial(_gen_item_result | agen_item_result, fn, kwargs)` for the mapped
  paths; all four are module-level, so both calls pickle by reference. They pass each
  value to `fn` as is, splat the keyword arguments and then the `ResourceView`, drop
  `context`, and yield each return value as one result. `udf` is resolved but its parser
  does not run (the gameplan's `fn` riding into `udf` as a per-call extra) for two
  reasons: execution sits below `modules` in the layer DAG, so it cannot import an
  adapter from `riko/modules/udf.py`; and the processor's `_start` (`normalize_input` →
  `setup`/`get_skip`/`get_field`) assumes a `DotDict` item, so skipping `_wrap_item`
  would mean a parallel `_start` branch behind a hidden keyword. Direct `udf.pipe` is
  untouched.
- **One value vs. a stream.** An interface's `item_call` is the call an execution
  maps over items one at a time (the sync thread pool through `_start_stream`, the
  process pool through `run_pickled_item`, the async mapped paths in
  `AsyncExecution._build_pulled_call` and `_build_native_call`) and the one
  `require_process_safe` pickles; it equals `call` for a module node. A callable node's
  `item_call` applies `fn` to exactly one item and its `call` iterates the stream one
  level, so neither inspects an item for list-likeness: a list, tuple, or iterator item
  reaches `fn` whole under every executor.
- **Async `fn`.** When `is_async_callable(fn)`, `_resolve_callable` drops `udf`'s sync
  pipe, so sync iteration takes the existing async-only bridge
  (`SyncExecution._build_node_ports` else-branch through the portal) and the node is
  never sync-mapped. Async iteration awaits `fn` via `maybe_async`. For a sync `fn`,
  `_resolve_callable` drops `udf`'s async pipe instead, so async iteration runs it on a
  worker thread through `AsyncExecution._build_mapped_call`,
  honoring `concurrency`; the `inline` executor keeps it on the event loop. An
  awaitable a sync `fn` returns is awaited on the event loop (`agen_item_result` over
  the worker call); sync iteration still refuses it. Per-item calls don't count against
  `RIKO_NODE_THREADS`, like any mapped sync module; they share the loop's
  `RIKO_ITEM_THREAD_LIMIT` limiter.
- **Process executor.** `require_process_safe` pickles `node.sync_interface.item_call`,
  so a lambda or closure `fn` fails at planning ("cannot be pickled") and a bound
  resource fails with "live resource values cannot cross a process boundary".
- **Resources.** `Workflow.with_nodes` declares each appended node's bound Context names
  on `Workflow.resources` (order-stable, de-duplicated), so `Workflow.validate` accepts
  them; a missing binding still fails in `_require_bindings` before acquisition.
- **No document form.** `validate_document_nodes` refuses a callable node in
  `serialize_workflow` and `build_raw_workflow` (so `Workflow.serialize`,
  `normalize_workflow`/`Workflow.parse` of a `Workflow`, and `compile_workflow` all
  raise); a raw node with family `"callable"` raises in `_build_node`.
- **Typing.** `map[R]` takes `Callable[[T_co], R] | Callable[Concatenate[T_co, ...], R]`
  and builds a `PipelineDefinition[R]` directly (no cast); `Pipeline.map` builds a
  `Pipeline[R]` the same way.

Regressions: `tests/public/test_pipeline_map.py::TestPipelineMap`,
`tests/public/test_workflow.py::TestCallableNode`, and the `callable` cases of
`tests/public/test_workflow_documents.py::TestWorkflowParse`, `::TestNormalizeWorkflow`,
and `::TestSerialize`.

## Per-item provenance — `_ItemEnvelope`

Owner:
[implementation-sequence.md § R5A](gameplans/implementation-sequence.md#r5a-per-item-results-and-provenance).

- **Envelope.** `_ItemEnvelope[T]` (`riko/types/_feed.py`) is a generic `NamedTuple` of
  `value`, `item_key` (`MISSING` until R6 key configuration), `generation`, and
  `observation`. `FeedResult`/`Metadata`/`FeedState` sit beside it and stay private (not
  in `_api_surface.py`) until a consumer lands. `_ItemEnvelope` and `FeedState` are
  generic over an explicitly covariant `T_co`, like `M_co`: under PEP 695 inference the
  3.13+ `__replace__` makes them invariant, so `_ItemEnvelope[str]` would not pass as
  `_ItemEnvelope[object]`. `ItemCall[T]`/`AsyncItemCall[T]` name
  the per-item calls (value → the node's per-item results as an `Iterator`/
  `AsyncIterator`, keywords bound); `TrackedCall`, used only by the process executor,
  takes an envelope and collects `EnvelopeList[T]`. The envelope containers mirror the
  item-side
  aliases: `Envelopes`/`AsyncEnvelopes`/`AnyEnvelopes` (iterables), `EnvelopeStream`/
  `AsyncEnvelopeStream` (iterators), `EnvelopeGenerator`/`AsyncEnvelopeGenerator`.
- **Generations are structural tuples**, never hashed in the hot path: a root is
  `(node_id, index)` under the source node or the seed target, a derived item
  `(node_id, parent_generation, index)`, a preserved item keeps its tuple
  (`build_generation` beside the `Generation` alias in `riko/types/_feed.py`;
  `_ItemEnvelope.from_parent` derives a child envelope, `with_value` preserves). Durable
  consumers digest a generation at their boundary; `canonical_bytes` has a fast path for
  these str/int/None/tuple shapes with byte-identical output.
- **Propagation** (`riko/execution/_provenance.py`): mappable nodes always run per item
  (`gen_result_envelopes`): `PRESERVE` keeps the parent's identity, `DERIVE` builds
  children, and an undeclared mode (`None`) derives. The mode is fixed when the plan is
  prepared, so no result is read ahead: a decorated processor infers it from its
  parser's return kind (annotation, generator, or else source; a processor whose source
  cannot be read warns once at decoration and derives), and a plain loopable pipe
  declares it as an `identity` attribute beside `loopable` (`ResolvedModule.identity` in
  `riko/execution/_prepared.py`). `build_assignment` (`riko/modules/_assignment.py`)
  likewise fixes the assigned shape from the parser's return type and `count` alone: a
  stream assigns a list, `"first"` a bare value, and nothing peeks. Whole-stream nodes
  use `NodeProvenance.from_identity`, which picks one of two strategies: COMBINE nodes
  (`count`, `sum`) fold contributor generations into `(node_id, digest, index)`
  (`_FoldProvenance`); other operators strip envelopes into a weakref-keyed identity
  table and re-attach them to the same objects coming out (`_TableProvenance`),
  first-in-first-out when one object is read more than once, and a miss derives from the
  last input. A processor or callable node fed a secondary input stream runs
  whole-stream too, so the table applies and its declared `preserve`/`derive` mode does
  not (owned by feed-native-streaming.lazy-operators beside `join`; tripwire
  `tests/internal/test_execution.py::TestBuildEnvelopeStream::test_keeps_a_fan_in_node_s_declared_identity`).
  Riko's operators declare `normalize_item` (`NormalizesItems`), applied before tracking
  so dicts and scalars keep identity; a node's mode comes from `DeclaresIdentity`
  (processor return-kind inference + `emit`, operator subtype), or `None`.
- **Seams.**
  `SyncExecution.build_envelope_stream`/`AsyncExecution.abuild_envelope_stream` yield
  envelopes (the seam R7 transports); `run`/`arun` strip them. The process pool ships
  one positional `partial` over `run_pickled_item`, and both executions' streaming paths
  map a per-item `open_item` that wraps the call's results in
  `gen_result_envelopes`/`agen_result_envelopes`; `build_item_call` binds a
  mappable native node's context and extras once, positionally through `run_item` when
  the prepared call is a `RunsItems`. `PreparedCall`/`NodeCall` take `context`
  positionally or by keyword (`(item=None, context=None, **extra)`, the pipe's shape
  minus `conf`); a bare callable's prepared call is a positional `partial` over
  `_call_plain`, which forwards `conf` and `context` by keyword. `_call_plain` and the
  callable-node helpers (`_gen_item_result`, `_gen_stream_results`, and their async
  twins) take their bound leading parameters positional-only, so a named input port or
  keyword argument sharing a name (`options`, `wrapper`, `fn`) reaches the call.
  `CallableNode` rejects keyword arguments named `item`, `context`, `resources`,
  `version`, `identity`, or `fn`'s keyword-capable first parameter
  (`gen_positional_names`).
- **Overhead vs v0.77 tree (20k items):** processor chains and roots 1.00–1.10×, derive
  (`tokenizer`) about 1.13–1.15×, pass-through operators alone about 1.24× until
  feed-native-streaming.lazy-operators.

## Write sessions — private seam awaiting `WriteNode`

> **Not a user-facing capability yet.** The private sync/async write sessions and
> `build_write` exist, but no production code drives a session: `Pipeline.write(dest)`
> only declares a validated `WriteNode`, and `WriteNode` execution (R5C) will be the
> sessions' first caller, run under the `SyncExecution`/`AsyncExecution` exit stacks.
> Provider integrations add provider-native targets/sessions →
> [execution-semantics.md](gameplans/execution-semantics.md),
> [effects.md](gameplans/effects.md),
> [implementation-sequence.md](gameplans/implementation-sequence.md). The shipped
> `riko.modules.write` module does not use them: it writes through `export` (the async
> twin runs it on a worker thread), so its appends share `export`'s framing.

The fluent `write()`/`sink()` verbs of the v1 pipe classes were deleted with those
classes at v1-cutover step 4 (2026-10-02). What remains is four durable layers:

- **declarative** — `WriteOperation` (frozen `mode` + unified `keys`), `SupportsWrite`
  (a destination that *reports write capabilities*, it does not itself deliver records;
  the protocol lives in `riko/types/_target_protocols.py`), and `Formats`
  (`riko/definitions/_write.py`).
- **prepared** — `PreparedWrite` (target + normalized operation + resolved
  `WriteCapabilities`) is the validated object; `WriteOperation` on its own is
  unvalidated intent. `WriteCapabilities` stores only independent facts (`modes`, `fmt`,
  `incremental`, `match_keyed_modes`, `idempotent_modes`);
  `appendable`/`serializes`/`keyed_modes` are **derived** properties. `build_write` +
  `validate_target_mode` live in `riko/definitions/_targets.py`; `normalize_strs` lives
  in `riko/base/_require_guards.py` so `WriteOperation` can normalize its own
  `mode`/`keys` (it is a dedicated helper, *not* a widened `_iterutils.listize`).
  `Pipeline.write(dest)` calls `build_write` to validate the destination when it
  declares the `WriteNode`.
- **runtime** — the `SyncWriteSession`/`AsyncWriteSession` protocols (`write` /
  `finalize` / `abort` / `close`) and the `_FileWriteSession` state machine
  (`_SessionState` OPEN/FINALIZED/ABORTED/CLOSED, acquire-once) in
  `riko/runtime/_write_session.py`. `finalize` commits (idempotent), `abort` abandons,
  `close` **never commits**; the `file_write_session`/`async_file_write_session` CMs
  only acquire + clean up, and `build_write_resource` wraps the sync one as a one-shot
  `Resource`.
- **host adapters** — `write_through`/`awrite_through` map full-exhaust/graceful-close →
  `finalize` and terminate/failure → `abort`; they are exercised by tests only until
  `WriteNode` execution uses them.

Invariants worth stating:

- **keys are unified** — the caller supplies a single `keys` list because a target's
  `match_keyed_modes` and `idempotent_modes` are disjoint
  (`match_keyed_modes & idempotent_modes == ∅`, enforced in `__attrs_post_init__`), so
  `(target, mode)` alone fixes whether keys mean record-match identity or
  idempotency/dedup identity. There is no separate `idempotency_key`.
- **incremental is a `target × format` capability**, not a global format trait — `File`
  owns `FILE_APPEND_FORMATS` (shared with `export`'s append guard) and the private
  `_FILE_INCREMENTAL_FORMATS`; there are no global `APPENDABLE_FORMATS` /
  `STREAMABLE_FORMATS`. `appendability` derives from `WriteMode.APPEND in modes`.
- **converters own framing, the session owns the destination boundary** — CSV/JSONL
  converters keep their own row/record terminators (no bracket-stripping; JSONL uses
  riko's `records2json(newline=True)` + one final terminator), and the session only
  repairs an existing append file's missing newline via a **binary** tail check.
  `export` to a path does the same, comparing the tail with the newline in its
  `encoding` and writing it only before content (an empty append leaves the file alone);
  it refuses a `mode` that neither truncates, creates, nor appends (`r+b`). A csv append
  to a non-empty file skips the header whether or not `skip_header` is set, writes rows
  in the file's header order and raises before writing on a field the header lacks,
  reading a header that starts with a byte order mark. A binary `mode` encodes text
  once, and a text `mode` leaves encoding to the file handle. An append to a non-empty
  file with `bom`, or in a byte-order-mark or UTF-16/UTF-32 encoding (`utf-8-sig`,
  `utf-16-le`), raises before writing, so an append never puts a mark mid-file or mixes
  byte orders; onto a
  missing or empty file it is a fresh write. An append reads the file only to end its
  last line, and raises when it cannot read it rather than writing blind. `bom` is
  dropped when the encoding writes its own mark (meza's per-chunk marks: upstream fix
  10). An open file ignores `mode`: the handle decides what is written.
- `abort` promises no rollback for incremental targets (CSV/JSONL); it only discards
  staged content for framed targets (JSON/GeoJSON). An empty append never mutates the
  destination.
- the durable public verbs are `read()` / `write()` (terminality is a graph-position
  property, not a verb); there is no `sink()`.
- **runtime-only** — `PreparedWrite`, `WriteCapabilities`, and session strategy are
  execution-time facts and never serialize into the R4A workflow IR.

The target ownership once `WriteNode` executes:

```text
AsyncExecution / SyncExecution
   ├── closes the session via its exit stack
   ├── exhaustion       → finalize
   ├── graceful close   → finalize
   ├── failure          → abort
   └── terminate/cancel → abort
```
