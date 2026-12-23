# Test-suite layering gameplan

> **Scope:** the durable *ownership* rule for the four test layers and the concrete
> fix/remove/consolidate work to get there. The layering shipped as **P13**
> ([§ P13](#p13-public-typing-and-internal-test-split), history in
> [MILESTONES.md](../MILESTONES.md) "P13"); open work is in [§ Slices](#slices).
>
> **Provenance.** Audited the full test surface at a `features`-branch working state
> on 2026-08-19 (pytest then collected `tests`, `riko`, `README.rst`, and `docs`,
> with both Python-module and `*.rst` doctests enabled). One item is **already done**:
> the standalone `tests/public/test_fluent_discovery.py` was dropped as part of P9A and
> its coverage folded into `public/test_collections.py` (since removed;
> `TestModuleNameEnum`) and `public/test_modules.py` — where that file is named below,
> read it as "the discovery coverage that now lives in those two files." Everything else
> in the audit still maps onto the current tree.

## 1. The ownership rule (the durable principle)

Consolidate aggressively, but **not by chasing test count**. One test owner per
contract:

> **Doctests** own documented happy paths. **Public tests** own API-boundary behavior
> and edge cases. **Internal tests** own generator mechanics, drift guards, and failure
> modes. **Functional tests** own cross-layer fixture and CLI integration.

The boundary with `manage lint` is just as fixed: pytest input is Python, runtime, and
API behavior plus the generators' and linters' own mechanics over fixture text, while
`manage lint` owns repository consistency (doc and Markdown freshness, citation checks,
import architecture). A tracked Markdown or prose file is never pytest input: a check
that a doc edit would fail belongs in `manage lint --docs`, so the suite cannot go red
over documentation. Generated Python compared against its generator stays a pytest drift
guard. The same boundary holds against every other CI gate: a regression that
`--check-types`, test collection, or a tox leg already fails is not a pytest owner's
job, and a test proves a riko contract, never that Python or a library (attrs
`frozen`, `pickle`, `json`) behaves as documented. The type checker owns a case only
when its static error and the runtime exception come from one declaration (an attrs
`frozen` field, an attrs or Python signature); a hand-written runtime guard is a riko
contract pytest keeps even when the call site also needs a pyright ignore.

Because pytest executes doctests in Python modules, `README.rst`, and `docs/*.rst`, the
README/FAQ already exercise string-based `SyncPipe` construction and `list_modules()`
filtering — so new tests do not re-prove those string paths. The biggest net improvement
is **making each layer have one clear job**, not shrinking the suite.

## 2. Highest-priority findings (fix before deciding redundancy)

These are real test bugs — coverage that looks stronger than it is. Fix them first.

1. **`tests/functional/test_basics.py` — `_load()`/`_aload()` discard `value`/`check`.**
   (Fixed; the helpers were merged on 2026-10-13.) Both accept `value`/`check` but
   hard-code the defaults when delegating:

   ```python
   def _load(self, items, pipe_name, value=0, check=1):
       ...
       _check_results(pydeps, items, pipe_name, value=0, check=1)  # ignores args
   ```

   So `self._load(items, pipe_name, 25, 0)` never verifies `< 25`/`== 25` — it always
   verifies the default `> 0`. The async twin had the same bug. A large part of the
   legacy functional suite is weaker than it looks.
   **Fix this before pruning any pipeline tests.**

2. **`tests/functional/test_pipeline.py` was not a test module** (since removed). It
   contains a generated `pipe_testpipe1()` implementation and no `test_*` functions.
   **Remove or relocate** it to the generated-pipeline fixture area.

3. **Typed module-name behavior is tested in three places** — the (now-removed)
   `test_fluent_discovery.py`, `internal/test_codegen.py`, and `TestModuleNameEnum` in
   `public/test_collections.py` (since removed). `TestModuleNameEnum` already owns
   normalization, constructor normalization, enum/string equivalence, `|`, and
   `.pipe()`. Discovery tests should own **discovery**, not generic enum acceptance.

4. **`internal/test_modules.py` has an exact behavioral duplicate.**
   `test_loop_fold[emit-all]` and
   `test_loop_level_field_selects_child_input` invoke the same
   `_tokenizer_loop(... count="all", emit=True)` and expect the same output. The latter
   does not isolate the `field` behavior its name claims — give the parent both `title`
   and another candidate field so choosing `field="title"` changes the result.

5. **One resolver precedence test is ineffective.**
   `test_runtime_registration_shadows_entry_point` uses the same `marker` callable for
   both the entry-point definition and the runtime registration, so it passes regardless
   of which wins. Use two distinguishable callables.

## 2b. Regression batch from the branch audit

The
[correctness-audit register](correctness-audit.md#8-open-defect-register--features-branch-audit)
found 17 confirmed defects in the non-module runtime, none of which fails a happy-path
test today. The register owns the *fixes*; this section owns the *coverage*, because the
register's shape is a coverage verdict: finite lists, local fixtures and file paths are
well covered, while **iterator exhaustion, unbounded sources, falsey values, nested
objects, real HTTP behaviour, binary formats, and sync/async parity** are where every
row landed.

Each of these is a **regression** test — write it against the current
tree, watch it fail, then fix. They belong to the layer that owns the unit under test
(§ 1), not to one new file:

| Test | Layer | Row |
|---|---|---|
| ~~`Fetch(url, memoize=False)` returns the full body and closes the response~~ — **landed** as `tests/internal/test_io.py` (threaded local server; a fixture file cannot reach this branch) | internal | R1 |
| ~~`p(assign="x")` preserves the constructor `conf`~~ — **moved** to the split's `public/test_pipeline.py` exit tests ([MILESTONES § split](../MILESTONES.md)); writing it against the doomed `PyPipe.__call__` only pins an API being deleted | public | R2 |
| ~~keyed `join(count(), finite_other)` yields a first result~~ — **landed** as `tests/public/test_modules.py` (keyed **and** keyless cross join; asserts bounded consumption, since the operator wrapper reads one item ahead) | public | R3 |
| `async_pipe` (`send`) yields its first item before the source is exhausted — open; R7.pubsub deletes `send`, which closes it | public | R4 |
| `compile_workflow` handles ids `"class"`, `"foo bar"`, `"foo.bar"`, `"1st"`, `"café"` | internal | R5 |
| ~~an unsupported object **nested** in a dict/list arg bypasses `repr_cache` and reaches the function unchanged~~ — **landed** as `tests/internal/test_values.py::TestReprCache`; fixed on 2026-09-01 by propagating `_UNSUPPORTED` in `_to_hashable` (correctness-audit R6) | internal | R6 |
| ~~`gather_results([none(), one(), none()])` preserves all three positions~~ — **landed**, then retired 2026-12-16 with `gather_results` itself: its callers now use AnyIO's `gather`, which keeps `None` results in place (correctness-audit R7) | internal | R7 |
| ~~`Reencoder.read(1)` returns one character and the remainder survives the next `read`~~ — **landed** as `tests/internal/test_io.py::TestReencode::test_char_count_preserves_remainder`; fixed with a char/byte remainder buffer (correctness-audit R8) | internal | R8 |
| `fetchtable` reads a real `.xlsx` and `.sqlite` fixture, sync **and** async | functional | R9 |
| `fetchdata` detects the format of `…/export.json?token=x` | internal | R10 |
| ~~a tz-aware `struct_time` (`+03:00`) produces the matching epoch~~ — **landed** as `tests/internal/test_values.py::TestDatetimeToDatedict::test_keeps_the_moment_offset_and_zone`; `utime` now builds an aware datetime + `.timestamp()` (correctness-audit R11, utime half) | internal | R11 |
| ~~`get_skip({"content": "none available"}, {"field": "content"})` follows field-presence semantics~~ — **landed** in `tests/internal/test_parsing.py::TestGetSkip`; absent `text` no longer coerced to `"None"` (correctness-audit R12) | internal | R12 |
| ~~`listize=True` turns `0`/`False`/`""` into one-element lists~~ — **landed** as `tests/internal/test_modules.py::TestPrepare`; `build_conf` branches on the option, not truthiness (correctness-audit R13) | internal | R13 |
| a stalled async iterator is actually interrupted by `timeout` | internal | R14 |
| the same bytes decode identically across sync HTTP, async HTTP and async local file | functional | R15 |
| ~~`has_header=False` closes the original source as well as the spool~~ — **landed** as `tests/internal/test_modules.py::TestCsvParser::test_csv_headerless_closes_original_source` (spies the original's `close`, cross-version); fix predated this via the variadic `auto_close` (correctness-audit R16) | internal | R16 |

Both open-question rows are now resolved. R19 (`filter`'s `greater`/`less` over strings)
was **decided** in favour of type-aware comparison — numeric when both operands coerce
to a number, else lexicographic — so its characterization test was
*updated, not deleted*, into a regression. R17 (`parse_dag` on an empty module list, not
reproduced) landed as a **strict-xfail tripwire** — the divergent empty-input handling
(full-def `IndexError` vs DAG silent output-only) was a gap deferred to the Workflow v2
normalization boundary
([extensibility §3](extensibility.md#3-canonical-workflow-v2-specification)), not
accepted behaviour to pin. That boundary landed at cutover step 3 (2026-09-29): the
`PipeDag` reader (now `Workflow.parse`) rejects an empty DAG with
`InvalidPipelineError`, the tripwire is retired, and
`tests/public/test_workflow_documents.py::TestPipeDag::test_parse_rejects_invalid_pipe_dags`
row `empty-modules` guards it.

## 3. Layout and enforcement

The suite is laid out so that placing a test is a lookup, not a judgment. The rules live
in the test folders themselves — this gameplan does not restate them:

- `tests/__init__.py` (docstring) — the two-step placement rule (tier first: functional,
  then public, then internal; then the subject's row), the in-file layout (every test in
  a `Test<Subject>` class, async twin after its sync class, behaviors → rejection tables
  → strict-xfail tripwires), and the size triggers (past ~2000 lines, move misplaced
  tests out and trim overlaps first, then move the largest row with the rows sharing its
  concept into the tier file that already owns that concept when the two stay under 2000
  lines together, or else into a concept-named file; merge one under ~300 into the
  neighbor `manage lint --tests` names; either ends with an overlap/misfit/move check
  across the files it touched). It also routes a case that asserts only what the type
  checker reports to `tests/typing/`.
- `tests/<tier>/__init__.py` (generated whole by `manage codegen --tests`; never
  hand-edited) — that tier's summary and index: one row per file naming the subjects it
  owns. Files start coarse (3 public, 8 internal, 2 functional) and split only when
  unwieldy. Files are named for stable concepts, never mirrored from `riko/` package
  paths, so package refactors move imports, not tests.
- Shared helpers live in `tests/_*.py` (`_lifecycle`, `_execution`, `_workflows`,
  `_loopback`, `_hash_seeds`, `_resources`, `_timeouts`; the last three load as pytest
  plugins from the root `conftest.py`); no helper is defined in two test files. A result
  that must not depend on `PYTHONHASHSEED` joins the `_hash_seeds` probe script and
  asserts its slice of the session-scoped `hash_seed_probes` fixture rather than
  launching interpreters of its own.
- `tests/typing/{valid,invalid}/` holds type-check cases: top-level `check_*` functions
  that never run. `valid/` cases are `assert_type` calls; each rejected line in
  `invalid/` carries a rule-scoped `# pyright: ignore[rule]`, so
  `reportUnnecessaryTypeIgnoreComment` fails `manage lint --check-types` once the line
  stops being rejected. The type checker reads the folder and pytest never collects it
  (`collect_ignore_glob` in the root `conftest.py`).

Enforcement:

- `manage lint --tests` (in `--all`, `riko/cli/_lint_tests.py`) fails on a stale
  generated tier index (`manage codegen --tests` regenerates it), a subject owned by two
  files, a top-level `test_*` function, a private name imported in `public/`, a
  history-named file (`test_regressions.py`), a helper module inside a tier, or a stray
  folder; it prints size advice without failing, and fails when the longest tier test
  file exceeds its `[tool.riko.tests]` ceiling, which ratchets down to 2000 lines. It
  also fails on a test bound off the
  ladder in `tests/__init__.py` (a `timeout` marker, a `fail_after`/`move_on_after`
  bound, a `wait`/`join`/`result` timeout, and the `timeout`/`faulthandler_timeout`
  globals, `faulthandler_timeout` below `timeout`), an inner bound not below the test's
  outer one (its smallest `timeout` marker, else the `pyproject.toml` backstop), a
  `sleep` on the test's own path that lasts as long as that outer bound, and a test that
  reads a tracked doc (a path built from
  `ROOT_DIR`/`DOCS_DIR`/`PACKAGE_DIR`/`TESTS_DIR`/`__file__` naming `_docs`, `docs`, or
  a `.md`/`.rst` file, or a `Path`/`open` of a `.md`/`.rst` name), the §1 rule that
  Markdown is never pytest input. The bound checks also cover `tests/_*.py` helpers and
  every non-test function and method, a `communicate` timeout counts as a bound, a
  `timeout` marker may not equal the backstop, every
  `subprocess.run`/`check_output`/`check_call`/`call` sets `timeout=` (or splats options
  that may carry it), a strict `xfail` mark (a decorator, a `pytest.param` mark, or a
  module-level constant) sets `raises=`, and an `async def` test must await something.
  It rejects inline multi-line `parametrize` tables and `pytest.param` rows without
  `id=`. Over `tests/typing/` (`riko/cli/_lint_typing.py`) it fails an `invalid/`
  `check_*` function with no rule-scoped ignore, any ignore in a `valid/` file, an
  ignore that names no rule, and a `tests/typing/` file listed in
  `.basedpyright/baseline.json`. Its size advice names the same-tier file sharing the
  most riko imports that a short file fits beside. Its
  `Bound`/`gen_bounds`, its scope walk (`gen_scopes`), and its literal readers also feed
  `.claude/tidy/fit_bounds.py`, which reads saved `--durations=0` runs and labels
  each bound LOOSE, TIGHT, or ok against the ladder, so both tools read a marker the
  same way. It scans `tests/_*.py` helpers too, charges a helper-held bound the worst
  time of the tests that call it, and skips a strict xfail whose worst time reaches its
  bound (at least 95% of it), since that test spends its bound by design.
- Ruff `ERA` (commented-out code) is enforced for `tests/` (generated `pyworkflows`
  excepted).
- `manage lint --docs` fails on a backticked `tests/<tier>/test_*.py` citation in a
  tracked `_docs/` root doc, a gameplan, `CONTRIBUTING.rst`, `CLAUDE.md`, or
  `docs/*.rst` that names no current file; a line saying the file was deleted, retired,
  removed, dropped, merged, or superseded records history and is exempt. Its
  `path::Class[::test]`, class-less `path::test`, and `Class::test` citations, and bare
  `test_*` names (a `[param-id]` suffix allowed), must also name a current test class,
  test, or test-file basename. `.claude/tidy/move_tests.py` repoints these forms
  when it moves or renames a test (a bare name only when no other test keeps it); an
  in-place class rename (`--rename` with `DEST` the class's own file) also rewrites
  whole-word prose mentions, but only of a class name defined once under `tests/`, and
  refuses a new name already defined there. Keep each citation on one line.
- The same check fails on a backticked `riko/*.py` citation in a tracked `_docs/` root
  doc, `CLAUDE.md`, `README.rst`, or `CONTRIBUTING.rst` that names no current source
  file; gameplans, `MILESTONES.md`, and `docs/*.rst` keep historical paths and are
  exempt.
- `manage test --ratchet` fails when the full suite leaves more statements uncovered
  than `[tool.riko.coverage] uncovered` in `pyproject.toml`, and lowers that ceiling on
  a gain (recording the day as `uncovered-lowered`; a ceiling held past
  `[tool.riko.ratchet] stale-days` warns without failing). The ceiling counts uncovered
  lines rather than a percentage, so losing coverage of existing code and adding
  untested code both fail it while deleting code never does. It is measured in the full
  dev environment (Python 3.12, all extras); `/land` and that CI leg run it. Dev-only
  `manage` tooling is omitted (`[tool.coverage.run] omit`), and the console scripts
  count through their subprocess runs (`patch = ["subprocess"]`); a new `manage` helper
  module joins the omit list.
- `.claude/tidy/overlap_scan.py` lists (without failing) a doctest call whose every
  argument and an expected value appear in one `pytest.param` row of a test naming the
  callee (`doctest-args`, which sees short literals such as `"8"`/`"many"` that
  `overlaps` drops), a doctest `Traceback` whose exception and message match a
  `pytest.raises` (`doctest-raises`), and a docstring with six or more examples on a
  function a test table already names (`doctest-balance`). Its module docstring lists
  the other sections and their known false positives. Those sections include
  `Test<Subject>` classes whose subject does not start with a riko name and is not one
  of the named concept classes (`placement`), sync/async twins that check different
  amounts or exist on one side only (`twins`), `while True` helpers (`endless`), `once`
  tests that count nothing (`once`), determinism tests that never leave one process
  (`determinism`), and async tests that close or open a task group with no bound
  (`drains`). The shared `/audit-tests` skill's `covdiff.py` reads one
  `--cov-context=test` coverage file and lists the lines the tests to be cut execute
  that their covering tests never do; an id that matches no recorded test context exits
  2.
- `/tidy` § 3.9 asks the judgment questions the lint cannot: right tier and row, and
  whether a doctest or existing test already owns the case.

Pending: `manage lint --tests` bans only `_private` names in `public/`. The fuller
placement rule — a public test uses only supported names — would check `public/` imports
against `riko/base/_api_surface.py`; the `public/` files' imports of non-surface modules
need moving or an allowlist first. As of the 2026-10-30 surface triage the remaining
non-surface names in `public/` are the `SyncModuleWrapper`/`AsyncModuleWrapper` cast
targets (waiting on the slot-type decision in [extensibility.md](extensibility.md)), the
`riko.bado._backend` test primitives (`checkpoint`, `fail_after`, `async_sleep`),
`DEF_CONCURRENCY_LIMIT`, `maybe_aclosing`, and the `TestFilter` seam patches
`load_local_tz` and `ALLOW_INF` (patched to pin the local time zone and to enable
infinity comparison, never imported for use). The 2026-10-31 sibling audit found more
names that a supported signature, field, or return exposes but no surface exports.
Publishing them is deferred (user ruling) to one surface pass:
`SyncPolicy`/`AsyncPolicy` (`ExecutionSettings` fields),
`GraphIndex`/`GraphEdge`/`RunnableNode`
(`Workflow.index`/`graph_edges`/`runnable_nodes`), `ModuleCategory`
(`ModuleMetadata.category`, `list_modules(category=)`), `FrozenDict`/`FrozenConf`
(`Workflow`/`ModuleNode` fields), `PreparedModule` (`prepare`/`setup`), the underscore
names `_AsyncURLStream`/`NamedTextIOWrapper` (returned by `async_url_open`) and
`_Destination` (`export`'s `f`), `DotDict` (an `Item` member), and the `*RawConf` family
plus `OptionValues` (`riko.types.Conf`, `CallOptionsLike`). The 2026-12-08 test audit
found more non-surface names in `public/`: `settings`, `DEFAULT_OUTPUT`, and
`require_int` from `riko.base._config`, `riko.modules.split`, and the
`riko.definitions._settings.config` patch (`test_pipeline.py`); `datetime_to_datedict`
(`test_modules.py`); `InputRef` (`test_workflow.py`); `NodeId` and `freeze`
(`test_workflow_documents.py`); the `riko.bado._backend` primitives in five files; and
the `riko.ext.codegen` test classes (`test_modules.py`; codegen is not on the extension
surface).

No static check fits rows shadowed by an earlier branch in the code under test (needs a
mutation-style check), xfail comparisons that are false on their face, xfail worst times
that measure the defect rather than the test, a `sleep` that outlasts its bound inside a
nested function or a shielded cleanup, same-subject tests whose bodies differ in more
than literals, or test names that keep a retired verb (every flagged name still named a
live function); the audit agents look for those by hand. A sync-only run needs no local
plugin: the CI `optional=false` legs install no extras, and `manage test --tox -e py312`
reproduces that locally.

Seed close is owned twice on purpose (ruling amended 2026-11-03, superseding the
2026-10-29 "retire together" line):
`tests/public/test_pipeline_stream.py::TestAsyncClose::test_early_close_closes_the_seed`
owns an async root closing each `CLOSING_SEEDS` shape, and the plan-level pair
`TestSeedClose::test_run_closes_a_seed_once_on_exit`/`TestAsyncSeedClose::test_arun_closes_a_seed_once_on_exit`
in `tests/internal/test_seed_closes.py` keeps what the `Pipeline` tests don't show: a
sync-only root reading the seed on a worker thread, a close on execution exit without
`aclose`, and one close across two triggers. An async-root row there would duplicate
`TestAsyncClose`. `Pipeline`'s sync `open` does reach an async seed:
`tests/public/test_pipeline_stream.py::TestClose::test_leaving_open_closes_the_seed`
closes each of its `CLOSING_SEEDS` shapes, async iterators included, on leaving the
block. Generator finalization is not riko's close to prove: a drained generator runs its
own `finally`, and the asyncio runner finalizes an async generator a sync run abandons.
So the sync test leaves out the async-generator seed (`RUN_CLOSING_SEEDS`) and the
drained reader leaves out both generator seeds (`ARUN_SEED_CASES`); the
closable-iterator rows carry those cases.

### Import-linter coverage gap

The layers and forbidden contracts are import-linter's own and tested upstream. riko
owns only the same-layer contract (`SameLayerContract` in
`riko/cli/_lint_import_architecture.py`, pytest owner
`tests/internal/test_cli.py::TestImportArchitectureLint`) and the `ImportLayers` loader.
Not yet covered: `from . import _private` and `from . import b`; a mixed multi-target
import naming a private and a public module; `typing.TYPE_CHECKING` beside the bare
name; several offenders reported in a deterministic order; and `from_pyproject` over a
synthetic `pyproject.toml` (a `containers` contract skipped, `|` and `:` splitting).

### Discovery coverage

Discovery is owned by `public/test_modules.py` (`TestListModules`, `TestDescribeModule`)
and the `ModuleName` enum by `public/test_pipeline.py` (`TestModuleNameEnum`). Prove the
enum crosses the pipe boundary with a deterministic module rather than comparing
`.name`; keep the graceful `describe_module(unknown) is None` edge; do not add
assertions that only test `StrEnum` behavior.

## 4. Doctest audit

Different deletion rule from pytest, because doctests are executable documentation.
Which side keeps a case shown in both a doctest and pytest is settled once, for public
and private symbols alike, by [DOCUMENTATION_STANDARD.md](../DOCUMENTATION_STANDARD.md)
(removing-examples rule 6 and "Doctests and unit tests share coverage"); this section
adds only what that rule does not say:

- **Doctests stay** when they demonstrate a useful API behavior — overlap between a
  README journey and a module example is not inherently wasteful. One module-level
  example is a soft default, not a cap: keep a second example when it demonstrates a
  distinct first-class mode or completes the module's primary workflow.
- **Deleting a module example requires an ownership check.** First look for equivalent
  function/class doctests and pytest coverage. Move genuinely uncovered behavior to the
  appropriate test before deleting the example; do not create a duplicate pytest test
  when another doctest already owns it. If the example is later restored, remove a
  pytest test that exists only as its duplicate.
- **The root `riko/__init__.py` doctest should go.** It re-teaches a normal `SyncPipe`
  workflow the README/module docs already own. The package initializer should describe
  the namespace's purpose, audience, stability, and package-wide semantics instead. This
  exception removes the requirement for a package example; it does not permit collapsing
  a public package docstring to a vague label.
- **FAQ doctests should own ordinary discovery examples** (`list_modules()`
  ordering/type/loopable/ subtype/primary/metadata/export targets) — which is *why*
  several simple `public/test_modules.py` assertions can disappear. Once typed discovery
  is documented there, add `Modules.Sources`, `list_modules`, and `describe_module`
  happy paths to the FAQ.
- **`docs/INSTALLATION.rst`** doctest is worth keeping: a self-contained "imports +
  basic chaining" installation smoke test.
- In sync-only environments `conftest.py` skips Async/Bado doctest items whole and skips
  the individual examples of every other doctest (`.rst` files included) that call
  `run(...)` or import the async extra (`ASYNC_EXTRA` in `riko/base/_config.py`). Do not
  add `is_sync` branches solely as doctest fallbacks; write the real async example and
  let collection policy handle unavailable optional support.
- `>>>` in `examples/**`, `_docs/**`, and `CLAUDE.md` are **not** collected today —
  which is exactly why `functional/test_script.py`'s `TestExamplePipelines` matters: it
  is what actually executes the example pipelines.

## 5. First-pass patch (conservative, mostly indisputable)

```text
FIX
- test_basics._load/_aload forward value/check correctly
- resolver precedence tests use distinguishable implementations
- loop field-selection test actually isolates field selection
- test_script output helper stops carrying ineffective comparison logic

REMOVE
- tests/functional/test_pipeline.py
- test_codegen_names::test_member_is_shared_object
- 2 redundant test_gen_config structural tests
- test_loop::test_loop_has_async_pipe
- one duplicate loop count/field test after rewriting the useful one
- test_sync_async_parity::TestLifecycleObservableParity
- redundant import-surface assertions
- private _inference doctests duplicated by test_inference

CONSOLIDATE
- augment_entries fallback tests
- sync/async Kazeeki expectations
- simple example pipelines
- DotDict deletion matrix
- codegen taxonomy tests
- export-surface tests
- ModuleName tests into one owner
```

**Do not** reduce the compile, concurrency, streaming, or core lifecycle classes just to
shrink the suite — they cover contracts hard to catch elsewhere: `TestCompileWorkflow`
in `tests/public/test_workflow.py`; `TestSyncPolicy`, `TestPoolLifetime`,
and `TestAsyncPolicy` in `tests/internal/test_concurrency.py`; `TestThreadBudget` in
`tests/internal/test_thread_budget.py`;
`TestAsyncOperatorLaziness` in `tests/internal/test_modules.py`; and
`TestSyncExecution` and `TestAsyncExecution` in `tests/internal/test_execution.py`;
and `TestResourceAcquisition` and `TestAsyncResourceAcquisition` in
`tests/internal/test_resources.py`.

**Shipped (first-pass patch).** The conservative FIX/REMOVE set has landed:

- `test_basics._load` and its async twin (since merged) now forward `value`/`check`; the
  two stale expected counts the live assertions exposed were corrected to the
  deterministic fixture truth (`feeddiscovery` 25→15, `simplemath_1` 4→6).
- Resolver precedence tests use distinguishable callables:
  `test_runtime_registration_shadows_entry_point` now proves the runtime marker (not the
  entry-point one) wins, and `test_first_hit_wins` puts a different object in the first
  two stores so it proves precedence, not fallback.
- `test_loop_level_field_selects_child_input` now isolates `field` (a parent carrying
  both `title` and `alt`, tokenizing on `alt`), so it is no longer a duplicate of
  `test_loop_fold[emit-all]`.
- `test_script.assert_output_matches` dropped the dead/broken `bool` branch and the
  `SequenceMatcher` `partial` path; `test_benchmark` now asserts the stable benchmark
  labels directly (each label heads a line, robust to the right-justified name padding).
- Removed `test_loop_has_async_pipe`, `TestLifecycleObservableParity` (both engines
  already covered in `test_pipe_lifecycle.py`), and the two redundant `test_gen_config`
  structural tests (byte equality subsumes them).
- Trimmed `_inference.infer_from_source` doctests to one descriptive example; the
  map/sum/unknown edge cases live in `test_inference.py`.

**Shipped (§ 3 consolidation, first batch).**

- `test_dotdict.py` — nine deletion tests folded into one parametrized
  `(source, key, expected)` matrix (root/nested/deep, case variation, missing paths),
  one case per `pytest.param` id.
- `test_codegen_names.py` — the three taxonomy partition tests collapsed into a single
  golden partition (`test_taxonomy_partition_matches_golden`); the enum override case
  folded into the `test_enum_member_name` parametrization; the two provider tests now
  **execute** the generated source (`exec`) and assert on the resulting enum objects
  instead of string-searching it.
- `test_decorators.py` — dropped `test_lambda_infers_sync_without_isasync`/
  `test_lambda_needs_explicit_isasync` (duplicates of `TestIsasyncInferenceValid` rows);
  the class now owns only the end-to-end async-execution proof.
- `public/test_modules.py` split public↔internal: exact metadata derivation
  (`get_module_metadata` classification) + the `@operator` subtype inference moved to
  the new `internal/test_modules.py`; the public file now owns only discovery-filtering
  combinations, API errors, and input test-flag scoping. (Internal tests import from
  defining modules per the established convention — not the `riko` facade.)
- `public/test_collections.py` (since removed) deduped: the sync/async copies of
  `test_pipes_use_loopability_for_mapping` folded into one `_ENGINES`-parametrized
  parity test, and the redundant `test_enum_and_string_resolve_identically` dropped
  (equivalence is already proven by the `normalize_module_name` doctest +
  `test_seed_stores_plain_string`).
- `internal/test_modules.py`: dropped the facade-level `test_register_requires_name`
  (the registry-level `test_runtime_register_requires_name` already owns the
  `"needs a name"` validation; the facade just forwards, and its delegation is covered
  by `test_register_resolves_via_facade`), and renamed the misleading
  `test_pipeline_delegates_to_compiler` →
  `test_non_stored_workflow_name_routes_to_module_registry` (it proves a plain name
  routes to the module registry, surfacing `UnsupportedModuleError`).
- `functional/test_basics.py`: the identical `fetchpage`/`fetchpage_loop` tests folded
  into one parametrized `test_fetchpage` (`plain`/`within-loop` ids) — they assert the
  same output.
- `internal/test_modules.py` consolidated: the homogeneous classification tests folded
  into a single `test_classification` `(pipe, kind, source)` matrix (module-level pipe
  fixtures; `source` asserted only where the originals did, via a `MISSING` sentinel —
  no new claims), and the three UNKNOWN-with-reason tests into one
  `test_unknown_with_reason` `(pipe, reasons)` matrix. Multi-kind, decorator-unwrap,
  `infer_from_source`, and `gen_operator_return_kinds` cases kept as distinct owners.
- `functional/` layering: the three direct `augment_entries` unit tests moved to the new
  `internal/test_rssutils.py` (since merged; parametrized fallback matrix), the mocked
  `_io` backend test moved to `internal/test_io.py` (whose loopback-server tests are now
  grouped under a `simulated_network`-marked class so the mock test isn't mislabeled),
  the sync/async Kazeeki expected payloads shared via module constants + a
  `_assert_kazeeki` helper, and the four single-item example pipelines
  (`simple1`/`simple2`/`split`/`wired`) folded into one `test_simple_pipeline`
  parametrization.
- `public/test_modules.py` (the P13 exit test) consolidated
  **without weakening the contract**: the two per-name `hasattr` parametrizations
  collapsed into one single-assertion resolve check parametrized over every
  surface module's `__all__` (`test_every_exported_name_resolves` in
  `internal/test_codegen.py`);
  `test_no_private_names_in_public_all` removed and its guarantee folded into
  `test_partial_surface_matches_expected` (equal surfaces already get no-private free
  from golden-set equality; the partial `riko.modules`/`riko.exceptions` surfaces now
  assert it explicitly — and the modules check now also covers `riko.modules._names`);
  and `test_no_leaked_public_functions`'s overclaiming docstring corrected to state it
  guards *functions* specifically (classes/constants like `Context` are intentionally
  unexported).

**Not done, by design.** Two § 3 suggestions were assessed and **declined** as
coverage-losing:

- *Trim `test_collections.py` chaining tests as "README doctests already own hash
  basics."* README covers `.hash()` and `| Transforms.HASH` (the **enum** form) only —
  it does **not** exercise the **string** forms (`| "hash"`, `.pipe("hash")`) or their
  source-binding semantics, which those chaining tests specifically own. Trimming them
  would drop real coverage, so they stay.
- *Trim the `TestExamplePipelines` `gigs`/`kazeeki` exact records to smoke contracts.*
  The full-record assertions are the only exact check of the example entry-point output;
  smoke-trimming loses that.

The deeper `test_collections.py` split into focused files is not warranted either — the
audit detail says "keep TestModuleNameEnum / pub-sub identity+cleanup / pool ownership
**here**", i.e. the concern is dedupe (done), not file fragmentation.

**Shipped (§ 2b regression batch).** The local-repair rows (R6/R7/R8/R11/R12/R13/R16)
are fixed with regressions verified failing-first (see the
[correctness-audit register](correctness-audit.md#8-open-defect-register--features-branch-audit)
for per-row detail). The remaining rows are owned by other gameplans, so each landed as
a **strict xfail tripwire** — it asserts the future-correct behavior, fails today, and
flips to XPASS (failing the suite, forcing the marker's removal) the moment its owner
lands:

- **R5** —
  `tests/internal/test_codegen.py::TestPythonise::test_pythonise_yields_valid_identifiers`
  (module-enums.md; re-homed from the deleted `test_compile.py` at v1-cutover step 5,
  2026-10-03).
- **R9** — `TestFetchtable::test_fetchtable_reads_sqlite_fixture` in
  `tests/public/test_fetch_modules.py` — the sqlite half proves the binary-as-text
  defect (no xlsx writer in the env; the xlsx and async halves stay owned)
  (connectors.md).
- **R10** —
  `tests/public/test_fetch_modules.py::TestFetchdata::test_query_string_does_not_defeat_extension`
  (connectors.md).
- **R14** —
  `tests/internal/test_modules.py::TestAsyncTimeoutIterator::test_timeout_interrupts_a_stalled_source`,
  asserting elapsed rather than content (content is unchanged across the fix)
  (execution-semantics.md § 7.2).
- **R15** —
  `tests/internal/test_io.py::TestAsyncUrlOpen::test_async_url_open_honors_content_type_charset`
  — the async-HTTP charset half (the `async_url_read`/`fetchpage` halves stay owned)
  (bado-anyio § 2c).
  `tests/internal/test_io.py::TestAsyncUrlOpen::test_sync_and_async_decode_line_endings_alike`
  is the line-ending half: sync and async must decode `b"abc\rdef\n"` alike (bado-anyio
  § 2c).
- **R18** —
  `tests/internal/test_resolution.py::TestResolverDispatcher::test_runtime_registered_pipe_prefixed_module_resolves`
  (extensibility § 24).
- **R17** — `tests/internal/test_compile.py::test_convert_dag_empty_modules_raises`
  (since retired) asserts that `parse_dag({"modules": []})` raises is **retired**. It
  does *not* today — the terminal `output` node is appended unconditionally, so an empty
  DAG silently yields `{_OUTPUT}` (the reported `module_ids[-1]` crash is
  *not reproduced* on this path; only the full-pipe-def path raises, via
  `MALFORMED["empty"]`). A clean typed rejection + one validation front-door that makes
  both paths reject identically is owned by the **Workflow v2 spec**
  ([extensibility §3](extensibility.md#3-canonical-workflow-v2-specification) — the §3.1
  `normalize_workflow() -> validate` boundary; CLI surface: cli.md
  `riko pipeline validate`); recalibrate the tripwire from `IndexError` to the spec's
  error when it lands. The topology both paths share is now the immutable `GraphIndex`
  built by `Workflow.index` — the structural seam that front-door validates over
  ([§3.11](extensibility.md#311-reuse-of-the-shipped-graph-index)).
  **Resolved at cutover step 3 (2026-09-29):** the bare-bones DAG (`PipeDag`) reader is
  now `Workflow.parse`, which routes through that canonical `normalize_workflow` →
  `validate` front door, so an empty DAG raises
  `InvalidPipelineError("workflow has no nodes")` — the same rejection the full-document
  path gives. The tripwire is **retired**; the behavior is guarded by the regular test
  `tests/public/test_workflow_documents.py::TestPipeDag::test_parse_rejects_invalid_pipe_dags`
  row `empty-modules`.

**Shipped (§ 2b open-question rows).** R19's characterization test was
**updated, not deleted**, into a regression once the contract was decided (type-aware
comparison):

- **R19** — `tests/public/test_modules.py::TestFilter::test_filter_ordered_compare`
  asserts that `filter`'s `greater`/`less` compare numeric strings numerically
  (`"10" > "9"`) and fall back to lexicographic comparison for non-numeric strings
  (correctness-audit R19, now fixed).

**Remaining.** R4, which R7.pubsub's removal of `send` closes; the rest of the § 2b
regression batch is complete (local repairs fixed, owned rows guarded by strict-xfail
tripwires).

**Shipped (second pass, 2026-10-13).** The suite is 13 indexed subject files (3 public,
8 internal, 2 functional) with `Test<Subject>` classes and shared `tests/_*.py` helpers;
duplicate cases and copy-paste families are gone (each deletion names its covering
owner); the § 3 enforcement is in place, with the uncovered-line ceiling recorded at
584.

**Shipped (whole-suite audit, 2026-10-30).** A read-only `/audit-tests` pass, triaged
the same day, landed in three slices. The bounds slice fixed tests that could not fail
and tests that ended only by a timeout, gave every subprocess a `run_python` timeout,
and clears asyncio debug mode for test runs. The layout slice fixed class order
(behavior, rejection, tripwire), misfiled classes, async twins and helper placement. It
moved supported-name tests to the public tier and split `test_resolution.py` out of
internal `test_modules.py` and `test_workflow_documents.py` out of public
`test_workflow.py`. It also put module constants at the top of every test file (the
shared `/tidy` skill's `lift_constants.py`). The dedup slice cut duplicate tests and
rows after a per-test coverage diff, trimmed doctests to basic usage, and folded
same-shape tests into module-level tables. The speed slice runs the CLI commands
in-process (`run_command` in `tests/functional/test_script.py`); subprocesses remain
only for one entry-point row per console script, one outside-checkout row, two
`python -m` rows that run each command's `__main__` block, and the example scripts that
register modules. It also cut the `test_demo` matrix to a four-row diagonal, set the
benchmark's simulated I/O wait from `RIKO_BENCHMARK_DELAY`, and refit loose bounds from
measured durations. `test_benchmark` also caps the benchmark's worker pools at two
through `RIKO_BENCHMARK_WORKER_CNT` (uncapped by default, so benchmark numbers stay
comparable across commits): ten spawned processes each re-importing riko pushed the
subprocess past its 5 s bound when every tox environment ran in parallel.

**Shipped (whole-suite audit, 2026-11-24).** A second `/audit-tests` pass ran as one
workflow: per-file-group auditors verified the scanner leads and read only for what no
script sees, and a skeptic re-checked every proposed deletion. It fixed 18 tests that
could not fail or ended only by a timeout (each proven to fail under a simulated
regression), sorted class order, renamed classes to riko names (fifteen concept classes
are now permitted), shared copied helpers, and cut or folded duplicates after a per-test
coverage diff (4134 → 4121 collected; sync resource-acquisition tests became tables that
mirror the async ones). `manage lint --tests` now leaves a `wait`/`join` inside a fake
the test defines off the bound ladder, since it is blocking work under test.

## 5b. Execution lifetime proofs (R4)

`implementation-sequence.md` R4 adds a proof obligation that does not fit the existing
file map, so name its owner now: **functional tests** own the external-resource
lifecycle proof, because it needs a real client rather than a fixture double.

The matrix is small and deliberately non-negotiable — two resource kinds crossed with
two execution modes:

| | sync Pipeline execution | async Pipeline execution |
|---|---|---|
| `@contextmanager` sync resource | native entry | worker-adapted entry |
| `@asynccontextmanager` async resource | portal entry, exit bounded by `shutdown_timeout` | native entry |

Each cell proves eager open, lazy open, mid-execution failure rollback, early consumer
abandonment, cancellation, and `ExceptionGroup` grouping of multiple cleanup errors.

Two internal drift guards accompany it:

- no execution-spawned task escapes the execution's task group (assert no surviving
  tasks after cleanup, including on the cancellation and abandonment paths);
- no module, parser, factory, or extension code constructs an event loop, portal,
  executor, worker thread, or task group. A grep-style guard over `riko/` outside
  `riko/execution/` is adequate and cheap.

Both guards belong in `tests/internal/`, since they are drift guards rather than API
behavior.

## 5c. Write-session coverage (shipped)

The write-session architecture (see
[IMPLEMENTED.md § Write sessions](../IMPLEMENTED.md#write-sessions--private-seam-awaiting-writenode))
ships with its behavior proven in two files, laid out by the same ownership rule as § 1:

- `tests/public/test_write.py::TestWriteCapabilities` — the capability model
  (`appendable` derives from `modes`, `serializes` from a resolved `fmt`, `keyed_modes`
  is the union of both keyed sets, match/idempotent sets never overlap and stay subsets
  of `modes`), with the `File × {CSV, JSONL, JSON}` rows in `TestFileTarget`;
  `tests/internal/test_definitions.py` — the key-validation matrix;
  `tests/internal/test_io.py` — session behavior (one converter call on the whole-stream
  path, per-item passthrough; CSV header/schema/append boundaries; JSONL one value per
  line with one final terminator; framed JSON/GeoJSON stage-then-publish-once with abort
  discarding the staged document; the `_SessionState` transitions and misuse).
- `tests/public/test_write.py` — the public surface: `TestPipelineWriteDefinition`
  pins the `write` verb's declared node, and the pending `TestPipelineWrite` tripwires
  hold the pipeline-level write behavior until a write node can run.

For incremental formats these tests deliberately do **not** assert rollback of
already-written bytes. When R4B/R5C take over session-lifetime ownership, they reuse
this same contract rather than re-proving it.

## 6. Relationship to the P-track

Live status (done/next/suite count) lives only in the generated
[PHASE_CHECKLISTS.md](../PHASE_CHECKLISTS.md) tracker — do not restate it here.

### P13: Public, typing, and internal test split

Split the suite into layers that each own one kind of contract. The indexed
public/internal/functional layout (§ 3), `manage lint --tests`, and the uncovered-line
ratchet (`manage test --ratchet`) shipped under the ownership rule of § 1; its exit test
is `public/test_modules.py` (extended public/EXT `__all__`; no accidental internal
exports; see [MILESTONES.md](../MILESTONES.md)). The type-check tier the phase also
named shipped as the `typing` slice; its public-surface coverage is the open
`typing-coverage` slice ([§ Slices](#slices)).

## 7. Operations as Code and cross-package test ownership

Operations as Code adds cross-package scenarios but
**does not change the one-test-owner rule**. Tests follow the contract owner rather than
being copied into every package that participates:

| Concern | Test owner |
|---|---|
| `OperationSpec`, `OperationPlan`, reproducibility, overlays, import provenance/lossiness, `CompatibilityReport`, deployment drift | `operations-as-code.md` / `riko-ops` |
| provider-native asset discovery/acquisition/export/deployment/inspection and target compatibility facts | `provider-integrations.md` / the integration |
| common capability discovery/catalog/policy/approval | `mcp.md` / `riko-mcp` |
| provider `OperationHandle` waiting | `provider-integrations.md` |
| Microsoft `ChangePlan`/desired-state/apply/verify | `microsoft-administration.md` / `riko-microsoft` |
| durable scheduler/runner phase boundaries | `orchestration.md` / orchestration adapter package |
| operation command parsing/rendering/exit codes | `cli.md` / `riko-cli` |
| Pipeline/runtime/state/idempotency mechanics used underneath | existing Core public/internal owners |

Do not create a giant duplicated "Operations as Code" test suite inside Core.
Cross-package functional fixtures should prove composition while each semantic assertion
remains concentrated in its owning package.

Two architecture fixtures are required once the corresponding adapters exist. They
belong to the adapter plans that own those contracts (per the table above), not to this
plan:

### SuperOps script → GitHub Actions

A functional fixture should prove the composition:

```text
provider discovery/acquisition
→ preserved source artifact/provenance
→ normalized OperationSpec
→ shared capability discovery
→ CompatibilityReport
→ target deployment
→ target inspection
→ automation-drift comparison
```

The provider fixture owns extraction/deployment facts; `riko-ops` owns normalization,
compatibility, and drift assertions; CLI tests, if any, only prove command adaptation.
The fixture must include at least one target-specific semantic that is flagged as
adaptation/manual/unsupported so the test does not accidentally assert universal
portability.

### Windows Autopilot approval + long provider wait

A functional fixture should prove:

```text
OperationSpec
→ Microsoft ChangePlan
→ OperationPlan containing the ChangePlan fingerprint
→ human/policy approval
→ apply
→ OperationHandle
→ wait_operation
→ authoritative Microsoft verification
→ operation verification/evidence
```

The test must invalidate approval when the nested `ChangePlan` changes and must prove
that long waiting still uses provider `OperationHandle` semantics even if orchestration
persists/resumes the handle across a run boundary.

These fixtures should use deterministic fake providers/runners until live integration
tests are explicitly enabled. Secrets, tenant IDs, remote script contents, and
unredacted imported values do not belong in snapshots/golden files.

Implementation scaffolding should add tests in the same order as the corresponding
owners land: provider hooks → operations services → orchestration/CLI adapters →
cross-package fixtures. The `testing.md` layer rules remain unchanged; Operations as
Code is another consumer of them, not a fifth test layer.

### Workflow scenario fixtures

Deterministic fixtures substituted through `Context`/`Resource` serve every workflow
scenario test: recorded API responses, files, and database adapters replace the live
resources, and the unchanged `Workflow` runs under the ordinary runtime against
bootstrap, unchanged-source, changed-source, expired-cursor, retry, and
incomplete-output fixtures. There is no second fixture runtime or workflow simulator
(what Duckstring's Puddles provide is a usability pattern, not an execution model to
copy).

## Slices

<!-- planning-slices: Generated by `manage codegen --planning`. Do not edit manually. -->
| Slice | Lands with | Status |
| --- | --- | --- |
| [typing · Type-check test split](#slices) |  | Complete |
| [split-destinations · Splits and merges find an existing home](#slices) |  | Complete |
| [typing-coverage · Public-surface type-check cases](#slices) |  | Planned |
| [public-surface-imports · Public tests import only supported names](#slices) |  | Planned |
| [import-lint-cases · Same-layer import contract cases](#slices) |  | Planned |
| [lifetime-proofs · Execution lifetime proofs](#slices) |  | Planned |
| [property-tests · Property-based tests: setup and first targets](#slices) |  | Planned |
| [property-coverage · Property-based tests: remaining targets](#slices) |  | Planned |
<!-- /planning-slices -->

**typing: Type-check test split.** Type-only cases live in `tests/typing/valid/`
(`decorators.py`, `pipeline.py`) and `tests/typing/invalid/` (`decorators.py`,
`frozen.py`). `manage lint --check-types` checks them; pytest never collects them.

Each case is a top-level `check_*` function that never runs. Accepted cases are
`assert_type` calls. In `invalid/`, each rejected line carries a rule-scoped
`# pyright: ignore[rule]`, and the existing `reportUnnecessaryTypeIgnoreComment =
"error"` fails the type check once the line stops being rejected. Each rejected line
follows an un-ignored read of the same attribute and assigns a same-typed value: an
ignore hides every same-rule error on its line, so this keeps a misspelled name from
passing.

`manage lint --tests` (`riko/cli/_lint_typing.py`) fails an `invalid/` `check_*`
function with no rule-scoped ignore, a `valid/` file with any ignore, an ignore that
names no rule, and a `tests/typing/` file listed in `.basedpyright/baseline.json`.

The pytest tests that asserted only what pyright checks moved here and were deleted;
the pickle round trip of `Context` lost only its post-pickle frozen assertion. Two
limits: pyright rejects `del` only on attrs fields without `converter=`, so `Context`
has assignment cases only, and an undeclared attribute is not a case.

Earlier notes call it P13.typing.

**split-destinations: Splits and merges find an existing home.** Repeated splits no
longer leave several small files that share a concept. `riko/cli/_lint_tests.py` ranks a
file's same-tier siblings by how many riko `(module, name)` import pairs they share
(`gen_siblings` over the `TierFile` records `load_tier_files` reads), and both tools
below use that one ranking.

The under-300 advice names the top sibling whose combined size stays within 2000 lines:
"consider merging it into `<file>` (`<n>` lines together; both import ...)". When no
sibling fits, it keeps the generic "a neighboring file" text. The over-2000 advice says
to move the largest concept into the tier file that already owns it, or else into a new
file named for it, and the size rule in `tests/__init__.py` says the same.

In `.claude/tidy/move_tests.py`, `--plan-split FILE` lists up to three same-tier
destination files per class as `before -> after` sizes, marked `(past 2000)` when over.
`--plan-concept REGEX FILE` plans a concept split: the tests whose names match, the
helpers only they use (with line counts), the shared helpers, and the same destination
rows. Raised 2026-12-08.

**typing-coverage: Public-surface type-check cases.** Type-check cases on the supported
surface for each stable and extension entry point, so completion criterion 18 rests on
the public API's types and not only on the frozen-field and decorator cases that exist
today.

**public-surface-imports: Public tests import only supported names.** `manage lint
--tests` checks every `public/` import against `riko/base/_api_surface.py` instead of
banning only underscore-prefixed names, including the public-case files in
`tests/typing/`, since pyright's private-usage rule does not flag imports from private
modules; the non-surface names § 3 lists move or get an allowlist first.

**import-lint-cases: Same-layer import contract cases.**
`tests/internal/test_cli.py::TestImportArchitectureLint` covers the cases § 3's
import-linter coverage gap lists as not yet covered.

**lifetime-proofs: Execution lifetime proofs.** The functional external-resource
lifecycle matrix of § 5b (sync and async resources under sync and async execution)
and its two internal drift guards.

**property-tests: Property-based tests: setup and first targets.** Hypothesis property
tests start here, per the shared portfolio convention; riko's scope there is full:
[hypothesis-convention.md](/Users/reubano/Documents/Projects/portfolio/hypothesis-convention.md).
Riko's own rules win where the two differ:

- **Setup.** `hypothesis` joins the `test` dependency group in `pyproject.toml`, never
  a runtime dependency. The convention's `ci` (default) and `dev` settings profiles are
  registered in the root `conftest.py`, since riko has no `tests/conftest.py`;
  `HYPOTHESIS_PROFILE` selects one. `.hypothesis/` goes in `.gitignore`.
- **Placement.** A property is one more test in its subject's `Test<Subject>` class
  (`TestAsync<Subject>` for the async twin), in the file the tier rule and the tier
  index pick (`tests/__init__.py`): no `test_properties.py`, no new concept class.
  Under the overlap rule (§ 1), a property is added only where it asserts what no
  example test or doctest reaches, or it replaces the example test it generalizes, with
  that test's input kept as an `@example`. Strategies two files share go in
  `tests/_strategies.py` (the `tests/_*.py` helper rule), not `tests/strategies.py`.
- **Regressions.** Every failing input Hypothesis finds is pinned with `@example(...)`
  and gets the bookkeeping of any regression: a `CLASS_HISTORY` ref, and a changelog
  line only under the hints' changelog rule (a defect shipped in the last release). A
  property that fails on unfixed code is proved with `fail_first.py` first; added
  before its fix, it is a strict xfail with `raises=` and a plain-English reason.
- **Async.** AnyIO's pytest plugin runs a `@given` coroutine test (it unwraps the
  Hypothesis inner test), so `async_test` applies to an async property as to any other
  async test.

First targets:

- **Read-ahead order.** Over any count of items read before a source failure and any
  buffer or limit, an ordered concurrent map (`imap`, and the async ordered map behind
  `async_flat_map`) delivers exactly those items in input order and then raises the
  source failure; an unordered one delivers the same set. What the consumer sees never
  depends on concurrency, the 12-09 read-ahead ruling. Fails today: phase-23 audit C1;
  it lands as C1's regression property
  (`_docs/briefs/riko-phase-23-fix-shapes.md` C1).
- **Assigned-output shape.** An item's truthiness never changes the output count of an
  assigning pipe: C2's regression property, which fails today (phase-23 audit C2).
- **Canonical identity.** `canonical_key` never raises over a strategy of JSON values,
  scalars, sets, and nested containers; values Python conflates (`1` and `True`)
  get distinct keys; `canonical_bytes` and `digest` are unchanged by every
  `ROUND_TRIPS` row (pickle, copy, deepcopy), frozen values included.

**property-coverage: Property-based tests: remaining targets.** The rest of the
convention's riko targets, on the setup `property-tests` lands:

- **Sync/async equivalence.** An ordered `Pipeline` run over a generated seed yields
  the same items synchronously and asynchronously, under any `concurrency`.
- **Order preservation.** An ordered run's output follows input order under any
  `concurrency` and executor; under `ordered=False`, a sync run keeps each item's
  output contiguous, ordered by each item's first result (`RUNTIME_CONTRACT.md` § 3).
- **Run lifecycle.** A `RuleBasedStateMachine` over one `Pipeline`'s runs, with rules
  that start, step, exhaust, and close a run in either mode. Its invariants are those of
  `RUNTIME_CONTRACT.md` § 3: a run never restarts; a consumed or closed stream yields
  nothing and `next(stream, default)` returns the default; only iterating a started
  stream in the other mode raises `PipelineStateError`; a new run of the same
  definition, given a fresh seed or self-starting, yields again.
