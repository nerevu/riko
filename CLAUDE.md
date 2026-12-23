# riko

Python stream processing engine modeled after Yahoo! Pipes.

This file is the router: purpose, the current package hierarchy, API tiers,
cross-cutting invariants, coding style, and project quirks. Long-form detail lives
in `_docs/` (see the Docs Map); read `_docs/DOCUMENTATION_STANDARD.md` before writing
docstrings or doctests, and start status questions at `_docs/PHASE_CHECKLISTS.md`.

## Key Paths

The repository is grouped by dependency responsibility. The enforceable layer DAG
is `_docs/gameplans/dependency-layers.md`; detailed file ownership is
`_docs/KEY_PATHS.md`.

| Path | Role |
|---|---|
| `riko/__init__.py` | stable application facade; implementations live below it |
| `riko/base/` | bottom-layer constants, paths, logging, strings/iterators/date/graph helpers, generic guards/narrowing and record helpers, `DotDict`, canonical identity encoding, sentinels, exceptions, private API declarations |
| `riko/types/` | static contracts: streams/items, configs, options, compiler/pipeline/resource/I/O types, enums/wrappers |
| `riko/coercion/` | casts, `DynamicConf`, **generated** objconf classes, objectification |
| `riko/bado/` | stable async backend/iterator API; transport/file I/O is in `riko/io/` |
| `riko/definitions/` | immutable/declarative module, resource, target, write, and Workflow v2 graph contracts, plus workflow loading/saving (normalize, migrate, serialize); the `Context` (`_context.py`) and `Resource` (`_resource_definition.py`) definitions live here |
| `riko/io/` | sync/async URL/file I/O, serialization, re-encoding |
| `riko/parsing/` | config parsing, XML/HTML/document parsing |
| `riko/rss/` | feed discovery, parsing, entry normalization |
| `riko/execution/` | explicit execution layer: execution planning, one-shot sync/async executions, lifetime primitives, execution-local resource acquisition and owned-resource cleanup, event sink |
| `riko/runtime/` | executable orchestration: export, resolver/registry, pipelines, pub/sub, write sessions, codegen |
| `riko/modules/` | built-in pipe implementations; private decorator/preparation/metadata/looping internals; generated discovery names |
| `riko/ext/` | supported extension-author facade + extension codegen/name helpers; shares the `modules` architecture layer |
| `riko/cli/` | CLI commands, private generators, docs checks, and import-contract linters; `manage.py` stays a thin composer |

Concrete file locations (export, compiler, executions, stores, pipelines, planning
data, ...) are in `_docs/KEY_PATHS.md`.

## Dependency Direction

The package hierarchy is executable policy. Current layers are:

```text
base < types < {bado | coercion | definitions} < io < parsing < rss
        {bado | coercion | definitions} < execution
        {execution | parsing} < runtime
        {rss | runtime} < modules < api < cli
```

`Context` and `Resource` are definitions, so their modules map to `definitions`.
`riko.ext` and `riko.modules` share the `modules` layer. `riko.__init__` is `api`;
`riko._package` is `base`.

The layer DAG's one source is the `[tool.importlinter]` layers contract in
`pyproject.toml`. `manage lint imports --architecture` runs its contracts, including
the same-layer public-import rule, and `manage lint imports --all` runs all import
contracts. `manage lint --all` includes
the import checks and is the standard CI lint path. There are no upward imports,
function-local ones included: move the shared contract to the lower owning layer or
split the type so the higher layer extends it.

## Docs Map

| Path | Role |
|---|---|
| `_docs/KEY_PATHS.md` | current source-tree map and file-local invariants |
| `_docs/INTERNALS.md` | codegen/discovery/import-lint/tooling internals |
| `_docs/gameplans/dependency-layers.md` | authoritative human-readable package DAG + executable import-policy mapping |
| `_docs/RUNTIME_CONTRACT.md` | **stable** shipped runtime guarantees; feature/end-state topics live in gameplans |
| `_docs/IMPLEMENTED.md` | as-built companion: what ships and where it lives; landing status lives in the planning TOML |
| `_docs/PHASE_CHECKLISTS.md` | generated status tables plus done-phase summaries |
| `_docs/MILESTONES.md` | P-track history companion, not forward implementation order |
| `_docs/ROADMAP.md` | routing-only authority index for shipped contracts, active owners, status/history, and forward sequence |
| `_docs/gameplans/implementation-sequence.md` | authoritative forward dependency order among owner contracts |
| `_docs/gameplans/` | active target/implementation plans, one semantic owner per concept |
| `_docs/gameplans/*.toml` | planning-data source (dates, edges, lanes, decisions) beside each owning gameplan; status, order, and next-up are derived |
| `_docs/research/` | prior art/rationale; context only, never authoritative |
| `_docs/archive/` | older superseded material until it leaves the tree; history only (new superseded plans are deleted, git history keeps them) |
| `_docs/DOCUMENTATION_STANDARD.md` | authoritative docstring/doctest/`__init__.py` standard |
| `_docs/API_SURFACE.md` | STABLE `riko` / EXTENSION `riko.ext` / private import contract; generated name blocks come from `riko/base/_api_surface.py` |
| `docs/CHANGES.rst` | user-observable changelog vs the last release; no private implementation-move journaling; an unreleased feature (`Pipeline`) is one "Added" bullet edited in place, never a stream of "gained/now" deltas (`_docs/INTERNALS.md`) |
| `docs/MIGRATION.rst` | consolidated supported migration guide |
| `docs/DAG_FORMAT.rst` | bare-bones DAG format + `build-workflow`/`compile-workflow`/`run-pipe` |
| `README.rst`, `docs/{FAQ,COOKBOOK,INSTALLATION}.rst`, `CONTRIBUTING.rst` | user-facing docs |

## API Tiers

- **STABLE** — application code imports from `riko`.
- **EXTENSION** — module/integration authors import from `riko.ext`.
- **TYPES** — supported typing imports live under the documented `riko.types`
  surface where explicitly exported.
- **PRIVATE** — underscore modules and non-exported implementation paths may move;
  their placement expresses internal architecture, not a SemVer promise.

The supported name sets are declared once in `riko/base/_api_surface.py`; the
marked blocks in `_docs/API_SURFACE.md` are generated from that source.

## Async Backend

`riko.bado` is the stable AnyIO-only async namespace and falls back to sync-only
behavior without the async extra; async transport/file I/O lives in `riko/io/_async.py`.

## Cross-cutting invariants

Non-obvious decisions that shape code across modules — **do not silently revert
them**. A one-off bug belongs in its regression test and changelog entry, not as a
new permanent bullet here.

- **`is None` over truthiness** — `0`, `False`, and `""` are valid values. Missing
  data is not the same as a present falsy value.
- **One canonical identity system** — durable identity (checkpoints, generation,
  idempotency, fingerprints) uses the shared canonical encoding layer in
  `riko/base/_canonical.py` (`canonicalize`/`canonical_bytes`/`digest`), never
  Python's randomized `hash()` or an ad-hoc encoder (`freeze*` names are reserved for
  immutability, e.g. `freeze`/`json_freeze`). It distinguishes types Python conflates
  and raises on unsupported/cyclic values; process-local caches may bypass instead of
  raising. Definition fields holding user values compare through its never-raising
  `canonical_key` (attrs `eq=canonical_key`), so `1` and `True` stay unequal.
- **Immutable prepare** — `Module.prepare()` returns a frozen `PreparedModule` with no
  mutable call cache; call-site options cannot leak across items/concurrent invocations.
  A node is prepared once per execution plan
  (`PreparedNode.sync_interface`/`async_interface`), and the prepared state is plain
  data so the process executor can ship it.
- **Immutable definitions, mutable execution** — `Context`, resource definitions,
  module definitions, and write intent are structural snapshots. Derive changed
  definitions; never smuggle execution-owned mutable state back onto them.
- **Definition/execution split** — declarative resource/write contracts belong in
  `riko/definitions/`; concrete lifecycle/session state belongs in the explicit
  execution/runtime layers.
- **Foreign-option guard raises at decoration/import time** — handing one decorator
  another decorator's option is an author error, not a runtime data condition.
- **Pool/pipe lifecycle** — an execution owns and closes its one worker pool;
  executions are one-shot; exceptional termination discards buffered/partial
  output rather than silently committing it.
- **Lazy async I/O lifetime** — a lazy parser must retain its async URL/file handle
  through iteration. Do not shorten the lifetime with an `async with` that exits
  before the returned iterator is consumed.
- **Architecture is enforced** — new modules must classify into the layer DAG.
  Only `TYPE_CHECKING` edges are exempt; module-scope and function-local runtime
  imports may not point upward.

## Coding Style

- No comments unless the logic is genuinely non-obvious.
- Single `return` statement per function; no early-return style unless an existing
  specialized pattern explicitly requires it.
- Runtime data conditions degrade only when the data contract survives
  (`logger.warning` + carry on). Missing required call arguments are programming
  errors and raise; `require_arg` in `riko/base/_require_guards.py` owns that pattern.
- Docstrings follow `_docs/DOCUMENTATION_STANDARD.md`: annotations own types except
  the documented pipe conventions; summaries use third-person present. Public
  modules (and private files whose re-exported API includes a function, or any class
  other than a type-only or exception class, enums and records included) keep a
  useful entry-point example; one example is a soft default, not a cap when distinct
  modes or a complete workflow need more. Public package docstrings preserve
  namespace purpose/audience/stability rather than collapsing to generic one-liners.
- No internal jargon in shipped text. Phase codes (`R4B`/`P10`), gameplan/section
  refs, `_docs/` paths, and ticket ids never appear in docstrings, comments, test
  names/`xfail` reasons, `docs/*.rst`, or runtime messages — say what the behavior or
  pending capability is in plain English; keep phase cross-refs in `_docs/` and here.
  Full rule: `_docs/DOCUMENTATION_STANDARD.md` (No internal jargon in shipped text).
- **A `Pipeline` variable is `pipeline`, never `flow`** — in code, tests, examples,
  docs, gameplans, and drafts alike: `fetch = Pipeline.from_module("fetch")`,
  `pipeline = fetch.with_execution(...)`, `stream = iter(pipeline)`. `flow` names
  only a bare `Workflow` (`flow = pipeline.workflow`). Don't copy `flow = ...` from
  older text; rename it. Examples never rebind a name: each step gets its own. A
  `PipelineDefinition` is `definition` (or a step name), never `pipeline`.
  The rule runs both ways: a `Workflow` binding is `flow`, never `workflow` (the
  decorator's name); `manage lint --bindings` enforces it and knows the exempt
  fields and keywords. A `RawWorkflow` mapping is `raw` (unenforced).
- **Workflow forms go by their type names** — `Workflow`, `RawWorkflow`,
  `WorkflowDocument` ("workflow document" on first use), `PipeDef` ("pipe definition"
  on first use), `PipeDag`; old JSON is a "serialized `PipeDef`". Full rule and
  exemptions: `_docs/DOCUMENTATION_STANDARD.md` (No internal jargon in shipped text).
- New code is fully typed and documented. Prefer type narrowing over `cast`; narrow
  untyped values once at the boundary and carry the tightened type forward. A value
  that is a workflow node id is annotated `NodeId`, never bare `str`.
- **Constants at the top** — after the imports come the module `logger`, then `type`
  aliases, then constants, private (`_NAME`) before public (`NAME`), one-line
  constants on adjacent lines; a helper a constant calls goes just above the first
  constant that needs it. Only test `pytest.param` tables stay above their class.
  The shared `/tidy` skill's `lift_constants.py` applies the order (`.claude/hints.md`
  `## tidy` gives riko's `--generated` options).
- **Bounds vs counts** — a *bound* caps what may pile up or run at once: typed `Limit`,
  checked with `require_limit`, `math.inf` lifts it (never `0` or `None`), and its
  default is finite. Its name is `limit` (calls or tasks in flight), `buffer` (items
  held for a consumer), or `*_cache_size`. Its minimum is the smallest value that still
  makes progress: `1` for a `limit` or a tee's `buffer`, `0` (unbuffered handoff) for a
  stream's `buffer`. A *count* says how many things to create or take: plain `int`,
  never infinite, named for the thing counted (`worker_cnt`, `threads`, `count`,
  `stop`), never `limit` or `buffer`; a plural noun names the objects themselves. A
  name implies its type. The public `concurrency` setting is a bound under its
  documented name.
- **One-line conditional expressions only** — use `a if cond else b` only when it
  fits on one line; otherwise bind a named variable with a plain `if`/`else`
  statement and use the name. Never splice a multi-line conditional dict into a
  literal (`**({} if x is None else {...})` spanning lines); bind it first.
- **attrs record shape** — store what a record is built from and derive the rest as
  a `cached_property`; a `Factory`/private init alias is only for state a caller may
  legitimately supply, never to inject a derived value. A function that builds `X`
  is an `X.from_*` classmethod; a function over one record is its method or
  property; a filter needed in two places is one cached view on the owning type.
- A predicate property restating `x.attr is None` does not narrow `x.attr`, and a
  `TypeIs` method cannot narrow `self` (type guards narrow their first argument and
  need a distinct type to narrow to). When callers need the narrowed value, let them
  test the optional attribute itself; add a predicate only for readers that need just
  the boolean. Where the variants genuinely differ, model them as a tagged union so
  `isinstance`/`match` narrow.
- Guard optional imports with `try/except` and set the backend/feature flag in the
  exception path.
- Keep package-local imports relative; canonical import and architecture rules are
  enforced by `manage lint imports`.
- **Guards live beside the contract they narrow** — `riko/base/_guards.py` holds only
  guards over generic shapes (mappings, sequences, callables, protocol checks); a guard
  for a specific contract (`is_subpipe`, `is_lifecycle_factory`,
  `is_pipe_id`) is defined in the module that defines that contract. Two exceptions keep
  a guard with its consumer: moving it would need an import the layer rules bar
  (`is_conf_rule`, `_is_seed`), or it decides between alternative forms for a single
  consumer (`is_pipedag`/`is_pipedeflike`/`is_raw_workflow` in `_serialize.py`).
- **`StrEnum` vs `Literal`.** Use a `StrEnum` when a caller
  **supplies the value at a Python call site** (a parameter, or a field callers
  construct) or for a runtime **state** — they get named members and one import instead
  of magic strings; `.value` is canonical. Use a `Literal[...]` when the value only
  **arrives as a serialized/JSON string**, is produced internally and merely
  read/matched (a return tag / discriminant), or is a fixed `ClassVar` tag. Non-string
  internal markers/states use a plain `Enum`. **Carve-out:** the metadata axes
  `ModuleType`/`ModuleCategory`/`ModuleSubtype` stay `Literal` even though they appear
  as `list_modules(...)` args — their canonical form is the bare metadata string; the
  discovery *tree* is the enum layer. A lone sentinel option beside another type
  (`concurrency: int | Literal["auto"]`) is also `Literal` — a one-member enum buys no
  choice, only a public name; promote it to a `StrEnum` when a third member arrives:
  an enum earns its keep at three or more members; with one or two, use a bool, a
  `Literal`, a raise, or move the decision into the caller.
- **Callable parameter names.** `fn` is a callable the user supplies
  (`Pipeline.map(fn)`, `CallableNode.fn`); `call` is a pipe's or node's prepared call,
  its configuration and context already bound (`NodeCall`, `ItemCall`,
  `build_item_call`); `func` is any other callable (helpers, pools, parsers).
- **Exception names.** `error` is the exception that is the outcome: raised,
  propagated, or primary (`raise X from error`, `with_cause(error, cause)`). `failure`
  is a secondary exception held back, noted beside a primary or stored to raise later
  (`*failures`, `raise_stored(failure)`). `cause` is what an error translates. An
  `__exit__`/`__aexit__` takes `(kind, error, *_)`, naming `traceback` only when
  it passes it on; never `exc` or `err`.
- **Coroutine prefix marks a sync twin.** Give an `async def` an `a`/`_a` prefix only
  when it has a sync counterpart of the same name (`run`/`arun`, `close`/`aclose`,
  `write`/`awrite`); sibling sync/async classes never share a method name across colors.
  An async-only helper keeps a plain name (`maybe_async`, `as_awaitable`). An `async_`
  prefix only says the function is async-flavored and may be a plain `def`
  (`async_pipe`, `async_get_temp_file`). Names that mirror stdlib/AnyIO
  (`enter_async_context`, `run_sync`) are exempt.
- **Function-verb vocabulary.** Name a function by what it does. The eight verbs a
  developer weighs are in the table below; each row's rule is the test. `require` is not
  "`resolve` but raising": it is the general narrow-or-raise / prerequisite-enforcement
  verb, and `require(resolve(...))` is one specialization of it, which is why the
  `require_str`/`require_mapping`/`require_options` guard family carries it. `build`
  absorbs the old `prepare`/`convert`/`make`. Specialized verbs are not alternatives to
  weigh: `cast` (coercion), `compile` (compiler), `generate` (codegen: returns generated
  source), `gen_` (generators: a generator function must use it, a method that yields
  may), `migrate` (version migration), `serialize`, `register`,
  `read`/`write`/`open`/`close`, `bind` (resource binding only; fixing a call's
  configuration is `prepare`), and `is`/`has` for predicates (an attrs `validator=`
  callable keeps the predicate name it checks, `_is_single`/`_has_pipe`: attrs owns the
  raise).

Rows are in decision order: take the first verb whose rule fits, and start the
docstring summary with its word (`manage lint --docstrings` enforces the match). The
table is generated from `riko/base/_verbs.py` (`manage codegen --verbs`); the full
table with each verb's meaning, raises, returns, and example, and the commonly
confused verb pairs, are in `CONTRIBUTING.rst`.

<!-- verb-rules: Generated by `manage codegen --verbs`. Do not edit manually. -->
| Verb | Summary starts with | Rule |
| --- | --- | --- |
| `load` | Loads | **MUST** cross an acquisition boundary |
| `validate` | Validates | **MUST NOT** transform or return a replacement value; observationally idempotent |
| `require` | Requires | **MUST NOT** silently default, repair, or substitute; **MAY** use lookup or context |
| `resolve` | Resolves | **MUST** involve reference, context, fallback, or precedence; chooses what applies rather than canonicalizing the input |
| `parse` | Parses | **MUST NOT** use resolution context; the input is a representation *of* the output |
| `normalize` | Normalizes | **MUST** be idempotent; **MUST NOT** use resolution context |
| `build` | Builds | Creates a new artifact from semantic components; dependencies should be explicit |
| `get` | Gets | **MUST NOT** acquire external or ambient state; does not canonicalize or construct a substantial artifact |
<!-- /verb-rules -->

A function doing two of these is named for the guarantee callers rely on; its summary
may describe the inner step (`require_from_keys` builds a guard that requires). The
lint's `COMPOUND_FUNCTIONS` allowlist records those exceptions.

Defaults split `normalize` from `resolve`: filling an omitted field with the default its
contract fixes (an embed without `conf` means `conf: {}`) rewrites a shorthand, so it is
a `normalize`; substituting a default the caller supplies or chooses
(`resolve_enum(default=)`) is a fallback, so it is a `resolve`.

## Project Quirks

- **uv** — run commands as `uv run --active --no-sync ...`: `--active` uses the
  current shell venv instead of creating a repo `.venv`, and `--no-sync` skips the
  re-sync (and editable rebuild) uv otherwise does on every call. Refresh the venv
  explicitly with `uv sync --active --group dev --all-extras`.
- **Python 3.12+** — `requires-python = ">=3.12"`; use PEP 695 type params and
  modern union syntax.
- **Doctests are tests** — configured pytest testpaths include source/docs/examples.
  Before deleting a doc example, confirm its behavior still has an executable owner;
  before adding any pytest test, search every tier and the doctests for the behavior
  it asserts (the overlap rule in `tests/__init__.py`).
  When async support is unavailable, Async/Bado doctests are skipped whole and any
  other doctest's `run(...)` examples and async-extra imports (`import anyio`) are
  skipped individually, so do not add `is_sync` fallback branches solely for doctest
  collection.
- **`manage`** — `riko.cli.manage:manager` is the Click entry point. `manage.py`
  composes private command modules by reason to change. It collides with
  `mezmorize`'s console script in some install orders; use
  `python -m riko.cli.manage` if the wrong executable wins.
- **Codegen selectors** — `manage codegen` defaults to config; `--config`,
  `--names`, `--api`, `--tests`, `--verbs`, `--user-agents`, `--planning` are
  additive; `--all`
  runs all generators. `--progress` writes the git-ignored progress page and is
  never part of `--all`.
- **Generated files are never hand-edited** — `riko/coercion/_configs.py`,
  `riko/modules/_names.py`, `riko/types/_module_ids.py`, `riko/base/_user_agents.py`,
  the marked name blocks in `_docs/API_SURFACE.md`, the verb tables in `CLAUDE.md`
  and `CONTRIBUTING.rst`, the `<!-- planning-* -->` blocks (sourced from
  `_docs/gameplans/*.toml`; edit the TOML, run `manage codegen --planning`),
  the `tests/<tier>/__init__.py` tier indexes, and `.basedpyright/baseline.json`
  (regenerate with `basedpyright -p pyproject.toml --writebaseline`; it lowers
  itself as `Any`s go) all have canonical sources and drift guards. The
  `workflows`/`pyworkflows` fixture trees are not generated; they are
  `WorkflowDocument`s plus hand-maintained typed probes.
  Details: `_docs/INTERNALS.md`.
- **Lint selectors are additive** — bare `manage lint` is Ruff plus rumdl (Markdown);
  `manage lint --all` runs the whole standard suite, every selector and import
  contract included, so none needs a separate run. Type verification with basedpyright
  (`--check-types`/`--verify-types`), pylint strict mode, distribution checks,
  the networked dependency-bounds check (`--bounds`, also run by `manage upgrade`),
  and the networked external-tripwire check (`--external`) remain explicit heavyweight
  checks.
- **CI legs reproduce in tox** — `tox -e py312 -- pytest --no-cov -q TARGET...` for a
  bare leg, `tox -e py313-extras -- …` for an all-extras one; `tox -e floors` runs the
  suite at the declared dependency floors.
- **Whole-tree gates run through `gates.py`** — every full `lint --all`,
  `test --ratchet`, `--check-types`, `--verify-types`, `prettify`, or `codegen` run, in
  any skill or ad hoc, goes through `python ~/.claude/skills/land/gates.py run <gate>`,
  which runs the gate's command from `.claude/land/land.toml` and records the pass
  against the tree, so `/land` skips it instead of rerunning. A bare run records
  nothing. Targeted runs (one file, `-k`) stay bare. The gate runner is maintainer
  tooling that lives in the user-level skill outside the repository; without it, run
  the plain `manage` commands from `.claude/land/land.toml` directly.
- **The index is the user's** — the user stages hunks mid-session to approve them, so
  files appearing staged are approvals, never a tool side effect. Agents never stage,
  unstage, or reset the index (`git add`, `git restore --staged`, `git reset`); only a
  handed-over `/land` commit chain does, and the user runs it.
- **Never delete** — no `rm`, `unlink`, `shutil.rmtree`, or `git worktree remove` from
  the shell or scripts, not even in a scratch folder, and no `git stash`, `checkout`, or
  `restore` that discards work in the user's tree. Throwaway output goes in a fresh
  `mktemp -d` folder left for the OS to clean up. Probe old behavior with `git show` at
  the old revision, or make a probe worktree with `/land`'s `handover.py` (never a bare
  `git worktree add`):
  `python ~/.claude/skills/land/handover.py --probe REV --ledger <scratchpad>/plan-out`
  records the worktree so its removal lands in the next `/land` or `/wrapup` handover
  line. The user removes files and worktrees, and only by running handover lines. The
  one exception: Claude may delete files inside a probe worktree, since an experiment
  there never touches the user's work.
- **Restore stashes with pop** — a stash/restore sequence handed to the user restores
  with `git stash pop --index`, never `git stash apply` plus `git stash drop`; pop
  already keeps the stash when it conflicts.
- **Docs stay consistent by lint** — `manage lint --docs` guards the authoritative
  `_docs/` model; transient scratch material does not belong in authoritative root
  docs.
- **Module catalog + discovery enums are derived** — `list_modules()` /
  `describe_module()` read runtime metadata; `Modules`/`Sources`/`Transforms`/
  `Sinks` and `Formats` are re-exported from the stable `riko` surface. `Formats`
  (serialization) is not `Sinks` (pipe category).
- **meza resolves from PyPI releases only** (a `meza>=` floor, no git source);
  lower-level conversion ownership remains with meza where the runtime contract says
  so. Workarounds for meza defects are tracked in `_docs/gameplans/upstream-fixes.md`.
- **Bug-class table** — `python .claude/tidy/mistake_scan.py --classes` ranks the
  defect classes past fixes repaired, with each class's scanner rule or audit probe;
  audits rank risk areas from it, fixes record their class in it.
- **Tunable knobs live in `riko/base/_config.py`** — static project policy plus a
  frozen `Settings` with `RIKO_*` env overrides (a malformed value logs a warning and
  falls back to the default); add operator-tunable defaults there, not as scattered
  literals. Its constants are listed in `_docs/KEY_PATHS.md`.
