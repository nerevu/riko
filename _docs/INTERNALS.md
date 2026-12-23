# Internals

Long-form implementation notes extracted from `CLAUDE.md`. The short repo router
lives there; `_docs/KEY_PATHS.md` maps concrete source locations; and
`gameplans/dependency-layers.md` defines the package dependency DAG.

## Index

- [Codegen & generated files](#codegen--generated-files)
- [Pipeline fixtures](#pipeline-fixtures)
- [Discovery enums & export formats](#discovery-enums--export-formats)
- [Import contract tooling](#import-contract-tooling)
- [Tooling & environment notes](#tooling--environment-notes)

## Codegen & generated files

The `manage codegen` command is selector-based. With no selector it regenerates
config types; selectors are additive, and `--all` runs every generator except the
on-demand `--progress`:

```text
manage codegen
manage codegen --config
manage codegen --names --api
manage codegen --tests
manage codegen --all
```

The private command implementation is `riko/cli/_codegen.py`; individual generators
live beside it as `_gen_*.py`. Standalone `gen-*` console scripts remain available.
All Python-source generators format through the shared
`riko.base._strutils.ruff_format(str) -> str` helper rather than shelling out
at call sites.

- **Config** — `riko/cli/_gen_config.py` derives `<Name>Objconf` classes from the
  `<Name>Conf` TypedDict contracts in `riko/types/modules.py` and writes
  `riko/coercion/_configs.py`. `DynamicConf` lives in
  `riko/coercion/_dynamic_conf.py`. Edit the hand-maintained config contracts, not
  the generated objconf file.
- **Names** — `riko/cli/_gen_names.py` derives both `riko/modules/_names.py`
  (`Modules`/`Sources`/`Transforms`/`Sinks`) and `riko/types/_module_ids.py`
  (`ModuleId`/`LoopableModuleId`/`BUILTIN_MODULE_IDS`) from the runtime module catalog.
  Both artifacts are deterministic and generated; never hand-edit them.
- **API surface** — `riko/cli/_gen_api_surface.py` rewrites only the marked name
  blocks in `_docs/API_SURFACE.md` from the private declarations in
  `riko/base/_api_surface.py`. Surrounding prose stays hand-maintained.
- **Verb tables** — `riko/cli/_gen_verbs.py` (`manage codegen --verbs`) rewrites the
  marked blocks in `CONTRIBUTING.rst` (`verbs`/`verb-pairs`, grid tables) and
  `CLAUDE.md` (the compact `verb-rules`, Markdown) from
  `riko/base/_verbs.py`, which `manage lint --docstrings` also reads to match each
  summary's verb to its function name; `manage lint --docs` flags stale blocks.
  Surrounding prose stays hand-maintained.
- **Test index** — `riko/cli/_gen_tier_index.py` (`manage codegen --tests`) generates
  each whole `tests/<tier>/__init__.py`: the generated-file header naming its command,
  then a docstring holding the tier's summary (`TIER_SUMMARIES`) and its
  `Index (file, ...)` rows from the tier files' `Test<Subject>` classes. Edit the
  summary in the generator, never in the file.
- **User agents** — `riko/cli/_gen_user_agents.py` (`manage codegen --user-agents`)
  writes `riko/base/_user_agents.py`, the `UserAgent` pools: `DESKTOP_USER_AGENTS` and
  `MOBILE_USER_AGENTS`, each the 20 most common distinct agents of that device type in
  the installed `fake-useragent`'s bundled `browsers.jsonl` (a lint-group dependency,
  read without network). `UserAgent.RANDOM` draws from both. The drift guard in
  `tests/internal/test_codegen.py` skips when `fake-useragent` is not installed.
- **Planning blocks** — `riko/cli/_gen_planning.py` (`manage codegen --planning`)
  rewrites the `<!-- planning-* -->` blocks in the documents `get_planning_docs`
  returns: the R/P tracker tables in `_docs/PHASE_CHECKLISTS.md`, the Mermaid graph,
  next-up, lanes, and decisions in `_docs/gameplans/implementation-sequence.md`, and the
  slice table in each gameplan whose TOML lists top-level slices
  (`_docs/gameplans/feed-native-streaming.md`). Its source is the planning model from
  `riko/cli/_planning.py` (`load_planning`), which joins the facts in
  `_docs/gameplans/*.toml` (dates, `blocked_by`/`scheduled_after` edges, riders, areas,
  lanes, decisions) to the titles and prose in their Markdown homes (`### <id>: name`
  headings, whose summary is the first sentence of the paragraph right after them unless
  it is a lead-in, and `**<id>: title.**` lead-ins, whose title is the bold text minus
  its final period; an R-phase's exit criteria are its last three lead-ins,
  `**<phase>.add: title.**`, `.migrate`, and `.delete`, which have no TOML entry and
  count as met when the phase lands) by id, and derives status, landing dates, order,
  next-up, and unlocks. Edit the TOML or the lead-in, never a block.
  `manage lint --docs` reports planning-data problems (unknown refs, cycles, dead ends,
  open R-track slices no milestone waits for, missing Markdown homes, landed before a
  predecessor, a complete phase, plan, or lane still holding a deferred slice) and
  stale, missing, or unknown planning blocks. `python -m riko.cli._gen_planning --json`
  prints the whole model with links pinned to the current commit instead of writing any
  document. Each Markdown home records the line it starts on and its heading's text,
  exported as `line`, `doc`, and `section`; a heading's `plan_url` is its rendered
  anchor, while a lead-in, which has no anchor of its own, links to its line in the
  source view (`?plain=1#L<line>`).
- **Forward track** — `riko/cli/_gen_forward_track.py` adapts the planning model to an
  external page's contract, `_docs/forward-track.schema.json`, with its page copy in
  `_docs/forward-track.toml`. Run as a module it prints the view for the current commit
  and exits 1 when the view breaks the schema or its cross-reference checks. Work items
  read `<ref> · <title>` (a phase's work items are its slices and riders; a rider takes
  the ref of the slice it rides and keeps its own tag) and carry the optional `planUrl`
  and `location` (`implementation-sequence.md › R7 › R7.fan-in`); they list ready items
  first, then planned and deferred, then complete (within each group, slices a release
  needs come first), and a rider counts as next up with its host. A plan card's dialog
  lists the plan's riders too, greyed after its own slices, each naming what it lands
  with. A phase's exit criteria are not work items: they are its "Closes when" list,
  read from its last three lead-ins and met when the phase lands. Scheduled work is
  whatever an accepted milestone needs: `PlanningData.get_gate` follows only
  prerequisites (`blocked_by`, a container waiting on its slices, a rider shipping with
  its host), while `get_leg` also follows chosen orders and only ranks the ready queue.
  Open phases and plans with gated slices (`PlanningData.gated_slices`) become `areas`:
  one card per phase, and one `kind: "plan"` card per gated plan placed by the plan
  TOML's top-level `area` (a gated plan without one is a planning problem), whose `work`
  is every slice of its plan no phase carries, tagged with its gate, `After <release>`
  for one that follows a release (`PlanningData.following_slices`: it waits on an
  accepted milestone, none waits on it, and the latest such milestone wins), or no tag.
  A card lists its open milestones and the other-area cards it really `needs`. An area's
  cards run next up first; each connected group is placed by `_place` on a grid of real
  in-area `edges`, and the groups pack into bands five columns wide in the `wide` area
  and two in any other; `areaEdges` are the cross-area dependencies, transitively
  reduced. Each milestone lists its `prerequisites` ready, then pending, then landed,
  the open work it `enables` (the following slices it is the latest release of, never
  counted in its gate), and carries its gate `lane` (0 for the longest chain of gates,
  then one lane per gate that branches fork from) and the gate it comes `after`; only a
  gate that follows the one above it gets a connector. `plans` is the shelf of plans
  with no card: each plan file without a gated slice whose slices do not all land with a
  phase, its title from the Markdown H1, and each such slice's status (`ready`,
  `waiting`, `in_progress`, `complete`, `deferred`), `needs` (its unfinished blockers, a
  slice of its own plan by label), and row and column from `_place_shelf`, which centers
  each parent over the children only it leads to. The page opens each plan on its first
  slices and reveals the rest per card, compacting empty columns and drawing a dashed
  "via" connector through a hidden slice. `manage codegen --progress` (left out of
  `--all`) renders the validated view through `_docs/forward-track/index.html.j2` (its
  `style.css` and `controls.js` inlined, and no document wrapper since the artifact host
  adds one) to `output/forward-track.html`, which is never committed: overview tiles,
  Next up, Phases (by number), History, Scheduled work (area boxes on a grid of equal
  columns, the n-th area of each column sharing a row, a `wide` bottom area on its own
  full-width row, the areas in one row sharing its card columns evenly, cards on a CSS
  grid, elbow connectors drawn by the script, dashed cards for plans) beside Release
  gates (one lane box per gate lane, a disclosure open by default whose closed heading
  shows its gates' badges, each gate listing everything its release needs that no
  earlier release brings, not just its direct `blocked_by`, and showing three rows
  before a "Show N more" toggle and an "Enables" line, its dialog listing them in full),
  then the full-width plans shelf (one disclosure row per plan), and a dialog per phase
  and per plan card. It refuses (exit 1, no file) when the view fails its checks. Claude
  republishes the page to the progress-view artifact
  (<https://claude.ai/artifact/Gy1JHYcXhr1EaTdmjEzdYM>) on request.
- **Marked blocks** — `riko/cli/_gen_blocks.py` is the shared helper behind the
  verb, API-surface, and planning generators: it builds the block patterns
  (`<!-- key -->`/`<!-- /key -->` in Markdown, `.. begin key`/`.. end key` in RST),
  rewrites the blocks with the do-not-edit note, and reports drifted ones for
  `manage lint --docs`.

Tests under `tests/internal/` byte/structure-check generated outputs so source and
generated artifacts cannot drift silently.

## Pipeline fixtures

`tests/workflows/*.json` and `examples/workflows/*.json` are workflow documents
(`WorkflowDocument`s) — exactly what `Workflow.serialize` emits by default: indented,
with sorted keys and a trailing newline — and the v2 runtime executes them directly.
They are hand-maintained sources, not generated output. `tests/internal/test_codegen.py`
reparses and reserializes each file, so a committed fixture that drifts from canonical
form fails there.

The `tests/pyworkflows/pipe_*.py` and `examples/pyworkflows/pipe_*.py` modules are a
reduced covering set of hand-maintained typed probes. Their job is to put the
`<Name>RawConf`/`<Name>Conf`/`<Name>ConfRule` shapes in real call position so pyright
surfaces a config-contract error; the same test asserts each probe yields the items
its JSON sibling does. Each probe also demonstrates the `@workflow` contract: its pipe
declares `input_schemas=`/`dependencies=`, and
`TestWorkflowProbes.test_probe_declares_what_its_document_declares` asserts the stamped
metadata `describe_module` reads equals its sibling `Workflow`'s. There is no generator
behind them — edit them by hand, and add one only for a config shape the surviving
probes do not already reach.

Type-only cases live in `tests/typing/{valid,invalid}/`, which the type checker reads
and pytest never collects. A rejected line in `invalid/` carries a rule-scoped
`# pyright: ignore[rule]`, and because `reportUnnecessaryTypeIgnoreComment` is an
error, the type check fails once pyright stops rejecting it. `manage lint --tests`
(`riko/cli/_lint_typing.py`) guards the markers (every `invalid/` `check_*` function
has a rule-scoped ignore, no `valid/` file has any, no ignore omits its rule) and the
baseline (no `tests/typing/` file in `.basedpyright/baseline.json`).

The compiler implementation lives under `riko/runtime/`; workflow loading lives under
`riko/definitions/`:

- `riko/runtime/_compile.py` — the Workflow v2 generator behind `compile_workflow`.
- `riko/definitions/_workflow_definition.py` —
  `Workflow.from_raw`/`parse`/`load`/`serialize` (`Workflow.parse` also reads a
  `PipeDef`, a pipe definition), over the data-returning
  `_normalize.py`/`_migrate.py`/`_serialize.py`.
- `WorkflowIndex` (`riko/types/_workflow.py`) — derives the topology from node ids,
  edges, and outputs; `Workflow.index` builds it, and validation and execution planning
  both read it.
- `riko/runtime/templates/` — `pyworkflow.txt`, the v2 generator template.
- `riko/types/_pipedef.py` — `PipeDef`/`PipeDefLike` and `PipeDag` type contracts;
  all three are exported on `riko.types`.

The console scripts are v2-native. `riko/cli/_document.py` is their one document front
door (`read_document`, `require_workflow`). `build-workflow` reads through
`Workflow.parse`, which detects whether a document is a serialized `PipeDag`, a
serialized `PipeDef`, or a `WorkflowDocument` (`get_document_shape`) unless `--format`
pins the `DocumentShape`. `build-workflow` is the only lenient reader — it accepts all
three and always emits a `WorkflowDocument`; `compile-workflow` and `run-pipe` go
through `require_workflow`, which refuses anything older. The v1 compiler was deleted at
cutover step 5 (2026-10-03).

## Discovery enums & export formats

- **Module catalog is derived, not declared.** `riko/modules/_metadata.py` discovers
  built-ins and reads decorator-set metadata. `list_modules()` and
  `describe_module()` expose that truth through supported facades.
- **Discovery enums are generated.** `riko/modules/_names.py` owns the flat
  `Modules` namespace and the `Sources`/`Transforms`/`Sinks` buckets. The stable
  `riko` facade re-exports them; do not hand-maintain parallel lists.
- **Name normalization lives in `riko/definitions/_module_definition.py`; discovery in
  `riko/modules/_metadata.py`.** Public name-accepting discovery APIs
  (`get_module_metadata`, `describe_module`) normalize a string or
  discovery member to the canonical module id before constructing metadata.
- **Formats are not sinks.** `Formats` is the serialization/export enum used by
  `riko/runtime/_export.py` and the write stack. `Sinks` is a generated bucket
  of pipe modules. These are separate axes even when a write module ultimately writes
  a serialized format.
- **Write contracts live below execution.** Declarative write intent and protocols
  are in `riko/definitions/_write.py`; target validation is in
  `riko/definitions/_targets.py`; live session state is in
  `riko/runtime/_write_session.py`; export helpers are in
  `riko/runtime/_export.py`.
- **Async I/O moved out of Bado.** Backend/iterator helpers remain under
  `riko/bado/`, while `async_url_open`, `async_write`, and async temp-file support
  live under `riko/io/` and are promoted through the stable `riko` surface.

The chainable `write` verb and terminal `sink` verb use the same prepared write and
session contracts. `sink` returns `WriteResult`; terminality is a collection
consumption choice rather than a distinct `Sink*` object hierarchy.

## Import contract tooling

Package boundaries are executable policy rather than documentation-only convention.
The relevant CLI is:

```text
manage lint imports                 # canonical check (default)
manage lint imports --relative
manage lint imports --architecture
manage lint imports --all
manage lint --all                   # includes all import checks
```

The implementation is split by responsibility:

- `riko/cli/_import_graph.py` — pure AST module and import discovery, parsed once per
  `manage lint imports` run and shared by the canonical and relative checks.
- `riko/cli/_lint_canonical_imports.py` — rejects internal imports through re-export
  facades when a canonical defining module exists.
- `riko/cli/_lint_relative_imports.py` — requires relative sibling imports within a
  package.
- `riko/cli/_lint_import_architecture.py` — runs the `[tool.importlinter]` contracts
  from `pyproject.toml` in process, reads their layers (`ImportLayers`), and defines
  the `same_layer` custom contract type behind the same-layer public-import rule
  (`IAR001`).
- `riko/cli/_import_commands.py` — shared selector command and exit-code handling.

The current layer/package mapping is documented in
`gameplans/dependency-layers.md`. Keep that document and the executable mapping in
sync when source is moved between package groups.

## Tooling & environment notes

- **`manage` is a thin composer.** `riko/cli/manage.py` registers commands; private
  `_build`, `_lint`, `_docs`, `_test`, `_upgrade`, `_codegen`, `_release`, and
  import-lint modules own implementation by reason to change.
- **`manage` console-script collision.** `mezmorize` also declares a `manage`
  script. If install order selects the wrong executable, invoke
  `python -m riko.cli.manage`. Tox uses the module form to avoid that ambiguity.
- **`uv`.** Use `uv run --active ...` when the current shell environment should win
  over the default `.venv`.
- **`uv.lock` is the only tool-version source.** CI installs with `uv sync --locked` and
  runs ruff, rumdl, and the workflow linters through `uv run --no-sync`; tox uses the
  lock runner. The pre-commit ruff, rumdl, actionlint, and zizmor hooks are
  `language: python` local hooks pinning `ruff==<locked>`, `rumdl==<locked>`,
  `actionlint-py==<locked>`, `shellcheck-py==<locked>`, and `zizmor==<locked>` in
  pre-commit's own environment, so they need neither `uv` on the Git client's `PATH`
  nor an active venv (`uv run --active` without `VIRTUAL_ENV` silently falls back to a
  stale `.venv`). Those pins are the only copies of locked versions outside `uv.lock`:
  `manage upgrade` rewrites them and
  `manage lint --deps` fails when one drifts. That lint also requires every `[project]`
  dependency to be imported at run time, except the data-only packages deptry's
  `DEP002` ignore list names (`tzdata`, which `zoneinfo` reads itself). Upgrades happen
  locally:
  `manage upgrade` runs `uv lock --upgrade` (or `--upgrade-package` per `--package`) and
  syncs the active environment with every group and extra. Both hold to
  `[tool.uv] exclude-newer = "1 week"`: no release younger than a week resolves, a
  security fix included, so an urgent one needs uv's `exclude-newer-package` override
  for that package (the maintainer's own `csv2ofx`, `meza`, `mezmorize`, and `pygogo`
  are exempt). Runtime dependencies and extras declare floors only, each the lowest
  version the suite passes at on Python 3.12, and upper bounds only for a known
  incompatibility; dev-group linters keep minor caps, except the workflow linters
  (`actionlint-py`, `shellcheck-py`, `google-yamlfmt`, `zizmor`), which take floors
  only: nothing lifts a cap but a printed warning, and the lint gate surfaces a release
  that adds checks. `manage lint --bounds`
  (`riko/cli/_lint_bounds.py`; explicit, never in `--all`, and run after every
  `manage upgrade`) flags a cap that excludes the newest release older than the
  window, a floor the lowest-direct resolution lifts, and a floor riko fails to install
  or import at; without PyPI it warns and passes. `tox -e floors` (also a CI job) runs
  the suite at the floors, and `tox -e <leg> -- pytest …` reproduces a CI leg.
  `--daily` skips when `.cache/last-upgrade` holds today's date, which
  only a successful full upgrade and sync writes.
  `[tool.pyright] pythonPlatform = "Linux"` keeps local type checks on CI's platform.
- **Dependency defect checks.** `manage upstream` (`riko/cli/_upstream.py`; explicit,
  never in `--all`, never in pytest) calls each dependency riko works around directly
  and prints one line per check: state, dependency, check, and evidence. `present`
  (the workaround stays) and `skipped` (not installed) pass; `fixed` (the workaround
  can go) and `error` fail. `manage upgrade` runs it in a fresh interpreter after a
  successful sync and warns without failing. The ledger is
  `_docs/gameplans/upstream-fixes.md`.
- **External tripwires.** `manage lint --external` (`riko/cli/_lint_external.py`;
  explicit, never in `--all`) asks GitHub through `gh` about each slice's `waits_for`
  entries and each lane's `watch`, skipping complete and deferred slices. It prints one
  line per tripwire: state, tripwire, the slice ref or lane id it blocks, and evidence.
  `waiting` passes; `tripped` (issue closed as completed, repository exists, or lag
  reached `days`), `dropped` (issue closed for another reason), and `unknown` (missing
  issue, version file, or bundled tag: fix the plan's data) exit 1. Offline, signed out,
  or on any `gh` transport failure it warns and passes; a missing `gh` raises. A watch
  reads the upstream version the downstream's latest release bundles (the JSON `version`
  in `version_file` at that tag) and measures the age of the oldest newer upstream
  release, ignoring drafts and prereleases. A tripped or dropped wait means: delete the
  entry and re-plan the slice (an issue closed as completed may only have been folded
  into another, so go and look). A tripped watch means: reconsider the switch's timing,
  then raise or remove the watch.
- **Test layout lint.** Each `tests/<tier>/__init__.py` is generated whole by
  `manage codegen --tests` (`riko/cli/_gen_tier_index.py`) from the files'
  `Test<Subject>` classes. `manage lint --tests` fails when the file differs from its
  generated form. An `Async<Subject>` class is left out when its `<Subject>` or
  `Sync<Subject>` is in the same file, so a twin pair takes one index entry. A bare
  section keyword (`Examples`, `Returns`) on its own index line reads as a docstring
  section to pydocstyle, so name such subjects longer. The bound checks take
  `[tool.pytest.ini_options] timeout` (`get_backstop`) as the outer bound of a test with
  no `timeout` marker. One scope walk (top-level function, class, method) feeds both the
  bound checks and the public `gen_bounds(tree)`, which yields
  `(owner, Bound, is_marker)` for `.claude/tidy/fit_bounds.py`; the fitter also
  imports the walk itself (`gen_scopes`, `Scope.get_outer`) and the literal readers
  (`gen_module_constants`, `get_seconds`, `get_leaf`), so the two tools read a marker,
  a constant, and a number literal (never a `bool`) the same way. An inline multi-line
  `parametrize` table and a `pytest.param` row without `id=` are plain findings. What
  these checks and the tracked-doc-read check cannot see is listed in the
  `riko/cli/_lint_tests.py` module docstring.
- **Basename lint.** `manage lint --basenames` fails when two modules under `riko/`
  (`__init__.py` aside) share a file name. Deliberate pairs are allowlisted in
  `DUPLICATE_BASENAMES` in `riko/base/_config.py`; an allowlisted name that is no longer
  shared also fails, so the allowlist is pruned when a pair is renamed away.
- **Typing escapes.** basedpyright's `reportExplicitAny` (an error under
  `[tool.pyright]`, off for `tests/` and `examples/`) gates explicit `Any` in `riko/`
  against the committed `.basedpyright/baseline.json`, so a new `Any` fails
  `manage lint --check-types`. The baseline lowers itself when an `Any` goes (keep the
  diff); rerun `basedpyright -p pyproject.toml --writebaseline` only when the user
  accepts a new `Any`. `reportExplicitAny` misses an `Any` reached through a module
  attribute (`typing.Any`, `t.Any` after `import typing as t`,
  `typing_extensions.Any`), so `manage lint --qualified-any` (`_lint_qualified_any` in
  `riko/cli/_lint.py`, in `--all`) fails on each one under `riko/`, quoted type
  expressions included (`upstream-fixes.md`, basedpyright). Ruff's `TID251`
  bans `typing.cast` in `riko/` (tests and examples are exempt). The ban fires on a
  `from typing import cast` import and on a qualified call, so a needed cast uses the
  qualified `typing.cast(...)  # noqa: TID251` form, which lets the `noqa` sit on the
  call's own line; Ruff's `RUF100` fails a stale one.
  `reportPrivateUsage`, `reportUnusedFunction`, and `reportUnusedClass` are errors
  for `riko/` too (private usage is off for `tests/` and `examples/`); a deliberate
  cross-module private use, such as the execution and tee internals shared between
  sibling modules, carries `# pyright: ignore[reportPrivateUsage]`, and
  `reportUnnecessaryTypeIgnoreComment` fails one that goes stale.
- **Pylint and file-length checks.** Pylint's whole-package run stays explicit
  (`manage lint --strict`, not gated). `manage lint --pylint` (in `--all`) enables only
  the messages Ruff and basedpyright lack and the package passes clean
  (`_PYLINT_MESSAGES` in `riko/cli/_lint.py`). `duplicate-code` stays out of it: the
  repeats it finds are deliberate (facade `__all__` lists, generated configs, sync/async
  twins). `manage lint --module-lines` ratchets the longest package module down to
  pylint's `max-module-lines` (also its warning level), and `--tests` ratchets the
  longest tier test file down to `SPLIT_LINES`; both go through `ratchet_longest` in
  `riko/cli/_ratchet.py`, whose `floor` stops a ceiling going stale once it is reached.
- **Escape-baseline timer.** basedpyright's `.basedpyright/baseline.json` and the
  `# noqa: TID251` casts gate each site; `manage lint --escapes` (in `--all`) only adds
  staleness: it records their counts in `[tool.riko.escapes]` through
  `ratchet_ceiling(strict=False)`: the recorded count is the lowest reached, only a
  new low restarts the clock, a higher count is reported without failing, and no new
  low within `stale-days` warns.
  Deliberate `reportPrivateUsage` ignores have no clock.
- **Single-use helper ratchet.** `manage lint --helpers` (`riko/cli/_lint_helpers.py`)
  finds each `A -> B -> C` chain under `riko/` whose `B` and `C` are called once: one
  calling function each, never imported by another module, and, for a method, never
  defined or used on `self`/`cls` by a subclass in another module (one whose bases,
  matched by bare name or attribute tail, reach the method's class through scanned
  classes; an unrelated class with a same-named method does not count). Methods are
  keyed by class, and `self.x`/`cls.x` resolves through same-module base classes; any
  other `obj.x` or identifier string in the same module, and any module- or class-level
  use, counts as a non-function caller. A same-named attribute or string in *another*
  module does not count. `KEPT_HELPERS` in the same file is the keep-list of
  `(repo-relative path, qualified name)` helpers that stay by ruling (holds or sits
  inside a try/except, passed by reference, `cached_property`, per-item closing
  generator, or a sync/async twin); a function that calls itself counts as its own
  caller, so a recursive one is never single-use and needs no entry; kept helpers are
  neither counted nor printed, and an entry that is no longer a single-use helper fails
  the lint as stale. It counts the remaining distinct single-use helpers `B` against
  `[tool.riko.helpers] chains` through the same ratchet and prints the chains only when
  the count exceeds the ceiling.
- **Ownership lint.** `manage lint --ownership` (`riko/cli/_lint_ownership.py`, part of
  `lint --all`) checks that every stream the execution layer (`riko/execution/*.py`)
  builds reaches an owner: no `_Owned` wrapper; a run's `add` only inside its registrars
  (`_register_port`, `build_envelope_stream`/`abuild_envelope_stream`,
  `_build_splitter_ports`/`_abuild_splitter_ports`, `_RunStream`);
  and a stream factory's result (`amap`, `async_iter`, `as_async`, `to_async`,
  `to_sync`, the unwrap and envelope adapters) is an owner's argument, returned or
  yielded, a `with` context, set on a run attribute, or bound to a name one of those
  later receives. Limits: it follows only direct arguments and the containers,
  conditionals, and comprehensions around them, so a stream stored in another record is
  reported; `as_async` counts as a factory whatever its argument; `for`/`async for`
  directly over a factory call is reported; and a name counts as owned when any owner
  receives it on or after the line that binds it, whichever branch. The runtime twin is
  the autouse `no_leaked_async_generators` fixture in `conftest.py`, which fails a test
  whose riko async generator reaches the loop's finalizer (`QUIET_LEAKS` exempts).
  That detector sees only async generators: a sync wrapper dropped while holding a
  resource raises `ResourceWarning` from `auto_close.__del__`, which the suite turns
  into an error, and close-counting tests cover the rest.
- **Ratchet staleness.** Recording or lowering a ceiling also records the day as
  `<key>-lowered` under it (a holding ceiling without one gets today's date). A ceiling
  holding longer than `[tool.riko.ratchet] stale-days` prints a warning; without that
  key there is no check. A ceiling of 0 never goes stale. Exit codes never change.
  Under GitHub Actions the warning, and any `pyproject.toml` change the run makes (CI
  discards it), print as `::warning::` annotations.
- **Docstring parameter-section lint.** `manage lint --docstrings` flags a parameter
  with a default under `Args:`, one without under `Keyword Args:`, and a `**kwargs`
  bag under `Args:` (`gen_misplaced_params`); `Args:`/`Keyword Args:` entries out of
  signature order, ignoring names that are no parameter such as bag keys
  (`gen_unordered_params`); a starred `*args:`/`**kwargs:` entry under `Args:` or
  `Keyword Args:` in any docstring, since a variadic parameter's entry is its bare name
  (`gen_starred_entries`); and a run of two or more blank lines in any docstring.
  Built-in pipe docstrings list `item`, `conf`, and `context` under `Args:` and the
  call options under `Keyword Args:`; a pipe's signature is `*args, **kwargs`, so none
  of those names is a parameter and the checks never see them.
- **Docstring review-note lint.** `manage lint --docstrings` flags a docstring line
  that starts with a `TODO` marker (bare or after `#`) or carries an unquoted `???`
  outside doctest source (`gen_review_notes`); a mid-line `TODO` and a double-backtick
  ```` ``???`` ```` are prose and pass.
- **Docstring run-binding lint.** `manage lint --docstrings` flags a `>>> NAME = run(`
  line in a doctest whose pytest name (dotted module path plus qualname) contains
  none of `ASYNC_DOCTEST_MARKERS` (`riko/base/_config.py`, `async`/`bado`;
  `gen_run_bindings`). In the same doctests it flags a name bound by importing the
  async extra (`ASYNC_EXTRA`: `anyio`, `asyncer`, `httpx`) and read by a later
  example outside a function body (`gen_extra_reads`); an example that calls `run(`
  or imports the extra itself is exempt. Without async support conftest skips such a
  doctest's `run(` and extra-import examples one at a time, so the bound name would
  be undefined for the examples after it; only `async`/`bado` doctests are skipped
  whole. `manage lint --rst` runs the same two checks over each `.rst` doc file, which
  runs as one doctest named after the file (`gen_skipped_example_issues`).
- **Docstring example lint.** `manage lint --docstrings` also flags a doctest line
  that ends in `is None` (`gen_null_checks`; the bare call shows a `None` result), a
  doctest that imports a public name through a private `riko` module path, a module
  example in an underscore-prefixed module that defines no public name or only
  type-only public names (aliases, `Protocol`s, `TypedDict`s, exceptions, constants),
  and a missing one in an underscore-prefixed module whose public names include a
  function or a class other than a `Protocol`, `TypedDict`, or exception. The last
  three read the
  public names from `riko/base/_api_surface.py`: `STABLE` maps to `riko`, `EXTENSION`
  to `riko.ext`, `EXT_CODEGEN` to `riko.ext.codegen`, and `TYPES` to `riko.types`,
  first match winning (`resolve_public_path` in `riko/cli/_docstyle.py`).
- **Docstring name-binding lint.** `manage lint --docstrings` flags a doctest name
  that no example imports or defines and that is no builtin (`gen_unbound_names`),
  and a class or function example that imports a name its own module defines
  (`gen_own_name_imports`). Class and function examples run with their module's
  globals, so they may use the module's own definitions bare; a module docstring
  gets no such allowance and imports its own names through the public path. A name
  the module only imports, or both imports and assigns (an optional import with a
  fallback), never counts as its own.
- **Stale citation lint.** `manage lint --docs` fails on a backticked
  `tests/<tier>/test_*.py` citation (in the tracked `_docs/` root docs, gameplans,
  `CONTRIBUTING.rst`, `CLAUDE.md`, or `docs/*.rst`) or `riko/*.py` citation (in the
  tracked `_docs/` root docs, `CLAUDE.md`, `README.rst`, or `CONTRIBUTING.rst`;
  gameplans, `MILESTONES.md`, and `docs/` keep history) that names no current file. A
  line saying the file was deleted, retired, removed, dropped, merged, or superseded is
  exempt (`gen_stale_test_citations`/`gen_stale_path_citations` in `riko/cli/_docs.py`).
  The same documents' `path::Class[::test]` and `Class::test` citations must name a
  current test class or test, and a bare backticked `test_*` name (a `[param-id]` suffix
  allowed) must be carried by a current test or test file
  (`gen_stale_test_symbol_citations` over `gen_test_symbols`). A symbol followed by
  `` in `tests/<tier>/test_*.py` `` must live in that file, not just somewhere. One
  whose file is missing is left to the file check, and a citation must sit on one line
  to be checked. Likewise, a `` `name` (`riko/…py`) `` or
  `` `Class.member` (`riko/…py`) `` pair in the `riko/*.py` citation documents must name
  something that file binds at top level, imports included, or that its top-level class
  binds (`gen_stale_source_symbol_citations` over `gen_source_symbols`). To cite a
  location rather than a definition, write `` `name` in `riko/…py` ``. An
  `` `a`/`b` (`riko/…py`) `` pair checks both names, and a bare `b` after a dotted `a`
  takes `a`'s class (`` `C.x()`/`y()` `` cites `C.y`). A bare backticked private name
  (`` `_name` ``, `` `_name()` ``) in any tracked `_docs/` document outside `archive/`,
  `research/`, and `MILESTONES.md` must be bound or read somewhere under `riko/` or
  `tests/`, module names and `_`-prefixed string literals included
  (`gen_stale_private_names` over `gen_private_names`); besides the history words, a
  sentence that plans ahead (target, planned, next, future) and a paragraph carrying an
  ISO date (a dated history note) are exempt. A sentence never runs past its block
  (`gen_paragraphs` in `riko/cli/_docs.py`, line-based for Markdown and RST alike): a
  block ends at a blank line or a blank quoted line (`>` alone), and a list item, table
  row, or heading starts a new one. Fenced code stays scanned.
- **Reserved-terms ruling lint.** `manage lint --docs` also fails when a `BANNED_TERMS`
  phrase (`riko/cli/_lint_terms.py`) is missing from the `## Reserved terms` section of
  `_docs/DOCUMENTATION_STANDARD.md` (`gen_unruled_terms` in `riko/cli/_docs.py`); the
  section ends at the next level-two heading. The check reads a tracked Markdown
  document, so it is a lint rather than a pytest test (`_docs/gameplans/testing.md` §1).
- **Coverage ratchet.** `manage test --ratchet` counts `missing_lines` from a JSON
  report written to a fresh temp folder. That folder also holds the run's coverage data
  (`COVERAGE_FILE`), so another pytest run in the checkout cannot erase or combine it.
  Coverage runs on the `sysmon` core (Python 3.12 `sys.monitoring`; about the cost of a
  no-coverage run) and measures the console scripts through `patch = ["subprocess"]`.
  The root `conftest.py` puts the checkout first on `PYTHONPATH`, so those subprocesses
  run the checkout under test (a git worktree included) rather than whatever checkout
  the venv's editable install points at. Dev-only `manage` modules are listed in
  `[tool.coverage.run] omit`, so a new `manage` helper module must join that list. The
  ceiling is specific to the full dev environment on Python 3.12; other environments run
  `--no-cov`.
- **Python 3.12+.** Prefer PEP 695 type parameters and modern union syntax.
- **Doctests are tests.** Source/docs examples under the configured pytest testpaths
  are collected; avoid copying the same happy-path example into multiple files.
- **Pub/sub state.** Runtime pub/sub lives under `riko/runtime/_pubsub/`; tests reset
  that context-local hub state between cases.
- **`DotDict`.** The implementation lives in `riko/base/_dotdict.py`; fast paths
  for simple keys should remain simple rather than routing everything through
  dotted-path parsing. A read checks the casefolded store first and walks a dotted path
  only when no key has the whole name. Item assignment and `update` are literal and
  write the store directly (`update` copies a plain dict's or another `DotDict`'s
  entries in one store update). Only `set`/`delete` write a dotted path: they copy the
  mappings on the path and nothing else, so they never edit the caller's nested dicts
  or re-read sibling fields, and their cost grows with the sizes of the mappings on that
  path rather than with the item's top-level keys. `DotDict` interprets no
  configuration; `resolve_conf` (`riko/parsing/config.py`) does.
- **`meza` resolves from PyPI releases only.** riko declares a `meza>=` floor and no
  git source, so the lockfile and a user's install see the same meza; a riko change
  that needs unreleased meza waits for a meza release (`exclude-newer-package` admits
  it before the one-week release-age rule would). Meza owns the lower-level conversion
  semantics referenced by the runtime contract. Defects riko works around in meza and
  its other dependencies are tracked in
  [gameplans/upstream-fixes.md](gameplans/upstream-fixes.md).
- **Local type stubs.** meza ships no type information, so `typings/meza/` holds
  hand-written `.pyi` stubs that basedpyright reads from its default `stubPath`. They
  cover only the meza names riko imports, so a new meza import needs its stub here
  first. `basedpyright --verifytypes` does not read `stubPath`, so a meza base class of
  a riko class that reaches the verified surface is declared instead as a
  `TYPE_CHECKING` facade in the subclass's module, with the meza import in the `else:`
  branch (`_Objectify` in `riko/coercion/_objectify.py`). feedparser is untyped too:
  `typings/feedparser/` stubs `parse` and `FeedParserDict`, typing `entries` (and its
  `items` alias from feedparser's `keymap`) as riko's `ParserRSSEntry`, so those entry
  TypedDicts in `riko/types/_rss.py` must keep matching what both feed parsers emit.
- **Changelog style.** `docs/CHANGES.rst` records user-observable behavior in the
  shortest useful form; implementation moves and private helper names do not belong
  there unless they change a supported import or command surface.
- **2026-introduced defects share one bullet.** A fix for a defect that first
  shipped after v0.67.0 (whose code predates the 2026 rewrite) gets no bullet of its
  own: the general **Fixes** bullet covers it. Fixes for behavior v0.67.0 already had
  keep their own bullets. The general bullet names
  classes of fixes (async runs, dates, …) but no release and no individual fix; a new
  2026-origin fix whose class is missing extends the list.
- **Declined migration lines.** These changes get no `docs/CHANGES.rst` or
  `docs/MIGRATION.rst` line:
  - `async_map(content=)` → `source` and `async_write(filepath=)` → `dest`: positional
    parameters renamed, so positional calls are unaffected.
  - `riko.ext.protocols` and `riko.types.DynamicConf`: both first shipped after v0.67.0
    and are superseded within the unreleased rewrite (`DynamicConf` is exported from
    `riko.ext`).
  - `riko.types.modules.AnyConfRule`: dropped from `__all__` only, so a plain import
    still works.
  - `riko.bado.itertools.async_map`: an unlisted module with no guarantee per
    `docs/MIGRATION.rst`; the name lives on `riko` and `riko.bado`.
- **Summary-first bullets.** Bullets that share a shape fold into one leading bullet
  whose items are nested sub-bullets: "Added to ``riko``: …", "Added to
  ``riko.ext``: …", and "Added module options: …" under **New**; "Invalid input now
  raises instead of being ignored or yielding nothing: …" (no exception types) under
  **Changes**; "Removed (old → replacement): …" under **Removed**, nested like the
  rename list; and "Fixed <subject>: …" for several fixes to one subject. Each item
  keeps only its name and a few words; what a name does belongs to its docstring, and
  API walkthroughs go to the Cookbook or FAQ. A list a reader needs in full (the
  ``RIKO_*`` variables, an old-to-new call map) gets a doc home and the bullet points
  at it. **Dev** is one line pointing at ``manage --help``.
- **Unreleased features get one entry, not a history.** The changelog describes the
  delta against the *last release*, so a feature that has never shipped (today:
  `Pipeline` and the workflow model) is one "Added …" bullet under **New** that
  states what the feature does when it ships. Each change to it on `next`/`features`
  edits that bullet in place; never append "`Pipeline` gained …", "`Pipeline.write`
  now …", or similar deltas against a state no user has seen. A placeholder verb that
  raises `NotImplementedError` is not user-observable behavior and is not mentioned at
  all; the bullet is written against the capability that will actually ship. Deltas
  are written only against names that appear in a released version.
- **Changelog order.** A release's sections run **New**, **Changes**, **Removed**,
  **Fixes**, **Dev**, so everything that breaks an upgrade sits together. Every section
  follows one subject order: core model (`Pipeline`, `Workflow`, `Context`); workflow
  formats and CLI; module authoring (decorators, `ModuleDefinition`, registry,
  `riko.ext`); I/O and async (`riko.io`, `riko.bado`); individual modules' behavior;
  settings. Within a subject the most user-impacting bullet leads, and a bullet that
  depends on another comes after it.
- **No type entries.** A name that only ever appears in annotations (type aliases,
  `TypedDict`s, annotation-only `Protocol`s, and other `riko.types` names) gets no
  changelog line in any section: not in New, not as a Changes delta, and not as a
  "→ `riko.types`" pointer in a Removed list. A name users write in code that runs
  (constructing it, passing one of its members, subclassing or implementing it) is a
  concrete class and keeps its line: `ModuleMetadata`, enums such as `CastType` and
  `Formats`, and protocols extension authors implement such as `SupportsRead`.
- **Define once, in reading order.** A term the release introduces gets its gloss (and
  its `riko.` prefix) at its first mention anywhere in the release section, and the bare
  ``name`` after that. The leading bullet is written so it needs no term defined later.
- **Released sections keep shipped names.** A released section describes what that
  release shipped: it never borrows a later concept's name (`WorkflowModule`, stored
  workflow) for an earlier artifact. Where the shipped term is now banned
  (`BANNED_TERMS` in `riko/cli/_lint_terms.py`), name the artifact by its identifier or
  command instead (a ``pipe_<id>`` name, a Python module ``compile-pipe`` generated).
  "Define once" applies per release section, so each section glosses its own first
  ``PipeDef`` as "pipe definition (``PipeDef``)".
- **One citation form per name.** A name importable from two places is cited by its
  stable path (``riko.async_map``, not ``riko.bado._map.async_map``) unless the
  change is specific to the other location (a re-export removal). A method carries its
  receiver, spelled by the variable-naming rule (``pipeline.open(items)``,
  ``flow.serialize``, ``resource.strategy``); a classmethod or constructor carries its
  class (``Pipeline.from_module``, ``Workflow.parse``). A dot-led ``.method`` appears
  only in a run of methods on a receiver the same sentence just named. The verb names
  what the method acts on: attribute chaining "chains a module", never "a workflow".
- **A rename is a lookup, not a definition.** The rename bullet under **Changes** alone
  maps old to new names, as one "Renamed (old → new):" bullet with one nested
  `old` → `new` sub-bullet per pair. Other bullets, **New** included, use the new name
  bare, with no "(formerly …)", so **New** preceding **Changes** needs no forward
  reference.
- **No cross-section pointers.** Never write "see above/below". A bullet that only makes
  sense alongside a rename or removal folds into that bullet instead (e.g., an attribute
  added to a renamed exception, or the new behavior of a removed argument's
  replacement).

The source hierarchy itself is not a compatibility promise for private modules.
It is an internal architecture promise: code belongs in the lowest package layer
that owns its responsibility, and `manage lint imports --architecture` enforces the
runtime direction between those layers.
