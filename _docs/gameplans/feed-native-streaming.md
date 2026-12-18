# Feed-native streaming gameplan

> **Scope:** discharge the P7 bounded-memory streaming carryover by driving the legacy
> materialization seam down to genuinely eager operators only.
>
> **Ownership boundary:** this plan owns per-module Feed-native migration,
> streaming-memory behavior, streaming `write`, streaming async URL body reads, and
> sync/async streaming parity. It consumes:
>
> - Feed-native parser inference / `parser_mode` escape hatch -> `callable-pipes.md`;
> - Pipeline batch semantics/backend negotiation -> `execution-semantics.md`;
> - public fan-out/subscription semantics -> `fanout-topology.md`;
> - canonical Workflow v2 structure/ordering -> `implementation-sequence.md` +
>   `extensibility.md`;
> - AnyIO helper/version audit -> `bado-anyio-alignment.md`;
> - serialized streaming codecs -> `artifact-conversion.md`.

## 1. Reframe: which parsers can be Feed-native?

The useful question is not whether a sync implementation has an AnyIO equivalent. It is
whether a parser can consume/produce incrementally without a whole-source compatibility
materialization.

Async-generator parsers are inferred Feed-native. Legacy coroutines returning completed
iterables remain a compatibility fallback. `parser_mode=` exists only when inference is
ambiguous.

Acceptance target:

> the legacy materialization seam is reached only by genuinely eager legacy operators or
> extensions, not ordinary streaming composers/reducers.

Feed-native migration is **incremental across the forward implementation sequence**. It
does not wait wholesale for R10. Once the runtime capability a module needs is stable,
that module may migrate:

```text
R5A  ordinary transforms/reducers using the final _ItemEnvelope envelope
R5C  streaming WriteNode/effect path + removal of legacy Python write module
R7   publish/subscribe runtime + removal of send/receive modules + bounded split
R8   batch representation optimization
R10  remaining legacy-seam cleanup and parity proof
```

The fluent `write()`/`sink()` FILE path already delivers `csv`/`jsonl` incrementally
through its write-session (framed formats stage and publish on finalize). That does
**not** make every write path Feed-native: the legacy `riko.modules.write` operator
remains the module-level migration seam until R5C removes it.

The R3-adjacent slice corrected only the async **operator** call boundary (operators
return an `AsyncIterator` directly). It deliberately did **not** begin Feed-native
parser migration: no async-generator parser inference (`isasyncgenfunction`), no
`abuild_assignment()`/`aprocess()`, no lazy `send.async_parser`, and no
aggregator/processor/splitter parser rewrites. Those remain owned by the phases below —
ordinary transforms at R5A, `send`/`receive`/`split` at R7, and the final wrapper/parser
seam cleanup at R10.

## 2. Per-module migration audit

| Pipe | Priority | Feed-native approach | Natural owner |
|---|:---:|---|---|
| `truncate` | A | async islice-equivalent; lazy, stops upstream early | R5A+ |
| `union` | A | async chain-equivalent; preserves input provenance | R5A+ |
| `filter` | A | native `async for` over rule engine | R5A+ |
| `uniq` | A | `async for` + bounded ordered-dict window | R5A+ |
| `tail` | A | `async for` + `deque(maxlen=count)` | R5A+ |
| `count` | A | incremental accumulator | R5A+ |
| `sum` | A | incremental accumulator | R5A+ |
| `timeout` | A | cancellation/deadline around awaited next item | R5A+ / execution |
| legacy `receive` | A | reuse incremental receive mechanics inside final Subscription runtime, then remove module | R7 |
| legacy `send` | A | reuse publish-then-pass mechanics inside final PublishEdge runtime, then remove module | R7 |
| `split` | A/B | execution-owned bounded branch channels | R7 |
| legacy `write` | A/B | reuse bounded writer mechanics behind `WriteNode`, then remove module | R5C |
| `forever` | B | native async repeat/source | R10 if not earlier |
| `loop` | B | `async for` over the input, running the embed per item as it arrives (today it reads the whole async input first, so an endless source never yields; tripwire `tests/internal/test_loop.py::TestAsyncLoop::test_async_loop_yields_from_an_endless_source`) | R10 if not earlier |
| `join` | B/C | incremental/hash strategy where semantics permit | R10 if not earlier |
| `sort` | C | collect then sort | intentionally eager |
| `reverse` | C | collect then reverse | intentionally eager |

Each async parser rewrite also tightens its `stream` parameter from `Feed` to
`Stream | AsyncStream`: the wrapper's `setup` always hands a parser an iterator, and the
docstrings already say it shares the `tuples` iterator (`aggregate`/`timeout` at R5A,
`send` at R7, `write` at R5C; `AwaitableOperatorParser.__call__` in
`riko/types/_wrappers.py` with the R10 seam cleanup; 2026-11-13 audit).

The target is semantic sync/async parity, not replacing every helper with AnyIO.

## 3. Eager output is not eager storage

An operator may need EOF before it can emit without needing the entire source in memory:

| Pipe | Needs EOF before output? | Needs whole input in memory? |
|---|:---:|:---:|
| `count` | yes | no |
| `sum` | yes | no |
| `tail` | yes | no, O(count) |
| `write` | no | no |
| `split` | no | no |

Reducers keep one logical accumulator across any internal batches. Never change
semantics to "reduce each chunk and emit each chunk" merely because batch execution is
enabled.

## 4. `split()` uses bounded execution-owned fan-out

An unbounded tee cache is not the production contract. The target is explicit
execution-owned branch channels with bounded buffering/backpressure:

```text
                 -> bounded branch A
source -> producer -> bounded branch B
                 -> bounded branch C
```

Only reachable/used outputs become active. Unused outputs allocate no queue and exert no
backpressure. Active branches are lossless. Default buffer size is zero/rendezvous;
bounded non-zero buffers may be supported but split never has a lossy/drop overflow
mode.

Canonical Workflow v2 still represents split as an ordinary multi-output `ModuleNode`
with `out`, `out:1`, `out:2`, ... ports. Runtime queues are execution state, not
serialized graph objects.

The runtime provides observable branch isolation and chooses the cheapest safe
copy/share strategy. There is no public copy-mode override initially.

This section implements semantics owned by `fanout-topology.md` /
`execution-semantics.md`; it does not define a second split contract.

## 5. Streaming `write` is a passthrough effect

`write` emits each logical value unchanged after performing its side effect; it is not a
whole-stream terminal by definition. In the target graph it is a `WriteNode`, not a
public module and not a desugared subscription callback.

Incremental codec interfaces remain useful:

```python
class StreamEncoder(Protocol):
    def start(self) -> bytes: ...
    def encode(self, items: Iterable[Item]) -> bytes: ...
    def finish(self) -> bytes: ...
```

`STREAM_ENCODERS` is separate from whole-dataset conversion functions because the
interfaces and framing state differ.

A writer may use bounded internal chunks while preserving Pipeline semantics.
Destination file atomicity can use temp-write + flush/fsync/close + atomic replace where
appropriate. Failure removes the temp artifact and does not publish it as successful.

Successful write completion is reported out-of-band through the common `EventSink` as
`WriteResult`; ordinary records continue downstream unchanged. Incremental downstream
delivery cannot roll back later downstream side effects if a subsequent write fails, so
retry/resume correctness relies on the common side-effect/idempotency and
checkpoint/disposition rules from `execution-semantics.md`.

There is no *permanent* public `sink()` terminal in the target API. The interim fluent
`sink()` that shipped with the R3 write-session seam is removed at the R5C clean-break;
useful writer/codec mechanics are reused only behind `WriteNode`.
Reconciliation/destructive write modes are write semantics of the Target/operation
contract; terminality comes from graph position.

## 6. Internal batching uses the single Pipeline batch contract

The earlier separate `BatchPolicy(max_records/max_bytes/max_delay)` target is
superseded. There is one public batch model:

```python
Pipeline(batch=True, batch_size=1000)(items)
```

`batch_size` is invalid without `batch=True`.

Batch representation follows the execution-semantics capability/cost model, **not** a
global Arrow/Polars/Pandas ranking:

```text
candidates = upstream representations ∩ representations the node accepts

1. keep the current representation when accepted
2. prefer a zero-copy/interchange-backed candidate
3. otherwise use the cheapest supported conversion
4. Python objects are the universal fallback
```

Equal-cost ties use a documented deterministic order; that order is a tiebreak, not a
statement that one dataframe library is globally preferred. A forced
unavailable/incompatible `batch_backend=` raises.

Implementation helpers such as:

```python
async def batch_feed(source, *, batch_size) -> AsyncIterator[tuple[T, ...]]: ...
def batch_stream(source, *, batch_size) -> Iterator[tuple[T, ...]]: ...
```

may exist privately for streaming writers/fan-out/adapters, but they do not define
another public batching API. A batch is an ordinary logical value in Pipeline batch
mode; `.map(fn)` therefore receives that batch.

## 7. Sync/async streaming parity

Sync and async implementations should differ primarily in how they wait/cancel, not in
when they materialize or their asymptotic memory behavior.

| Characteristic | Sync | Async |
|---|---|---|
| laziness | same | same |
| logical ordering | same | same |
| memory complexity | same | same |
| side-effect timing | same | same |
| waiting/cancellation | runtime-specific | runtime-specific |

Share runtime-neutral algorithm/state where practical (unique-state, reducers, encoders,
identity derivation), with sync and async adapters around waiting/I/O.

Memory-parity gap (2026-10-29 unboundedness audit, owned by R10's parity audit): the
async URL readers (`async_url_open`/`async_url_read`, `riko/io/_async.py`) buffer
`response.content` whole with no size cap, while sync `Fetch` streams `r.raw`. Tripwire
(strict xfail):
`tests/internal/test_io.py::TestAsyncUrlOpen::test_async_url_open_reads_received_lines_before_the_body_ends`
— the first line of a stalled body is readable in sync but the async read times out
first.

### 7.1 Stream-boundary source normalization

Classify one-item vs many-item sources consistently:

| Input | Normalized as |
|---|---|
| `None` | source invocation / one produced source, not automatically empty |
| mapping | one record |
| primitive / `str` / `bytes` | one item |
| iterable | stream of items |
| async iterable | async stream |
| awaitable | await, then normalize result |

The same Pipeline definition can execute sync or async. One-shot/lazy sources retain
their native replayability semantics; Pipeline immutability does not recreate consumed
sources.

## 8. FeedResult and state propagation

Feed-native sources/parsers may return:

```python
FeedResult(items=..., metadata=..., state=...)
```

Ordinary transforms propagate state/metadata while truthful. Final finite
`FeedResult.state` is only committable after successful completion of `items`; infinite
feeds require explicit incremental checkpoint boundaries.

Per-item provenance remains private in `_ItemEnvelope` and is not surfaced as a second
parser API. Fanout transports that envelope so crossing a split/publish boundary does
not accidentally invent new item identity.

## 9. Pub/sub migration boundary

The existing `send`/`receive` parsers may be made incremental as transitional
implementation work, but R7 consumes those mechanics into the final object-first API and
removes the Python modules:

```python
events = Pipeline.subscribe("events", func=archive)
pipeline = pipeline.publish(events)
```

Canonical Workflow v2 represents that relationship as a `PublishEdge` targeting a
`SubscribeNode`. Attached local subscription branches are execution-owned; users do not
drain them for cleanup. Async buffering/backpressure, branch error handling, isolation,
multiple publishers, completion, and receive-time `func` semantics remain owned by the
fan-out/execution contracts.

`func` is intentionally retained: it executes when an item is received/materialized by
the subscription, which is different from ordinary downstream UDF evaluation timing. Its
return value is discarded and the original item remains the logical stream value.

Pre-R7 streaming fixes must not harden the old DONE/PENDING lifecycle or create a
compatibility API. Once R7 lands, no legacy send/receive runtime/module survives behind
the object-first surface.

## 10. Side effects, identity, cache, and checkpoints

Streaming ports must not invent replay/checkpoint semantics.

- item identity/generation follows canonical `_ItemEnvelope` propagation rules;
- explicit `Pipeline.cache()` owns replay semantics; ordinary streaming helpers do not
  cache results;
- side-effecting `write` uses the centrally derived idempotency key where the
  destination supports it;
- generic persistence uses `FeedState` / `StateStore` / `.checkpoint()`;
- CAS conflicts propagate rather than causing automatic reload/rerun;
- a streaming port cannot advance committed state beyond a failed required handoff.

## 11. Implementation order

This local order is subordinate to `implementation-sequence.md`; it records module
migration order, not a second runtime roadmap:

<!-- planning-slices: Generated by `manage codegen --planning`. Do not edit manually. -->
| Slice | Lands with | Status |
| --- | --- | --- |
| [source-normalization · Source normalization and Feed-native inference tests](#11-implementation-order) |  | Planned |
| [timeout · Lazy timeout that cancels a blocked next item](#11-implementation-order) |  | Planned |
| [streaming-fetch · Streaming async URL body reads](#11-implementation-order) |  | Planned |
| [lazy-operators · Feed-native truncate, filter, union, and uniq](#11-implementation-order) |  | Planned |
| [bounded-reducers · Bounded tail, count, and sum reducers](#11-implementation-order) |  | Planned |
| [send-receive · Send and receive streaming mechanics](#11-implementation-order) | R7.pubsub | Planned |
| [bounded-split · Bounded split implementation](#11-implementation-order) | R7.fan-in | Complete |
| [streaming-write · StreamEncoder and streaming WriteNode](#11-implementation-order) | R5C | Planned |
| [legacy-seams · Other eligible modules and legacy-seam minimization](#11-implementation-order) | R10.cleanup | Planned |
| [batch-representation · Pipeline batch representation optimization](#11-implementation-order) | R8.batching | Planned |
<!-- /planning-slices -->

**source-normalization: Source normalization and Feed-native inference tests.**
Stream-boundary source normalization (§ 7.1) plus the tests that pin which parsers infer
as Feed-native.

Earlier notes call it S0.

**lazy-operators: Feed-native truncate, filter, union, and uniq.** The pass-through
operators `truncate`, `filter`, `union`, and `uniq` become Feed-native, reading and
yielding `_ItemEnvelope`s directly (identity and design notes below). The rewrite also
switches `uniq`'s `limit` window from the last `limit` yielded keys to the last `limit`
seen keys, so a suppressed repeat refreshes its key. That changes v0.77.3 behavior and
needs a CHANGES line when it lands. Its tripwire is
`tests/public/test_modules.py::TestUniq::test_a_suppressed_repeat_keeps_its_key_in_the_window`
(strict xfail), which flips when the rewrite lands. Union's async path still reads its
whole first input before yielding, and drains a secondary input before yielding it;
their tripwires are
`tests/public/test_modules.py::TestUnion::test_an_async_union_streams_its_first_input`
and
`tests/internal/test_modules.py::TestAsyncOperatorLaziness::test_async_union_yields_before_draining_a_secondary_input`
(strict xfails), which flip when the rewrite lands. Closing or failing a union never
closes an `others` stream the caller still holds; its `union` rows in
`tests/public/test_module_close.py::TestModuleClose::test_a_module_closes_what_it_holds`
and `…::test_an_async_module_closes_what_it_holds` (strict xfail, triage 2026-12-09)
flip when the rewrite closes the inputs it stops reading.

Earlier notes call it S1.

**bounded-reducers: Bounded tail, count, and sum reducers.** `tail`, `count`, and `sum`
stay EOF-blocking but hold bounded memory while they read. The sync `count` and `sum`
keyed paths already hold one total per group; their async paths still collect the whole
input until operators stream natively. Today an async `count`, `sum`, or `uniq` runs its
sync parser on the event loop after collecting, so a long input blocks other tasks. When
their async paths land, they read with the `RIKO_YIELD_INTERVAL` pacing clock. That
makes them its third reader after `_gen_paced` (`riko/bado/_aiterutils.py`) and
`coop_reduce` (`riko/bado/itertools.py`), so the clock moves into one shared pacer in
`riko/bado/_backend.py` then (a three-copy helper threshold).

Earlier notes call it S2.

**timeout: Lazy timeout that cancels a blocked next item.** Async `timeout` becomes
Feed-native: it yields each item as it arrives instead of collecting every item until
the deadline (`AsyncTimeoutIterator.__await__` drains through `materialize` today), so
it holds no collected items. The async run also stops a source that is blocked waiting
to produce its next item once the deadline passes, by cancelling the pending read;
today the deadline is checked only between items, so a source that never produces
again never times out. The sync run can stop only between items, so its docstring
keeps saying so.

Earlier notes call it S3.

**send-receive: Send and receive streaming mechanics.** The transitional
`send`/`receive` streaming mechanics fold into the execution-owned publish/subscribe
runtime (§ 9).

Earlier notes call it S4.

**bounded-split: Bounded split implementation.** `split()` runs over bounded
execution-owned fan-out (§ 4).

Earlier notes call it S5.

**streaming-write: StreamEncoder and streaming WriteNode.** A `StreamEncoder` and a
streaming `WriteNode` make `write` a passthrough effect (§ 5).

Earlier notes call it S6.

**streaming-fetch: Streaming async URL body reads.** `async_url_open` reads each
response or file body as its parser consumes it instead of buffering the whole body
first, so a large or slow fetch holds bounded memory and gets read-time backpressure.
Today the handle wraps a buffered, seekable sync copy (`BytesIO` from `_read_bytes` in
`riko/io/_async.py`; "eager-read, lazy-parse" in `IMPLEMENTED.md`), and its callers
(`fetchdata`, `xpathfetchpage`, feed discovery) read it with sync parsers. The rewrite
needs a body those parsers can read without blocking the event loop, keeps a seekable
buffer only where a parser must seek, and keeps `any2dict` choosing its JSON branch
correctly: it reads the remaining byte count off the buffer today, so an async fetch
streams only by size. The open connection then lives as long as the lazy parser holds
the handle, which the lazy async I/O lifetime invariant already requires. The handle's
return type is stable API, so the change needs a CHANGES line when it lands.

**legacy-seams: Other eligible modules and legacy-seam minimization.** The other
eligible modules migrate and the legacy seam shrinks. Closing or failing a `join` never
closes the `other` stream the caller still holds; the `join` rows of the module close
tests that lazy-operators cites (strict xfail, triage 2026-12-09) flip when `join`
migrates.

Earlier notes call it S7.

**batch-representation: Pipeline batch representation optimization.** The internal batch
representation behind the single Pipeline batch contract (§ 6) gets faster.

Earlier notes call it S8.

Identity at lazy-operators (2026-11-11, recorded with R5A): R5A keeps pass-through
operators' per-item identity with an execution-owned identity table that strips each
`_ItemEnvelope` going in and re-attaches it to the same value coming out. The
lazy-operators slice's envelope-native built-in operators receive and yield
`_ItemEnvelope`s directly and so bypass that table; the table remains for extension
composers that still see plain values. The lazy-operators exit: the built-in
pass-through operators run within the ≤10 % provenance overhead budget that R5A holds
processor chains to (R5A allows them about 25 % while the table carries them).

Design note for lazy-operators (traced 2026-11-13): a `value_of` accessor threaded
through the operator decorator's `setup` alone does not reach envelope-native operators.
An envelope would cross five seams: `normalize_input`/`anormalize_input` (`_wrap_item`
would wrap it as `{"content": envelope}`), `setup` → `PreparedModule.resolve_and_cast`
(per-item conf reads the item's fields), every built-in pass-through parser and its
async twin, the `loop_embed_*` path, and `process` → `build_assignment`
(`DotDict.dictize`, `islice`).
`ItemDispatch(item, casted)` is the natural carrier at `setup`; the parsers and
`build_assignment` are the real cost. The lazy-operators slice plugs in at the execution
call site (a node whose interface takes envelopes natively skips `NodeProvenance`), so
the table and fold strategies stay for extension composers. Built-in pass-through
operators already return their input objects and `normalize_item` makes every input
weak-referenceable, so lazy-operators buys overhead, not correctness. The bypass is a
per-interface capability the execution reads at that call site, not a third
`NodeProvenance` strategy (the table and the fold are the complete fallback set), and no
envelope-native interface flag lands before lazy-operators gives it a setter.

Tripwire for lazy-operators and legacy-seams:
`tests/internal/test_modules.py::TestAsyncOperatorLaziness::test_async_truncate_stays_lazy_over_a_long_source`
(strict xfail) probes the seam at `riko/modules/_decorators.py` where an operator
without an `async def` parser materializes its whole async input; today async `truncate`
pulls its whole (finite, counted) source before yielding its first item, while the sync
run is lazy. It flips when `truncate` migrates or the seam goes. The splitter wrapper's
`_arun` has the twin seam (`await materialize(items)` for a plain-`def` parser), pinned
by
`tests/internal/test_modules.py::TestSplitter::test_async_splitter_with_a_sync_parser_streams_a_long_feed`
(strict xfail), which flips when that seam goes.

Closing a bare `truncate`, `uniq`, or `filter` pipe early never closes a source the
caller still holds, sync and async alike: the operator wrapper closes only what it
creates, the parser's result (`maybe_closing(result)` in `_gen`, `auto_close(…, result)`
in `_agen`, `riko/modules/_decorators.py`) and its own normalizer stream when the parser
stops early (`aauto_close(processed, input_)` in `_agen`), never the caller's input, and
a generator parser's frame unwinds without closing it; lazy-operators still owns closing
the input. Input lifetime under execution belongs to the adapter that reads each stream
([execution-semantics.md](execution-semantics.md)). Each lazy-operators Feed-native
rewrite closes the source it stops reading. Tripwires (lazy-operators, strict xfail
tables over the three pipes, triage 2026-11-14):
`tests/internal/test_modules.py::TestOperatorInputClose::test_closing_sync_early_closes_a_held_source`
and `…::test_closing_async_early_closes_a_held_source`; each row flips as its pipe
migrates.

The same seam never yields to the event loop while it drains (`materialize` reads a sync
source through `as_async(cooperative=False)`), so async `forever | truncate` through
`Pipeline` hangs, grows without bound, and ignores a cancel scope (2026-10-29
unboundedness audit: 566 MB after 6 s). The sync run returns at `concurrency=1`, and
since R7.fan-in C6 (2026-12-13) also under `with_execution(concurrency>1)` and the
async run under any explicit `concurrency`: a mapped node's per-item output streams
there instead of being collected first, except under the process executor (2026-11-03
repo-audit triage, async twin found by the 2026-11-14 external audit; the flipped
tripwires are listed under R10 in
[implementation-sequence.md](implementation-sequence.md#r10-feed-native-cleanup-and-parity-proof)).
Tripwire (lazy-operators and legacy-seams, strict xfail, finite source so the suite
never hangs):
`tests/internal/test_modules.py::TestAsyncOperatorLaziness::test_async_truncate_yields_to_the_event_loop_while_draining`.
Until it flips, the async `truncate`/`uniq`/`forever` docstrings say to bound an endless
source with `timeout`, which does checkpoint.

The same seam drains async secondary inputs: async `union` drains its `others` streams
(as are async terminal sub-sources passed as the `format`/`formatted` keywords) before
the operator yields its first item, while the sync run chains them lazily. A strict
xfail in `tests/internal/test_modules.py` marks it for lazy-operators and legacy-seams.

## 12. Definition of done

1. Ordinary Feed-native transforms do not hit whole-source materialization.
2. Inherently EOF-blocking reducers remain bounded-memory where possible.
3. Sync/async laziness/order/memory/side-effect timing match semantically.
4. `split()` uses bounded execution-owned branches, not unbounded tee or whole-source
   copy.
5. `WriteNode` streams through bounded memory, passes records through, emits
   `WriteResult` through the common EventSink, participates in common
   side-effect/idempotency semantics, and the legacy Python `write` module is absent.
6. Public batching is only `Pipeline(batch=True, batch_size=...)`; no `BatchPolicy` or
   `BatchPipe` target remains and no global dataframe-backend ranking is documented.
7. FeedResult metadata/state and private per-item provenance survive streaming ports
   correctly.
8. Legacy `send`/`receive` modules are absent after R7; public pub/sub uses
   `publish`/`subscribe`, and subscriber `func=` retains receive/materialization-time
   semantics distinct from downstream UDFs.
9. Feed-native migration lands with its owning runtime capability; R10 leaves only
   intentionally eager materialization points and legacy-seam cleanup.
10. `async_url_open` reads a body as it is parsed, never buffering the whole body
    before the first item.
