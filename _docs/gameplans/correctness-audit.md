# Correctness audit gameplan

## 1. Mission

The `riko/modules/*.py` documentation sweep (all 52 pipes, standard in
[DOCUMENTATION_STANDARD.md](../DOCUMENTATION_STANDARD.md)) was nominally about
docstrings. In practice most of its value came from *running* each pipe to verify what
the docs claimed, which surfaced a steady stream of real defects — frozen clocks,
fabricated values, unreachable error paths, config keys that did nothing.

Those defects were not module-specific. They are recurring shapes, and the ~55
non-module files under `riko/` have never had the same treatment. This plan carries
the method and the taxonomy forward.

**This is an audit plan, not a rewrite plan.** Every item is "verify by execution, then
fix or record" — not "restructure".

## 2. The method

The sweep's one transferable lesson: **reading code does not find these; running it
does.** Concretely, for each unit under audit:

* Call it with the edge inputs — missing key, `None`, `""`, `0`, unparseable text,
  wrong type — and look at what comes back, not at what the code appears to do.
* Verify every documented default by executing it. Six were wrong in `riko/modules/`,
  including `emit` defaults documented as the opposite of reality.
* Read enumerations at runtime (`[m.value for m in SomeEnum]`), never from a piped or
  truncated `grep`. A truncated grep produced a false claim during the sweep and cost a
  broken working tree.
* Run twice with different `PYTHONHASHSEED` when ordering is involved.
* Diff the sync and async halves of any pair; they drift.
* Use `git log -S"<symbol>"` to distinguish *vestigial* (once worked) from
  *never-implemented* (never read in any commit). The fix differs.

## 3. Defect taxonomy

Each class below was found more than once during the sweep. The example is real, the
detection recipe is what actually found it, and the fix is the pattern that was applied.

### C1 — import-time capture of runtime state

A module-level constant freezes the clock, the environment, or the filesystem at import,
then gets used as if it were live.

* **Found:** `rssitembuilder.DEFAULTS = {"pubDate": NOW.isoformat()}` stamped every item
  with the *process start* time. `datebuilder.SWITCH` froze `today`/`tomorrow`/
  `yesterday`/`now`, so a long-running process resolved `"today"` to the day it booted.
  `exchangerate.PARAMS` reads an API key from the environment at import.
* **Detect:** grep module-level assignments for `NOW`, `TODAY`, `getenv`, `now()`,
  `date.today()`, `Path.cwd()`. Anything that stamps or resolves *data* is suspect;
  epoch-style constants are fine.
* **Fix:** resolve per call. A plain `DEFAULTS` dict cannot hold a lazy value, so the
  call moves into the parser.

### C2 — unreachable or self-defeating code

A guard exists and looks right, but can never fire or repairs nothing.

* **Found:** `datebuilder`'s `raise ValueError("Unrecognized date string")` was dead,
  because `parse_date_string` raises rather than returning `None` — so callers saw
  `dateutil`'s `ParserError` instead. `currencyformat`'s `amount is None` branch was
  unreachable (the cast defaults to `NaN`, never `None`). Best of the set:
  `def_itemgetter`'s `if isnan(casted): casted = default` — where `default` *was* `NaN`,
  so it replaced NaN with NaN and `float` sorts silently returned input order.
  A second shape is the repair that is computed and then thrown away:
  `get_regex_rule` filtered a raw rule down to the dataclass's fields and called
  `RegexConfRule(**filtered)` without assigning it, so `rule` stayed a dict and the next
  line raised `AttributeError`. The suite missed it because every test reaches that
  function with a dataclass already — the dict branch had no coverage at all.
* **Detect:** branch coverage over the test suite; `git log -S` on the symbol; and for
  every guard, ask what value the remedy actually resolves to at runtime. When a
  function branches on input *type*, check that both branches are exercised — an
  untested branch is where this class hides.
* **Fix:** make the guard's remedy come from a different source than the problem.

### C3 — declared but never read

Config keys and parameters that exist in types, defaults, and docs but no code reads.

* **Found:** `regex.convert` (in `DEFAULTS`, in `RegexConf`, in four doctests — never
  read in any commit), `regex.singlematch`, `send.name` (copy-pasted from `receive`,
  and `Required`). The inverse also occurs: `urlbuilder.param` was documented optional
  but `extract` made it mandatory.
* **Detect:** for each key in `riko/types/modules.py`, grep for `objconf.<key>`,
  `rule.<key>`, `conf["<key>"]`, `kwargs.get("<key>")`. Then round-trip the other way:
  call the pipe *without* each documented-optional key. Grep the whole repo, not just
  `riko/` — `make_regex_conf_rule` looked dead until `tests/pyworkflows/` turned up ~50
  callers.
* **Fix:** delete — but see **C9** first.

### C4 — silent fabrication

The unit succeeds and returns a plausible-looking value instead of signalling absence.
The most dangerous class, because pipelines built on it look correct.

* **Found:** a missing date formatted as `01/01/1970 00:00:00`; a missing amount as
  `'$NaN.00'`; a missing `base` as the url `'None?s=gm'`; `"30 minutes"` parsed as
  *00:30 today* rather than now+30m; `geolocate`'s canned records for any input
  (see [enrichment-modules.md](enrichment-modules.md) § 6b).
* **Detect:** feed each unit a missing/`None`/garbage input and ask whether the output
  is distinguishable from real data. `""` and `NaN` are self-evidently empty; an epoch
  date, a `0`, or a canned record are not.
* **Fix:** degrade to the type's empty value (`""`) where the pipe emits text, to a
  detectable sentinel where it emits numbers, or raise a pipe-named error when the data
  contract cannot survive. Match the neighbours — see § 4 of
  [enrichment-modules.md](enrichment-modules.md) for the text-vs-numeric split.

### C5 — third-party errors leaking

An exception from a dependency escapes with a message that names neither riko nor the
offending config.

* **Found:** `slugify` with `separator=None` raised
  `TypeError: replace() argument 2 must be str, not None` from inside `python-slugify`;
  `dateformat` raised `AttributeError: 'NoneType' object has no attribute 'strftime'`.
* **Detect:** call every boundary that hands user config to a dependency with `None`
  and with a wrong type.
* **Fix:** the house pattern is `require_conf_key`/`require_arg` for programming errors
  (`TypeError: the 'x' pipe requires the 'y' conf key`) and `logger.warning` + degrade
  for data conditions. Never let the dependency's own message be the user's error.

### C6 — duplicated logic where one copy is weaker

* **Found:** `datebuilder` reimplemented a two-unit subset of `cast_datetime`'s
  relative-date parsing, with bare `timedelta` instead of `relativedelta`, and let
  everything it did not handle fall through to `dateutil`. Deleting it in favour of
  delegation *gained* `"next week"`/`"last month"` and fixed month arithmetic.
* **Detect:** look for two functions sharing a vocabulary (`today`, `days`, `weeks`).
  Compare their capability matrices, not their code.
* **Fix:** delegate to the richer implementation and move any capability the weaker one
  uniquely had *into* it, rather than keeping both.

### C7 — doc/runtime drift

* **Found:** `rssitembuilder` documented and FAQ-listed as a `source` while its runtime
  metadata said `transformer`; `tokenizer.emit` documented `False`, actually `True`;
  `dateformat.async_pipe` nesting `assign`/`field` inside `conf` where they are not
  read; `subelement`'s module docstring instructing a `path` that never matched.
* **Detect:** compare `get_module_metadata()` against `docs/FAQ.rst` and the docstrings;
  execute every documented default.
  The harder variant is **consensus drift**, where nothing disagrees: `urlbuilder`'s
  runtime metadata and the FAQ both said `transformer` and agreed with each other, so no
  cross-check could flag it — yet it is conf-driven, works with no input item, and is
  the twin of `itembuilder`/`rssitembuilder`, both sources. Only comparing it against
  *sibling modules of the same shape* surfaced it.
* **Detect:** compare `get_module_metadata()` against `docs/FAQ.rst` and the docstrings;
  execute every documented default. Then ignore all three and ask what the module
  actually is, by comparison with its nearest sibling.
* **Fix:** decide which side is right by behaviour, then correct the other. Prefer
  fixing the code when the docs, the FAQ, and a sibling module all agree against it.
  Reclassifying a processor as a source changes its `assign` default to `"content"` and
  moves it between discovery buckets, so it needs `gen-names`, the golden `_SOURCES` set
  in `tests/internal/test_codegen.py`, and the FAQ's module table and
  `list_modules(category='source')` count.

### C8 — non-determinism

* **Found:** `tokenizer`'s `dedupe` used a `set`, so token order changed with
  `PYTHONHASHSEED`; `NaN` sort keys made `sorted()` return input order.
* **Detect:** run under three `PYTHONHASHSEED` values; grep for `set(` in any path
  whose output order is observable.
* **Fix:** `dict.fromkeys` to dedupe in order; an orderable filler for sort keys.

### C9 — dataclass vs TypedDict before removing a field

**Check this before acting on C3.** A `TypedDict` is inert, so deleting a member is a
type-level change only. A `@dataclass` validates, so deleting a member turns
"silently ignored" into `TypeError: __init__() got an unexpected keyword argument` for
any existing config still carrying it.

* **Found:** removing `singlematch` from `RegexConfRule` (a dataclass) broke two real
  Yahoo Pipes fixtures. `send.name` and `regex.convert`, both `TypedDict` members, came
  out cleanly.
* **Fix:** for a dataclass, either strip the key from the fixtures/exports first and
  accept that stale configs now raise, or keep the field and mark it — the codebase's
  existing pattern is `SortConfRule.cast: bool = False  # Not implemented`.
* **Better: make the boundary tolerant.** Any `SomeDataclass(**raw_dict)` turns an
  unrecognized key into a hard failure. `get_regex_rule` now filters to
  `{f.name for f in fields(RegexConfRule)}` first, so an export carrying an option riko
  never implemented still loads. Audit every such construction — `grep -rnE
  "[A-Z][A-Za-z]+\(\*\*[a-z_]+\)" riko/` currently finds `_strutils` only, but the
  same shape will recur wherever raw config meets a dataclass.

### C10 — omitted conflated with an explicit `None`

A call site that never mentioned a parameter is indistinguishable from one that passed
`None`, so the "default" path overwrites state the caller meant to keep, or invents a
criterion the caller never supplied.

* **Found:** `PyPipe.__call__` writes `conf=None`/`context=None`/`inputs=None` into
  `self.kwargs` for every kwarg the caller omitted (§ 8 **R2**); `get_skip` does
  `if text := str(_skip.get("text")):`, so an absent `text` becomes the truthy literal
  `"None"` and starts matching real content (**R12**); `listize=True` skips falsey
  pieces because the guard is `if pieces and opts.get("listize")` (**R13**);
  `gather_results` filters `r is not None` to mean "not finished" (**R7**).
* **Detect:** for every `x or default` / `if x:` / `str(x)` over a user-supplied value,
  ask what `0`, `False`, `""` and a deliberate `None` do. Call each entry point twice —
  once omitting the argument, once passing `None` — and diff the results.
* **Fix:** a module-level sentinel, the house `MISSING` sentinel in
  `riko/base/_sentinels.py` (see `CLAUDE.md` § "Absent field ≠ present-`None`"). Never
  let `None` carry two meanings; never let truthiness stand in for presence.

### C11 — a lazy stream consumed eagerly

The unit is documented as streaming, and the sync happy path over a list looks right,
but an iterator input is drained before the first output appears — so an unbounded
source hangs and a large finite one is retained whole.

* **Found:** keyed `join` builds `product(stream, other)`, and `itertools.product`
  tuples **both** inputs, so the primary stream is materialized even though the module
  contract says `other` is the replayed side (§ 8 **R3**); async `send` appends every
  item to `sent` and returns `iter(sent)` after `complete` (**R4**); the non-memoized
  text branch of `_io.opener` requests with `stream=False` and then reads `r.raw`
  (**R1**); `AsyncTimeoutIterator` only checks its deadline *between* `anext` calls, so
  a stalled source is never bounded (**R14**).
* **Detect:** feed the unit `itertools.count()` (or any generator that logs each pull)
  and assert a first output arrives. Assert on *time to first item*, not just on the
  final list. Grep for `product`, `list(`, `sorted(`, `tuple(` on the primary stream.
* **Fix:** retain only the side the contract says is retained, and yield inside the
  loop. Where a deadline is involved, bound the *await* (an AnyIO cancel scope with the
  remaining deadline), not the interval around it.

### C12 — sync/async divergence

The pair shares a name, a docstring and a config, but the two halves resolve values,
bound waits, or release resources differently — so a pipeline behaves differently purely
by execution mode.

* **Found:** sync `send` yields as it publishes while async `send` buffers (**R4**);
  `async_url_open` decodes with the caller/default encoding and ignores the HTTP charset
  while `async_url_read` ignores its explicit `encoding` and returns `response.text`,
  and `fetchpage.async_parser` never forwards `objconf.encoding` at all (**R15**);
  sync `receive` honors `max_wait` and async does not
  ([execution-semantics.md § 7.1](execution-semantics.md#71-async-receive-timeout)).
* **Detect:** run the same conf through `pipe` and `async_pipe` and diff the outputs,
  including on the edge inputs of § 2. Diff the two implementations side by side — the
  divergence is usually one missing argument, not a different algorithm.
* **Fix:** one resolution order, stated once and shared. For encoding that order is
  explicit conf → response charset → `ENCODING` default; for waits it is the same
  `on_timeout` policy on both sides.

## 4. Scope — the un-swept surface

`riko/modules/` is done. Group the rest by risk, highest first.

| Area | Files | What to look for |
|---|---|---|
| Cast & coercion | `cast.py`, `_iterutils.py`, `dates.py`, `_date_utils.py` | **C4** above all — this layer decides what a missing value becomes, so its defaults propagate everywhere. **C2** in every guard. |
| Types & config | `types/*.py` | **C3** exhaustively, then **C9** before deleting. Doc-hint defaults (`= 5`) that disagree with the module's real `DEFAULTS`. |
| Parsing & IO | `parsers.py`, `_io.py`, `_rssutils.py`, `_strutils.py`, `autorss.py`, `_reencode.py` | **C5** (lxml, requests, feedparser), **C4** on malformed input. Note `_strutils.make_regex_conf_rule` is *not* dead — it has ~50 callers in the hand-written `tests/pyworkflows/*kazeeki*.py`, which is itself worth a look: those import a **private** module, so `_strutils` is effectively part of the pipeline-authoring surface. |
| Core runtime | `collections.py`, `_decorators.py` (already partly covered), `context.py`, `dotdict.py`, `_objectify.py` | **C7** against `RUNTIME_CONTRACT.md`, **C2** in the assignment/lifecycle guards. |
| Async | `bado/*.py`, `_pubsub/*.py` | **C6** against AnyIO (owned by [bado-anyio-alignment.md](bado-anyio-alignment.md)), sync/async behavioural parity. |
| Extension & CLI | `ext/*.py`, `cli/*.py`, `compile.py`, `topsort.py` | **C3**, **C7**. Known: `describe_module` shipped with three always-`None` fields because nothing exercised them. |

## 5. Phases

* **A0 — config-key census.** Mechanical and highest value per hour: every key in
  `types/modules.py` cross-checked against its readers, and every doc-hint default
  against the module's `DEFAULTS`. Produces a delete/keep/fix list. Apply **C9** per
  row.
* **A1 — cast & coercion.** The `CAST_SWITCH` defaults, `_resolve_default`, and every
  guard in `_iterutils`. Carries the open decision in
  [enrichment-modules.md](enrichment-modules.md) § 6c (settable timezone).
* **A2 — parsing & IO boundaries.** C5 sweep over every dependency call; decide
  whether `_strutils` helpers used by hand-written pipelines belong on a public surface.
* **A3 — core runtime.** Behaviour verified against `RUNTIME_CONTRACT.md` §§ as written,
  not as remembered.
* **A4 — async parity.** Sequenced after / with `bado-anyio-alignment.md`.
* **A5 — extension & CLI.**

Each phase lands with: fixes for unambiguous defects, a `docs/CHANGES.rst` entry per
behaviour change, a regression test *verified to fail before the fix*, and a
`CLAUDE.md` invariant for anything a future reader would otherwise "clean up" back.

The § 8 register is the concrete work list for these phases — each row carries the
phase that owns it. The three **P0** rows do not wait their turn: they gate the
`features` → `main` merge
([release-readiness § 9.1](release-readiness.md#91-merge-gate-features--main)).

## 6. Testing posture

The sweep settled three test kinds; keep them distinct, because they fail for different
reasons and want different responses.

* **Regression** — pins a fixed bug. Must be verified failing before the fix.
* **Tripwire** — pins behaviour that is *correct today* but that a planned change could
  silently break. Simulate the planned change to prove the tripwire catches it.
* **Characterization** — pins behaviour that is *wrong today* and slated to change, so
  the change cannot slip through a green suite. Its docstring must say it should be
  **updated, not deleted**, when the behaviour changes.

Do not pin behaviour that is merely arbitrary (tie order among equal sort keys); that
cements what a fix means to change.

## 7. Definition of done

1. Every config key declared in `types/` is read, or deleted, or marked unimplemented.
2. No unit fabricates a value indistinguishable from real data on missing input.
3. No dependency's exception reaches a user without a riko-owned message.
4. No module-level constant captures runtime state used as if live.
5. Output order does not depend on `PYTHONHASHSEED`.
6. Documented defaults match executed defaults, repo-wide.
7. Each fix has a regression test that was verified to fail beforehand.
8. Every § 8 register row is resolved one of three ways: **fixed** (with a regression
   test per #7); **downgraded** to an accepted behaviour pinned by a characterization
   test that says what would change it; or **deferred** to a named owning gameplan —
   guarded by a strict-xfail tripwire that flips to XPASS (failing the suite, forcing
   its removal) when that owner lands, or, where no meaningful tripwire can precede the
   owning refactor (e.g. a class the refactor deletes), recorded as a known-live defect
   in the merge gate
   ([release-readiness § 9.1](release-readiness.md#91-merge-gate-features--main)).
9. No unit that documents streaming drains its primary input before the first output.

## 8. Open defect register — `features` branch audit

A static correctness pass over the **non-module** runtime (I/O, wrappers, compiler,
sync/async execution, parsing, extension resolution) on `features` as of 2026-08-23.
It is the first evidence that § 4's ranking was right: nearly every row lands in an
un-swept area, and none of them break a happy-path test. Each row below was
**re-verified against the tree on 2026-08-23** — the audit's own claims got the § 2
treatment before being written down, which is why two of its findings are recorded
here as *not reproduced*.

`Class` is the § 3 taxonomy; `Phase` is § 5; `Owner` is the gameplan that holds the
design when the fix is more than a local repair.

The register is runtime **defects** only. The dead `riko/data/` files and the two-shape
`Region` TypedDict are a **C6** redundancy/clarity item, not a defect (nothing
misbehaves), so they are tracked by [reference-data.md](reference-data.md) and stay off
this register and out of the merge gate.

| # | Pri | Where | Defect | Class | Phase | Owner |
|---|:---:|---|---|:---:|:---:|---|
| R1 | ~~P0~~ **fixed** | `_io.py:271` | Non-memoized **text** fetch requested with `stream=False` (`stream=binary`) then read the already-consumed `r.raw`. Reproduced against a local server: it does not return an empty body, it raises a bare `StopIteration` from meza's `Reencoder.__init__` straight out of `Fetch` (uncaught — neither `RequestException` nor `URLError`). Fixed by `stream=not memoize`; regressions in `tests/internal/test_io.py`, verified failing first. | C11 | A2 | — |
| R2 | ~~P0~~ **fixed** | `collections.py:519` (deleted) | `PyPipe.__call__` writes every omitted kwarg into `self.kwargs` as `None`, and never syncs `self.conf`/`self.context`/`self.inputs` — so `p(assign="x")` drops the constructor `conf`, and `p(conf=new)` leaves `p.conf` disagreeing with what executed (`_prime` reads the attributes, `__call__` reads the kwargs). **Decided 2026-08-24: not patched here** — the `Pipeline`/`Execution` split deletes the class, so the fix is immutable reconfiguration in the new API, not a sentinel on a doomed one. **Fixed by removal 2026-10-02 (`69b8bec6`, v1-cutover step 4):** the class is gone, step configuration is fixed when declared, and composition derives a new immutable `Pipeline`. The sentinel corollary (omitted ≠ explicit `None`) now binds `with_execution(...)`, the open R4B deliverable. | C10 | — | [MILESTONES § split](../MILESTONES.md) (rules + exit tests) · [release-readiness § 9.1](release-readiness.md#91-merge-gate-features--main) |
| R3 | ~~P0~~ **fixed** | `join.py:124,129` | `product(stream, other)` tuples **both** inputs, so the primary stream was materialized despite `other` being the documented replayed side; `join(count(), other)` never emitted. The keyless natural join had the **same** defect one level down — `meza.process.join` is `map(merge, it.product(left, right))` — so both branches were fixed: `others = list(...)` + a nested lazy loop; `meza.process.join`/`itertools.product` no longer imported. Output order unchanged. Regressions in `tests/public/test_modules.py`, verified failing first (they hung). They assert **bounded** consumption, not zero: the operator wrapper reads one item ahead of the parser. | C11 | A3 | [feed-native § 2](feed-native-streaming.md#2-per-module-migration-audit) |
| R4 | P1 · **partly fixed** | `send.py:80` | `async_parser` buffers into `sent` and returns `iter(sent)` after `complete`; sync `parser` yields per item. Unbounded sources never return, finite ones duplicate the stream in memory — on the one pipe whose purpose is lazy fan-out. **Two adjacent defects fixed 2026-08-24:** (a) `complete` sat *after* the loop, so a `ReceiverUnavailableError` from `publish` skipped it and every healthy receiver blocked forever on a channel nobody would close — now in a `finally`; (b) the loop was a sync `for`, so the `AsyncIterator` that `operator.aparse`/`setup` legitimately produce raised `TypeError: 'async_generator' object is not iterable` — now iterated via `bado.itertools.async_iter`. Both regressions in `tests/internal/test_modules.py::TestAsyncSend`, verified failing first (a hung to the timeout marker, b raised). **The buffering itself is deferred to F1, not A4** — yielding lazily requires `async_parser` to be an async generator, and the operator wrapper's post-parser path is sync-only *and fails silently*: an async gen isn't awaitable (`_decorators.py:1050`), so `isinstance(stream, Iterator)` is `False`, `build_assignment` (`_assignment.py:110`) takes its `else` branch and emits the generator **object** as a single item. Guard test landed as a `strict` xfail so it flips when F1 lands. | C11 · C12 | ~~A4~~ **F1** | [fanout-topology § 14.1](fanout-topology.md#141-migration-staging-boundary) |
| R5 | P1 | `compile.py:302` | `pythonise` replaces four characters and ASCII-`replace`-encodes, so `"class"`, `"my module"`, `"foo.bar"`, `"1st"`, `"café"` all survive into generated source as identifiers. A pipeline that runs through `build_pipeline` can fail to compile. `ext/codegen.py:59`'s `enum_member_name` already does this properly. | C6 | A5 | [module-enums § one identifier sanitizer](module-enums.md#one-identifier-sanitizer-r5) |
| R6 | ~~P1~~ **fixed 2026-09-01** | `_serialize.py:231` | The unsupported check was shallow (`_UNSUPPORTED in hashable_args`) while `_to_hashable` substitutes **recursively**, so `cached({"x": Opaque()})` called the wrapped function with `{"x": _UNSUPPORTED}` and every `Opaque()` collapsed onto one key. Fixed by propagating `_UNSUPPORTED` upward in `_to_hashable` (a container with any unsupported child hashes to `_UNSUPPORTED`), so the shallow call-site check now catches nested cases. Regression in `tests/internal/test_values.py::TestReprCache::test_nested_unsupported_bypasses_cache_and_reaches_fn`, verified failing first. | C4 | A3 | — |
| R7 | ~~P1~~ **fixed** | `bado/_util.py:68` | `gather_results` returned `[r for r in results if r is not None]`, so a legitimate `None` result was dropped and the list no longer aligned with its inputs. Fixed with the house `MISSING` sentinel (`riko.base._sentinels`): unfilled slots are `MISSING` and the filter is `r is not MISSING`, so `None` results are preserved. No production caller (only the pub/sub collection test); regression in `tests/internal/test_stream_helpers.py::TestGatherResults::test_gather_results_preserves_none_positions`. The eventual replace/delete stays owned by bado-anyio. | C10 | A4 | [bado-anyio § 2](bado-anyio-alignment.md#2-helper-audit-all-confirmed-present-in-the-current-tree) (still slated for replace/delete) |
| R8 | ~~P1~~ **fixed** | `_reencode.py:66` | `read(n)` was `islice(self.stream, n)` — `n` *iterator elements*, not characters/bytes, so `read(1)` over a chunk iterator returned a whole chunk. Fixed with a character/byte remainder buffer: `read(n)` pulls chunks (rejoined with `join_char`) into `self._buffer` until it holds `n` units, returns `buffer[:n]`, and carries `buffer[n:]` forward. `read(0)`→empty and drain (`None`/negative) preserved. Regression in `tests/internal/test_io.py::TestReencode::test_char_count_preserves_remainder`, verified failing first. | C7 | A2 | — |
| R9 | P1 | `fetchtable.py:91,134` | The module advertises xls(x)/mdb/dbf/sqlite, but both halves open the resource as **text** (`Fetch(url, encoding=…)` / `async_url_open(url, encoding=…)`) before handing it to `meza.io.read`. An xlsx is a zip; decoding it first cannot work. Needs format-dependent binary handling. **Strict-xfail tripwire** landed: `tests/public/test_fetch_modules.py::TestFetchtable::test_fetchtable_reads_sqlite_fixture` (sqlite half proves the binary-as-text defect; xlsx has no writer in the env), flips to XPASS when connectors.md lands. Re-probed 2026-10-13: the first failure is now a `TypeError` (the csv-only `delimiter` option reaches meza's sqlite reader) ahead of the text-mode open, so the tripwire pins both (`raises=(TypeError, UnicodeDecodeError)`). Until it lands, `fetchtable.py`'s module, `parser`, and `pipe` doctests are identical to `csv.py`'s because only the CSV reader works (`async_pipe` differs by option: `sanitize: False` vs `has_header: False`, 2026-11-14); the landing change gives them a non-CSV fixture (audit 2026-11-10). | C7 | A2 | [connectors.md](connectors.md) |
| R10 | P1 | `fetchdata.py:82,124` · `fetchtable.py:96,137` | `splitext(url)[1]` runs against the whole URL, so `…/export.json?token=abc` mis-detects. Want `splitext(urlparse(url).path)[1]`. Disproportionate for signed/authenticated export URLs — exactly the API-automation direction riko is moving in. **Strict-xfail tripwire** landed: `tests/public/test_fetch_modules.py::TestFetchdata::test_query_string_does_not_defeat_extension`, flips to XPASS when connectors.md lands. | C4 | A2 | [connectors.md](connectors.md) |
| R11 | ~~partly fixed~~ **fixed** | `dates.py:92` · `_date_utils.py:107` | `tt_to_datedict` derived `_tzinfo` from the tuple but computed `"utime": timegm(tt)`, and `timegm` reads the fields as UTC — an aware `+03:00` timestamp got the 12:00-UTC epoch. **Fixed:** `utime` now builds an aware datetime (`dt(*tt[:5], min(tt[5], 59), tzinfo=_tzinfo or UTC)`) and calls `.timestamp()`; regression in `tests/internal/test_values.py::TestDatetimeToDatedict::test_keeps_the_moment_offset_and_zone`, verified failing first. **Second half fixed 2026-09-03:** `gen_tzinfos` no longer snapshots `dt.now()` (it samples a fixed Jan+Jul `2020` instant so both a zone's standard and daylight abbreviation are captured regardless of import date) and resolves ambiguous abbreviations first-wins over a US-centric `_PREFERRED_ZONES` prefix, so `CST` is US Central (UTC-6), not Asia/Taipei (UTC+8). Regressions in `tests/internal/test_values.py::TestParseDateString::{test_ambiguous_cst_resolves_to_us_central,test_tzinfos_capture_both_standard_and_daylight_names}`, verified failing first (CST parsed as +8h). | C4 · C1 · C8 | A1 | — |
| R12 | ~~P2~~ **fixed** | `parsers.py:778` | `if text := str(_skip.get("text")):` turned an absent criterion into the literal `"None"`, so `{"content": "none available"}` could be skipped by a rule that specified only `field`. Fixed by reading the raw value first (`text = str(raw) if raw is not None else ""`) so an absent `text` takes the field-presence branch; an explicit empty `text` still does too. Regression in `tests/internal/test_parsing.py::TestGetSkip::test_get_skip` (row `field-follows-presence-not-text`), verified failing first. | C10 | A2 | — |
| R13 | ~~P2~~ **fixed** | `_prepare.py:141` | `if pieces and opts.get("listize")` meant `0`/`False`/`""` stayed scalars under `listize=True`, which the `listize + objectify` path then tried to iterate. Fixed to `if opts.get("listize") and pieces is not None` — branches on the option and special-cases only `None` (preserved, since `listize(None)==[]` may not be wanted here). Regression in `tests/internal/test_modules.py::TestPrepare::test_listize_wraps_falsy_extracted_value`, verified failing first. | C10 | A3 | — |
| R14 | P2 | `timeout.py:99` | `AsyncTimeoutIterator.__anext__` checks the clock either side of `await anext(...)`, so a source that stalls forever is never bounded — the deadline holds only while items keep arriving. Needs a cancel scope carrying the **remaining** deadline. **Strict-xfail tripwire** landed: `tests/internal/test_modules.py::TestAsyncTimeoutIterator::test_timeout_interrupts_a_stalled_source` (asserts elapsed, not content — content is `[{"x": 0}]` both today and post-fix), flips to XPASS when execution-semantics § 7.2 lands. | C11 · C12 | A4 | [execution-semantics § 7.2](execution-semantics.md#72-a-blocked-anext-must-not-outlive-the-deadline) |
| R15 | P2 | `bado/io.py:114,131` · `fetchpage.py:96` | `async_url_open` decodes with the caller/default encoding and ignores the HTTP charset; `async_url_read` ignores its explicit `encoding` for HTTP and returns `response.text`; `fetchpage.async_parser` forwards no encoding at all. Four paths decode the same bytes four ways. **Strict-xfail tripwire** landed: `tests/internal/test_io.py::TestAsyncUrlOpen::test_async_url_open_honors_content_type_charset` (async-HTTP charset half; `async_url_read`/`fetchpage` halves remain uncovered), flips to XPASS when bado-anyio § 2c lands. Line-ending half: sync keeps a `\r` beside a `\n` that async translates — strict-xfail `tests/internal/test_io.py::TestAsyncUrlOpen::test_sync_and_async_decode_line_endings_alike`. | C12 | A4 | [bado-anyio § 2c](bado-anyio-alignment.md#2c-encoding-resolution-precedence-syncasync-parity) |
| R16 | ~~P3~~ **fixed** | `csv.py:93,135` · `fetchtable.py:94,135` | `seekable()` documents that its spooled replacement leaves the original open, but both callers `auto_close`d the spool only — the HTTP response leaked when `has_header=False`. Fixed by making `auto_close` variadic and passing **both** the spool and the original fetch (`auto_close(content, source, f)` / `(…, source, r)`); the leak surfaced only on py314 (`ResourceWarning`). Cross-version regression in `tests/internal/test_modules.py::TestCsvParser::test_csv_headerless_closes_original_source` (spies the original's `close`). | C2 | A2 | — |
| R17 | ~~P3 · deferred~~ **resolved** | `compile.py:936` | *Not reproduced.* `parse_dag` on an empty module list was reported to reach `module_ids[-1]`, but DAG expansion appends the terminal `output` node unconditionally, so it returns just `{_OUTPUT}` with no wires (verified). The paths diverge: the **full-pipe-def** path *does* reject empty input — `parse_pipe_def`/`build_pipeline` on `{"modules": [], "wires": []}` raises `IndexError` at `compile.py:936` (`module_ids[-1]` over an empty topological sort), pinned by `MALFORMED["empty"]` — while the **DAG** path silently yields output-only. **Strict-xfail tripwire** landed: `tests/internal/test_compile.py::test_convert_dag_empty_modules_raises` (asserts `convert_dag({"modules": []})` raises; is **retired**, flips when a rejection lands). A clean typed rejection + a single validation front-door that makes both paths reject identically is a schema-validity decision **deferred to the Workflow v2 spec** — its extensibility §3.1 `normalize_workflow() -> validate` boundary is that front-door, and §3.2 requires an unambiguous leaf (an empty graph has none), so empty-input rejection is native there; today's `parse_dag`/`_INPUT`/`_OUTPUT` format is the legacy v1 §3.4 normalizes away. Topology is now interpreted once into the immutable `GraphIndex` (`parse_pipe_def`); the empty case still surfaces `IndexError` via `module_ids[-1]` over the empty `order` (behavior preserved), and that index is the structural seam the §3.1 front-door validates over — see [§3.11](extensibility.md#311-reuse-of-the-shipped-graph-index). Recalibrate the tripwire from `IndexError` to the spec's chosen error (CLI surface: cli.md `riko pipeline validate`) when it lands. **Resolved at cutover step 3 (2026-09-29):** the bare-bones DAG (`PipeDag`) reader is now `Workflow.parse`, which routes through the canonical `normalize_workflow` → `validate` boundary, so an empty DAG raises `InvalidPipelineError("workflow has no nodes")` on the same front door the full-document path uses — the two no longer diverge. The tripwire `tests/internal/test_compile.py::test_convert_dag_empty_modules_raises` is **retired**; the behavior is guarded by the regular test `tests/public/test_workflow_documents.py::TestPipeDag::test_parse_rejects_invalid_pipe_dags` row `empty-modules`. | — | A5 | [extensibility §3](extensibility.md#3-canonical-workflow-v2-specification) |
| R18 | P3 | `riko/runtime/_module_registry.py` `is_compatible` | `name.startswith(("pipe_", "pipe:"))` rejects the name for the module registry, so the dispatcher routes it to the workflow resolver unconditionally and a registered **leaf** extension named `pipe_transform` can never resolve through `ModuleRegistry` (the miss raises `UnsupportedModuleError`). Either reserve the prefixes at registration time or try registered modules first. **Strict-xfail tripwire** landed: `tests/internal/test_resolution.py::TestResolverDispatcher::test_runtime_registered_pipe_prefixed_module_resolves`, flips to XPASS when extensibility § 24 lands. | C7 | A5 | [extensibility § 24](extensibility.md#24-module-registry-and-plugins) |
| R19 | ~~open question~~ **fixed** | `filter.py:76` | `NUMERIC_OPS = {"atmost", "atleast"}` excluded `greater`/`less`, so they compared string operands lexicographically (`"10" < "9"`) — an asymmetry with `atleast`/`atmost`, which already coerced numeric strings. **Decided 2026-09-03 (type-aware, matching Yahoo Pipes' numeric inference + jq/JMESPath):** an `_ordered` comparator wraps the four ordered ops (`greater`/`less`/`atleast`/`atmost`) and compares numerically when **both** operands coerce to `Decimal`, else lexicographically over both as strings — never raises, preserves legitimate string ordering. The characterization test was **updated (not deleted)** into a regression: `tests/public/test_modules.py::TestFilter::test_filter_ordered_compare`, verified to differ from the old lexicographic result. Tier 2 (an optional per-rule `type` hint to disambiguate version-like strings, SQL/pandas-style) is a deferred **enhancement**, not a defect. | C4 | A3 | — |

**What the shape of this register says.** The finite/list/file-fixture paths are
covered; the defects cluster in iterator exhaustion, unbounded streams, falsey values,
nested objects, real HTTP behaviour, binary formats, and sync/async parity — which is
precisely the coverage gap
[testing.md § 2b](testing.md#2b-regression-batch-from-the-branch-audit) now owns.
