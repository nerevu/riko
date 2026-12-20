# Finalized architecture implementation sequence

## 1. Purpose

Translate the reconciled target contracts into an implementation dependency graph for
the `features` branch.

This plan owns **implementation sequencing only**. Semantic ownership remains in the
individual gameplans, especially:

- `execution-semantics.md` — Pipeline execution, Context/Resource, identity, state,
  batching;
- `extensibility.md` — canonical workflow specification and ecosystem contracts;
- `fanout-topology.md` — publish/subscribe/split/routing/fan-in topology;
- `feed-native-streaming.md` — per-module Feed-native migration;
- `connectors.md` — connector/session/credential and concrete adapter contracts;
- `callable-pipes.md` — callable/decorator specialization;
- `provider-integrations.md` — provider semantics, operation waiting, provider-native
  operation import/export/deployment/inspection hooks;
- `mcp.md` — capability discovery/catalog/policy/approval;
- `operations-as-code.md` — `OperationSpec`, `OperationPlan`, Git source-of-truth,
  validate/plan/apply/verify, compatibility, migration, deployment drift;
- `orchestration.md` — external scheduling and durable run boundaries;
- `cli.md` — terminal adapters;
- `release-readiness.md` — public-release gate and pre-1.0 Python API removal policy;
- `module-enums.md` — generated discoverability;
- `testing.md` — test-layer ownership.

The P-track is dated history: every P-phase in the planning data has landed, and the
work its unlanded phases named now belongs to R7.pubsub and to the `module-enums`,
`feed-monitoring`, `testing`, and `extensibility` plans. Its older sketches are not an
API contract; where one conflicts with this dependency graph, the reconciled gameplan
owner and this graph win.

Operations as Code is deliberately sequenced **after** the shared
Core/provider/capability seams it consumes. This document may say when its scaffolding
lands; it must not restate its types or lifecycle contracts.

## 2. Existing work classification

### Keep as foundations

**P8 registry/resolver separation** is structurally correct:

- `ModuleRegistry` resolves module implementations;
- `WorkflowResolver` resolves stored workflows;
- `PipeResolver` is the compiler-free facade;
- entry-point registration remains the external-extension seam.

Do **not** redo that separation. Refactor its types and resolution API when the public
`Pipeline` class lands.

**P9A module-name/taxonomy mechanics** are also retained. Generated module identifiers
remain a discovery layer over canonical string IDs. The shipped `Sinks` bucket is
historical, not part of the final taxonomy: remaining installed-environment aggregate
and `.pyi` work must target module `Sources` / `Transforms` plus the separate `Backends`
/ `Formats` discovery surfaces and must not encode removed `SyncPipe`/`AsyncPipe`,
`write`, `output`, or `Sinks` APIs.

**P10 bounded execution algorithms** are retained conceptually:

- bounded async mapping;
- ordered/unordered delivery;
- worker pools/executors;
- shared concurrency-budget primitives.

They live in the private execution modules `riko/execution/_pools.py` and
`riko/execution/_concurrency.py`; what was `collections.py` survives only as
`riko/runtime/_export.py` (`Formats`, `export`, `list_formats`).

**Workflow graph index** is a retained foundation. `Workflow.index` (`WorkflowIndex` in
`riko/types/_workflow.py`; formerly the v1 `parse_pipe_def`, deleted at cutover step 5)
builds one immutable `WorkflowIndex` (`riko/types/_workflow.py`) that interprets a
workflow's edges exactly once — wire-level `edges`/`incoming`/`outgoing` (ports kept
verbatim) plus node-level `order`/`upstream`/`downstream`/`roots`/`leaves`/`outputs`. It
replaces the old `ParsedPipeDef` `graph`+`wires` fields; R4A's
`migrate_v1_to_v2()`/`normalize_workflow()`/`validate` build on it and R4B's
`ExecutionPlan` reuses its structural facts. The v1-behavior-preserving deltas it still
carries (`_OUTPUT` as a node, verbatim ports, dropped orphans) are resolved at the R4A
boundary, not in the index — see
[extensibility §3.11](extensibility.md#311-reuse-of-the-shipped-graph-index). Keep
execution concepts (resolved callables, portals, resource values, task groups) off it.

The reuse seam runs *through* the compiler, not around it. Graph
parsing/validation/ordering/resolution is kept and adapted; the legacy
generator-construction tail is replaced. Concretely: graph ordering (`topological_sort`,
cycles reported by `WorkflowIndex.cyclic`),
`ModuleRegistry`/`PipeResolver`/`WorkflowResolver`, the `WorkflowIndex`, and the
argument-binding *concepts* in `_get_input_module`/`_gen_pykwargs` all survive into R4B
preparation. What was replaced (and deleted at cutover step 5, 2026-10-03) is
`_gen_steps`/`_build_pipeline`/`build_pipeline`, which resolved, wire, invoke, and
construct a running generator in one pass keyed off "the last topologically-sorted
module." R4B splits that boundary one step later — preparation produces an immutable
`ExecutionPlan` of prepared nodes (no invocation), and a separate run step executes it
against explicit `outputs` rather than a terminal-module assumption. The `PipeDag`
reader and `gen_parented_graph`'s orphan-dropping stay on the v1 authoring/migration
side and do not feed canonical v2 preparation.

### Retain but reshape

**Current module decorators/preparation** remain the parser invocation seam. Extend
existing preparation to inject declared execution-bound `resources`; do not add a second
signature-based DI system.

**Current `_serialize.py` canonicalization/cache work** is the starting point for one
shared freezing system, but its current representation is process-local and unsuitable
for durable identity. Refactor rather than layering a second serializer beside it.

**Current sync/async pub/sub hubs** are useful behavioral fixtures and migration inputs.
Their process/contextvar ownership and hidden sentinel/id bookkeeping are superseded by
execution-owned subscription runtime state and canonical publish edges.

**Current writer/adapter mechanics** behind the `write`/sink-target experiments are
useful migration inputs. Reuse streaming writer, codec, and adapter mechanics where they
fit `WriteNode`; retaining those mechanics does not retain either old public
abstraction.

### Remove at the R5C clean-break

Shipped-but-interim surfaces exist only until the write effect can take their place,
then are removed under the pre-1.0 clean-break policy with no deprecated wrapper, alias,
compatibility enum/category, or legacy loader form. The fluent **`sink()`** terminal
verb that shipped alongside the R3 write-session seam was already deleted with the v1
pipe classes at the v1 cutover; there is no public `sink()` — terminality is a
graph-position/consumption property, not a second verb — and no serialized `SinkNode`
ever existed. What remains:

- the shipped Python **`riko.modules.write`** module, removed when `Pipeline.write()` /
  `WriteNode` lands. Serialized `PipeDef`s (pipe definitions) containing `write` are
  handled only by the bounded v1 migration boundary in R4A/extensibility.

### Superseded target designs

Do not implement these pending-plan shapes:

- public `ExecutionContext`;
- `BatchPipe` or a separate public `BatchPolicy` execution model;
- `SourceCheckpoint` / `CheckpointStore` parallel to `StateStore`;
- generic state-store leases;
- `state_checkpoint="replay"|"persist"`;
- separate `AgentGraph` / `AgentNetwork` execution system;
- argparse-shaped CLI plugin contracts;
- public `collect()` execution terminal (`first()`/`afirst()` are permitted one-item
  readers and `open()` a scoped run handle; see
  [execution-semantics.md](execution-semantics.md));
- a public `sink()` terminal parallel to `write()` (the interim fluent `sink()` that
  shipped with the R3 write-session seam was deleted at the v1 cutover, see above);
- execution knobs on `with_config()`;
- RDP-owned generic `Checkpoint` or sequence/expansion-path identity;
- duck-typed lifecycle discovery on arbitrary resolved resource values
  (`open`/`aopen`/`close`/`aclose` introspection) as the conceptual resource model;
- a global batch backend preference ladder (`Arrow → Polars → Pandas → list`);
- automatic callable fingerprinting treated as sufficient for durable semantic identity;
- a Core-owned `OperationSpec`/`OperationPlan` or second operation runtime;
- provider-local `CompatibilityReport` or capability catalog;
- orchestration-owned operation source-of-truth/planning semantics.

## 3. Dependency graph

<!-- planning-graph: Generated by `manage codegen --planning`. Do not edit manually. -->
```mermaid
flowchart TD
    subgraph a_foundations["Foundations"]
        n_R0["R0 · Characterization and internal naming"]
        n_R1["R1 · Stable errors first"]
    end
    subgraph a_identity["Identity & encoding"]
        n_R2A["R2A · Canonical value encoding"]
        n_R2B["R2B · Semantic identity and version contract"]
    end
    subgraph a_definitions["Definition model"]
        n_R3["R3 · Immutable Context and Resource definitions"]
        n_R4A["R4A · Pipeline definition and Workflow v2"]
        n_R4C["R4C · Callable nodes"]
        n_R4D["R4D · Workflow input schemas"]
    end
    subgraph a_execution["Execution runtime"]
        n_R4B["R4B · Executions and lifetime"]
        n_R11["R11 · Resource seams and lifecycle"]
        n_R7["R7 · Publish, subscribe, and split"]
        n_R9["R9 · Resumable loops"]
        n_R8["R8 · Batch execution"]
    end
    subgraph a_feed_native["Feed-native migration"]
        n_R5A["R5A · Per-item results and provenance"]
        n_R10["R10 · Feed-native cleanup and parity proof"]
    end
    subgraph a_config["Module configuration"]
        n_R4L["R4L · DotDict literal access"]
        n_R4E["R4E · Module configuration contracts"]
    end
    subgraph a_state["Cache, effects & state"]
        n_R5C["R5C · Write and action effects"]
        n_R5B["R5B · Cache replay"]
        n_R6["R6 · Checkpoints and durable state"]
    end
    n_P1["P1 · API boundaries"]
    n_P2["P2 · Objconf → DynamicConf (`ParsedConf` collapsed away)"]
    n_P3["P3 · split `modules/__init__.py`"]
    n_P4["P4 · inference diagnostics"]
    n_P5["P5 · One-shot lifecycle"]
    n_P6["P6 · ExecutionMode"]
    n_P7["P7 · Sync/async parity + true async streaming"]
    n_P8["P8 · Module registry + resolution seam"]
    n_P9A["P9A · enum + taxonomy discoverability"]
    n_P10["P10 · Bounded parallelism + backpressure"]
    n_P12["P12 · Stable errors and events"]
    n_P13["P13 · Public, typing, and internal test split"]
    n_M1["M1 · v1-parity merge"]
    n_M2["M2 · Announcement release"]
    n_M7["M7 · HigherGov production release"]
    n_M9["M9 · HigherGov streaming release"]
    n_M6["M6 · riko-ops preview"]
    n_M3["M3 · Monthly-invoicing release"]
    n_M8["M8 · HigherGov MCP source release"]
    n_M4["M4 · Monthly-reports release"]
    n_M10["M10 · MissionOps automated site"]
    n_M5["M5 · Core 1.0"]
    n_P10 --> n_R4B
    n_R0 --> n_R1
    n_R1 --> n_R2A
    n_R1 --> n_R3
    n_R1 --> n_R2B
    n_R2A --> n_R2B
    n_R3 --> n_R4A
    n_R4A --> n_R4B
    n_R4B --> n_R4C
    n_R4C --> n_R4D
    n_R4C --> n_M1
    n_R4D --> n_R5A
    n_R4D --> n_M1
    n_R5A --> n_M1
    n_R5A --> n_R5C
    n_R5A --> n_R7
    n_R4L --> n_R4E
    n_R4L --> n_M2
    n_R4L -.-> n_R10
    n_M1 -.-> n_R4E
    n_M1 --> n_M2
    n_M1 -.-> n_R7
    n_R4E -.-> n_R5C
    n_R4E --> n_M2
    n_R5C --> n_M2
    n_R5C --> n_R6
    n_M2 --> n_M7
    n_M2 -.-> n_R11
    n_M2 --> n_M3
    n_M2 --> n_M8
    n_M2 -.-> n_R8
    n_M2 -.-> n_R10
    n_M2 --> n_M10
    n_M7 --> n_M9
    n_R11 --> n_M5
    n_R7 -.-> n_R4L
    n_R7 --> n_M1
    n_R7 --> n_M5
    n_M3 -.-> n_R2B
    n_M3 --> n_M4
    n_R2B --> n_R5B
    n_R2B --> n_R6
    n_R2B --> n_M5
    n_R5B --> n_M5
    n_R6 --> n_R9
    n_R6 --> n_M4
    n_R9 --> n_R10
    n_M4 -.-> n_R8
    n_M4 --> n_M5
    n_R8 --> n_R10
    n_R10 --> n_M4
    n_R10 --> n_M5
    classDef planned fill:#ffffff,stroke:#8c959f
    classDef in_design fill:#fff8c5,stroke:#9a6700
    classDef in_progress fill:#ddf4ff,stroke:#0969da
    classDef complete fill:#dafbe1,stroke:#1a7f37
    classDef deferred fill:#f6f8fa,stroke:#d0d7de
    classDef proposed stroke-dasharray:5 5
    class n_P1 complete
    class n_P2 complete
    class n_P3 complete
    class n_P4 complete
    class n_P5 complete
    class n_P6 complete
    class n_P7 complete
    class n_P8 complete
    class n_P9A complete
    class n_P10 complete
    class n_P12 complete
    class n_P13 complete
    class n_R0 complete
    class n_R1 complete
    class n_R2A complete
    class n_R3 complete
    class n_R4A complete
    class n_R4B complete
    class n_R4C complete
    class n_R4D complete
    class n_R5A complete
    class n_R4L complete
    class n_M1 in_progress
    class n_R4E planned
    class n_R5C planned
    class n_M2 in_progress
    class n_M7 planned
    class n_M9 planned
    class n_R11 planned
    class n_M6 planned
    class n_R7 in_progress
    class n_M3 planned
    class n_R2B planned
    class n_R5B planned
    class n_R6 planned
    class n_R9 planned
    class n_M8 planned
    class n_M4 planned
    class n_R8 planned
    class n_R10 in_progress
    class n_M10 planned
    class n_M5 in_progress
    class n_M6 proposed
```
<!-- /planning-graph -->

Feed-native migration is **incremental across this graph**, not deferred wholesale to
R10. Ordinary streaming transforms may migrate once R5A supplies the final
value/provenance envelope; streaming write migrates with R5C; send/receive/split migrate
with R7; batch representation optimization lands with R8. R10 is the final legacy-seam
elimination and parity proof.

The two R4 slices deliberately separate definition from execution. R4A freezes the graph
language and normalization boundary before R4B executes it. That is the same
definition/IR-before-runtime split used by mature workflow/compiler systems and keeps
authoring sugar, migration, and graph validation out of execution code.

**Recorded ordering decision (2026-10-03).** R5A and R7 run *before* R5B/R5C so the
branch reaches the v1-parity merge (§4, "M1") without waiting on cache or effects; the
graph already permits that, so this is sequencing, not a dependency change. R4C and R4D
are the callable-node and input-declaration slots that the parity path needs and that
earlier revisions left unnumbered.

**Recorded ordering decision (user, 2026-11-22).** R5C moves before M2 (it deletes the
STABLE `Sinks`/`riko.modules.write`); R5B leaves the M4 path and follows R2B in parallel
with M4's connector and provider slices (R2B feeds both R5B and R6 directly); R4L is
built in parallel with R7.fan-in and R7.pubsub and merges right after M1; M3 pulls the
resource-seam slice and the read-only connector slices forward; M4 pulls the Airtable
and provider CRUD slices forward; R8 is decoupled from R6's position (a negotiation
spike after M2, the full phase after M4).

The graph is intentionally not identical to P8–P14 numbering. The reconciled
architecture introduced foundational identity/resource/state work that cuts across those
phases.

### Phase closure rule

Every R-phase closes against three questions:

- **ADD** — what canonical capability or contract now exists?
- **MIGRATE** — which existing consumers, representations, or mechanics now use it?
- **DELETE** — which superseded runtime, surface, shim, or representation is now gone?

A phase is not complete while both the canonical path and its superseded implementation
remain, unless the older form is an explicitly bounded compatibility boundary with a
named owner and removal point.

Compatibility must terminate at an ingress boundary; it must not preserve a parallel
runtime path.

A phase's exit answers them in order as its last three lead-ins,
`**<phase>.add: <title>.**`, `**<phase>.migrate: <title>.**`, and
`**<phase>.delete: <title>.**`. When a phase
genuinely has nothing to migrate or delete, its exit criteria say `none` explicitly
rather than omitting the category.

Exit criteria are not slices: they have no planning-data entry, and they count as met
when the phase lands. A phase that is not sliced yet plans its work as the phase itself
until it is.

### Slicing and deferral

A phase that reaches the next-slice table (§6) is sliced before any of it is built: its
slices go in the planning TOML, each with a lead-in, and `manage codegen --planning`
regenerates the tables. An edge names the smallest work its downstream needs: a slice
when one slice is enough, the whole phase only when all of it is.

Deferral means no known trigger. Once a slice has a blocker it is not deferred, and a
deferred slice's lead-in names the condition that would revive it. A landed phase never
holds a deferred slice: before the phase lands, a slice whose trigger is now known is
scheduled under the work that triggers it, and one still without a trigger moves to an
open plan with its revival condition. `manage lint --docs` reports a complete phase,
plan, or lane that still holds one. Planned work never waits in prose: only a deferred
slice's lead-in may call its work `unscheduled` or `unsequenced`, which
`manage lint --docs` also checks.

### Phases, plans, and milestones

Each planning record answers one question. A plan owns what its work is and how it
behaves. An R-phase changes Core: it adds a canonical contract, migrates its consumers,
and deletes what it supersedes, so it closes against the phase closure rule. A milestone
owns what ships and names the phases and slices its release needs.

Work gets an R-phase only when it replaces a Core contract that other code must migrate
off. Adapters, providers, CLI commands, product integrations, and external proofs build
on Core contracts without changing them: their slices stay in their own plans, and a
milestone waits on those slices directly. A plan slice rides an R-phase (`lands_with`)
only when that phase's own change carries it.

A release holds only what it needs. A milestone's scope is what it reaches through
prerequisites: `blocked_by` edges, a container waiting on its slices, and a host
carrying its riders. A chosen order, including the order of a container's slices, ranks
work and never pulls a slice into a release.

## Areas

Each R-phase belongs to one area which the §3 graph groups phases by.

**foundations: Foundations.** Characterization seams and stable error families laid
before any replacement.

**identity: Identity & encoding.** Canonical value encoding and version-first semantic
identity.

**definitions: Definition model.** Immutable `Context`/`Resource`, the
`Pipeline`/Workflow v2 IR, callable nodes, and input schemas.

**execution: Execution runtime.** Private executions and lifetime, fanout and
publish/subscribe, batching, and loops.

**config: Module configuration.** Literal `DotDict` access and strict conf contracts.

**feed-native: Feed-native migration.** The per-item envelope, per-module streaming
work, and the final legacy-seam cleanup.

**state: Cache, effects & state.** Replay, write/action effects, durable state, and
idempotency.

**ecosystem: Adapters, ecosystem & release.** Providers, CLI, orchestration,
Operations as Code, external proof, and the 1.0 release gate.

## 4. PR sequence

### R0: Characterization and internal naming

Create a safe seam before public runtime replacement.

Changes:

- rename the internal parser callable alias `Pipeline` → `ModuleWrapper` everywhere;
- characterize the current resolver native-interface behavior;
- characterize source normalization (`Mapping`, iterable, `str`/`bytes`, generator,
  Feed, Awaitable);
- pin the current one-shot execution/lifecycle behavior that should move into private
  executions;
- add failing R2A regression coverage for omitted-vs-explicit-`None` reconfiguration;
- characterize current sync/async pub/sub semantics before deleting hub internals.

Keep P8 behavior unchanged except for type-name cleanup. The characterization suites
live in `tests/internal/`.

**R0.add: Characterization tests pin the seams.** Characterization tests pin the
resolver, source-normalization, one-shot lifecycle, and pub/sub seams that later phases
replace.

**R0.migrate: Parser alias renamed.** The internal parser callable alias is
`ModuleWrapper`, leaving `Pipeline` available for the public definition type.

**R0.delete: No released runtime deletion.** None; R0 intentionally makes no released
runtime deletion.

### R1: Stable errors first

Avoid landing new foundations with temporary builtin exceptions.

Add/normalize the Riko-owned families needed by later PRs:

```text
RikoError
├── ConfigurationError
├── ModuleDefinitionError / ModuleResolutionError / ModuleRegistrationError
├── PipelineStateError
├── ResourceError
├── IdentityError
│   ├── InvalidIdentityError
│   ├── StateKeyError
│   ├── IdentityEncodingError
│   └── CyclicIdentityError
├── StateStoreError
│   ├── StateCodecError
│   │   ├── StateSerializationError
│   │   └── StateDeserializationError
│   └── CheckpointConflictError
├── PublishError
└── SubscriptionError
```

Do not force every current legacy call site through the new hierarchy in this PR.
Establish the public types and use them in new code; migrate old call sites when
touched.

As built, the tree in `riko/base/_exceptions.py` has `RikoError`, the
`ModuleError`/`TargetError`/`PipelineError` (incl. `PipelineStateError`)/`PubSubError`
families, and the `IdentityError` branch's
`IdentityEncodingError`/`CyclicIdentityError`. The rest of the tree lands with its first
consumer rather than as unused types:

- `StateStoreError` (with its codec and `CheckpointConflictError` children) and
  `StateKeyError` → R6;
- `InvalidIdentityError` → R2B;
- `PublishError`/`SubscriptionError` → R7 (today's pub/sub errors sit under
  `PubSubError`);
- `ConfigurationError` and `ModuleDefinitionError`/`ModuleRegistrationError` → R4E
  module contracts (resolution failures already raise `UnsupportedModuleError`);
- `ResourceError` → added when a resource failure contract is defined, most likely with
  the provider sessions [provider-integrations.md](provider-integrations.md) owns.

**R1.add: Stable error families exist.** The stable Riko-owned error families exist; the
families listed above as deferred land with their consuming phases.

**R1.migrate: New foundations use them.** New foundations use those errors, and legacy
call sites migrate when touched rather than introducing new builtin-exception contracts.

**R1.delete: No bulk legacy migration.** None; untouched legacy call sites are
intentionally not bulk-migrated in R1.

### R2A: Canonical value encoding

One deterministic *value* encoder before checkpoints/idempotency/fingerprints
depend on it.

As built: `IMPLEMENTED.md` §Canonical value encoder.

R2 is split because its two halves have very different confidence levels. R2A is
mechanical, fully testable, and safe to make load-bearing. R2B is inherently incomplete
and must not be.

Refactor/generalize `_serialize._to_hashable()` into the shared private freezing layer.

Deliver:

- aligned `NonNullHashable` / `Hashable` static and runtime contracts;
- bool/int, int/float/Decimal distinctions;
- datetime/date/struct_time canonical temporal handling via existing timezone utilities;
- PurePath, bytes, UUID, Enum/StrEnum support;
- recursive tuple logical keys;
- tagged mapping/list/tuple/set/frozenset/dataclass freezing;
- cycle detection;
- deterministic heterogeneous mapping-key sorting;
- canonical UTF-8 JSON encoding v1;
- fixed domain-separated BLAKE2b-128 durable digest helper;
- `Context(identity_encoder="auto")` backend contract may be typed here but backend
  resolution can land with R3.

`repr_cache` reuses the same freezing primitives but may bypass caching on unsupported
values; durable consumers raise.

**R2A.add: Golden encoder fixtures.** Golden canonical bytes/digests and cross-process
deterministic fixtures prove the shared value encoder.

**R2A.migrate: Identity consumers share primitives.** `repr_cache` and every durable
identity consumer use the shared freezing primitives.

**R2A.delete: Randomized hashing gone.** Python's randomized `hash()` and parallel ad
hoc encoders are absent from durable identity paths. R5A/R5B/R6 may depend on R2A
completely.

### R2B: Semantic identity and version contract

Node/resource semantic identity, deliberately weaker than R2A and documented
as such.

**R2A: canonical encoding.** Node semantic fingerprints use R2A encoding.

**M3: not needed for read-only counts.** M3 needs no rerun de-duplication for its
read-only counts, so R2B follows it.

Deliver:

- explicit node/resource `id`;
- explicit `version=` as the **authoritative** durable semantic identity;
- stable definition metadata participating in identity;
- best-effort automatic callable fingerprint helper using AST/config/distribution rules;
- the definition/effective fingerprint split: a node's definition fingerprint
  (configuration, implementation/`version=`, declared resource identities) is stable
  across executions, and its effective fingerprint, computed at preparation with
  canonical encoding from the definition fingerprint, the resolved `{"input": name}`
  values it references, and its upstream nodes' effective fingerprints, is what cache
  keys (R5B) and `StateKey`s/idempotency keys (R6) use
  ([execution-semantics.md §Callable and resource fingerprints](execution-semantics.md#callable-and-resource-fingerprints);
  gameplan audit triage 2026-11-05);
- node semantic fingerprints using R2A encoding and the best-effort/version contract
  above;
- node `version=` override plumbing (`CallableNode.version` is carried but inert until
  then);
- declared resource bindings included in semantic fingerprints by resolved definition,
  not Context lookup name.

The last three were re-homed from R5A on 2026-11-11: R5A is on the M1 path only for the
per-item envelope R7 transports, and no M1 consumer reads a fingerprint.

The scope reduction is intentional. Automatic introspection of arbitrary Python
callables — AST plus closure plus globals plus decorators plus instance config plus
distribution — can never be complete: a changed third-party dependency called from the
body, a runtime-derived global, a C extension callable, generated code, and
monkeypatching all defeat it. Making that the durability foundation turns Riko into a
Python-semantic hashing project before it finishes being an ETL engine.

So the priority is:

```text
automatic fingerprint = convenience/best-effort identity
explicit version=      = authoritative durable semantic identity
```

Automatic fingerprints stay useful for local caching, debugging, obvious
structural-change detection, and semantic fingerprints. Durable checkpoints and
idempotent side effects should use an explicit version when they must survive
software/dependency changes.

`execution-semantics.md` owns the semantics; this split governs sequencing and scope
only.

**R2B.versions: Explicit ids and versions.** Explicit node/resource `id` and an
authoritative `version=` exist; `CallableNode.version` stops being inert, and stable
definition metadata takes part in identity.

**R2B.fingerprints: Definition and effective fingerprints.** Node semantic fingerprints
use R2A encoding and split into a definition fingerprint and an effective fingerprint,
with the best-effort automatic callable helper, declared resource bindings fingerprinted
by resolved definition, identity-encoder selection, and resource identity metadata.
R5B's cache keys and R6's `StateKey`s and idempotency keys wait on this slice alone.

**R2B.decorated-or: Decorated functions on the pipe operator.** Decorated functions on
the right of `|` (a node holding an unregistered decorated module) need R2B.versions'
`version=` for durable identity; [callable-pipes.md](callable-pipes.md) §Existing
decorator model keeps the target. Strict xfail
`tests/public/test_pipeline.py::TestPipelineChaining::test_or_composes_a_decorated_processor`.

Earlier notes call it R4C.decorated-or.

**R2B.add: Explicit identity and versions.** Explicit node/resource identity and
`version=` exist, with automatic fingerprinting kept best-effort.

**R2B.migrate: Version-first identity construction.** Node/resource semantic identity
construction follows the version-first contract.

**R2B.delete: No runtime surface removed.** None; R2B removes no runtime surface, but no
durable contract may depend on automatic callable introspection being complete.

Note (2026-10-20, triage of the dict-key slowdown): the reference encoder is the cost
floor for any mapping-keyed process-local cache. A `repr_cache` hit on a dict argument
builds one JSON sort key per mapping pair per level and costs more than re-parsing the
conf it would save (29/116/439 µs against 26/83/298 µs at 2/10/40 keys), about 7x the
v0.77.3 native-hash key. A byte-identical key-only sort in `_canon_map` gains 13% and
was rejected as not worth touching the durable format. The conf-parse memoization in
`riko/parsing/config.py` was removed instead; memoizing mapping-keyed parses is worth
revisiting only once the accelerated `perf`-extra backend owned here lands.

### R3: Immutable Context and Resource definitions

Establish the public environment/resource-definition model before Pipeline
definitions bind resources and private executions acquire them.

Replace today's mutable execution-oriented `Context` with the target immutable
definition and land the type/normalization boundary, not the execution lifecycle:

- immutable `inputs`/configuration;
- Context-local module definitions and child-Context shadowing;
- public generic `Resource[T]` umbrella with unconstrained resolved value type `T`;
- public `ReusableResource[T]` category for wrappers safe in reusable Context
  definitions;
- private concrete external/factory/one-shot-owned resource variants;
- canonical `ResourceDefinition[T] = ReusableResource[T] | LifecycleFactory[T]` (an
  ordinary `ValueFactory` is not a definition: it must pass through
  `Resource.from_factory(...)` so cleanup ownership stays explicit);
- `Resource.from_external(value)` for caller-owned reusable resource values;
- explicit `Resource.from_factory(factory, *args, **kwargs)` for arbitrary
  constructors/provider callables, including sync/async callables and optional explicit
  cleanup;
- direct implicit ResourceFactory recognition only for unambiguous lifecycle-definition
  forms (sync/async generator or context-manager definitions), never arbitrary
  `callable(x)` or bare classes;
- bind `from_factory` args first, then validate the remaining invocation signature as
  exactly `()`, `(ctx)`, or `(ctx, resources)` with the reserved semantic names;
- return annotations remain optional and advisory for typing only;
- one-shot `Resource(value, cleanup=...)` remains a low-level
  compatibility/execution-local form outside `ResourceDefinition`, so reusable
  `Context.with_resource()` cannot accept it;
- eager validation of the complete declared resource graph, including symbolic
  dependency aliases, late binding through effective Context shadowing, missing
  dependencies, duplicate declarations, signatures, and cycles regardless of
  `lazy=True`;
- resource identity metadata includes stable factory/bound-argument/cleanup/dependency
  configuration, while live external resource values stay opaque and explicit `version=`
  remains authoritative;
- optional first-class `state_store` capability using the same reusable
  resource-definition contract;
- identity-encoder selection;
- `with_module()` / `with_resource()` immutable derivation;
- no catch-all ignored kwargs.

**Not built in R3 (re-homed).** These bullets did not land with R3 and now belong to:

- factory-signature validation (`()`/`(ctx)`/`(ctx, resources)`) and eager validation of
  the declared resource graph (dependencies, cycles, shadowing) → R11, beside the
  resource dependency ordering it already owns;
- `state_store` → R6;
- identity-encoder selection and resource identity metadata → R2B.

Context-local module definitions are owned by the extensibility plan
([extensibility.md](extensibility.md)), not by R3.

R3 classifies and normalizes what can be known from the definition. It must **not**
inspect a not-yet-created factory result to guess its runtime lifecycle. Context
construction also does not open, await, enter, close, or serialize execution-created
resource values. Runtime factory-result validation, single-flight lazy acquisition,
sync/async adaptation, rollback, and cleanup belong to R4B.

Caller-owned `Resource.from_external(...)` values are the explicit exception to "no live
values in a Context": the wrapper may hold the supplied process-local resource value,
but Riko never owns/closes it and no durable serialization guarantee follows from doing
so.

P8's global built-in/entry-point registry remains the default. Context-local module
definitions form an execution-time overlay; they do not require replacing entry-point
discovery.

#### R3-adjacent write-session seam

Landed beside R3, not a separate R-phase. Two foundational corrections that let later
phases inherit the right seams without pulling their runtimes forward:

- the async **operator** wrapper now returns an `AsyncIterator` directly rather than
  `Awaitable[AsyncIterator]`; async processors/splitters keep their awaitable contract
  for now;
- the fluent sync `write()`/`sink()` implementation is moved off the hidden
  `send`/`on_receive` pub/sub channel onto a private write-session mechanism
  (`build_write` → a `WriteSession` lifecycle) shared by both verbs.

This establishes the seam only. The fluent sync and async `write()`/`sink()` verbs that
first drove the sessions were deleted with the v1 pipe classes at the v1 cutover, so the
sessions currently have no production caller. R5C's `WriteNode` is their next caller,
invoking the same preparation/session under the private execution exit stack — reuse,
not replacement. Because writes no longer ride a hidden `send` channel, R7 can remove
send/receive without a write-specific compatibility path.

**R3.add: Immutable definitions and write sessions.** Immutable Context/Resource
definitions and the private sync/async write-session seam exist.

**R3.migrate: Declarations use the definition model.** Reusable resource declarations
use the immutable definition model, and writes use `WriteSession` rather than hidden
pub/sub callbacks (the fluent verbs that did so were later deleted at the v1 cutover;
`WriteNode` in R5C is the future caller).

**R3.delete: Mutable Context behavior gone.** Mutable/catch-all Context definition
behavior and the write path's hidden `send`/`on_receive` dependency are absent; the
explicitly bounded one-shot Resource form remains.

### R4A: Pipeline definition and Workflow v2

Freeze one complete definition/serialization language.

Scope: the public `Pipeline` definition and the canonical Workflow v2 IR.

The new execution runtime consumes it only once it is frozen.

**R3: Context and Resource definitions.** Workflow v2 serializes write intent and
resource references over the immutable definitions R3 established.

Deliver the public immutable `Pipeline[T]` definition/DAG plus the canonical Workflow v2
model. R4A owns definition structure, not runtime implementation of every node family.

Canonical node families:

```text
ModuleNode
ReadNode
WriteNode
CacheNode
ActionNode
SubscribeNode
```

Canonical edge families:

```text
StreamEdge
PublishEdge
```

`publish` is a relationship/delivery edge, not a pass-through `PublishNode`. `split`,
`branch`, `route`, `union`, `merge`, `join`, and `loop` remain registered module
behavior represented by `ModuleNode`; `loop` does not gain a separate graph-node family.

`WriteNode` (and `ActionNode`) carry semantic **intent only** — target, format, `mode`,
and a single unified `keys` list. The caller supplies just one `keys` because a target's
`match_keyed_modes` and `idempotent_modes` are disjoint, so the `(target, mode)` pair
alone fixes whether keys mean record-match identity or idempotency/deduplication
identity — there is no separate `idempotency_key`. They do **not** carry execution
details (`stream`/`buffered`/`incremental`, chunk size, file handle, live resource,
`WriteSession`); delivery granularity stays negotiated at execution time. R4A serializes
this intent and must **not** duplicate the write-session mechanism established alongside
R3. There is no `SinkNode` — terminality is a consumption behavior, not a node family.

Canonical port grammar:

```text
in / out             default port
in:N / out:N         positional port
out:<name>            semantic named output port
```

Legacy stable mapping begins with:

```text
_INPUT   -> in
_OTHER   -> in:1
_OTHER1  -> in:1   (alias of _OTHER; wiring both into one node is rejected)
_OTHER2  -> in:2
_OUTPUT  -> out
_OUTPUT2 -> out:1
_OUTPUT3 -> out:2
```

One source port may fan out to many stream edges. A target stream port has at most one
incoming stream edge; fan-in is represented by distinct `in`, `in:1`, `in:2`, ... ports.
`split` uses positional output ports; `branch`/`route` use semantic named ports where
branch identity is semantic. The registered node/module contract declares valid ports;
edges only connect them.

Workflow v2 normalization is one ingress boundary:

```text
legacy v1 -> migrate_v1_to_v2()
authoring v2 sugar
        -> normalize_workflow()
        -> strict canonical Workflow v2
        -> validate
        -> compile / serialize / execute
```

Deliver:

- top-level `nodes`/`edges` graph envelope;
- full `source`/`target` edge endpoints with explicit node/port; reject `src`/`tgt` and
  `from`/`to`;
- top-level named `outputs`, with omitted output sugar only for one unambiguous leaf;
- top-level `inputs`, each input's schema normalized to full JSON Schema;
- resource references and declared resource slots;
- configured immutable serializable `Target` and `Format` definitions/references;
- `TargetRegistry` contract and sync/async target capability protocols;
- canonical read/write/action/cache/subscription structural fields even when runtime
  execution lands in later phases (checkpoint declarations and the loop
  `until`/`max_iterations` fields were not built here; their structure lands with their
  runtimes in R6 and R9);
- deterministic serialization;
- during 0.x, serialized `PipeDef` input accepted only at the migration boundary,
  warning on migration and normalizing immediately to v2; v2 emitted only;
- `PipeDef` `write` module nodes migrate to canonical `WriteNode` plus Target/Format
  structure; the interim fluent `sink()` never had a serialized node form, so there is
  no legacy `sink` grammar to accept;
- normal runtime loading becomes v2-only at 1.0; an offline pure `migrate_v1_to_v2()`
  utility may remain;
- strict closed canonical schema: unknown structural fields, ports, references, edge
  types, resource slots, duplicate ids, and unsupported versions fail before execution.

Authoring node ids are optional; every canonical node has an id. Omitted ids normalize
to a deterministic readable `<name>-<occurrence>` form. Generated ids are stable for
that normalized definition only; authors provide an explicit `id` when logical identity
must survive structural revisions.

`id` is graph-node identity; `name` is the stable registered implementation identity;
`label` is optional human text.

R4A also locks `Backends` as endpoint/provider identities and `Formats` as serialization
formats. Concrete provider/storage implementations remain connector and provider
adapters. A `Workflow` can therefore validate `Target`/`Format` structure without
importing every optional client library.

Structural validation answers "is this a valid Workflow v2?" Runtime preparation later
answers "can this graph execute with the installed/available contracts and resources?" A
valid workflow document (`WorkflowDocument`) may therefore round-trip a node whose
runtime capability has not landed yet, while execution fails with a clear
unsupported-capability error.

#### R4A slice ordering

R4A is the largest single slice in this sequence and lands as ordered PRs, not one
sitting. The contract for each slice is `extensibility.md` §3; this ordering governs
sequencing only.

```text
R4A.0  vocabulary split
R4A.1  canonical v2 model
R4A.2  normalize_workflow()
R4A.3  validate()
R4A.4  migrate_v1_to_v2()
R4A.5  deterministic serialization + acceptance
```

- **R4A.0 — vocabulary split.** Resolve the `Targets`/`Formats` collision (extensibility
  §3.7): the shipped export `Targets` (serialization formats) becomes `Formats`, and
  `Targets` is redefined as endpoint/provider identities
  (`FILE`/`HTTP`/`S3`/`POSTGRES`/`AIRTABLE`/`INTUNE`). Introduce immutable serializable
  `Target`/`Format` defs+refs, a `TargetRegistry` parallel to `ModuleRegistry`, and
  sync/async target capability protocols. Files: `collections.py`, `targets.py`,
  `_api_surface.py`.
- **R4A.1 — canonical v2 model.** The closed discriminated node union and edge families
  (extensibility §3.3/§3.4), full `{node, port}` endpoints and port grammar, the
  `nodes`/`edges`/`outputs`/`inputs` envelope (§3.2/§3.6), inputs-as-JSON-Schema, and
  the public immutable `Pipeline[T]`. Structural only, no runtime. Files:
  `riko/types/_workflow.py`,
  `riko/definitions/{_nodes,_workflow,_pipeline_definition}.py` (placement supersedes
  the original `riko/workflow/` package note — see the clean-break policy below).
- **R4A.2 — `normalize_workflow()`.** See `IMPLEMENTED.md`. Authoring sugar →
  strict canonical (extensibility §3.1): omitted outputs→`outputs.default` (lone leaf
  only; ambiguity deferred to validate), omitted ids→`<name>-<occurrence>`, port
  aliases, family dispatch + `backend`/`fmt`/`mode` enum coercion,
  `src`/`tgt`/`from`/`to` rejection, string inputs→JSON Schema. The **structural,
  contract-free** pass: it reuses `require_binding` (so a bare-string `resources`
  self-binds, no contract needed), `normalize_strs`, `listize`, and the
  `is_mapping`/`is_listlike` guards; only format-from-locator inference and
  closed-schema rejection are deferred. Full `normalize∘serialize` idempotency is proven
  with the byte-stable serializer in R4A.5. File: `riko/definitions/_normalize.py` (the
  clean-break placement note below supersedes the original `riko/workflow/normalize.py`
  sketch).
- **R4A.3 — `validate()`.** See `IMPLEMENTED.md`. Structural closed-schema
  rejection (extensibility §3.9): unsupported version, empty node set, node-id/key
  mismatch, missing edge/output refs, >1 StreamEdge per target port, publish/subscribe
  edge-family coherence, unresolved resource refs, and a non-empty graph exposing an
  output (closing R4A.2's ambiguous-leaf case). The contract-aware §3.9 rules
  (undeclared ports, fan-in arity, registered conf/params/target-config validation) are
  **deferred**: `ModuleDefinition`/target contracts declare no ports or conf schemas
  yet, so they land with that metadata. Registered module-conf validation is scheduled
  as **R4E** (after M1, before M2). Structural validity is not runtime capability. Home:
  validation is a method on the model — `Workflow.validate()` / `isvalid` in
  `riko/definitions/_workflow_definition.py` — after the refactor that folded the
  standalone `riko/runtime/_validate.py` / `riko.ext.validate_workflow` into the spec.
- **R4A.4 — `migrate_v1_to_v2()`.** See `IMPLEMENTED.md`. Pure v1→v2
  (extensibility §3.1/§3.11): `_INPUT`/`_OUTPUT`/numbered `_OTHER` ports→canonical
  ports, v1 `write` module→`WriteNode` (`backend=file`, `fmt` from `conf.fmt`), terminal
  `_OUTPUT` passthrough→`outputs.default`, orphan handling deferred to validation rather
  than silent erasure. It reuses `normalize_workflow` for the shared structural pass;
  non-structural v1 module fields fold into `conf` for lossless migration. Warns during
  0.x, emits v2 only; the interim fluent `sink()` had no serialized node form, so there
  is no legacy `sink` grammar. File: `riko/definitions/_migrate.py` (the clean-break
  placement note below supersedes the original `riko/workflow/migrate.py` sketch).
- **R4A.5 — deterministic serialization + acceptance.** See `IMPLEMENTED.md` §
  Workflow v2 serialization. Byte-stable `Workflow.serialize`/`Workflow.parse` in
  `riko/definitions/_workflow_definition.py` over `_serialize.py`, full round-trip of
  every supported topology, golden fixtures, and `serialize ∘ migrate` never emitting
  v1-only structure. The **CLI v2-emission** bullet (`compile-pipe`/`build-workflow`)
  and the v1 compiler/fixture deletions are **deferred to R4B**: the extensibility §3.10
  CLI-emission acceptance is superseded by the clean-break policy, which completes the
  v1→v2 CLI/compiler cutover at R4B (the first phase v2 executes). Files:
  `riko/definitions/_serialize.py`, `tests/public/test_workflow.py`.
  **The deferred CLI v2-emission has since landed** at cutover step 3
  ([v1-cutover.md §Step 3](v1-cutover.md#step-3--retire-remaining-v1-cli-consumers)):
  `build-workflow` emits a `WorkflowDocument` from any supported form, `compile-pipe`
  generates from a `WorkflowDocument` through the new `riko/runtime/_compile.py`,
  `run-pipe` executes `WorkflowDocument`s, and `build_pipe_def` gave way to `parse_dag`
  (since folded into `Workflow.parse`). The `SyncPipe`/`AsyncPipe`/Collection class
  deletion (step 4) landed on 2026-10-02 (`69b8bec6`), and the v1 compiler deletion
  (step 5) on 2026-10-03 (`b60acd49`) completed the CLI/compiler cutover.

R4A.5 is the only slice gated on R2A (the canonical value encoder): the structural
slices R4A.0–R4A.4 proceed without it, and the byte-stable serialization/golden-fixture
work waits on it. R4A.0 is both the true unblocked head and the highest-risk decision —
the `Targets`→`Formats` rename touches the STABLE `riko` surface (`_api_surface.py`,
`tests/public/test_modules.py`) — so it is front-loaded to force that decision early.

#### R4A clean-break policy (supersedes the staged 0.x v1 loader)

Decided with the maintainer: R4A does **not** build or maintain a long-lived dual-format
loader. Each PR that lands a v2 construct deletes the v1 construct it replaces in the
**same commit** — there is no compatibility window carrying both. This supersedes the
"released v1 accepted at the migration boundary throughout 0.x" framing in
`extensibility.md` §3.1/§3.10: v1 is not a maintained runtime ingress. The v1→v2
runtime cutover completes **within R4B** (the first phase v2 executes), not gradually
across 0.x and not lingering to 1.0. R4B itself lands incrementally: v2 execution may be
reachable through the public `Pipeline` iteration surface while the v1 compiler still
exists during R4B's slices, provided the v1 compiler/fixtures are removed by the end of
R4B rather than surviving past it. `migrate_v1_to_v2()` is a one-shot corpus-conversion
/ offline rescue tool, never a live loader.

Because R4A.1 sits below any executor, it is the one **add-only foundation** commit —
there is no v1 counterpart to delete yet. Paired deletions begin once a consumer can
flip:

| v1 construct | Deleted at |
|---|---|
| (nothing — pure foundation) | R4A.1 |
| verbatim `_INPUT`/`_OTHER`/`_OUTPUT` ports, `_OUTPUT`-as-node | R4A.2/.4 (normalize/migrate resolve the `GraphIndex` legacy artifacts) |
| v1 `PipeDef`/`wires` compiler consumption (`_index_pipe_def` and its inlined `GraphIndex` assembly, `parse_pipe_def`, `_gen_steps`/`build_pipeline`); the generated `tests/pypipelines` tree and the v1 form of the `tests/pipelines` fixtures | R4B — by the end of the phase (see the incremental-landing paragraph above; v2 may execute through `Pipeline` while the v1 compiler still exists mid-phase, but neither survives past R4B). Cutover step 2 (`47a8f831`) already flipped the fixtures: the JSON is now `WorkflowDocument`s and stays, the generator is gone, and a covering set of hand-maintained probes remains; probes built on `SyncPipe`/`SyncCollection` go with the classes at step 4. Cutover step 3 then removed the CLI's dependence on the v1 compiler — `build-workflow`/`compile-pipe`/`run-pipe`/`benchmark` are v2-native and code generation moved to `riko/runtime/_compile.py` — so the v1 compiler had no consumer left; step 5 deleted it on 2026-10-03 |
| the shipped `riko.modules.write` Python module + its discovery entry; **`SINK_NAMES` + the `Sinks` discovery bucket** | R5C — the write module survives until `WriteNode` executes, and is retired in that same commit (see the R5C section and `v1-cutover.md`) |

`SINK_NAMES` (`riko/base/_config.py`, `{"output","write"}` → the P9A `sink` category)
has no v2 role — extensibility §3.3 defines no `SinkNode`, terminality is a consumption
behavior — but the shipped `write` module must stay resolvable until `WriteNode`
executes, so it is removed in the same R5C commit that retires the v1 `write` module and
the `Sinks` bucket.

The ordered step-by-step cutover checklist for this table (migration-before-deletion
sequencing, per-step drift guards, and the recorded keep-`migrate_v1_to_v2` divergence)
is [v1-cutover.md](v1-cutover.md); this table remains the authority for *what* pairs
with *what*.

**Placement (supersedes the R4A.1 `riko/workflow/` package note).** The canonical model
is not a new top-level package/layer; it lives in the existing declarative-contract
layer. Pure contracts live in `riko/types/_workflow.py`; the node/edge model in
`riko/definitions/_nodes.py`; the `Workflow` model, with
`Workflow.parse`/`load`/`serialize`, in `riko/definitions/_workflow_definition.py`, over
the data-returning `_normalize.py`/`_migrate.py`/`_serialize.py` beside it (amended
2026-10-12, superseding the 2026-10-05 amendment that put `normalize`/`migrate` in
`riko/runtime/`); `PipelineDefinition` in `riko/definitions/_pipeline_definition.py`;
and the runnable `Pipeline` subclass that adds iteration in `riko/runtime/_pipeline.py`,
so no definition imports upward. No `riko/workflow/` package is added.

**R4A.1 landed** (see `IMPLEMENTED.md`): the closed node/edge union, port grammar,
`Workflow` envelope, and public `Pipeline[T]`. `Pipeline` is STABLE (`riko`); the
node/edge/`Workflow`/`Endpoint` model is EXTENSION (`riko.ext`).

**R4A.add: Pipeline and Workflow model.** The public immutable `Pipeline[T]` and strict
`Workflow` model, validation, and serialization path exist.

**R4A.migrate: One Workflow ingress.** Compiler/CLI output and serialized `PipeDef`
ingress normalize once into a `Workflow`, including v1 `write` → `WriteNode` migration.

**R4A.delete: Workflow v1 representation gone.** V1 is absent as an emitted or
internal/runtime representation. During 0.x, only the bounded v1→v2 ingress migration
remains; the offline pure migration utility may survive 1.0.

### R4B: Executions and lifetime

Execute the frozen R4A definition model with one common lifetime boundary.

Scope: private `SyncExecution`/`AsyncExecution` and their lifetime.

**R4A: the frozen definition model.** The executions consume the definition and
serialization language R4A freezes.

**P10: bounded and executor mechanics.** P10's bounded/executor mechanics run under the
common execution lifetime rather than beside it.

Deliver:

- private `_execution/` package;
- fresh `SyncExecution` from `iter(pipeline)`;
- fresh `AsyncExecution` from `aiter(pipeline)`;
- native-wins module resolution over P8 definitions;
- execution-owned exit stack (the async task group moved to R7, the first phase that
  spawns tasks);
- execution-owned worker/portal bridge;
- one execution-local bridge/portal where adaptation is needed;
- source normalization at one boundary;
- immutable fluent chaining;
- `with_execution(...)` for executor/concurrency/order settings plus the execution-level
  shutdown/cleanup budget;
- minimal execution-owned `EventSink` transport and no-op default;
- execution-local resource acquisition/entry/rollback/exit from R3;
- runtime factory-result handling: await awaitables once, honor explicit cleanup first,
  otherwise prefer context-manager lifecycle over close/aclose capability and native
  execution mode over bridging;
- single-flight acquisition (lazy acquire-on-first-use and
  dependency-first/dependent-first ordering moved to R11, whose provider sessions are
  their first consumer; R4B ships `lazy=` as a recorded but not yet honored flag);
- transactional partial-acquisition unwind and comprehensive cleanup-error grouping;
- bounded cancellation-shielded resource cleanup;
- one R4B resource-model cleanup that normalizes user resource declarations into an
  executable lifecycle plan and stops carrying generator/context-manager/instance
  distinctions past that boundary;
- external-resource lifecycle/concurrency proof;
- remove `SyncPipe`/`AsyncPipe`/Collection classes rather than retain deprecated
  wrappers;
- migrate P10 executor/bounded-stream mechanics out of `collections.py` rather than
  reimplementing them.

The minimal `EventSink` is infrastructure, not the full observability layer. R4B owns
dispatch and lifetime only. Later phases define the semantic events/results they
produce; optional OpenTelemetry and other consumers remain ecosystem/observability work.

#### R4B lifetime invariants

1. every execution-spawned task is owned as
   [execution-semantics.md §6.4 Cancellation](execution-semantics.md#64-cancellation)
   requires;
2. every context-managed component is entered on the execution exit stack, and rollback
   is that stack unwinding rather than a separate cleanup path;
3. lifecycle composition is not execution-mode adaptation: potentially blocking sync
   entry/exit is adapted to a worker before it reaches an async stack;
4. cross-mode adaptation happens only at an execution boundary chosen during
   preparation. Parser, module, factory, and extension code never creates event loops,
   portals, executors, worker threads, or task groups;
5. resource cleanup is shielded from ambient cancellation only within the shared
   execution shutdown budget; cancellation remains the primary outcome and no
   per-resource timeout exists initially. This rule is the execution shutdown's: a
   stream closer (`maybe_aclosing`) cannot tell a caller's cancellation from riko's
   own stop, and a cancellation's scope discards notes, so a failed stream close
   raises over a cancellation as over a `GeneratorExit` (2026-12-11, after a pool
   teardown lost a source close failure). Extending this rule to stream closes would
   belong at the shutdown, which can see a pending caller cancellation;
6. event delivery is execution-owned and must not create a parallel callback/lifecycle
   framework.

#### R4B external-resource proof

Do not wait until the Core 1.0 external-package proof to discover that the execution
lifecycle cannot hold a real client. R4B exit tests prove a real sync lifecycle under
**both** sync and async execution, a real async lifecycle under native async execution,
and the fourth quadrant: async-native cleanup under sync execution. Amended 2026-10-31:
that quadrant bridges the cleanup of a value riko produced on the sync portal (an async
factory's cleanup, an `@asynccontextmanager` lifecycle) through the portal, bounded by
the shutdown timeout, and rejects a caller-made value whose only close is async with an
`InvalidPipelineError` before acquisition. (Until then every async-native cleanup on
`SyncExecution` was rejected before acquisition.)

Covered cases: eager open, mid-execution failure rollback, failure-induced task
cancellation, ambient-cancellation-safe cleanup, exception-aware `__exit__`/`__aexit__`
cleanup, and lone-versus-grouped cleanup-error reporting. Lazy open and early consumer
abandonment are deferred past this foundation commit. The
external-package proof covers the **external package API**; R4B proves the **runtime
architecture**.

#### R4B resource-model cleanup

The execution-owned exit stack is the architectural event that lets the resource model
simplify once rather than twice. R4B collapses the two resource-model concerns into a
single cleanup rather than carrying them forward as separate hotspots.

Classify and validate each user declaration once, then prepare it into an executable
lifecycle plan carrying `acquire`, native mode, `enter`, `close`, ownership, and cleanup
policy. After that boundary the runtime consumes the plan; it does not re-inspect the
original generator-vs-context- manager-vs-instance syntax.

As built (user ruling 2026-10-16, reshaped twice on 2026-10-21): the plan is the
definition's stored data, not a separate prepared object. `Resource` stores `_plan`,
`credential`, and `lazy`; `_plan` is a private tagged union defined in
`riko/types/_resource.py` (only `ResourceStrategy` is exported, 2026-10-28) —
`ExternalPlan` / `ValuePlan` / `ValueFactoryPlan` / `SyncLifecyclePlan` /
`AsyncLifecyclePlan`. Each constructor classifies its declaration once
(`build_factory_plan` / `build_lifecycle_plan`, where the generic factory guards
narrow), so no field-pair validator or cast exists. Lifecycle records split on
sync-vs-async, the axis execution dispatches on; each carries the declared `source`
(identity) and a picklable `enter` (a generator function is wrapped through a
module-level partial; a `contextmanager`/`asynccontextmanager` factory is `enter`
itself; a context manager is returned as given). `strategy`, `async_native`, `external`,
and `value` are derived properties. Both executions `match` on the plan; `FactoryKind`
no longer exists. The records are passive: calling a value factory and building a
lifecycle's context manager live in `riko/execution/_resource_acquisition.py` (where the
`(ctx, resources)` invocation extends them), and owned-value cleanup stays in
`run_bridged`/`maybe_async`/`asyncify` (`riko/bado/_util.py`).

1. Classification is input machinery and not the runtime ontology. The normalization
   boundary preserves the distinctions required to acquire and adapt a resource — value
   factory vs lifecycle, an explicit cleanup callable vs intrinsic cleanup, native sync
   vs async — and drops the ones that only described the user's original syntax
   (generator function vs context-manager factory vs instance survives only as the
   `source` a lifecycle record keeps for identity).
2. Public/static `OneShotResource` vs `ReusableResource` remain user-facing declaration
   types (on the stable `riko` surface with `Resource`); `Context` admission is their
   only `isinstance` reader. Reuse, ownership, and no-op-vs-real cleanup are carried
   into execution by the plan variant, not by subclass bodies; the private variants
   (`_OwnedResource`, `_LifecycleResource`, `_ExternalResource`, `_FactoryResource`) are
   absent.

#### R4B cross-mode adaptation — resolved audit tripwires

Preparation is now a resolution snapshot: `ExecutionPlan.from_workflow`
(`riko/execution/_prepared.py`) resolves each node's sync/async callables once into a
`PreparedNode` and the returned `ExecutionPlan` holds no dispatcher, so the executions
pick native-vs-adapter at run time from `PreparedNode.sync_interface`/`async_interface`
(`None` when the mode has no native pipe) without re-inspecting the registry
(regression: `test_execution_plan_snapshots_resolution`). The two cross-mode defects
this section tracked behind strict-xfail tripwires are now closed; the shared
adaptation helpers live in `riko/execution/_adapt.py` (regressions in
`tests/internal/test_execution_plan.py`).

1. **Lazy sync-under-async bridge.** A sync-only node under `AsyncExecution`
   materializes neither its async source nor its own output.
   `AsyncExecution._run_sync_node` (`riko/execution/_async_execution.py`) starts the
   sync pipe on a worker thread through `_run_on_node_thread` (asyncer's `asyncify`) and
   pulls its output one item per `__anext__` as the consumer demands it, while the pipe
   reads its async primary source and every async secondary input (named ports and
   `others`, both through `ExecutionExtras.map_inputs`) lazily from the worker through
   `anyio.from_thread.run` (re-exposed by `riko/bado/_backend.py` as `run_from_thread`).
   `_adapt.py` owns the pieces: `require_stream`/`require_async_stream` (the node-output
   boundary, moved out of `_execution.py`), `to_sync(call, stream)` — one
   async-stream-as-lazy-sync-iterator function that the sync execution's portal drain
   and the worker-side upstream reader share with a different `call` — and
   `to_async(...)`, its sync-iterator-as-lazy-async-stream counterpart.
   `_adapt_worker_inputs` and `_drain_sync` were removed. There are no background tasks
   and no channels: backpressure is pure demand, an error raises at the pull that hits
   it after every earlier item has been yielded, and abandoning or closing the async
   stream closes the sync pipe's generator off-loop. The MIGRATE item ("P10
   bounded/executor mechanics") therefore no longer owes a bounded channel at this
   boundary. Its `collections.py` half is done: the sync executor/pool mechanics live in
   `riko/execution/_pools.py` (`PoolHandle`/`open_pool` with the bounded
   ordered/unordered windows, since replaced by `WorkerPool`; `get_worker_cnt` is in
   `riko/base/_config.py`), consumed by the surviving `SyncPipe`/`SyncCollection` until
   their deletion and by `with_execution(...)` after; the async bounded mapping already
   lived in `riko/bado/itertools.py`. Pool characterization tests are
   `tests/internal/test_concurrency.py`. Cutover step 2 followed (`47a8f831`): the
   pipeline fixtures are `WorkflowDocument`s run by the v2 execution,
   `ModuleNode.options` carries per-node call options for every module node, and the
   positional-input seed rule and `migrate_v1_to_v2` were corrected so the fixtures
   convert faithfully (details in [v1-cutover.md](v1-cutover.md) step 2). Regressions:
   `test_arun_sync_only_source_raises_after_yielding_earlier_items`,
   `test_arun_closes_a_lone_sync_source_when_its_output_closes_mid_stream`,
   `test_arun_unconsumed_sync_only_source_does_not_block_exit`,
   `test_arun_sync_worker_node_reads_secondary_inputs_lazily`, and
   `test_arun_sync_worker_node_runs_off_the_event_loop`.
2. **Native-wins for loop embeds — execution-time adaptation.** Each node's mode is
   chosen at run time from the `ResolvedModule.sync_pipe`/`async_pipe` slots
   (`riko/execution/_prepared.py`): the native callable, else the other one to adapt,
   per the four native-wins quadrants, and a loop node's embed is resolved at
   build into a nested `PreparedNode.embed`. Both executions now re-select that embed
   against the **host pipe's actual mode**
   (`select_embed(embed, host_is_async=, run_sync=, to_sync=)` in
   `riko/execution/_adapt.py`, called once by the shared base execution's
   `_build_extras` with each execution's own async-to-sync drain) and,
   when the embed is adapted, forward a synthesized host-mode wrapper instead of the raw
   other-mode one. `adapt_embed(embed, to_sync)` and
   `async_adapt_embed(embed, run_sync)` copy the wrapper's discovery metadata (`name`,
   `type`, `subtype`, `subtypes`, `pollable`, `loopable`) and set `is_async` to the host
   mode — leaving `__wrapped__` unset — so `loop_embed_sync`/`loop_embed_async`,
   `is_subpipe`, and `bind_subpipe` treat the adapter as a native embed. An async-only
   embed under a sync host is drained per item (through the portal on the main thread,
   or through `run_from_thread` when the host pipe itself runs on a worker); a sync-only
   embed under an async host runs per parent item off the event loop and returns its
   results as a list, which the per-parent result count keeps bounded. Accepted
   limitation: the loop's `count="first"` early-close is not applied to a sync-only
   embed under an async host (the child runs to completion on the worker); tripwire
   `test_arun_count_first_stays_lazy_for_a_sync_only_embed` (strict xfail) is owned by
   R10's sync/async laziness parity work (it also needs the async embed wrapper shape
   R10 retires). The other direction is already lazy and closes the child promptly
   (regression `test_run_count_first_stays_lazy_for_an_async_only_embed`). This was R4B
   native-wins, not R9 (which owns iterative/resumable loop semantics only).
   Regressions: `test_run_adapts_async_only_embed_under_sync` (xfail removed) plus the
   sync-embed-under-async-loop and worker-host cases.

Repaired locally in the same series (not deferred): non-default output ports failed
closed until port-keyed dispatch landed. A reachable `StreamEdge.source_port` other than
`out`, or a selected output whose port was not `out`, raised `InvalidPipelineError`
instead of silently aliasing the node's `out` stream; `R7.ports` (2026-11-14) removed
the guard with executable port-keyed fan-out/split delivery. The regression rows
`nondefault-source-output-port` / `nondefault-selected-output-port` in
`tests/internal/test_plan_runs.py::TestPlanRun::test_run_rejects` remain and now assert
the port rule that replaced it: an ordinary module has no output port `out:1`, it
produces only `out`. A second
fail-closed guard, `Workflow.require_executable()` refusing a source port that feeds
more than one stream edge, is gone: port-keyed delivery (33c481e4a "Dispatch execution
nodes by port") gives each consumer its own stream, so fan-out from one source port
now builds. Regression:
`TestExecutionPlan::test_build_plan_accepts_fan_out_from_one_source_port` in
`tests/internal/test_execution_plan.py`.
Sparse positional inputs (`in` +
`in:2`) are executable, not guarded: `union` reads `others` as an ordered list and
legacy `_OTHER2` normalizes to `in:2` (`test_run_accepts_sparse_positional_inputs`);
`in:0`/`out:0` are grammar errors in `parse_port`; per-module arity stays with the
module port contracts (R4A.3's deferred fan-in arity; tripwire
`test_build_plan_rejects_undeclared_positional_input`; when it flips, three live tests
that wire `in:1` into `passthrough_pipe` need a host with declared positional ports:
`TestPreparedCall::test_the_plan_names_each_nodes_extras` and
`TestPreparedNode::test_secondary_input_stream_makes_a_node_unmappable` in
`test_execution_plan.py`, and
`TestPlanRun::test_run_rejects_seed_with_multiple_open_inputs` in `test_plan_runs.py`).
The R4B "source normalization at one boundary" item is also done: `InputLike`
(`ItemLike | AnyIterable[ItemLike | ItemValue] | Awaitable[...]`) is resolved once in
`SyncExecution.run`/`AsyncExecution.arun` (`_open_seed`/`_aopen_seed`, sharing `listize`
from `riko/coercion/_sequences.py`); `Pipeline.__call__`, `__ror__`, and the generated
module template hand the raw seed through, and the async `processor` wrapper maps an
`AsyncIterable` input lazily (`_aprocess_stream`) instead of treating it as one item.
Shutdown reporting now meets the cleanup-error contract: plain callbacks and task/budget
failures are recorded and noted on the unsuppressed primary error, while a native
`__exit__` keeps its replace/suppress semantics (`_unwind`/`_aunwind` through
`raise_failures`; regressions in `tests/internal/test_execution.py`).
Splitter nodes were likewise refused at plan build until port-keyed dispatch landed —
`ResolvedModule` (formerly `PreparedNode`) validated both pipe fields with
`require_single_output` (`riko/types/_wrappers.py`, keyed on the resolved pipe's
declared `type`), so the invariant held for every construction path — rather than by
sniffing the first value a node yields: the old shape guard consumed the whole upstream
before raising (split's parser is eager), surfaced a bare `TypeError` under async
execution, and let a splitter whose branches were lists through as items. `_adapt.py`'s
`require_items`/`arequire_items` became `require_stream`/
`require_async_stream(value, pipe)`: the execution-side boundary earned its narrowing
from the same `is_splitter` `TypeIs` guard (`riko/types/_wrappers.py`) on the pipe's
declared type, consuming nothing. Port-keyed dispatch removed that refusal too: today
`require_stream`/`require_async_stream(value, name)` (`riko/types/_streams.py`) only
check that a pipe returned an iterator, and `ResolvedModule`'s validator uses
`is_splitter` only to refuse sync and async callables that disagree on being a
splitter. Regressions: `TestResolvedModule::test_resolved_module_refuses_invalid_pipes`
(now rows
`sync-non-splitter`/`async-non-splitter`, the mismatch check),
`test_require_stream_refuses_a_splitter_pipe_without_consuming`, and the fluent
`test_iterating_a_split_pipeline_raises_before_running` pair (the last two retired
once splitter nodes ran). The async splitter
wrapper's inability to read an async input stream was left to R7, and `R7.ports` fixed
it (`test_async_splitter_accepts_an_async_input_stream`).

As-built close (2026-10-03):
`Pipeline.with_execution(executor=, concurrency=, ordered=, event_sink=, shutdown_timeout=)`
stores a frozen `ExecutionSettings` (`riko/definitions/_settings.py`; omitted arguments
are `MISSING`, explicit `None` restores the default), `with_context`/`with_resource` set
the run's `Context`, and `ExecutionSettings.sync_policy`/`async_policy` derive the
per-run mapping policy both executions honor (details in
[IMPLEMENTED §Private execution runtime](../IMPLEMENTED.md#private-execution-runtime--syncexecution--asyncexecution)).
Concurrent pulling of fan-in branches is R7's (its deliverable list names it); async
runs gained it in R7.fan-in C4.

**R4B.add: Executions own the lifetime.** Private sync/async executions own exit stacks,
adaptation, resources, events, and shutdown (the async task group arrives with R7's
spawned tasks).

**R4B.migrate: Mechanics run under executions.** P10 bounded/executor mechanics and R3
resource acquisition run under the common execution lifetime; resource declarations
normalize once into the executable lifecycle plan (`Resource._plan`). The write-session
lifecycle part of this item is **carried to R5C**: no node drives a write session
until `WriteNode` executes (tripwire `TestPipelineWrite` in
`tests/public/test_write.py`).

**R4B.delete: Pipe runtime classes gone.** `SyncPipe`/`AsyncPipe`/Collection runtime
classes and superseded one-shot pipe lifecycle hosts are absent rather than wrapped; no
parallel task-group/exit-stack/portal runtime remains; the private resource-variant
subclass hierarchy is absent, replaced by the `Resource._plan` tagged union.

### R4C: Callable nodes

Give `Pipeline.map(fn, ...)` a real node so a Python callable is a
first-class, mode-neutral graph step without a second wrapping path beside the
decorator/preparation model.

Scope: pure one-to-one callable `map` nodes, plus the bare decorator form and
`Pipeline.open()`.

[callable-pipes.md](callable-pipes.md) owns the semantics; this slot owns scope and
order.

Deliver:

- `Pipeline.map(fn, *, resources=(), version=MISSING, execution=None, **kwargs)` for
  **pure one-to-one** callables only, runnable under both executions through the R4B
  adaptation policy (`auto`/`inline`/`thread`/`process`) and the `with_execution(...)`
  ceiling;
- the callable node in the canonical Workflow v2 IR in the representation
  callable-pipes.md settles, with declared `resources=` bound through the common R3
  model;
- `version=`/`identity=` accepted and carried on the node; `version=`'s fingerprint
  semantics arrive with R2B and `identity=`'s propagation with R5A rather than being
  invented here;
- process execution fails during planning when the callable or its configuration cannot
  be serialized.
- the bare decorator form: `@processor` / `@operator` / `@splitter` wrap a function
  exactly as `@processor()` does, for sync and `async def` implementations alike
  ([callable-pipes.md](callable-pipes.md) §Existing decorator model), so a module
  author never needs empty parentheses. The async case is
  `@processor async def async_pipe`; a single async implementation named `pipe` keeps
  raising until R4E classifies interfaces by `is_async`;
- `Pipeline.open()`: a fresh single-use run handle per call that is a sync and async
  context manager (`closing(iter(pipeline))` /
  `aclosing(aiter(pipeline))`), the scoped early-exit form of iteration whose semantics
  [execution-semantics.md](execution-semantics.md) owns; it rides this slot as the next
  Pipeline-surface PR, not as callable-node work. It carries the adopted seed direction
  in [execution-semantics.md](execution-semantics.md) §Canonical definition and
  execution model: an open pipeline takes its seed per run (`pipeline(items)`,
  `open(items)`, `first(items)`) and `PipelineDefinition.source` goes along with the
  `Pipeline(source=…)` parameter, and an unseeded open pipeline raises;
  `pipeline(items)` returns a plain stream and `open(items)` the only `PipelineRun`
  context manager, with no `first`/`afirst` on either (all decided there 2026-10-10).

Resolved (triaged 2026-10-16, decided 2026-10-23): which node a seed targets. The
default port alone decides openness: `WorkflowIndex.is_open` is true when no edge enters
the node's bare default `in` port, so a node wired only through named `in:<name>` or
positional `in:<n>` ports is open (`GraphEdge.is_positional` is renamed `is_default` and
the edge-level `is_positional` no longer exists). A seed feeds the single open node that
does not start itself, or, when every open node starts itself, the single open node
(`ExecutionPlan.require_seed_target`). Source modules (declared `subtype == "source"`)
and value feeders (not an output's node; every outgoing edge enters a named port) start
themselves; unseeded, any other placeholder-fed node raises `InvalidPipelineError`
("requires a seed") in `ExecutionPlan.gen_build_order`, so the internal placeholder
never reaches output. The old
`test_run_still_seeds_a_node_wired_only_through_a_named_value_port` was superseded by
the named-port seed-target tests in `tests/internal/test_plan_runs.py`.

Out of scope here: `flat_map`/strict flat-map (needs R5A's derive/combine envelope),
side effects and idempotency (R6), state/checkpoints (R6), and per-item gating
(`skip_if`, callable-pipes §Per-item gating, pending a decision).

**R4C.seeds: Per-run seeds and the open stream.** A pipeline takes its seed per run,
and `Pipeline.open()` returns a single-use stream.

**R4C.callable-map: Callable nodes on map.** `Pipeline.map` builds a mode-neutral
callable node, and the bare decorator form wraps the same way as the called form.

**R4C.add: Callable nodes and open streams.** `Pipeline.map` exists as a mode-neutral
callable node; the callable-node tripwires in `tests/public/test_pipeline.py` flip to
passes. The bare decorator form wraps
(`tests/internal/test_modules.py::TestBareDecorator` checks the bare and called forms
wrap identically). `Pipeline.open()` exists, with sync and async tests that a `break`
inside the block closes the run in the opening task and that concurrent `open()` calls
on one pipeline run independently; README, FAQ, and the abandoned-async-iteration note
recommend it over `aclosing(aiter(...))`.

**R4C.migrate: Callables move onto map.** The retired `udf(func=…)`-through-a-pipeline
usages and the kazeeki/example callables move onto `.map`; module preparation remains
the single definition mechanism.

**R4C.delete: No second wrapping path.** None at the public surface; no parallel
callable-wrapping path exists beside the decorator/preparation model.
`PipelineDefinition.source` is deleted: no stored seed coexists with per-run seeds
(`pipeline(items)`/`open(items)`), and a generator-seeded pipeline re-runs when handed a
fresh seed (with `SourceLike` renamed `InputLike`).

### R4D: Workflow input schemas

Give each workflow input a top-level schema in the canonical IR, with
execution values arriving through `Context.inputs`, per
[extensibility.md §3.6](extensibility.md#36-inputs).

Deliver:

- each `Workflow` input's schema (canonical full JSON Schema; authoring shorthands
  normalize to it; requiredness inferred from an absent default; `default: null` implies
  nullable); a `Workflow` already rejects a non-mapping declaration (the `schema-*`
  rows of `TestWorkflow::test_a_field_rejects_a_value_of_the_wrong_type` in
  `tests/public/test_workflow.py` pin it);
- the `{"input": name}` structural reference grammar in node configuration;
- a decision on callable nodes (R4C `map`): whether `{"input": name}` references also
  apply to a `CallableNode`'s keyword arguments, so `pipeline.map(fn, q={"input": "q"})`
  calls `fn(item, q=<value>)`, and whether a callable ever receives `context=` (R4C
  passes none; [callable-pipes.md](callable-pipes.md) §Callable Context). References
  covering the real uses closes `context=` as "not passed"; adopting it needs a concrete
  need references cannot express;
- validation of `Context.inputs` against the declarations at plan/preparation time,
  before resources open or sources are consumed;
- serialization/normalization/migration round-trip coverage for the new top-level field.
- a stored workflow's module subtype derived from what its roots need (triaged
  2026-10-28): `build_workflow_pipes` (`riko/runtime/_workflow_pipes.py`) tags the pipe
  `"source"` when it can run without a seed (`ExecutionPlan.is_self_starting_output`)
  and `"transformer"` otherwise; declared inputs don't affect the tag. The old rule,
  `"transformer" if flow.inputs else "source"`, made a workflow whose root takes an
  input stream but declares no inputs a source that started itself as a node of another
  pipeline, and made one that declares inputs over a source root a transformer that
  raised "requires a seed" when run unseeded. Routed here from R4C's per-run seed work
  (2026-10-24) because the fix belongs with the input schemas it reads. Strict xfail
  flipped:
  `tests/internal/test_plan_runs.py::TestPlanRun::test_run_starts_a_stored_source_workflow_with_input_schemas`.
- value sources without a graph heuristic (triaged 2026-10-27; decided and landed
  2026-11-05): R4C's rule started any non-output node whose outgoing edges all entered
  named ports, so an ordinary transform there ran on the internal placeholder seed. No
  generic node flag. Registered source modules are eligible to start unseeded, but only
  when their configuration has no `subkey` dependencies and all `terminal` references
  resolve to connected named ports. The same condition applies to explicitly recognized
  value-feeder modules (`strconcat`, the Yahoo Pipes String Builder root in
  `pipe_b962874`). Other transformers require a default input. Terminal names use the
  runtime's existing normalization (`replacer(name, "")`), so `1_URL` matches the port
  `in:_1_URL`; an empty `subkey`/`terminal` counts as unset, as conf resolution treats
  it. The `Sources` registry and `ftype=NONE` classification are unchanged: they
  establish source capability, not unconditional permission to run without input
  (revised 2026-11-06).
  `PreparedNode.is_self_starting` (`riko/execution/_prepared.py`) owns the check; a
  module capability contract replaces it only if plugins show a real need. Asserted by
  `TestPlanRun::test_strconcat_starts_when_it_reads_no_default_input`,
  `TestPlanRun::test_run_never_starts_a_non_self_starting_module_unseeded`,
  and the `is_self_starting` doctest.
- a typed `Workflow.input_schemas` (decided 2026-12-01): the field is
  `FrozenDict[str, FrozenJSON]` and its converter's accepted key type is `str`; direct
  construction rejects a non-str input name (`{1: ...}`) and a non-mapping schema
  (`{"q": 5}`), as the `schema-*` rows of
  `TestWorkflow::test_a_field_rejects_a_value_of_the_wrong_type` in
  `tests/public/test_workflow.py` pin. Schema validity is deliberately checked lazily,
  not at construction: `validate_input_schemas`, `Workflow.parse`, and the plan-time
  checks own it.
- the `Context.inputs` value type: `Inputs` (`Mapping[str, str | int | bool]`) types the
  field as scalar-valued, yet its converter list deep-freezes nested values
  (`{"tags": ["a"]}` is stored as `('a',)`), so pyright rejects valid calls and
  `.inputs` misreports what it holds. Decide scalar-only (reject nested values at
  runtime) or JSON-valued (widen `Inputs`) alongside the declaration schema, and replace
  the converter list with a single typed converter in the same change.
- referenced-input dependency information retained from resolution: which declared
  inputs each node's configuration references, resolved and validated here, so that
  the effective fingerprint (R2B,
  [execution-semantics.md §Callable and resource fingerprints](execution-semantics.md#callable-and-resource-fingerprints))
  can fold the resolved values into that node's identity and propagate them
  downstream; a tenant or reporting-period input must give two executions of one
  definition different cache keys and `StateKey`s (gameplan audit triage 2026-11-05).

Audit note (2026-10-31 sibling audit, retired 2026-11-09): stored-workflow describe
(`build_workflow_pipes` in `riko/runtime/_workflow_pipes.py`) returned its
`description`/`inputs` dicts by reference in the describe modes, so a caller's mutation
leaked into later calls. The describe modes are gone: `describe_module` reads the frozen
`input_schemas` and the `dependencies` tuple stamped on the pipe, so the tripwire
`test_document_description_is_fresh_per_call` was deleted with them.

**R4D.add: Typed input schemas.** Typed input schemas and `{"input": …}` references
exist in the Workflow v2 IR and are validated against `Context.inputs` during
preparation.

**R4D.migrate: Inputs read from declarations.** The `input` module's
default/prompt/`test` behavior and the generated module's describe-inputs mode read the
declared inputs instead of scanning node configuration. (Superseded 2026-11-09: the
describe modes, including the `Pipeline` xfail in `tests/public/test_pipeline.py` and
the probes' describe-inputs branches, were retired; the probes declare
`@workflow(input_schemas=, dependencies=)` and
`TestWorkflowProbes.test_probe_declares_what_its_document_declares` compares them with
each sibling `Workflow`.) `migrate_v1_to_v2` declares a `PipeDef`'s `input` modules as
workflow inputs (pinned by
`tests/public/test_workflow_documents.py::TestMigrate::test_input_module_conf_migrates`).

**R4D.delete: No second input carrier.** None at the public surface; no second
input-declaration carrier exists beside the IR.

### M1: v1-parity merge

Bring every v1 capability back on the v2 surface and merge `next` into
`features`.

Scope: the `next` → `features` merge.

A milestone, not an R-phase: fixups are squashed and the changelog curated there per the
branch model. The order to reach it was decided 2026-10-03.

**R4C: callable nodes.** Parity includes callable nodes (`TestPipelineMap`); R4C and
R4D are the callable-node and input-declaration slots the parity path needs.

**R4D: workflow input schemas.** The parity path needs each workflow input's schema.

**R5A: the per-item envelope.** R5A is on the M1 path only for the per-item envelope
R7 transports.

**R7.fan-in: concurrent fan-in.** The retired v1 concurrent fan-in behavior came back
for async runs with R7.fan-in C4 (split already returned with the tee slices); C5 and C6
remain.

**R7.pubsub: local pub/sub.** The retired v1 local pub/sub behavior comes back with
R7.pubsub. The other open R7 slices (output types, seed handoff, async seed close) are
not parity items and follow M1 (user, 2026-12-06).

Parity means every strict-xfail tripwire written for a retired v1 behavior — local
pub/sub and split (`TestPipelineSubscriptions`, `TestSplit`; bound the drain in
`TestPipelineSubscriptions::test_idle_drain_returns_promptly` below its elapsed-time
assertion when it flips, since today only the global backstop ends a blocked drain),
concurrent fan-in (`TestAsyncPipelineFanInParallel` in
`tests/public/test_pipeline_execution.py`, flipped by R7.fan-in C4 with the max-to-sum
thread-demand change), and callable nodes (`TestPipelineMap`) — has flipped, with two
documented exceptions: per-item gating (`skip_if`), whose successor is still undecided,
and decorated functions on `|`
(`TestPipelineChaining::test_or_composes_a_decorated_processor`), which needs R2B's
`version=` (R2B.decorated-or). Write execution (`TestPipelineWrite`) is R5C and is
**not** a parity item.
[release-readiness.md §9.1](release-readiness.md#91-merge-gate-features--main) points
here for merge sequencing; its correctness-audit rows remain the gate's defect half.

### R4L: DotDict literal access

Stop `DotDict.get` from interpreting stored business data as configuration. It moves
from `next` to `features` right after M1 (user, 2026-11-22).

**R7.definition: no execution code.** R4L touches no execution code, so it is built
between the R7 slices rather than after them (user, 2026-11-22), taking its turn in the
alternation with the TOML migration batches (user, 2026-11-27).

**R4L.build: Build beside R7.** Built between R7.definition and R7.fan-in, with a TOML
migration batch on either side.

**R4L.fast-construction: Faster `DotDict` construction.** Replace the `OrderedDict`
store inherited from `CaseInsensitiveDict` with a plain dict built in one step, with a
fast path for a plain `dict` input, so a `DotDict` builds about 2× faster from a dict
and up to 4× faster from another `DotDict`; the measurements, the type override, and
the `is_mapping` fast fail it added are in [dotdict-parsing.md](dotdict-parsing.md)
under "Casefolded store".

**R4L.base-move: `DotDict` moves to `base`.** Move `DotDict` and `match_key` from
`riko/parsing/_dotdict.py` to `riko/base/_dotdict.py`, so the execution planner and
workflow loading can use it; no behavior changes.

**R4L.casefold-retire: `casefold_keys` gives way to `DotDict`.** Retired
`casefold_keys`: the run-once configuration readers (execution planning, workflow
migration) read conf through `DotDict`, and `normalize_conf` lowercases configuration
keys once at prepare time, so `resolve_conf` no longer folds per item; the measurements
behind the split are in [dotdict-parsing.md](dotdict-parsing.md) under "Casefolded
store".

[dotdict-parsing.md](dotdict-parsing.md) owns the design (its "Recommended boundary",
phases 1–3, and "Decisions"); this slot owns scope and order. Before R4L.build,
`DotDict.get` interpreted stored business data as configuration — typed-value strings,
numeric-string keys, dotted keys — so modules silently corrupted output (`count`
nested `"riko pt. 1"` into `{"riko pt": {" 1": 1}}`).

Deliver:

- a literal `DotDict` (`riko/base/_dotdict.py`): item assignment, `del`, `pop`, the
  constructor, `update`, and `|` treat a key literally, while `[]`, `in`, and `get`
  read the stored key first and only then follow a dotted path, and `set`/`delete`
  write a dotted path (`DotDict.from_paths` builds from path pairs); no separate raw
  read is needed;
- typed parsing, terminal references, subkeys, and casting in one recursive walk,
  `resolve_conf` (`riko/parsing/config.py`), with the terminal-reference test
  `is_terminal_ref` and its `TERMINAL_KEY` beside `Terminal` in `riko/types/modules.py`;
- module output written literally and module paths written through `set`/`delete`,
  turning the former strict xfails into regression tests:
  `tests/internal/test_parsing.py`
  (`TestDotDict::test_typed_value_shaped_business_data_reads_literally`,
  `test_dot_only_key_keeps_the_empty_key`, and the
  `test_path_read_agrees_across_get_getitem_and_contains` rows
  `no-read-through-nested-scalar`, `no-read-through-scalar`, and
  `numeric-string-key-literal`) and
  `tests/public/test_modules.py::TestCount::test_count_key_values_containing_dots_stay_literal`;
- DotDict key lookup casefolds, and `group_by(ignore_case=True)` and streamed JSON paths
  with it
  (`TestDotDict::test_path_read_agrees_across_get_getitem_and_contains[caseless-key]`);
- no compatibility mode for migrated `PipeDef`s (phase 4): the v1 fixture corpus holds
  no typed or terminal mapping outside `conf`.

**R4L.add: Literal data access.** Literal data access and an explicit
configuration-parsing path exist.

**R4L.migrate: Configuration parsed explicitly.** Every internal `DotDict.get` call that
interpreted configuration uses `resolve_conf`; module output writes keys literally.

**R4L.delete: Business data stays literal.** No runtime path interprets business data as
typed configuration; any legacy typed-value compatibility is bounded to the v1 migration
ingress.

### R4E: Module configuration contracts

Check module configuration against typed contracts so invalid config fails
before source consumption.

Scope: module configuration contracts, strict conf validation, and `is_async` interface
classification.

**M1: after the parity merge.** Scheduled 2026-10-04 after the v1-parity merge.

**R4L: literal data access first.** Strict conf validation builds on literal data
access rather than under it, and both phases edit `riko/parsing/config.py`.

[extensibility.md](extensibility.md) §1
owns the module contract ("generate configuration JSON Schema from typed configs";
invalid config fails before source consumption) and §3.9 owns the rule ("invalid
registered module conf when the module contract is available"); this slot owns scope and
order. Until it lands, an unknown conf key is silently ignored and a wrongly typed value
fails mid-run with whatever error the parser hits.

Deliver:

- input schemas inferred from conf fields (vocabulary and rule:
  [extensibility.md §3.6](extensibility.md#36-inputs), decided 2026-11-08): an
  `{"input": name}` reference in a typed conf field takes that field's schema, so
  authors write only what the fields cannot supply (a default, a description, a narrower
  rule); each input's schema is the merge of what was written and every field it feeds;
  a build-time check rejects an input whose written schema the field does not accept, or
  that feeds fields no value can satisfy; `flow.serialize()` writes each input's merged
  schema, so a stored document stays self-describing without the module catalog;
  `describe_module()` and the `Workflow.input_schemas` attribute report the merged
  schema, so there is one view; the same field schemas disambiguate a literal from a
  reference (triaged 2026-11-14): a field whose closed object schema declares an `input`
  property reads `{"input": name}` as a literal, and every other position, open mapping
  fields such as `regex` `default` and `map` keywords included, keeps the shape reserved
  for references ([extensibility.md §3.6](extensibility.md#36-inputs));
- `ModuleDefinition` declares its configuration contract, derived from the existing
  typed `<Name>Conf` `TypedDict` contracts in `riko/types/modules.py` (the same source
  `gen-config` consumes), so there is one source of truth; plugins declare theirs
  through the same field;
- declared output ports for splitter modules (fanout-topology §10, extensibility
  port declarations): `ExecutionPlan` reads every splitter's port set from its
  `splits` conf (default 2), so an extension `@splitter` whose count lives in another
  conf key plans as two ports and an edge from `out:2` fails at plan build (strict
  xfail `TestExecutionPlan::test_build_plan_reads_an_extension_splitters_declared_ports`
  in `tests/internal/test_execution_plan.py`; triaged from the 2026-11-21 branch design
  audit). The declared-port metadata replaces the conf read; the built-in `split`
  module keeps `splits` as the conf that derives its port set, and the `splitter`
  decorator docstring's port paragraph is rewritten to name the declaration;
- a generated configuration JSON Schema per module, consumable by `describe_module()`
  and the catalog;
- plan-build validation of every module node's `conf` against its registered contract:
  unknown keys, wrong types, invalid enum/operator values, and missing required keys
  raise `InvalidPipelineError` naming the node and key, before resources open or the
  source is read; a node whose module declares no contract is not rejected. The check
  lands inside `ModuleWrapper.prepare`, which the plan already calls once per node
  (`PreparedNode.sync_interface`/`async_interface`), so no second preparation path is
  needed. The contract also decides whether an empty string in a required key is
  missing: the fetch-family modules already reject an empty `url` at call time
  (`require_conf_key(strict=True)`), while `urlbuilder.base`, `subelement.path`, and
  `currencyformat.currency` still accept `""` (2026-11-10 triage); make the three
  consistent with the ruling. The same check covers a direct `pipe()` call (triaged
  2026-11-14): today `split.pipe(items, conf={"isolate": "false"})` and
  `csv`/`fetchtable` with `has_header: "false"` read the bare string as true
  (`bool(objconf.isolate)` in `riko/modules/split.py`, `if objconf.has_header` in
  `csv.py`/`fetchtable.py`), while `ExecutionPlan.from_workflow` already rejects it
  (`_parse_isolate` in `riko/execution/_prepared.py`) and the legacy typed value
  `{"type": "bool", "value": "false"}` casts correctly — strict xfails
  `tests/internal/test_modules.py::TestSplitter::test_a_direct_call_rejects_a_string_isolate`
  and
  `tests/internal/test_modules.py::TestCsvParser::test_a_direct_call_rejects_a_string_has_header`.
  The derived schema must resolve through to the objconf type: `CsvConf`
  (`riko/types/modules.py`) types `has_header` as `NotRequired[Value]` while
  `CsvObjconf` types it `bool`, so a schema taken from the `TypedDict` alone would still
  admit the string. A filter date operator (`after`/`before`) whose literal rule `value`
  does not parse as a date is invalid conf (today the rule silently matches no item); a
  `value` that references the item (a subkey or terminal reference) cannot be checked
  statically and is exempt — strict xfail
  `tests/public/test_workflow.py::TestValidate::test_invalid_conf_rejected_before_the_source_is_read[unparseable-date]`
  (triage 2026-11-19);
- the same check for built-in and entry-point modules;
- the describe modes retired (ruled 2026-11-09, [release-readiness.md
  §4](release-readiness.md#4-api-shape-compression-the-highest-value-remaining-work);
  brought forward from R4E to phase-13): `describe_module()`
  takes a name, a stored workflow's `pipe_<id>`/`pipe:<id>` name, or a pipe, and its
  `ModuleDefinition.input_schemas`/`.dependencies` read the metadata `@workflow` stamps
  (`riko.ext` exports `workflow` and `resolve_inputs`); `ExecutionMode`, `Context.mode`/
  `describe_input`/`describe_dependencies`, the generated `DEPENDENCIES` constant, and
  the describe branches in generated pipes and the `pyworkflows` probes are removed, and
  a pipe call passing `mode=` raises `TypeError`, so a pipe only runs. Not built here:
  `list_modules` listing stored workflows (now module-enums.stored-workflow-listing),
  and, deferred, a `riko describe` CLI command and a
  dry run (an `ExecutionSettings` knob, never a `Context` mode;
  [execution-semantics.md](execution-semantics.md));
- `resolve_conf`'s `item` (`riko/parsing/config.py`) is typed `Item | None` while the
  `SyncConfParseFunc` protocol passes `ItemOrValue`; `_prepare.py`'s
  `conf_parser: Func[AnyModuleConf | None]` masks the mismatch (triaged 2026-11-10,
  assigned here with the conf contract). Retype it here, narrowing with `is_mapping`
  inside (widening alone gives 15 pyright errors in `config.py`), and settle whether a
  scalar item can reach it: `resolve_conf` tests `if item` for truthiness before
  `DotDict.dictize`.
- interface classification by `is_async` rather than by attribute name, so a single
  async implementation named `pipe` (`@processor async def pipe`) wraps as the async
  interface instead of raising `TypeError` (scheduled here by the 2026-10-22 triage, out
  of R4C; [callable-pipes.md](callable-pipes.md) §Sync and async implementations owns
  the semantics,
  [release-readiness.md §4](release-readiness.md#4-api-shape-compression-the-highest-value-remaining-work)
  makes it a 1.0 requirement). It touches the decorator wrapper builder,
  `ModuleDefinition`'s interface slots, and codegen, beside the plain-callable slot
  decision in [extensibility.md](extensibility.md) §1. That rebuild also owns two
  findings from the 2026-11-14 repo audit: `loopable` and `sequential_inputs` are
  derived from the module's file name (`is_loopable`/`has_sequential_inputs` in
  `riko/modules/_derive.py`), so a plugin module named `union` or `input` inherits the
  built-in's flags and no plugin can declare sequential inputs — strict xfail
  `tests/internal/test_modules.py::TestModuleMetadata::test_plugin_named_like_a_builtin_keeps_its_own_flags`;
  the end state is decoration options stamped as given (set on `join`/`union`/`input`)
  with the name tables deleted. And the three decorator `__call__` methods in
  `riko/modules/_decorators.py` repeat the same sync/async wrapper pair and
  `wraps`/`cast`/`_set_wrapper_metadata` tail; the rebuilt wrapper builder dedupes them
  into one helper, with the operator passing its own async body. The 2026-12-08 deep
  repo audit found the loop module chosen the same way:
  `_PreparedOperator.embedded_kwargs` in `riko/modules/_decorators.py` tests
  `prepared.name == "loop"`, and `riko/modules/_loop.py` tests `module_name == "loop"`
  and `op_module_name == "loop"`, so embed handling follows the module's name rather
  than its decoration; those checks fall under the same end state.
- callable nodes that resolve without a donor module (triaged 2026-10-27):
  `Pipeline.map` borrows the registered `udf` module's metadata (`_resolve_callable`),
  so `register_module(..., replace=True)` of a sync-only `udf` makes `.map` of an async
  callable raise "neither a sync nor an async callable" although `udf` itself never
  runs. The extensibility.module-contract plain-callable slot decision removes the
  borrowing. Strict xfail
  `tests/public/test_pipeline_map.py::TestPipelineMap::test_map_ignores_a_replaced_udf_module`.

Audit note (2026-11-09 wart audit triage; no tripwires, nothing returns a wrong value):

- the interface flag on resolution: `Resolver.require`/`Dispatcher.resolve`
  (`riko/types/_wrappers.py`), `ResolverDispatcher.require`/`resolve`/`is_capable`
  (`riko/runtime/_resolver.py`), `ModuleRegistry.require`, `WorkflowResolver.require`,
  and `require_interface` (`riko/runtime/_importutils.py`) take `is_async=` and switch
  the returned wrapper's type, yet every caller passes a constant, and
  `ResolvedModule.from_dispatcher` (`riko/execution/_prepared.py`) calls `resolve()`
  once per color. When the interface slots change here, one dispatcher call returns both
  interfaces (a pair of optional wrappers), which removes `is_capable` (a restated
  `require_interfaces`) and the double lookup. Decide
  `ModuleDefinition.get_pipe(is_async)` in the same change, so the flag goes from both
  or neither. A module-store entry with both interfaces is traversed (store plus
  dependency checks) once per color, and again by `validate`/`is_capable` during each
  plan build; the single call removes those repeats too;
- `ResolvedModule._metadata_pipe` (`riko/execution/_prepared.py`) reads the async
  pipe's metadata when a module has both; its validator `_is_consistent` makes every
  attribute it reads agree across the twins (triaged 2026-11-21 from a repository
  audit), so the choice is immaterial today. When the interface slots change here,
  validate the twins at `ModuleDefinition` construction and keep mode-specific metadata
  on the selected `SyncInterface`/`AsyncInterface`, retiring the projection. That
  validation covers the catalog path too, with one combined attribute list (triaged
  2026-11-30 from a deep repository audit): the built-in catalog check
  `_metadata_from_targets` (`riko/modules/_metadata.py`) compares
  `name`/`type`/`subtype`/`subtypes`/`pollable`/`loopable` via `WRAPPER_META`, while
  `_is_consistent` compares `loopable`/`sequential_inputs`/`type`/`subtype`/`identity`
  and splitter-ness, so each misses attributes the other checks. Read the combined
  list as a separate tuple with a defaulted `getattr` (`hash.pipe` has no `identity`);
  never widen `WRAPPER_META`. Tripwire: `TestResolvedModule` in
  `tests/internal/test_execution_plan.py`, test
  `test_resolved_module_refuses_mismatched_pollable`;
- near-duplicates this slice collapses (triaged 2026-11-24 from the
  `.claude/skills/tidy/reuse_scan.py --all --shapes` scan): the
  `require_conf_key(objconf, ..., strict=...)` call (18 sites in `riko/modules`), the
  repeated decoration-option dicts (`{"ftype": BasicCastType.TEXT, "field": ...}` ×7,
  the `TEXT` + `listize`/`field`/`extract` form ×5, the `NONE` +
  `listize`/`extract` form ×4), and `getattr(self._metadata_pipe, ..., None)` ×3 in
  `riko/execution/_prepared.py`. Required-key checks move into the conf contract,
  the decoration options move with the decorator wrapper-builder rebuild, and the
  projection retires, so no interim shared helper is built before this slice;
- read-only items at the entry points (triaged 2026-11-24): every alias built on `Item`
  rejects a read-only mapping (`FrozenDict`), because `Item` is a union of mutable
  shapes only. `ItemLike = Item | Mapping[str, ItemValue]` (`riko/types/_streams.py`)
  already widens the pipeline seed (`InputLike`). The stub rewrite applies the same
  rule to every place riko only reads caller data, and keeps `Item` wherever riko
  produces items or hands them to code that may change them:
  - accept `ItemLike` (and `Items`/`Stream`/`Feed` input variants built on it): the
    wrapper inputs `SyncProcessorWrapperInput`/`AsyncProcessorWrapperInput`,
    `SyncOperatorWrapperInput`/`AsyncOperatorWrapperInput`,
    `SyncSplitterWrapperInput`/`AsyncSplitterWrapperInput`
    (`riko/types/_wrappers.py`) and any other public function that takes a stream of
    items only as input (`Pipeline.__ror__` already takes `object`);
  - keep `Item`: wrapper and pipeline outputs (`Stream`, `AsyncStream`, `Cascade`,
    `PipelineStream`), what a parser receives after normalization (`DotDict`/`Item`,
    which parser code may assign into), and internal aliases carrying items riko built
    (`ItemGenerator`, `auto_close[Item]`);
  - pin the contract first: widening the inputs promises that riko never mutates a
    caller's input item. A frozen-seed run of identity, `strtransform`, `hash`,
    `count`, `sort`, and `rename` (sync, async, async stream) mutated nothing on
    2026-11-24 (`.claude/skills/drafts/frozen_seed_check.py`, parked for this); add a
    test or lint covering every built-in module before the types promise it;
  - then dedupe the test rows the type rejection kept literal: every
    `[{"x": 1}, {"x": 2}]` and `[{"content": ...}, ...]` row that feeds a widened
    input becomes the shared frozen `X_ROWS` (`tests/__init__.py`) or a frozen
    constant, and `AB_ROWS` (`tests/public/test_modules.py`) becomes `freeze(...)`.
    Rows that are a fixture iterator's asserted output stay literal. Find the sites
    with `python .claude/skills/tidy/reuse_scan.py --all --tests --shapes` (the
    `[{'x': <int>}, ...]` and `[{'content': <str>}, ...]` clusters, the single-row
    `iter([{'x': 1}])`, the `[{'title': ...}]`, `[{'a': ...}]`, `[{'name': ...}]`, and
    `[{'t': ...}]` rows, a wrapper-fed `as_async([...])`, and `session.write({...})`,
    whose `Item | Items` parameter is mutable-only);
- `ModuleMetadata.has_sync`/`has_async` (`riko/types/modules.py`) restate
  `describe_module(name).interfaces` and nothing in `riko/` reads them; retire them in
  favor of `interfaces` when classification moves to `is_async`, updating the
  [module-documentation.md](module-documentation.md) generator inputs;
- ~~the spelling of the color flag~~ (settled by the 2026-11-17 triage, ahead of this
  slice; every tier now says `is_async`/`is_sync`) (2026-11-17 naming audit):
  `isasync`/`issync` (the STABLE `riko.isasync`/`riko.issync` pair, the
  `processor`/`operator`/`splitter`/`workflow` decorator option, the `WRAPPER_META`
  member, `host_isasync`, `skipif_issync`) and `is_async` (the
  resolver/`get_pipe`/`compile_workflow`/`resolve_closer`/`push_closer` parameters,
  `ValueFactoryPlan.is_async`, `Execution.is_async`) name the same boolean with no rule
  splitting them. Merge to `is_async`/`is_sync` in this slice, which already rewrites
  the decorator and resolver overloads carrying the flag; the public rename
  (`riko.isasync`/`issync`, the decorator option, the wrapper metadata attribute
  extension authors read) is one entry in the `docs/CHANGES.rst` rename list, with
  `docs/COOKBOOK.rst`/`docs/FAQ.rst`, the ~40 built-in `isasync=True` decorations, and
  the `skipif_issync` marker following.

Its decisions below are settled during R7, so R4E starts with them settled.

**R4E.legacy-keys: Unread legacy conf keys.** Legacy conf keys declared in the raw conf
types but read by no module: `FetchRawConf.offline`, `CsvRawConf.other_sep`, and
`InputRawConf.debug`/`param`/`position`
(`tests/workflows/pipe_e519dd393f943315f7e4128d19db2eac.json` and
`tests/workflows/pipe_UuvYtuMe3hGDsmRgPm7D0g.json` set `offline`/`other_sep`). Since the
contract derives from these types, decide whether these legacy keys are accepted and
ignored or rejected as unknown before the strict check lands.

**R4E.config-docstrings: Config type docstrings.** Whether config `TypedDict`s are
exempt from class docstrings in the documentation standard; otherwise the
`docstring-ratchet.D101` rider gives each a one-line concept docstring.

**R4E.conf-reader: Contract reader.** Triaged 2026-10-05: the released
`riko.ext.get_conf_type` reads a
parser's `objconf` annotation and returns the generated `<Name>Objconf`, but no runtime
path consumes it, and parsers receive a plain `Objectify`, never the annotated class.
R4E either derives the declared contract from that annotation (making `get_conf_type`
the contract reader) or keeps the contract on `ModuleDefinition` alone and deprecates
`get_conf_type`. Keeping both is the second carrier the exit forbids. Do not wire the
runtime to instantiate `get_conf_type(parser)` ahead of this decision. Conf keys should
match a module's declared names by casefold and reach it in the declared spelling; until
then `normalize_conf` lowercases them.

**R4E.conf-immutability: Prepared-conf immutability.** Triaged 2026-10-13:
`PreparedModule`
(`riko/modules/_prepare.py`) is a frozen record, but its `conf` is a plain mutable dict
(`Module.prepare` passes the merged `DotDict(...).asdict()`). An omitted conf gets a
fresh empty dict per instance (a field factory), so no dict is shared, but each one can
still be mutated. Nothing writes to `prepared.conf` today, and `ModuleNode.conf`
upstream is already frozen JSON, so this is a latent hazard against the "immutable
definitions" invariant, not a live bug. R4E owns it because the fix belongs with the
conf contract:

- **Target:** parse a node's conf once into a frozen, typed per-module config object and
  store that on `PreparedModule` (the shape Dagster `Config` and pydantic-settings use).
  The generated `<Name>Objconf` classes are typed but are mutable `DynamicConf` views
  built per item after resolution, and a dynamic conf (one naming a per-item terminal)
  must represent its unresolved references, so this is a contract redesign, not a type
  swap.
- **Interim, sized 2026-10-13:** mark every key of the conf `TypedDict`s `ReadOnly[...]`
  (PEP 705; no class-wide flag exists). A scripted rewrite of `riko/types/modules.py`
  wraps 247 keys across 89 classes and adds no pyright errors (no code writes into a
  conf `TypedDict`). It needs two helpers to look through `ReadOnly[...]`:
  `_get_key_qualifier` (`riko/base/_require_guards.py`), without which `typed_dict_keys`
  misreads `Required`/`NotRequired` in 27 conf types; and `_render_annotation`
  (`riko/cli/_gen_config.py`), without which regenerating `_configs.py` changes 127
  lines and the codegen drift test fails. Enforcement is static only.
- **Rejected:** deep-freezing with `freeze_json` (real confs carry non-JSON values such
  as NaN, and seven consumers are typed for a plain `Conf`); a `MappingProxyType` view
  (it cannot be pickled, and the process executor ships `PreparedModule`); defensive
  copies at each hand-off (convention only).

Do not freeze `PreparedModule.conf` or flip the conf keys to `ReadOnly` ahead of this
decision. The same contract covers the cast objconf one layer down (repository audit
triage 2026-11-11): `PreparedModule.static_casted` caches one mutable `Objectify` for a
static configuration and the processor wrapper hands that same object to every item (and
to every worker under threaded mapping), so a parser's write to it reaches the next
item. No built-in parser writes to its objconf; the frozen config object closes the
hazard for extension parsers. Strict xfail
`tests/internal/test_modules.py::TestPrepare::test_prepared_static_objconf_is_isolated_per_item`.

Measured 2026-10-20 (triage of the conf-parse memoization removal): a direct `pipe()`
call once per item costs 198 µs against 116 µs on v0.77.3, because every call prepares
afresh: 44 µs is the static-conf parse the release served from a native-hash cache, and
35 µs is the prepare machinery (`PreparedModule` record plus the `static_casted`
derivation) that predates the removal. Streams, plans, and loops prepare once and run
about 4x faster than the release, so the once-parsed typed config object targeted here
is the fix; an interim per-call cache was rejected (no cheap key until the accelerated
encoder lands, and a conf-identity key goes stale under mutation). `pipe.prepare()` is
the supported way to amortize repeated calls meanwhile. No tripwire: only a timing test
could probe it.

Measured 2026-11-18 (repeated-work audit triage): `regex` rebuilds its compiled rules
per item (`riko/modules/regex.py:67`, `_process_rules`), 7.5 µs per item with one rule
and 20.1 µs with three. The once-parsed typed config is the fix here too.

Caster typing (triaged 2026-10-15): the conf-casting types this redesign replaces do not
describe their callables. `_build_caster` (`riko/modules/_prepare.py`) hides behind
`cast("SyncConfCastFunc", ...)` that its `cast_pass` branch returns the conf unchanged
rather than a `DynamicConf`, and `ArgCaster` (`riko/types/_wrappers.py`) is
`Callable[..., T]` although `dispatch` calls every caster with exactly one positional
argument. Retype them with the typed config object (a one-argument `Callable`, no
`cast`); do not tighten them ahead of it. Type-checking only, so no runtime tripwire.

Out of scope: action-params and target-config validation (R5C contracts), declared ports
and fan-in arity (their own extensibility §3.9 rows), and `ModuleNode.options`
validation beyond what the contract already types. Unknown keyword arguments on a direct
module call (`hash.pipe(items, bogus=1)`) also stay out of scope: the low-level wrapper
forwards every kwarg to the parser, where one may be a named input such as `other=`, so
it accepts them silently. `Pipeline` is the supported front door, and `ModuleNode`
already rejects unknown `options` keys (triaged 2026-10-11, won't fix).

Naming (2026-10-10 naming triage): if `get_conf_type` survives as the contract reader,
rename it `resolve_conf_type` in the same change — it looks up the parser's annotation
and falls back to `DynamicConf`, which is resolve semantics. A deprecation retires the
name instead. Either way it is a released `riko.ext` name, so the change carries a
"Renamed"/"Deprecated" `CHANGES.rst` bullet.

Audit notes (2026-10-10 structural audit): (1) the typed `Pipeline.pipe(conf=...)`
parameter rejects the dict literals the docs show for modules whose rule types are
dataclasses (`SortConfRule`, `StrReplaceConfRule` in `riko/types/modules.py`): pyright
reports `dict[str, dict[str, str]]` as not assignable to `Conf`, and users only dodge it
because `__getattr__` chaining is typed `Pipeline[Any]`. Pyright-only, no runtime
tripwire; the conf-contract decision here settles which literal shapes the STABLE
signature accepts. Attribute chaining now accepts only built-in module ids
(`BUILTIN_MODULE_IDS` in the generated `riko/types/_module_ids.py`; other names raise
`AttributeError`, 2026-10-21 triage), so R4E can type it with generated per-module
signatures under `TYPE_CHECKING` rather than `Pipeline[Any]`. (2) The generated
`*RawConf` types are asserted private
(`tests/internal/test_codegen.py::TestImportSurface::test_raw_module_confs_are_private`)
while generated workflow modules import them from `riko.types.modules`; the contract
decision here must give generated code a supported conf type (shared with the R9 note on
generated-module imports). Extension protocol (user, 2026-11-22): R4E also takes the
subpipe-tag decision moved from R9 — keep or delete the tag, move it off `.type` to its
own marker and guard, say what `.name` a stored workflow's pipe carries, and decide the
supported import path generated modules use for `build_workflow_pipes` and `dispatcher`
(`riko/ext/workflows.py`; tripwire
`tests/public/test_workflow.py::TestCompileWorkflow::test_generated_source_imports_no_private_module`)
— so the protocol is frozen before M2. (3) There is no public route from a module *name*
to its conf type: `describe_module` reports no conf, `get_conf_type` takes a parser
callable and answers `DynamicConf` for any other object (a name included) without an
error, and the only name-to-conf map is the private `RAW_CONFS` in
`riko/runtime/_compile.py`. The per-module configuration schema that `describe_module()`
consumes (above) is that route.

Typing note (2026-10-27 `Any`/`cast` audit, re-measured in the follow-up triage): every
module's `pipe`/`async_pipe` takes `*args: Any` (106 of the package's `Any` uses, two
per module; 104 on 2026-11-25). Nine more go with the same rewrite (2026-11-25
triage; each fails pyright as `object` because an untyped conf or parser signature
reaches typed code): the `*args`/`**kwargs` of the `WrapperMeta`, `SyncModuleWrapper`,
and `AsyncModuleWrapper` protocols (6), `SyncFieldParseFunc`'s `**kwargs`,
`NodeCall`'s `item`, and `DynamicConf`'s `Objectify[Any]` base. The decorators run
the stub itself per item (`_PreparedCall.parser` is the stub's `__wrapped__`), and its
overloads check it against the processor/operator parser protocols in
`riko/types/_wrappers.py`, which type `objconf` as `DynamicConf` while each parser
annotates its generated `<Name>Objconf`. `*args: object` alone gives 4 errors per
module, all in the stub's forwarding body. Measured removal chain (103 of the 106;
pyright clean and the full suite passing on a scratch copy): (1) make the
processor/operator parser protocols and the `processor` `__new__`/`__call__` overloads
generic over `C: DynamicConf` with `objconf: C`; (2) drop `**kwargs` from the six parser
protocols, or keep `**kwargs: object` and narrow in the eight stubs whose parsers take
typed keywords; (3) give each stub its parser's exact signature and forward explicitly;
(4) make `_inference.gen_return_inferences` resolve only the return hint, because
explicit stub parameters name `TYPE_CHECKING`-only imports and
`resolve_type_hints(pipe)` then raises `NameError` at import. The generic `C` does not
depend on the `get_conf_type` decision (it has no runtime callers; runtime `objconf` is
always a plain `DynamicConf`), but the user kept it here (2026-10-27 triage) so the
stubs are rewritten once, with the conf contract. The last three
(`aggregate`/`receive`/`write` `async_pipe`) also need their async parsers annotated
`stream: Feed`. Separately, 12 of the 22 casts in `riko/modules/_decorators.py` are
pure sync/async wrapper unions picked by the runtime `is_async` flag (11 outputs and the
operator's sync input), plus 3 `wraps` and 2 `embed` casts on the same split and 1 on
the untyped `_PreparedCall.parser`; `is_async` interface classification here should
type that split instead. When the 2 `embed` casts go, type `embed` as `object` at
`loop_embed_sync`/`loop_embed_async`: a string embed reaches their "No embedded module
provided!" and last `handled = False` arms, which the cast makes `reportUnreachable`
call dead. The other 4 are the two `cast("ItemOrValue", item)` calls the open typing
question below owns, the decorator factory `cls()` in `Module.__new__`, and the
`partial` over `arun_item` passed on as
an `AsyncItemProcessor`. The cast on `build_item_call`'s return in
`riko/execution/_concurrency.py` narrows the same `NodeCall` output union and goes with
it (2026-11-11 triage). The `reportExplicitAny` baseline and the `# noqa: TID251`
casts shrink as these go. The stub rewrite also gives call options one owner
(2026-11-03 repo-audit triage, deferred here): `Module.prepare` copies `count` into
`prepared.opts` where nothing reads it, while `_PreparedCall` answers `field`/`count`
from its raw `options` and `prepared.opts` answers `emit`/`assign`; drop the dead copy
and read every call option from one place then.

Redundant stream checks (2026-11-25 triage, owned here): the stub rewrite types
`NodeCall` and the wrapper outputs as unverified (`object` or `Iterable[object]`), so
the `require_stream`/`require_async_stream`/`require_any_stream` boundary checks in
`riko/types/_streams.py` are the one narrowing step. It then adds a
`@deprecated("already a stream")` overload to each for an argument already typed as an
iterator, and turns on pyright `reportDeprecated = "error"`, so a redundant stream check
fails type-checking. First count what `reportDeprecated` flags elsewhere, dependencies
included.

Open typing question (2026-10-27 `Any`/`cast` triage; assigned here from R5A 2026-11-11,
which kept the casts): `Item` is a union that includes TypedDicts (`RSSEntry`,
`StatefulItem`, `AnyLocation`, `StringyDict`), so `{**item, key: value}` and
`DotDict(item)` infer `object` values and need a `cast("Item", ...)`
(`riko/modules/_loop.py`, `join`, `rename`, `regex`, `subelement`,
`riko/coercion/cast.py` location merge). Annotating the spread as `dict[str, ItemValue]`
still fails. Decide the `Item` shape with the typed module conf contracts above; until
then the casts stay. The same decision removes the `copy` flag on `_wrap_item`
(`riko/modules/_decorators.py`, 2026-11-11): processors copy a `DotDict` input only so
the processor chain stays typed `DotDict[RikoValue]` (an unchanged pass-through could be
a `DotDict[PrimitiveValue]`, and `DotDict` is invariant); once `Item` is settled, both
paths pass a `DotDict` through, and the operator's `normalize_item` (the input
normalizer execution applies before identity tracking) drops its
`cast("ItemOrValue", item)`: it takes `object` because execution handles values
generically.

Audit note (2026-11-03 triage): a `DynamicConf` objconf parses a value only on
`__getitem__` or attribute access; its `items()`/`values()`/`get()` are the raw dict's
and skip the parse. `riko/modules/timeout.py`'s sync/async parsers build their
`timedelta` kwargs by indexing each key for that reason, and a plain comment there says
so. The frozen typed config object above removes the lazy parse; drop the comment then.
No tripwire (the current code is correct).

Rides along (user, 2026-11-22): the D101 docstrings for the config `TypedDict`s and
config-rule records in `riko/types/modules.py`, the ruling on whether the 76
`parser`/`async_parser` `**kwargs` bags join the pipe docstring exception, whether
`Test*` classes require docstrings, and then the `Keyword Args:`-aware parameter check
in `manage lint --docstrings` (R7's "Docstring-rule ratchet" block holds each scope).

**R4E.conf-validator: Conf validator and builder.** Assessed 2026-12-04 (cattrs
evaluation; not yet ruled): the plan-build check and the frozen typed config object
above need one validator and one builder. Both candidates read the `<Name>Conf`
`TypedDict`s as the single source; `gen-config` already consumes them, so emitting each
module's configuration JSON Schema from that codegen is in-house work either way.

- **`fastjsonschema` against the generated schema**, plus a small builder for the frozen
  record. One validator serves confs and workflow inputs (`fastjsonschema` is already a
  runtime dependency, used by `riko/definitions/_inputs.py`); `{"input": name}`
  references and terminals are an `anyOf` in the schema, and the
  literal-versus-reference rule ([extensibility.md §3.6](extensibility.md#36-inputs)) is
  already stated in schema terms. Costs: a hand-written builder, and mapping its errors
  onto the node and key `InvalidPipelineError` names; check whether it can report every
  failure or only the first.
- **cattrs** to validate and build frozen per-module attrs records. It structures
  `TypedDict`s (honoring `Required`/`NotRequired`), rejects unknown keys
  (`forbid_extra_keys`), and reports every failure with its path (`transform_error`
  flattens them); its generated structuring code replaces the hand-written builder, and
  frozen attrs records pickle for the process executor. Costs: it generates no JSON
  Schema, so conf and input validation would run through two validators that can drift;
  every field that accepts a reference becomes a `T | reference` union needing structure
  hooks; its exception groups need adapting to `InvalidPipelineError`; and confs
  carrying non-JSON values such as NaN must pass through.

Leaning (assessment, not a ruling): `fastjsonschema`, because the gameplans treat JSON
Schema as the one contract. cattrs wins only if the typed frozen config object becomes
the primary contract and the schema a derived export, so that its generated structuring
replaces more hand-written code than the reference hooks add. Decide by prototyping both
on a static module, a module with input references, and a splitter, comparing line
counts against HEAD (a library swap must shrink the code) and the resulting
`InvalidPipelineError` messages. Outside R4E, cattrs for loading and saving workflow
documents pays only if new node families
([extensibility.md §3.3](extensibility.md#33-node-families)) each add a hand-written
raw-to-record pair; migration (`riko/definitions/_migrate.py`)
and per-item coercion stay hand-written regardless.

Tripwires: a direct call given a `rule` (or `urlbuilder` `param`) of the wrong shape,
e.g., `"a"`, `1`, or `[["a", "b"]]`, fails mid-run with `AttributeError` today. The
strict-xfail rows of `test_wrong_rule_shapes_are_rejected` in
`tests/public/test_mixed_input.py` (`TestMixedInput` and `TestAsyncMixedInput`) flip
when it raises `InvalidPipelineError` instead.

**R4E.add: Conf validated at plan build.** Registered module conf is validated at plan
build; the strict-xfail tripwire table
`tests/public/test_workflow.py::TestValidate::test_invalid_conf_rejected_before_the_source_is_read`
(rows `unknown-key`, `wrong-type`, `bad-op`, `missing-key`) flips to passes.
`@processor async def pipe` wraps as async;
`tests/public/test_modules.py::TestProcessor::test_async_named_pipe_raises` (which pins
today's `TypeError`) is replaced by a test that it wraps.

**R4E.migrate: Parsers drop defensive checks.** Module parsers stop defensively
re-checking conf shapes the contract now guarantees, including the per-item `TypeError`s
for a missing `extract` key (`build_conf` in `riko/modules/_prepare.py`) and an
unsupported `simplemath` op, which only the `bad-op` and `missing-key` rows exercise
today (no passing test pins the interim call-time error).

**R4E.delete: No second conf schema.** None at the public surface; no second conf-schema
carrier exists beside the typed `<Name>Conf` contracts.

### M2: Announcement release

Publish the first public 0.x release of the `Pipeline` surface, the point at
which the announcement post can go out.

Scope: the `features` → `main` merge and the first 0.x publish.

A milestone, not an R-phase. Decided 2026-10-04; R5C moved before it (user, 2026-11-22).

**R5C: deletes `Sinks` before the announcement.** R5C lands before M2 because it
deletes `Sinks` and `riko.modules.write`, both STABLE today; announcing them and then
deleting them would break the first public surface.

Gate: M1 (which brings R4C's bare decorator form and `Pipeline.open()`, and R7's
`subscribe`/`publish`/`split`), R4L, R4E, R5C, the
[release-readiness.md §9.1](release-readiness.md#91-merge-gate-features--main) defect
rows, and green wheel/sdist smoke steps in `publish.yml`. Acceptance: every code sample
in `README.rst` and `docs/COOKBOOK.rst` runs on the released wheel. M2 enables the
announcement post (the announcement-post lane) rather than waiting on it. M2 is **not**
the 1.0 gate: the unified `riko` CLI (announced as "next up"), R6, and the rest of
release-readiness §9 follow it.

### M3: Monthly-invoicing release

Ship the first release on which `riko-msp` produces each client's monthly
invoicing counts.

A milestone, not an R-phase. Scoped 2026-10-04 as a read-only subset of the dashboard
([monthly-dashboard.md](monthly-dashboard.md) §11.1), so it lands before the effect
and durability phases.

The read-only connector slices in the core gate below supply the connectors the
invoicing counts read; each builds on `R11.resource-seams`, and none waits on R6.

Lazy acquire-on-first-use and resource dependency ordering stay in R11 (user,
2026-11-22). `riko-msp` targets the extension protocol frozen in R4E (subpipe tag,
generated-module imports) and the parser-protocol design frozen before M4 (see R10).

Tenant model (user, 2026-11-22): one run per client, with `tenant_id` and `period` as
workflow inputs; the owner is [monthly-dashboard.md](monthly-dashboard.md) §11.1.

Core gate (pulled ahead of R6):

- the shared connector credential-reference contract;
- [rest-incremental.md](rest-incremental.md) `source-plan`, `rest-module`,
  `record-selection`, `pagination`, and `credential-references` (REST module, data
  selection, pagination including GraphQL body-variable pagination, credentials);
- [provider-integrations.md](provider-integrations.md) `provider-specs` and
  `auth-lifecycle` (provider specs, auth lifecycle + Context resource bindings);
- [azure-automation.md](azure-automation.md) `microsoft-context`,
  `credential-providers`, and `graph-adapter` (Microsoft context, multi-tenant
  credential providers, Graph REST).

Scenario gate (`riko-msp`): a SuperOps managed-asset read and a Graph users read,
counted per client and reporting period, exported as one CSV record per client through
the shipped `riko.export`. Acceptance: for every client, the run reports the billable
user count (enabled users with at least one assigned license) and the billable device
count (SuperOps managed assets), with reporting period and generated-at, from live APIs,
registered through entry points with no Core edit. Acceptance requires complete
retrieval of every page of both provider listings: a failed, missing, or otherwise
incomplete page fails that client's run rather than producing a possibly understated
billable count, while a zero count stays valid when the API confirms an empty listing
(gameplan audit triage 2026-11-05).

**Not in M3:** R2B, R5B, R6 (M3 writes nothing, so R5C's effects go unused); the
Airtable adapter; cross-provider device reconciliation; license reallocation; QA
invariants; everything else in M4.

### M4: Monthly-reports release

Ship the first release on which the external `riko-msp` package can produce an
MSP client's monthly dashboard unattended.

A milestone, not an R-phase, per [monthly-dashboard.md](monthly-dashboard.md). Scoped
2026-10-04.

**R6: semantic identity and central idempotency.** R2B and R6 together make a
converged rerun create no duplicate Airtable history/current-state records.

**connectors.airtable-adapter: the Airtable record store.** The scenario writes its
history and current-state records through the [connectors.md](connectors.md) keyed
record-store adapter.

**provider-integrations.resource-operations: provider CRUD and search.** Beyond the
read-only slices M3 needs, the scenario searches and updates provider records
([provider-integrations.md](provider-integrations.md)).

**provider-integrations.batch-writes: batch writes and idempotency policy.** Provider
writes batch under one idempotency policy, so a rerun duplicates nothing.

**R10.parser-protocol: the frozen parser protocol.** `riko-msp` targets the extension
protocol frozen in R4E and the `riko.ext` parser-protocol design frozen before M4.

R5B is not on the path (user, 2026-11-22): the scenario uses no cache, and R6 does not
wait for replay. Core gate:

- **R5C** — `Pipeline.write()`/`WriteNode` with typed `append`/`merge` modes, keys, and
  `WriteResult` (the scenario's Airtable writes);
- the R6, Airtable, provider CRUD, and parser-protocol prerequisites above;
- R7's concurrent fan-in pulling (async runs since R7.fan-in C4) for reading several
  providers at once, and R4C's `map` (M1) for the device normalizers.

Scenario gate (`riko-msp`, monthly-dashboard MD0–MD10 and the Python half of MD12): read
SuperOps, Graph, Action1, Huntress, and Axcient; normalize; reconcile device identity;
compute distinct-union licenses; emit the QA record; write Airtable with
`append`/`merge`; register through entry points with no Core edit. Acceptance: one
client's monthly dashboard is produced from live APIs into Airtable, and a second run
for the same period creates no duplicate records.

**Not in M4:** destructive plan/apply/verify (MD11, with microsoft-administration's
`change-plan`, `reconcilers`, and `approval-integration` and
`provider-integrations.operation-waiting`) — the dashboard only detects and hands off
destructive candidates; the MD12 HTTP run surface and the orchestration adapter;
R5B; R8–R10 (except the parser-protocol design freeze, see R10); R11's lifecycle slice;
the Operations as Code scaffolding; the CLI; and the Core 1.0 gates. Where `riko-msp`
registers externally it doubles as a partial external-extension proof, but
`extensibility.external-packages` itself is not required.

### M5: Core 1.0

Release Core 1.0 once the completion criteria in §7 hold.

**M4: ships after the monthly-reports release.** Core 1.0 is the last release in the
sequence; its work already waits on most of M4's.

**R10: the finished Feed-native migration.** Core 1.0 ships with the legacy
materialization seam reduced to genuinely eager operators, which R10's cleanup closes
after R8 and R9.

**R11: the finished resource lifecycle.** Lazy, ordered, thread-safe acquisition is
part of the Core 1.0 resource contract, though M3 and M4 need only the resource seams.

**v1-cutover.final-removals: no superseded APIs.** Core 1.0 ships without the remaining
superseded 0.x APIs and categories or normal Workflow v1 runtime loading.

**extensibility.external-packages: an external extension proves the surface.** The
extension surface is frozen only once a plugin outside Core uses it without a core
edit.

**extensibility.plugin-ecosystem: the plugin policy it freezes.** The plugin conflict,
provenance, and compatibility policy must exist before the extension surface freezes.

**module-enums.fluent-discoverability: discovery covers extensions.** Generated
discoverability includes the external extension and no removed `Sinks`/legacy-module
surface.

**R2B: explicit versions.** Completion criterion 6 (§7): durable semantics rest on an
explicit `version=`. R5B and R6 wait only on R2B's fingerprints, so the versions slice
and decorated functions on `|` reach Core 1.0 through this edge.

**R5B: the finalized CacheNode contract.** Completion criterion 8 (§7): cache replay
uses the finalized Mezmoize-backed CacheNode contract and never publishes an incomplete
fill.

**R7: the slices after the parity merge.** M1 waits only on R7's fan-in and pub/sub.
The seed handoff and async seed close finish completion criteria 7 and 11 (§7): every
execution-owned cleanup, including the seed's, is attached to the execution's lifetime.
Per-module-type wrapper outputs serve criterion 18.

**testing.typing-coverage: public-surface type-check cases.**
[Completion criterion 18](#7-completion-criteria) (§ 7) is met when the
`tests/typing/{valid,invalid}/` type-check tier holds cases for each stable and
extension entry point.

**cli.core-commands: the unified CLI.** The Click-native CLI adapter ships the unified
`riko` command set that release-readiness §9 requires for 1.0.

**bado-anyio-alignment.encoding-parity: one text encoding.** Sync and async fetches
must pick the same text encoding before 1.0; it is the bado-anyio-alignment plan's one
user-visible bug. Its `async-memoize` slice is not part of 1.0.

Acceptance: the [release-readiness](release-readiness.md) wheel, typing, docs,
optional-dependency, public-surface, and Workflow v1-cutoff gates pass.

### M6: riko-ops preview

Preview the external `riko-ops` package; this milestone is proposed, not an
accepted plan.

Gate: the Operations as Code scaffolding slices of
[operations-as-code.md](operations-as-code.md) (`ownership-boundary` through
`operation-packs`, without the overlay and importer work), closed by its two
implementation-readiness fixtures: a SuperOps-like script imported and deployed with
target drift detected, and an Autopilot operation planned, approved, applied, and
verified.

### M7: HigherGov production release

Ship the first release HigherGov runs in production: its bounded I/O on `Pipeline`
and every ingestion boundary checked against a schema contract.

A milestone, not an R-phase, per [highergov-feed.md](highergov-feed.md). Scheduled
2026-12-07 after M2 (user); M3 and M4 do not wait on it.

**M2: a published release to pin.** HigherGov installs riko from a release, and M2
is the first 0.x publish.

**highergov-feed.callable-nodes: `flat_map` beside `map`.** Document fetching expands
one opportunity into many documents, which `Pipeline.map` alone cannot express.

**highergov-feed.schema-drift-core: the generic schema contract.** `inspect_schema`,
`diff_schema`, `validate_schema`, and `SchemaDriftReport` are the riko half of every
boundary check.

Gate: M2, and the highergov-feed `acceptance-fixtures`, `callable-nodes`, and
`schema-drift-core` slices. Acceptance: the golden fixtures, including the Airtable
table and Pipedrive field-definition responses, run through `Pipeline.map`/`flat_map`
and the schema contract on the released wheel, match the pre-riko output, and fail a
removed required field before transformation.

M7 enables HigherGov's adoption rather than waiting on it: the HigherGov repository's
`source-schema-adapters`, `integration`, and `drift-sentinel` slices follow the release,
and production findings feed back through `execution-hardening`.

**Not in M7:** `feed-native-integration`, which M9 gates; the HigherGov
`execution-hardening`, `row-stream-csv`, and `shared-projections` slices, which
production findings or measurements trigger; and the Airtable-to-Pipedrive workflow
migration itself, which the HigherGov repository owns (only its schema adapter is in the
gate).

### M8: HigherGov MCP source release

Ship the first release that reads HigherGov's remote MCP server through riko's MCP
client, with `mcptool` as a pipeline source.

A milestone, not an R-phase, per [mcp.md](mcp.md) and
[highergov-feed.md](highergov-feed.md#highergov-mcp). Scheduled 2026-12-07 after M2
(user); M7 does not wait on it, and it does not wait on M7.

**M2: a published release.** The client and the source ship in a 0.x release.

**mcp.streamable-http: HigherGov's server is remote.** HigherGov serves MCP over
Streamable HTTP with its API key as a bearer header; that server is this slice's
acceptance target.

**mcp.mcp-discovery: `mcptool` as a source.** It delivers `mcptool`, which runs as a
bounded source with no input stream (mcp.md § 10).

Gate: M2, `mcp.streamable-http`, and `mcp.mcp-discovery` (which bring
`mcp.client-spikes`, `mcp.capability-catalog`, and `mcp.execution-resources` with them).
Acceptance: the client spike uses HigherGov's server as its real remote target
(connect, bearer-header auth, `tools/list`, clean shutdown, no tool calls), and a
bounded `mcptool` source run calls `search_opportunities` and yields its records as
items within an explicit record bound, since every tool call spends HigherGov's metered
10,000-records/month allowance.

**Not in M8:** credential-provider resolution of the key
(`mcp.authenticated-integrations`); HigherGov application uses of MCP results, which
stay research areas in [highergov-feed.md](highergov-feed.md#additional-research-areas);
and the two adopted HigherGov uses that need no riko MCP client (exploring before
fixing contracts, cheaper document summaries).

### M9: HigherGov streaming release

Ship the release that moves HigherGov's async I/O onto Feed-native sources and parsers,
with every fetch read as its parser consumes it.

A milestone, not an R-phase, per [highergov-feed.md](highergov-feed.md) and
[feed-native-streaming.md](feed-native-streaming.md). Scheduled 2026-12-08 after M7
(user); M8 does not wait on it, and it does not wait on M8.

**M7: HigherGov already runs in production.** Streaming replaces a working
`Pipeline` integration rather than standing in for one.

**feed-native-streaming.source-normalization and timeout: Feed-native sources.**
HigherGov's async sources and parsers run Feed-native through the common `Pipeline`
execution bridge, and a source blocked past its deadline times out.

**feed-native-streaming.streaming-fetch: bounded-memory fetches.** Without it a
Feed-native parser still reads a fully buffered body, so a large or slow HigherGov
fetch holds the whole response in memory.

Gate: M7, and the feed-native-streaming `source-normalization`, `timeout`, and
`streaming-fetch` slices. Acceptance: async fetches run on Feed-native sources and
parsers with no whole-source materialization, a fetch holds bounded memory whatever the
body size, and a source blocked past its deadline times out. M9 enables HigherGov's
`feed-native-integration` slice rather than waiting on it.

**Not in M9:** the other Feed-native operator rewrites (`lazy-operators`,
`bounded-reducers`) and the remaining HigherGov slices (`execution-hardening`,
`row-stream-csv`, `shared-projections`), which wait for a consumer.

### M10: MissionOps automated site

Ship the first `riko-site` release that assembles a managed nonprofit website's
complete `SiteSpec` (editorial content and operational data) and hands it to the
site's Astro presentation layer.

A milestone, not an R-phase, per [riko-site.md](riko-site.md) and
[commercialization.md](commercialization.md#missionops-website). Scheduled 2026-12-11
after M2 (user). It is Stage 2 of the
MissionOps website; Stage 1 ships without Riko, so revenue does not wait on M10. M3, M4,
and M7–M9 do not wait on it, and it waits on none of them.

**M2: a published release to pin.** `riko-site` is a separate package and installs
riko from a release.

**riko-site.astro-data-adapter: the complete site model.** It brings the site domain
types, assembly with canonical JSON and schema, the named site modules (registered
through the shipped `riko.modules` entry points), and the approval store with it. It
also waits on `commercialization.missionops-site`: the Stage 1 site, to be built in a
site repository that is not yet created, after `commercialization.cms-evaluation`
picks its CMS, fixes the record conventions and component property interfaces the
adapter maps onto, and it is what the parity test compares against.

**connectors.content-files and calendar-feeds: the two sources.** Editorial content
arrives as Markdown and YAML files, and events as an iCalendar feed; Riko reads neither
today. Impact metrics need no new source: a published sheet reads through the existing
`csv` module.

Gate: M2 and `riko-site.astro-data-adapter` (which brings
`commercialization.missionops-site`, `commercialization.cms-evaluation`, `baseline`,
`site-domain-types`, `site-assembly-and-schema`, `site-modules`, `approval-store`,
`connectors.content-files`, and `connectors.calendar-feeds` with it). Acceptance: a
scheduled rebuild assembles the full `SiteSpec` from a site's editorial files, a
calendar feed, and a metrics sheet; equivalent Astro-native content and `SiteSpec`
inputs produce equivalent published routes and component properties; a changed record
invalidates its approval; and editor-owned content is never overwritten. The rebuild
runs in the site repository's CI against `riko-site` installed from PyPI, the calendar
feed is public, and the metrics sheet holds only figures approved for publication.

**Not in M10:** private calendar feeds, which wait on
`rest-incremental.credential-references`; the export-target registry, the `wei-app`
exporter, htpy, and every other renderer or framework adapter; POINT and Givebutter API
adapters and AI enrichment, which are Stage 3; and deploy safety (retaining the last
good deployment, preventing overlapping builds, rollback), which the site repository's
CI owns.

### R5A: Per-item results and provenance

Create the internal value envelope required by state, idempotency, generation,
cache replay, and cross-branch semantics without exposing wrapper objects to ordinary
parsers.

Scope: `FeedResult`, `Metadata`, and private per-item provenance.

Deliver:

- immutable `FeedResult[ItemsT]`;
- typed mapping/attribute `Metadata`;
- generic `FeedState[T]` shell;
- private `_ItemEnvelope[T]` carrying value/item_key/generation/observation;
- automatic provenance propagation through ordinary 1→1 transforms;
- explicit derive/combine handling for 1→N/N→1/N→N;
- source-node namespace in root identity;
- custom-node `identity=` (`IdentityMode`: preserve/derive/combine) only where inference
  is ambiguous, including which modes a one-to-one `map` accepts: `preserve` (default)
  and `derive`; `combine` raises `InvalidPipelineError` at definition time (tripwire
  `tests/public/test_pipeline_map.py::TestPipelineMap::test_map_rejects_combine_identity`,
  flipped from strict xfail);
- `FeedResult.metadata` carries observation outcome, declared source selection, and
  completeness at result scope, established only after successful traversal, with
  `_ItemEnvelope.observation` staying optional per-item provenance; interpreting those
  outcomes (unchanged, complete-empty, incremental-empty, incomplete) belongs to
  [feed-monitoring.md §8](feed-monitoring.md#8-source-position-is-a-feedstate-payload),
  and generic `Metadata` stays extensible rather than gaining three mandatory fields
  (gameplan audit triage 2026-11-05).

Normal parser APIs still receive values and their prepared arguments, not
`_ItemEnvelope`.

Once R5A lands, ordinary Feed-native transforms whose semantics depend only on the final
execution envelope may migrate immediately rather than waiting for R10.

Node semantic fingerprints, `version=` override plumbing, and resource-binding
fingerprints were re-homed to R2B on 2026-11-11 (R5A is on the M1 path only for the
envelope R7 transports). The open `Item` typing question moved to R4E the same day.

Decided design (2026-11-11):

- generations are structural tuples, never hashed in the hot path: a root (a source
  node's result, or a per-run seed item) is `(namespace, index)` under the source node
  id or the seed target node id, with `item_key` `MISSING`; a derived item is
  `(node_id, parent_generation, index)`; a preserved item keeps its tuple. Identity is
  run-local until R6 key configuration. Durable consumers (R5B cache keys, R6
  `StateKey`s and idempotency keys) digest a generation once at their boundary with
  `digest(generation, IdentityDomain.GENERATION)`; `canonical_bytes` has a fast path
  for these small str/int/None/tuple shapes (same bytes);
- pass-through operators preserve identity exactly through a per-node identity table
  (value object → envelope, released when the value dies; an object read more than once
  gets its envelopes back in input order); a miss, and every
  new-object operator, derives from the last input consumed. Only combining operators
  (`count`, `sum`) fold their contributors, into `(node_id, contributor digest, index)`;
- measured overhead budget: ≤10 % for processor chains and roots (measured 0–4 %);
  derive costs about 13–15 % (`tokenizer`: building each child's generation and
  envelope, inherent per child; any further cut belongs to
  feed-native-streaming.lazy-operators); pass-through operators may cost up to about
  25 % (measured 24 %) until lazy-operators makes the built-ins envelope-native and they
  bypass the table (lazy-operators exit item);
- mappable nodes (loopable, no secondary input streams) always run per item in both
  executions; each node's identity mode is fixed at prepare time (declared, inferred
  from a decorated parser's return kind, or a plain pipe's `identity` attribute) and an
  undeclared mode derives, so no result is read ahead. This replaced deciding by each
  item's result count (triage 2026-11-14, external branch review: the two-result peek
  delayed a loopable module's first result and let identity flip with the data);
- `build_envelope_stream`/`abuild_envelope_stream` is the envelope seam R7 transports;
  `run`/`arun` strip envelopes to plain values;
- `FeedResult`, `Metadata`, and `FeedState` stay private (absent from the API surface)
  until a consumer lands;
- exact provenance for `join` is owned by feed-native-streaming.lazy-operators, for
  `loop`/embeds by R9, and for `receive` by R7; until then their outputs derive from the
  last input consumed. The same holds for any processor or callable node fed a secondary
  input stream (it runs whole-stream, so the identity table applies and its declared or
  inferred `preserve`/`derive` mode does not): lazy-operators owns honoring the mode
  there, beside `join` (triage 2026-11-13; tripwire
  `tests/internal/test_execution.py::TestBuildEnvelopeStream::test_keeps_a_fan_in_node_s_declared_identity`).

**R5A.add: Feed-native item envelope.** `FeedResult`, `Metadata`, and the private
`_ItemEnvelope` provenance/identity envelope exist.

**R5A.migrate: Transforms use the envelope.** Ordinary streaming transforms that are
otherwise ready use the final Feed-native envelope.

**R5A.delete: No second provenance carrier.** None at the public surface; migrated
modules retain no second per-item provenance/identity carrier beside `_ItemEnvelope`.

- **CHANGES:** `riko.IdentityMode` was exported inert until this phase; its
  `docs/CHANGES.rst` entry lands here, where `map`'s `identity=` takes effect (triage
  2026-10-27).

Positional embed call (triage 2026-11-12): the loop
embedder (`bind_subpipe`, `riko/modules/_assignment.py`) binds a `RunsItems` call's
`run_item`/`arun_item` positionally, as `build_item_call` does; the async loop awaits
`arun_item`'s coroutine through `maybe_async`. Its keyword-only `host_is_async` is the
loop's color: an async embed in a sync loop (and any non-`RunsItems` call, such as a
stored workflow) keeps the keyword-bound `__call__`, so the lazy dual-protocol stream
never starts a coroutine nobody awaits (the strict xfail
`TestSyncPipeAsyncInput::test_sync_pipe_names_an_async_input[loop-async-embed]` still
owns the error for that case).

The close tests split into `tests/internal/test_plan_closes.py`.

### R5B: Cache replay

Implement explicit replay/materialization semantics without inventing another
cache backend hierarchy inside Riko.

Scope: the `CacheNode` runtime and Mezmoize replay.

**R2B.fingerprints: cache keys use effective fingerprints.** R5B needs only
R2B.fingerprints, since cache keys use the node's effective fingerprint. It is off the
M4 path (user, 2026-11-22), and neither R5C nor R6 waits for it.

`Pipeline.cache()` compiles to `CacheNode`. Runtime cache behavior uses a private
Riko-to-Mezmoize shim and Mezmoize/CacheLib backends rather than Riko-owned store
classes.

Deliver the locked cache semantics:

- cache semantic identity belongs to the graph/Pipeline definition; mutable cache
  contents belong to the cache service;
- cache keys use the node's effective fingerprint (R2B: definition fingerprint plus
  resolved referenced inputs, propagated from upstream) with the existing
  generation/policy, so a changed tenant or search-term input is a different key while
  changed records within that selection are not: source-data freshness still needs
  explicit invalidation, TTL, or an identity change
  ([cache.md §13](cache.md#13-testing) #13; gameplan audit triage 2026-11-05);
- plain `.cache()` uses a deterministic bounded process-local Mezmoize `SimpleCache`
  resource;
- explicit persistent/shared cache behavior is supplied through the normal CacheNode
  `cache` Resource slot;
- no semantic TTL by default; `ttl: datetime.timedelta | None`, canonicalized as exact
  integer milliseconds when present;
- default process-local capacity `DEFAULT_CACHE_SIZE = ByteSize(mebibytes=64)`;
- private chunk size `_CACHE_CHUNK_SIZE = ByteSize(kibibytes=256)`;
- chunk + manifest storage; publish the manifest only after all chunks exist;
- stream items downstream while staging, but commit a fill only after successful
  complete traversal;
- error, cancellation, or early consumer exit discards the incomplete fill;
- missing chunk means miss plus stale cleanup;
- concurrent duplicate fills are allowed and isolated by generation; no single-flight
  requirement;
- `cached.invalidate()` rotates generation so old contents become unreachable without
  eager deletion;
- backend failure emits an `EventSink` diagnostic and bypasses cache for the rest of the
  current execution; the next execution retries the backend;
- upstream execution failures remain execution failures, never cache bypasses.

Cache capacity is Resource/backend policy, not a `.cache(limit=...)` node option.
`ByteSize` is the public size-value type; canonical size representation is bytes.

**R5B.add: Mezmoize replay runtime.** `CacheNode` has the finalized Mezmoize-backed
chunk/manifest replay runtime.

**R5B.migrate: Cache uses canonical identity.** Cache identity, replay, invalidation,
and backend access use the canonical graph/R2A identity plus the private Mezmoize shim.

**R5B.delete: No parallel cache hierarchy.** Superseded cache representations that
bypass canonical identity or manifest/generation publication are gone; no parallel
Riko-owned cache-store hierarchy remains.

### R5C: Write and action effects

Establish one side-effect execution model.

Scope: provider-neutral write/action effects.

**R4E: rescheduled ahead of M2.** Scheduled (user, 2026-11-22) after R4E so it lands
before M2: R5C deletes `Sinks` and `riko.modules.write`, both STABLE today, and the
announcement must not advertise a surface the next phase removes (§4 "M2").

Deliver:

- `WriteNode` runtime over the R4A Target/Format/registry contracts;
- `ActionNode` runtime over registered provider-neutral action contracts;
- `WriteResult` and `ActionResult` event/result values;
- original input records pass downstream unchanged after successful write/action
  processing;
- successful writes aggregate completion per write node;
- results are emitted out-of-band through the R4B `EventSink`;
- sync/async target/action implementations adapt through R4B rather than creating local
  bridges;
- failure propagation and cancellation obey the common execution contract;
- remove the shipped `riko.modules.write` Python module/discovery entry, plus
  `SINK_NAMES` and the `Sinks` discovery bucket, when `Pipeline.write()` / `WriteNode`
  lands; do not keep a deprecated wrapper;
- `PipelineDefinition.write()` gives up its second meaning in the same commit: today a
  call without a destination chains the shipped `write` module (so attribute chaining
  keeps reaching it) while a call with one appends a `WriteNode`. Once the module is
  gone, `dest` is required and a bare `write()` is a `TypeError` (tripwire
  `tests/public/test_write.py::TestPipelineWriteDefinition::test_requires_a_destination`;
  audit triage 2026-10-05);
- preserve only the bounded persisted-v1 `write` migration owned by R4A/extensibility.
- a write node that feeds no workflow output still runs: execution today plans only each
  output's upstream subgraph (`WorkflowIndex.required`), so an effect branch hanging off
  the main path would be skipped. Pure off-output branches stay skipped (their values
  are discarded, per [fanout-topology.md](fanout-topology.md)), so validation does not
  reject unreachable nodes (repo-audit triage 2026-10-29). Tripwire:
  `tests/public/test_write.py::TestPipelineWrite::test_a_write_node_off_every_output_path_still_writes`.

`write()` is an effect operation, not a public module and not a terminal by definition.
Its graph position determines whether the user continues chaining. There is no public
`sink()` counterpart in the target API; the interim fluent `sink()` that shipped with
the R3 write-session seam was already deleted with the v1 pipe classes, and `write()` at
a graph leaf provides terminal consumption.

`read()` owns acquisition plus interpretation/parsing through Target + Format. `write()`
owns reconciliation/mutation. Provider commands that do not naturally mean data write
are actions. Concrete FILE/HTTP/S3/Postgres/Airtable/Intune/etc. adapters remain R11.

Audit note (2026-10-10 structural audit): `riko/runtime/_write_session.py` (sync/async
write sessions, incremental/framed delivery, finalize/abort/close) has no runtime
importer; only `tests/internal/test_io.py` exercises it since the v1 collections write
verbs went at v1-cutover step 4. Its sync/async session pairs duplicate the
newline/header/finalize state machine (`file_write_session` vs
`async_file_write_session` differ only by `await`; the `isinstance(target, FileTarget)`
guard appears three times with two exception types). This phase decides whether the
`WriteNode` path reuses it (then dedupe the twins) or replaces it (then delete it with
its tests). Likewise `resolve_format` (`riko/definitions/_targets.py`), whose only
consumer outside `_targets.py` (where `FileTarget.get_capabilities` uses it) is
`riko/modules/write.py` (2026-10-23 move audit): reuse it for `WriteNode` format
inference from a locator; it stays either way because `FileTarget` needs it. Coverage
triage (2026-10-15): the async twin's incremental stream write, append-mode
trailing-newline probe (`aends_with_newline`/`ainitial_file_size`/`aneeds_newline`), and
unsupported-target guard in `async_file_write_session` run in no test; they were left
untested rather than mirrored, so whichever shape this phase picks must cover them.
Shape audit (2026-10-29): the same accessors mix shapes —
`initial_file_size`/`ainitial_file_size` memoize by hand into a `None` field instead of
a `cached_property` (the async one is a `property` returning a coroutine),
`needs_newline`/`skip_header` and their `a*` twins are properties that change state when
read, `ends_with_newline`/`aends_with_newline` are zero-argument methods beside those
properties, and the `is_stream` setter performs a one-shot state transition that can
raise (the noun-named `_framed_content`/`_aframed_content` were inlined into
`_commit`/`_acommit` on 2026-11-22). Whichever shape this phase picks replaces them
(explicit state-transition methods, a cached size), so they were left as they are rather
than reshaped ahead of it. Atomic publication (shutdown-timeout triage 2026-10-29): a
replace write must leave the old content in place until it publishes
([effects.md §12](effects.md#12-fileserialized-writes): "temp artifact before atomic
publication"). Today the framed commit (`_commit`/`_acommit`) opens the destination with
`"wb"` and only then writes, so anything that interrupts it in between — including the
30-second shutdown timeout cutting off an early-close finalize, which this phase makes
reachable — leaves an empty file. Streaming replace writes open the destination up
front, so a failed run destroys it too. Tripwires:
`tests/internal/test_io.py::TestWriteFramed::test_interrupted_finalize_keeps_original_content`
and
`tests/internal/test_io.py::TestWriteExecution::test_failed_replace_keeps_original_content`,
which share the `ATOMIC_PUBLICATION_PENDING` mark;
`TestSessionLifecycle::test_incremental_abort_keeps_written_bytes` in the same file pins
the opposite today (an aborted default-mode replace JSONL session leaves its partial
bytes on disk), so it flips with them, or is rewritten to assert only the session's
aborted state, when staged publication lands (test audit 2026-11-24). A framed replace
that receives no items (`acquire`, no `write`, `finalize`) skips the commit and leaves
the prior file, while stream delivery of `[]` writes `[]`; the staged publication
decides the zero-item case — strict xfail
`tests/internal/test_io.py::TestWriteFramed::test_empty_replace_publishes_empty_document`
(repo audit 2026-11-14). Early close (gameplan audit triage 2026-11-05): this phase
distinguishes incremental consumption/encoding from publication
([effects.md §12](effects.md#12-fileserialized-writes)). A replacing write stages its
output and publishes only after a successful complete traversal and validation; a
snapshot-destructive mode additionally validates match-key uniqueness across the
complete staged input before mutating; and an early close never finalizes an incomplete
replacement. Today `write_through`/`awrite_through` (`riko/runtime/_write_session.py`)
finalize on a graceful `GeneratorExit`, so a consumer that stops early publishes the
prefix as the replacement document;
`TestWriteExecution::test_graceful_close_finalizes_prefix` in
`tests/internal/test_io.py` pins that (its `TestAsyncWriteExecution` twin and
`TestPipelineWrite::test_graceful_close_finalizes_prefix` in
`tests/public/test_write.py` likewise) and flips with the tripwire
`TestWriteExecution::test_graceful_close_keeps_original_content_for_replace` (an append
write still finalizes what it wrote on a graceful close). Retitle the
`WriteCapabilities.incremental` documentation (`riko/definitions/_write.py`) in the same
change; the interrupted- and failed-replacement tripwires above stay. The `WriteNode`
migration also re-pairs the async write twins that drifted from their sync mirrors:
`TestAsyncWriteExecution::test_csv_singleton_preserves_schema` mirrors
`TestCsv::test_passthrough_singleton_preserves_schema`, and
`TestAsyncWriteExecution::test_whole_stream_writes_one_document` mirrors
`TestWriteFramed::test_sink_writes_one_document` (all in `tests/internal/test_io.py`);
give them mirrored names and classes then, not ahead of the migration (test audit
2026-11-24). A CSV append writes its rows in the existing header's column order in both
the session and `export`, which share `read_csv_header` (`riko/io/_sync.py`; landed
2026-12-11 ahead of this phase, superseding the 2026-11-27 tripwire); whichever shape
this phase picks keeps that, and the `Pipeline.write` rows of
`tests/public/test_write.py::TestAppendFraming` (strict xfail until write nodes execute)
check it end to end. `export`'s destination path (`f`, `riko/runtime/_export.py`) folds
into the write session here (or is dropped), so writing to a destination has one
authority; until then `export` refuses an append `mode` for a whole-document format,
mirroring `FileTarget`'s rule through the shared `FILE_APPEND_FORMATS`
(`riko/definitions/_targets.py`), and ends an unterminated last line before appending to
a path through the write session's `ends_with_newline` probe (`riko/io/_sync.py`), which
this phase folds as well. `export` refuses an append to a non-empty path with `bom` or
in a byte-order-mark or UTF-16/UTF-32 encoding (`utf-8-sig`, `utf-16-le`) before
writing; when the session gains an encoding, its appends refuse the same way. `export`'s
`mode` is an `open()` mode string until then (it refuses one that neither truncates,
creates, nor appends, such as `r+b`); folding the path gives it the session's
`WriteMode` vocabulary, and the probe and its `aends_with_newline` twin move with the
accessor reshape above.

**R5C.add: Common effect runtime.** `WriteNode`/`ActionNode` execute through the common
effect runtime and report `WriteResult`/`ActionResult` through `EventSink`.

**R5C.migrate: Writes use WriteNode.** Internal write execution uses the canonical
`WriteNode` path and execution-owned write-session/lifetime machinery.

**R5C.delete: Legacy write module gone.** `riko.modules.write`, its discovery entry,
`SINK_NAMES`, and the `Sinks` discovery bucket are absent. The only legacy `write`
behavior retained is bounded persisted-v1 migration at the R4A Workflow ingress
boundary.

### R6: Checkpoints and durable state

Add durability through one CAS-protected `StateStore` protocol with
checkpoints and idempotency.

Scope: `StateStore`, checkpoints, CAS, and idempotency.

Durability lands only after canonical identity, provenance, replay, and the effect
runtime exist.

**R5C: effects before durability.** One side-effect execution model is established
before durable idempotency is layered on in R6.

**R2B.fingerprints: semantic identity and central idempotency.** `StateKey`s and
idempotency keys use the node's effective fingerprint.

Deliver public semantic types/protocols:

- phantom-generic `StateKey[T]`;
- generic `FeedState[T]` / `StateRecord[T]`;
- sync `StateStore` and async `AsyncStateStore` protocols with identical method names;
- opaque `StateVersion`;
- private execution-local store adapters;
- CAS-only save/delete (`MISSING` means create-only expectation);
- `CheckpointConflictError` with expected/actual versions;
- generic `.checkpoint()` identity/durability boundary;
- compile-time nearest-owner resolution and multi-frontier rejection;
- owner-level keys (`item_key=None`, therefore `generation=None`);
- recovery checkpoint deletion on successful owner completion;
- durable intrinsic source/poll state retained after success;
- backend-owned physical key/state serialization;
- standardized configured-instance capability visibility;
- concrete `validate_state(state) -> None` preflight with `StateSerializationError` on
  failure;
- no generic leases.

R6 reports checkpoint and state outcomes as event payloads on the R4B `EventSink`
transport.

Central execution derives idempotency keys from
`(node_id, fingerprint, item_key, generation, iteration)` and injects them into R5C
side-effecting nodes that declare support. The `fingerprint` there, and in `StateKey`,
is the R2B effective fingerprint, so executions of one definition over different
referenced inputs never share a cursor, observation, or checkpoint; no new `StateKey`
field or scope type is added (gameplan audit triage 2026-11-05).

Key-inference candidate (2026-11-11): R5A leaves `item_key` `MISSING`, so identity is
run-local. R6 key configuration may infer `item_key` from feed entry ids (`id`, `guid`,
`link`) where a source supplies them, before falling back to configured keys.

Tracking on demand (2026-11-11, decide when the first identity consumer lands, R5B or
R6): R5A tracks identity on every run although nothing reads it at runtime except
`build_envelope_stream`/`abuild_envelope_stream`; `run()` strips it at the endpoint. The
measured cost is about 0–3 % on processor chains, about 13 % on derive (`tokenizer`),
and about 25 % on pass-through operators until feed-native-streaming.lazy-operators. The
zero-overhead shape tracks identity only when the plan contains a consumer (R7
cross-branch delivery, `cache`, `checkpoint`, idempotent writes) or the caller asks for
envelopes, and runs bare otherwise. It costs a second, envelope-free execution mode in
every node builder and a doubled parity matrix, so it waits for a consumer whose needs
fix the plan-level rule.

R6 adds checkpoint declarations to the canonical Workflow v2 structure (R4A did not
build them) together with owner resolution, restore, persistence, CAS, cleanup, and
runtime validation.

**R6.add: One durability contract.** `StateStore`/`AsyncStateStore`, checkpoint
ownership, CAS, and central idempotency key derivation form one durability contract.

**R6.migrate: State uses the shared contract.** Recovery checkpoints, intrinsic
source/poll state, and R5C idempotent effects use the shared state/identity contract.

**R6.delete: No parallel persistence path.** None if no parallel durability prototype
exists; no `SourceCheckpoint`, `CheckpointStore`, generic lease layer, or non-CAS
persistence path may survive beside StateStore.

### R7: Publish, subscribe, and split

Implement the R4A `SubscribeNode`/`PublishEdge` topology and replace hidden
global hub lifecycle.

Scope: execution-owned publish/subscribe and split.

**R5A: the final provenance envelope.** R7 depends on R5A so fanout transports the
final `_ItemEnvelope` provenance envelope. It does not depend on cache/effects/state.

Decisions (user, 2026-11-14):

**R7.task-group: Execution-scoped task group.** The execution-scoped task group is
entered and exited by `AsyncExecution.__aenter__`/`__aexit__`, and `_PipelineStream`
owns the run's open/close; a driver task behind a bounded channel is started only for
plans that need tasks, and a garbage-collected run left by a bare `break` cancels the
scope and warns.

**R7.union-shape: Union as an instance method.** `Pipeline.union` is an instance
method, `def union(self, *others)` (the `set.union` shape), which settles the
classmethod-vs-chained-form question below.

**R7.subscription-completion: Structural subscription completion.** The legacy
bounded receive wait is retired, and its issue closed as superseded by structural
completion: an unknown serialized subscription target fails at plan build, a
subscription with no publishers yields an empty stream at once, and a subscription
completes when its last publisher does.

**R7.drop-policy: Drop only on bounded subscriptions.** Drop-oldest exists only on
`Pipeline.subscribe(buffer > 0, overflow="drop")`; `buffer=0` with
`overflow="drop"` is a validation error, and split/fan-out never drop.

**R7.branch-buffer: Lossless branch lag buffer.** Split/fan-out branches hold a
lossless lag buffer capped by `RIKO_BRANCH_BUFFER` (fanout-topology §7), and isolation
is `split(..., isolate=True)` with plain fan-out always isolating (§7.1).

**R7.slice-plan: Topical slices.** The remaining R7 work runs as separate slices
(user, 2026-11-16), each detailed in its topical owner.

**R7.definition-split: Managed-execution settings split by layer.** R7.settings is split
by layer (user, 2026-11-22): its definition-layer half ships as one small PR with
`Pipeline.union` and the D103 docstring rider, touching no execution code, and its
execution-layer half folds into R7.fan-in's shared plan walk.

The slices:

**R7.ports: Port-keyed dispatch.** Port-keyed dispatch (executions keyed by
`(node_id, port)`; one source port may feed several edges, each a teed, isolated copy),
splitter typing (separately typed stream and cascade paths, `PreparedSplitter`), the
streaming `split` module (`Tee`/`AsyncTee`, `isolate` conf), `Pipeline.split(splits, *,
isolate=True)`, and the `ExecutionPlan.validate()` output-port rule.

**R7.tee: Tee correctness.** Lock scope, atomic isolated copies, the drainable
read-error and fatal fan-out latches, prompt cleanup and close, and the
late-branch/reentrancy rules (fanout-topology §7, §7.1). It flipped four tests in
`tests/internal/test_tee.py`: `TestTee`/`TestAsyncTee`
`::test_buffer_overflow_discards_every_buffer_and_keeps_raising` and
`::test_closing_branches_frees_buffers_then_closes_source_once`.

Commit subjects call it Slice A.

**R7.hand-through: Async hand-through and stream ownership.** The async hand-through
and stream-ownership redesign (`909a7369`).

**R7.test-split: Test-file split.** `4437f15c` (user, 2026-11-22):
`tests/internal/test_execution.py` and `tests/internal/test_io.py` (both over 2000
lines, a `manage lint --tests` advisory) each lost their largest concept (the subject
rows that share it, not the largest class) to a concept-named file:
`tests/internal/test_resources.py` (resource acquisition) and
`tests/internal/test_stream_helpers.py` (mapping, merging, and closing streams), with an
overlap check (`.claude/skills/tidy/move_tests.py --plan-split`). R7.fan-in adds tests
to files already split.

**R7.definition: The small definition-layer PR.** R7.settings' definition-layer half,
`Pipeline.union`, and the D103 docstring rider (§5 `docstring-ratchet`), shipped as
one small PR that touches no execution code.

**R7.settings: Managed-execution settings.** The definition-layer half only:
`ExecutionSettings` (`riko/definitions/_settings.py`) and `with_execution(strict=,
overrides=)` (`riko/definitions/_pipeline_definition.py`). The execution-layer half (the
explicit per-site `branch_buffer`, strict splitter cardinality and strict overflow
timing, a strict flag on `Tee`/`AsyncTee`; execution-semantics § 6.5, fanout-topology
§7) folds into R7.fan-in's shared plan walk, so the four tee sites and two cardinality
sites in the sync/async twins are edited once.

The definition half landed with R7.definition, storing `strict` and `overrides` (only
`branch_buffer`); R7.fan-in C2 (built 2026-12-05) honors both. The per-run override's
tripwire,
`tests/public/test_pipeline.py::TestSplit::test_a_branch_buffer_override_lets_a_branch_lag_past_the_default`,
flipped. `strict` is pinned by
`tests/internal/test_plan_runs.py::TestPlanRun::test_strict_run_ends_a_branch_its_buffer_behind_at_the_end_of_input`,
`tests/internal/test_plan_runs.py::TestPlanRun::test_strict_run_rejects_a_split_branch_of_another_length`,
and their `TestAsyncPlanRun` twins
(`test_strict_arun_ends_a_branch_its_buffer_behind_at_the_end_of_input`,
`test_strict_arun_rejects_a_split_branch_of_another_length`).

Commit subjects call it Slice B.

**R7.union: Pipeline union.** `Pipeline.union` is a graph merge (`Workflow.with_union`,
`riko/definitions/_workflow_definition.py`): a new `union` node reads each pipeline's
default output in turn, and a `split` with its upstream nodes, already present
unchanged, stays one node, so the branches of one split read their source once. It
flipped `tests/public/test_pipeline.py::TestPipelineFanIn::test_union_merges_pipelines`
and `TestSplit::test_union_of_split_branches_reads_the_upstream_once`. Because union
reads its inputs in turn, later split branches buffer the whole stream and overflow past
`RIKO_BRANCH_BUFFER`. R7.fan-in C4's concurrent fan-in (async runs with a concurrency
above 1) overlaps the branches' first reads but does not bound the later branch's lag:
an ordered union still yields its first input before any later one, so with a per-branch
read-ahead of one item the later branches still buffer about the whole stream. Union's
async path also materializes its first input today (`riko/modules/_decorators.py`),
which feed-native-streaming.lazy-operators owns.

**R7.fan-in: Task group and concurrent fan-in.** The task group and driver task,
concurrent fan-in (with the max-to-sum thread-demand change; flipped
`TestAsyncPipelineFanInParallel` in C4), and R7.settings' execution-layer half. Two R10
defects ride it because they edit the same walk (user, 2026-11-22; `R10.walk-defects`).
The public pool helpers ride it as `R7.pool-hosting`.

Commit subjects call it Slice C.

**Design record (architect run, 2026-12-04).** Too large to land as one change, so it
lands as sub-slices, each leaving the suite green (user):

- **C1, shared walk** (built 2026-12-04): both executions build their call extras
  through `_BaseExecution._build_extras(node, inputs, values, to_sync)` and read the
  process branch buffer once (`_BaseExecution._branch_buffer`, replaced in C2). Only
  about 10 lines net moved: the ownership lint (`run.add` only in named registrars,
  factory results owned in the same function) and the per-mode awaits keep tees, roots,
  run setup, and `_register_port` per class. "Only leaves remain" would need a walk
  written once and driven by each class, which the two-explicit-classes ruling rules
  out.
- **C2, settings half** (built 2026-12-05): honors `overrides["branch_buffer"]` at
  every tee site, the built-in `split` module's tee included, and `strict`. One
  `ExecutionSettings.tee_limits` property (`TeeLimits(buffer=, strict=)`,
  `riko/base/_tee.py`) replaced `_BaseExecution._branch_buffer`; the overflow message
  also names the run's `branch_buffer` override. Flipped the branch-buffer override
  tripwire. Riding it, the ordered `async_map_stream` hosts whole windows through the
  unordered pool host (`_host_windows` over `_host_pool`, one worker, `buffer=0`), so
  its calls start on entering the block and any task may close it; that flipped the
  `[map]` cross-task close row (reshaped to `limit=1`).
- **C3a, pool hosting** (built 2026-12-04): `async_map_stream`/`async_merge` are async
  context managers (`riko/bado/_concurrent.py`) hosting their workers in the `with`
  scope; flipped both cross-task close rows. The private generator path behind
  `async_flat_map` stayed for C3b. (`async_merge` removed 2026-12-15: no caller)
- **C3b, execution host** (built 2026-12-07): each unordered map started its own root
  task on its first read (`_HostedFlatMap`, `riko/bado/_concurrent.py`), which replaced
  the private generator pool; flipped `[asyncio-unordered]`. C4 stage 1 superseded the
  per-stream root: the map now runs in a task the execution's driver hosts. Its leaf
  shape (its own cancel scope, a done event, a held failure) is the one C4's fan-in
  pullers followed. Up to `limit + 1` finished batches waited on the consumer until C6,
  which streams one result per item in flight. Acceptance rows: a mapped `MISSING` is
  data, not end of stream, and once the host records a sibling's failure, the next read
  raises it, even partway through a call's batch; a close never does (user, 2026-12-09:
  read-ahead never changes which failures a consumer sees). An over-built first attempt
  (2026-12-06) was dropped.
- **C4, concurrent fan-in** (built 2026-12-08/09): puller tasks per fan-in input;
  `get_thread_demand` gains the fan-in width. Landed in two stages, each leaving the
  suite green (user, 2026-12-08). Stage 1, the execution driver (built 2026-12-08): an
  async resource that held a cancel scope or task group across its `yield` failed at the
  async unwind with `RuntimeError`, since the unwind's cleanup scope was entered after
  the resource's own scope and the exit stack left the scopes out of order. Now one
  driver task per `AsyncExecution` (`Driver`, `riko/execution/_driver.py`) enters and
  exits every async resource (`enter_async_context` and lifecycle plans) in its own
  task. It starts lazily, at the first async resource entry or hosted task, as a native
  root task run in the contextvars context the execution copied when it was built, so
  resources see that context. Its cleanup scope is entered before any resource scope and
  gets its `shutdown_timeout` deadline only at shutdown. Shutdown runs in order
  (`Driver._unwind`): the hosted leaf tasks are cancelled and joined, then the run,
  stream, and seed closes on the `work` stack (`AsyncExecution._push_work_callback`),
  then the `resources` stack unwinds with the caller's exact exception (or the work
  phase's failure when it raised one). `aclose()` signals the driver and waits for it,
  shielded and bounded by `shutdown_timeout`; on timeout the driver keeps unwinding in
  its own task. A driver that never started unwinds both stacks inline in the closing
  task. Lifecycle entries are serialized through the driver, and the driver records an
  entry's acquisition before it wakes the caller, so `aacquire` stays at-most-once even
  when the acquiring caller is cancelled after entry. A resource whose own scope ends
  the driver task stops it as if the execution had closed, and every later entry, hosted
  task, or stop raises that failure. Unordered maps run in a task the driver starts: the
  execution passes `self._driver.start_soon` to `async_flat_map_unordered`
  (`riko/bado/_concurrent.py`), which builds a `HostedStream`; the per-stream root tasks
  and the execution's hosted-stream list are gone. `async_flat_map` (source order) and
  `async_flat_map_unordered` (completion order) both return `ClosableAsyncStream`
  (`riko/types/_streams.py`). `WorkerLifecycle`
  (`riko/execution/_resource_acquisition.py`) enters a sync lifecycle on a worker
  thread. Flipped the async `task_group` and scoped resource rows:
  `TestAsyncResourceAcquisition::test_lifecycle_factory_opens_and_closes`'s
  `[async_scoped_gen_factory]` and `[async_grouped_gen_factory]`, the same class's
  `test_closing_early_passes_the_close_past_a_grouping_resource`'s
  `[asyncio-task_group-acquired]` and `[asyncio-task_group-entered]`
  (`tests/internal/test_resources.py`), and
  `TestWithResource::test_async_early_close_cancels_the_resource_task`'s
  `[asyncio-waits]` and `[asyncio-fails]` (`tests/public/test_pipeline_stream.py`).
  Stage 2, concurrent fan-in (built 2026-12-08/09): when `async_policy.limit` is more
  than 1 or `inf`, `AsyncExecution._register_fan_in` gives each input of a
  `sequential_inputs` node (`union`, `join`) a branch from
  `build_fan_in(sources, *, start_soon, limit)` (`riko/bado/_fan_in.py`), whose puller
  task the driver hosts. Branches open on first read, at most `limit` ahead of the
  consumer in port order, and a read always opens its own branch; each puller reads one
  item ahead; a branch whose source ends or fails admits the next, and closing a branch
  frees its place but opens nothing. A speculative branch's read failure raises only
  when that branch is read, never from its close.
  `ExecutionPlan.get_thread_demand(output, *, is_async=False, limit=1)` sums the `limit`
  busiest incoming edges of a `union` or `join` (`heapq.nlargest`). The run's tees then
  read upstream in hosted tasks (`AsyncTee(..., start_soon=)`, the execution's
  `_tee_start_soon`, reaching the `split` module's tee as
  `ExecutionExtras.tee_start_soon` under the private `takes_tee` marker), so a reader
  cancelled mid-read only stops waiting; a hosted tee's close cancels the in-flight read
  and waits for it. Flipped the three `TestAsyncPipelineFanInParallel` ids
  (`FANIN_PENDING` is gone) and the strict xfail
  `tests/internal/test_fan_in.py::TestFanIn::test_closing_a_branch_mid_read_leaves_a_sibling_split_branch_whole`,
  and wrote the cardinality-latch tripwire C5 owns
  (`tests/internal/test_plan_runs.py::TestAsyncPlanRun::test_strict_arun_fails_the_sibling_of_a_miscounted_split_branch`).
  Known gap: union and async `truncate` read eagerly, so a truncated union drains its
  inputs before closing them and no pipeline test reaches a mid-read close today; the
  fan-in and tee unit tests cover it. The ordered-map tripwire
  `TestAsyncFlatMap::test_an_ordered_flat_map_source_cancelled_from_within_raises` was
  not C4's: the ordered map still read its source in the consumer's task (user,
  2026-12-08). It passes since C6 runs the ordered flat map one task per item in a
  hosted task (user, 2026-12-15).
- **C5, close ownership:** the execution owns the skipped worker closes, the `AsyncTee`
  source close, and the deferred `Tee` close; the three unbounded shields go and the
  close-and-note sites fold into one sync and one async helper. Close ownership (built
  2026-12-12; the seam became explicit keywords 2026-12-14, see the closer-keyword
  ruling under Decided below): the seam is one context variable per colour (see the
  close-owner ruling under Decided below), `run_closer` (`riko/base/_iterutils.py`) and
  `start_async_closer` (`riko/bado/_aiterutils.py`). `Tee`, `aauto_close`, and an
  unhosted `AsyncTee` read their owner when built, so a sync `Tee`'s deferred close on
  another thread still has it. Each execution's `_redirecting_closers()` sets the
  variables around `run`/`arun`, `build_envelope_stream`/`abuild_envelope_stream`, and
  each `_RunStream` read, so both split tees are built inside it. The sync owner
  (`_record_cleanup_error`) runs a close at once in the thread that hands it over and
  records its failure; the async owner (`AsyncExecution._start_async_closer`, which
  wraps the close in `_arecord_cleanup_error` so it holds its own failure, as a driver
  task must) starts it through `Driver.start_closer`, which runs it in the driver's
  outer task group, queues it until an unstarted driver's group is up, and raises
  `PipelineStateError` once the driver has stopped. An owed close runs under the
  driver's one shared bounded shield (`Driver.run_shielded`, also behind the unwind
  steps and a run or stream's `aclose`): the unwind deadline while the driver stops,
  else `shutdown_timeout` from the call; a cut-off sets `cancelled_caught`. An async
  owner that raises takes nothing, so the close goes as if there were no owner, and a
  failure recorded after the execution has reported its cleanup errors is logged. Only
  the skipped worker closes are owed (user, 2026-12-12): a cancelled
  `aauto_close.aclose()` hands its owner only the `inline=False` sync closers a
  cancelled scope cannot start; async and inline closers still run in place, forcefully,
  and with no owner the worker closes are still skipped. The shield on
  `aauto_close.__anext__`'s failed or cancelled read is gone. A hosted `AsyncTee` has
  one reader task (`_serve_reads`), started by its first read and woken per read with no
  read-ahead, that reads and closes its source unshielded (a shield there breaks a
  source that holds its own cancel scope) and never hands the close to an owner; a close
  failure is held and raised from `aclose` unless a read failed, when it is noted on the
  read error, and a cancellation is never that primary. An unhosted tee's two shields
  are gone and its deferred close goes to the owner. A run or stream's `aclose` runs on
  the driver's shared budget through `Driver.run_shielded`, with no `fail_after` of its
  own, so `stream.aclose()` no longer raises `TimeoutError`; the execution reports the
  shutdown's one `TimeoutError` when it exits (user, 2026-12-12). Seven close-and-note
  sites now call `close_noting` (`auto_close.__next__`, `to_sync.__next__`,
  `_close_streams`) or `aclose_noting` (`aauto_close.__anext__`,
  `AsyncTee._aclose_source`, `maybe_aclosing.__aexit__`, `_aclose_streams`), and
  `aclose_noting` counts no cancellation as the primary; the sync tee's
  `Tee._close_source` closes the source directly and logs a close failure through
  `log_failures`. `CloseOnce` is deleted: `HostedStream` and the ordered window's source
  close through `aauto_close`, which keeps the close failure raised from `aclose`; a
  cancelled close is not retried, matching Python's async generators (user, 2026-12-12,
  reversing the 2026-12-09 ruling that kept the retry). Flipped both rows of
  `tests/internal/test_tee.py::TestAsyncTee::test_a_hosted_split_source_reads_and_closes_in_one_task`
  (`[one-task]` and `[deadline]`),
  `tests/internal/test_plan_closes.py::TestAsyncPlanClose::test_arun_bounds_a_split_source_close_by_the_shutdown_timeout`,
  and the `[worker]` row of
  `tests/internal/test_stream_helpers.py::TestAutoClose::test_a_cancelled_aclose_still_calls_every_later_close`,
  reshaped with an owner as `[worker-owned]` (the bare `[worker]` row now pins the
  skipped close). `TestTee` and `TestAsyncTee`'s logged deferred-close tests became one
  target-parametrized pair, since 2026-12-14
  `test_a_deferred_source_close_failure_reaches_on_failure` and
  `test_a_deferred_source_close_failure_reaches_the_reader`. The `[one]` row of
  `tests/public/test_pipeline_execution.py::TestAsyncPipelineFanInParallel::test_reads_of_one_split_source_share_its_context`
  still guards a source that resets a context variable on close. The all-branches
  cardinality latch landed 2026-12-13 (user: fail the splitter's input tee with the
  error, no separate state): a strict port's count mismatch calls `Tee.fail`/
  `AsyncTee.fail`, which discards every buffer and keeps the error for every later read
  (the first error wins; a read in flight finishes but delivers nothing; a hosted tee's
  task then closes the source, an inline tee's source closes with the run), so every
  sibling port and the splitter's own input raise it at their next read; flipped
  `tests/internal/test_plan_runs.py::TestAsyncPlanRun::test_strict_arun_fails_the_sibling_of_a_miscounted_split_branch`.
  The `[merge]` row of
  `TestAsyncMapStream::test_early_exit_does_not_cancel_the_source_cleanup` flipped
  2026-12-13: a merge worker closes its iterable itself only once it ends, and
  `_host_pool` closes each iterable a stopped or failed worker leaves open (`unclosed`)
  after the pool's task group exits and before the source. The `[map-ordered]` row moved
  to R7.ordered-window (user, 2026-12-13): its pool worker reads the next window ahead,
  so the stop cancels an async-generator source mid-read, and a merged generator has the
  same race. Known gap: a raw `pool.submit` (`gen_ordered_map`/`gen_unordered_map` in
  `riko/base/_iterutils.py` since C6) does not carry the owner context variable, so a
  tee built inside a per-item pool call keeps the logging fallback.
- **C6, R10 defects:** nested stored-workflow thread demand with reservation borrowing
  (a count alone deadlocks a parent that reserves 2 at a budget of 2), and mapped-node
  streaming in both colors (built 2026-12-13). Thread demand: `build_workflow_pipes`
  (`riko/runtime/_workflow_pipes.py`) sets a stored workflow's async pipe's
  `node_threads` to its own plan's async demand (0 for an empty workflow; a sync pipe
  has none, and `_copy_wrapper_meta` in `riko/execution/_adapt.py` carries it onto an
  adapted embed). `PreparedNode.get_nested_threads(is_async=)` reads it from the pipe
  the run calls and from the embed its host picks (`ResolvedModule.get_run_pipe`), so a
  stored workflow embedded in `loop` counts too, and nesting recurses.
  `ExecutionPlan.get_thread_demand` adds `nested × limit` for a mappable node, since it
  keeps up to `limit` items open and each runs the stored workflow (user, 2026-12-13).
  The multiplier applies only where the run maps items: a node that takes the default
  seed and is self-starting runs once from the placeholder, so an unseeded stored source
  counts one run. A `math.inf` item limit with nested demand raises
  `InvalidPipelineError` ("set a finite concurrency"). A sync-only splitter's edges into
  one fan-in now count exactly (U + k): a source's first edge costs its demand, and each
  further edge from a thread-holding splitter costs 1, since each branch is read on its
  own thread. Other diamonds still over-count. Budget: `_ThreadBudget.held`
  (`borrowed_tokens` per borrower 2026-12-14, `reserved_threads` since 2026-12-17)
  counts threads per holder, which is the task that starts an async run or a sync run's
  execution (user, 2026-12-13). `_Reservation` gained `holder`, `loop_budget`, and
  `lendable` (a budget of the reservation's own count); since 2026-12-17 it splits into
  `_TopLevelReservation` (holds its borrower) and `_NestedReservation` (lowers its
  parent limiter's total while it holds the threads). The `_enclosing` context variable
  (`riko/execution/_execution.py`) replaces `_on_node_thread`;
  `lending_threads(reservation)` (`_redirecting_closers` until 2026-12-14) sets it
  around a run's build and each `_RunStream` read. A run started inside another run on
  the same event loop inherits that run's holder and borrows from what its reservation
  has free (the reserved threads neither its own nodes nor earlier nested runs hold;
  user, 2026-12-15); it never waits there, never takes threads from the loop's budget,
  and keeps its own `CapacityLimiter`. A run on another event loop, such as a sync
  nested run on its own portal loop, counts only against that loop's budget (user,
  2026-12-13: the node-thread budget is per event loop, and borrowing is same-loop
  only). Two refusals remain: demand over the total, and the holder's holdings plus
  demand over the total; a nested run whose demand tops what its parent's reservation
  has free raises "runs inside another run". `_BaseExecution._reservations` and the
  read-from-a-node-thread refusal are gone. Flipped
  `tests/internal/test_thread_budget.py::TestThreadBudget::test_nested_stored_workflow_threads_enter_the_parent_demand`
  and
  `TestThreadBudget::test_async_run_beside_own_open_stream_of_another_execution_raises`;
  the old nested short-of-threads test is now the `nested-stored-workflow` row of
  `TestThreadBudget::test_async_chain_over_thread_budget_raises_before_reading`. Two
  tasks that each hold a stream and open a second run at a budget of 2 still wait on
  each other: strict xfail
  `TestThreadBudget::test_async_tasks_waiting_on_each_others_threads_raise`, owned by
  R7.pubsub (user, 2026-12-13). Streaming (user, 2026-12-13): a mapped node's per-item
  call opens a stream. Concurrency covers opening it and reading its first result, and
  the consumer pulls later results as it asks. Read-ahead is one result per item in
  flight, at most `limit` (async) or `workers` (sync) items, with no setting. Async:
  `_abuild_envelope_stream` maps a per-item `open_item` through `async_flat_map` (source
  order: a window of streams opened and their first results read, then each stream
  yielded in turn) or `async_flat_map_unordered` (a `HostedStream` whose pool drains
  each item's stream, so results interleave across items). A budget slot is held across
  one pull of one per-item stream, never while a result waits for the consumer, since a
  lifetime slot deadlocks two chained mapped nodes at limit 1. The adapted-worker
  builder, `_build_pulled_call`, returns a per-node `async def` (`call_pulled`) that
  opens the stream on the worker and reads it through `to_async`, not a partial inside a
  partial (basedpyright cannot partially apply `run_sync`'s ParamSpec args). Sync: a
  thread-pool worker runs `start_stream` (`riko/base/_iterutils.py`), which opens the
  item's stream and reads its first result there, and the consumer pulls the tail
  inline. Unordered sync output keeps each item's results contiguous, ordered by first
  result; true sync interleaving is R7.sync-fan-in. The process executor still collects
  each item's whole output on the worker (`run_pickled_item`, into which the
  tracked-item runner folded): a documented exception, bounded by one whole item per
  worker. Deleted: `_build_async_tracked_call`, `arun_tracked_item`, `run_tracked_item`,
  `build_tracked_call`, and `AsyncTrackedCall`. Flipped
  `TestSyncPolicy::test_sync_mapped_node_output_streams_before_the_item_completes` and
  the three rows of
  `TestAsyncPolicy::test_async_mapped_node_output_streams_before_the_item_completes`,
  both in `tests/internal/test_concurrency.py`. The ordered flat map runs one task per
  item, so a ready item is no longer held back by a sibling: the `[ordered]` row of
  `tests/internal/test_stream_helpers.py::TestAsyncFlatMap::test_yields_a_ready_item_while_a_sibling_never_answers`
  is a plain row (user, 2026-12-15). Pool reshape (the conversion trigger of
  2026-11-23): `_PoolLifetime`, `track()`, `_active`/`abandoned`, and the pool opener
  are gone. `SyncExecution._build_pool` builds the run's one `WorkerPool`
  (`riko/execution/_pools.py`) when the run builds its first pooled node, with no lock,
  and its workers start on the first submit (user, 2026-12-13). At shutdown the pool
  decides from its submitted futures alone: it waits only when every one finished
  without being cancelled or failing, else terminates. About 1 run in 100 that closes
  early after all its read-ahead finished therefore waits instead of terminating;
  nothing is running then, so the outcome is the same (user, 2026-12-13). The generic
  `flat_map(func, source, *, ordered=True, pool, window)`, with `gen_ordered_map`,
  `gen_unordered_map`, and `start_stream`, moved to `riko/base/_iterutils.py`, the sync
  counterpart of `async_flat_map`. A closed map cancels its unstarted read-ahead and
  closes a running one's result once it finishes, so a close never waits on a worker.

Sequencing: C2 after C1; C3b after C3a; C4 and C5 after C3b; C6's nested demand needs
only C1, and its async streaming needs C3b.

Facts the design rests on (verified 2026-12-04):

- AnyIO has no backend-neutral detached spawn: a task group is entered and exited in
  one task, and bare iteration enters the execution from `__anext__`, so a group in
  `AsyncExecution.__aenter__` reproduces the bare-break defect. Every fan-in tripwire
  iterates bare, so scoping the group to `Pipeline.open()` alone flips none of them.
- Trio is not installed or tested; every async test id is `[asyncio-…]`.
- `ExecutionPlan.index.upstream` is a set of node ids, so a demand sum must iterate
  `node.incoming` edges (two edges from one splitter count twice).
- `PreparedSplitter.validate_streams` already checks the stream count on every run, so
  `strict` must check something else.
- The split module builds its own tee from `riko.modules.split.settings`, which the
  override tripwire patches, so the override must reach the module call.
- Ordered `union` over a split's branches holds about N − B items in the later branch's
  lag buffer for a per-source read-ahead of B. Concurrent pulling overlaps first reads
  but never bounds that lag (the R7.union paragraph above says so since C4).

Decided:

- Hosting covers leaf work (branch pullers, pool workers, owed closes) and, from C4,
  the execution's resources; the consumer's task still pulls the plan, so laziness and
  order are unchanged. As built in C3b (user, 2026-12-07), each unordered map started
  its own root task on its first read. C4 stage 1 (2026-12-08) consolidated those
  per-stream roots into the one driver task per execution, which enters and exits the
  resources in its own task and hosts the leaf tasks beside them; stage 2 added the
  fan-in pullers and the hosted tee reads to those leaves.
- The root is a native task from `create_task` in `riko/bado/_backend.py`
  (an alias of `asyncio.create_task`); backend neutrality is not a goal
  (user). `trio.lowlevel.spawn_system_task` applies only if trio joins the test matrix.
  Async executions refuse non-asyncio backends at entry; the deferred Trio seam is
  [bado-anyio-alignment.md](bado-anyio-alignment.md) § Trio pipelines (deferred).
  A parked thread running `anyio.from_thread.run(host_main, token=token)` was rejected:
  it still makes a native task on asyncio, costs a thread per execution, and can hang
  if the loop dies. Since C4 stage 1 the one root per execution is the driver task,
  and the execution's `Driver` holds its strong reference; there is no task registry.
- An abandoned run is stopped by the existing `_aopen_run` async-generator finalizer
  plus loop teardown, with no new stop mechanism. Close cancels the stream's own scope
  and waits for its task, from any task, and may repeat; `aclose()` signals the
  execution driver and awaits its result (C4 stage 1). `aclose()` and leaving
  `Pipeline.open()` are where callers can wait for cleanup; an iterator kept after a
  bare `break` stays resumable.
- A pool failure is held on the stream, not sent in-band: once the host records it,
  the next read raises it, even partway through a batch; a close never does (user,
  2026-12-09: read-ahead never changes which failures a consumer sees). A body error
  stays primary, with the held failure noted.
- Hosted work stops first at unwind (mirrors the pools `SyncExecution._unwind`
  releases), so no call outlives a resource. Unwind order (user, 2026-12-08, revising
  the same day's work-stack-first order): the hosted leaf tasks are cancelled and
  joined first, then the `work` stack (run, stream, and seed closes) unwinds, then the
  `resources` stack (lifecycles, value closes, callbacks) unwinds with the caller's
  exact exception. Principle: no task is inside a stream while another task closes it;
  tasks are still joined before resources. Serial calls stop first too (user,
  2026-12-09): each read of the run's output (so any serial call running in the
  consumer's task), and each call that runs user code while the run is built (a
  splitter's cascade take, a sync node's worker trip, an awaitable seed; user,
  2026-12-10), runs in a cancel scope the driver registers (`Driver.guard()`); when a
  resource's own scope ends the driver, it cancels and joins those calls with the
  leaves, the pending call raises the resource failure, and the cancelled call
  delivers no item. The join
  is shielded and bounded by the shutdown deadline, and a cancelled read discards
  whatever the stream returns or raises late; on a clean close it raises the closing
  error (user, 2026-12-09), noting and logging a late error on it, since a failure
  beside a primary error is a note, not its cause (user, 2026-12-10). The scope
  wraps the outermost stream `arun` returns (`_GuardedStream`), never across a
  `yield`: the cancelled read waits for the driver's failure only after it has left
  every generator in the run, since a guard on the inner `_RunStream` waited inside
  `_aunwrap`'s generator while the work stack closed it ("asynchronous generator is
  already running"). This replaced C3b's per-stream hosted closes pushed by `_aunwind`.
- Idle close (user, 2026-12-08): an execution whose driver never started unwinds both
  stacks inline, through the same `Driver._unwind`, under a shielded `move_on_after`
  of `shutdown_timeout` (measured about 541 µs per close through a driver task against
  about 5 µs inline).
- Bounded caller wait (user, 2026-12-08): `aclose()` waits for the driver shielded and
  bounded by `shutdown_timeout`; on timeout it records the `TimeoutError` and returns
  while the driver keeps unwinding in its own task. `shutdown_timeout=inf` waits
  unbounded.
- Two flat maps, explicit host (user, 2026-12-08, superseding the same day's single
  `async_flat_map(ordered=)` with an ambient host): a required capability is a
  required parameter, and one name serves both orders only when their signatures
  match, as `async_map_stream(ordered=)` does.
  `async_flat_map(func, source, *, start_soon, limit, budget)` keeps source order;
  `async_flat_map_unordered(func, source, *, start_soon, limit, budget)` yields in
  completion order and builds a `HostedStream`.
  The precedent is multiprocessing's `Pool.imap`/`imap_unordered` and Rust's
  `buffered`/`buffer_unordered`. `StartSoon` (`riko/bado/_concurrent.py`) matches a
  task group's `start_soon`, so `riko.bado` never imports `riko.execution`. The
  execution's `settings.ordered` picks the map and passes `self._driver.start_soon` to
  the unordered one; stage 2's `build_fan_in(sources, *, start_soon, limit)` takes the
  same parameter, and `AsyncTee(..., start_soon=None)` takes it optionally, since a tee
  read without a host stays in the reader's task.
- Lifecycle entries (C4 stage 1): resources are entered one at a time by the driver,
  so concurrent entries are now serialized; the driver records an entry's acquisition
  before waking its caller, so acquisition stays at-most-once when the caller is
  cancelled after entry. Resources are entered and exited in the contextvars context
  captured when the `AsyncExecution` was constructed; hosted leaf tasks run in their
  caller's context.
- Sync `enter_context` (user, 2026-12-08): `AsyncExecution.enter_context` stays sync;
  its docstring (`_BaseExecution`, `riko/execution/_execution.py`) says a context
  manager that holds an async cancel scope or task group must be entered with
  `enter_async_context`, which enters and exits it in one task.
- Ceiling (stage 2, user, 2026-12-08): `concurrency=N` caps speculatively open branches
  per fan-in node, and the consumer's read always opens its own branch. A cap on
  in-flight pulls would peak at 3 of 3 in `test_more_branches_than_limit_stay_bounded`,
  and a hard open-branch cap deadlocks a zip of three at width 2. It stays separate
  from `_concurrency_budget`, since a branch holding a budget slot for its lifetime
  deadlocks nested maps. `concurrency` of `None` or 1 adds no pullers.
- Read-ahead (stage 2, user, 2026-12-08): one item per branch (an unbuffered
  memory-object stream, `max_buffer_size=0`), with no setting. This is the default, not
  a permanent limit (user, 2026-12-19): a bounded-prefetch spike is step 8 of
  [performance.md](performance.md) §6.
- Stopping a puller mid-read (stage 2, user, 2026-12-08): closing cancels it at once.
  Since 2026-12-09 (user) the source closes after the stopped scope ends, never inside
  it: a pool borrows its source and the task hosting the pool closes it once the
  pool's task group exits (`_start_pool`), and a fan-in branch closes its source after
  its own scope. That flipped `[map-unordered]` and `[pipeline-unordered]`. The
  tripwire `TestAsyncMapStream::test_early_exit_does_not_cancel_the_source_cleanup`
  was routed to C5 for `[merge]` (each merged iterable was opened and closed inside the
  pool; C5 gave it an owed close the host runs, flipped 2026-12-13) and
  `[map-ordered]` (the window reads inside the pool, so stopping it cancels an
  async-generator source mid-read, which ends the generator before its `finally` can
  finish), which moved to R7.ordered-window (user, 2026-12-13).
- Thread demand (stage 2, user, 2026-12-08): `get_thread_demand(output, *,
  is_async=False, limit=1)`; a `sequential_inputs` node sums the
  `min(limit, len(node.incoming))` largest per-edge upstream demands (`limit=1` is
  the earlier max); the async run passes its `async_policy.limit` (1 when unset), the
  sync run keeps 1. C6 counts a sync-only splitter's edges exactly (U + k), pinned by
  the `THREAD_DEMANDS` rows `splitter-branch-reads-hold-a-thread` and
  `splitter-shares-upstream-threads`; other diamonds still over-count.
- Pullers attach to every `sequential_inputs` node in the execution's wiring, `join`
  included, and modules are unchanged (stage 2, user, 2026-12-08). A held failure on a
  speculative branch raises only from that branch's `__anext__`, never from its close.
- Memory-object pairs (user, 2026-12-08): the hosted map and each fan-in branch create
  their memory-object stream pair at first read, so an unread stream holds nothing and
  warns nothing. Built for `_HostedFlatMap` in stage 1 and for `FanInBranch` in
  stage 2.
- `strict` (C2, user, 2026-12-05): branch item counts per read port of an explicit
  splitter must equal its input counts, plus overflow reported only after the upstream
  read (a strict `Tee`/`AsyncTee` decides fullness after the item arrives, so a branch
  exactly at the cap when the input ends drains normally). A count mismatch raises
  `PipelineError` on the offending port and fails the splitter's input tee with it, so
  every sibling port raises it too (built in C5, 2026-12-13); early close never checks.
  The all-branches failure was routed from C4 to C5 (user, 2026-12-08); C4 stage 2,
  where concurrent pullers make a sibling's failure observable, wrote its tripwire
  `tests/internal/test_plan_runs.py::TestAsyncPlanRun::test_strict_arun_fails_the_sibling_of_a_miscounted_split_branch`.
- Getting `branch_buffer` into the split module's tee (C2, user, 2026-12-05): one
  `ExecutionExtras.tee_limits: TeeLimits` keyword, delivered only to a splitter
  decorated with `takes_tee=True` (user, 2026-12-07: a run setting never widens
  the keywords every extension parser receives, since parsers forward `**kwargs`; the
  bool is `takes_` so `tee_limits` names only the record). C4 stage 2 renamed the
  unreleased `takes_tee_limits` to `takes_tee` ("this splitter builds its own tee from
  the run's tee settings"; user, 2026-12-08), which delivers both `tee_limits` and
  `tee_start_soon` (the hosted tee read); the opt-in is private to the built-in
  `split` (a private marker, never a public `splitter` option; only a marked splitter
  reserves the two port names; user, 2026-12-09); `Tee`/`AsyncTee` take
  `limits=` in place of `buffer=`, and a direct `split` call without it keeps
  `RIKO_BRANCH_BUFFER`. `ExecutionSettings.tee_limits` replaced
  `_BaseExecution._branch_buffer`.
- Ordered `async_map_stream` cross-task close (C2, user, 2026-12-05): `_host_windows`
  runs whole windows through `_host_pool` with one worker, flipping the `[map]` row
  at `limit=1`. The original `limit=2` shape stays as the strict-xfail row
  `[map-window]` (`raises=TimeoutError`: nothing is yielded until the whole window
  finishes), owned by R7.ordered-window. `gen_windows` stays the generator path for
  an ordered `async_flat_map`, now over a shared `_gen_batches` (until 2026-12-15, when
  the ordered flat map moved to one task per item; `gen_windows` now serves the direct
  async pipe call).
- Hosted `AsyncTee` read (user, 2026-12-08; built in C4 stage 2): stage 2's tee test
  failed every run (a puller cancelled while advancing a tee latched an error on a live
  sibling split branch), so the driver hosts the tee's reads. One hosted task per read:
  `AsyncTee(source, *, isolate=False, limits=..., start_soon=None)`; with a host, the
  advancing read runs in a task `start_soon` starts and readers await its published
  result, so a cancelled reader only stops waiting and the read still reaches every
  branch. Reads stay on demand (no read-ahead, pull counts unchanged); without a host
  the reader reads in its own task, as before. The execution passes the driver's
  `start_soon` to its two tees and to the `split` module's tee only when
  `async_policy.limit` is more than 1 or `inf`. Every hosted read of one tee runs in one
  `contextvars.Context` the tee copies once (user, 2026-12-09): the hosted task awaits a
  native task started in it, so a source that sets a context variable in one read sees
  it, and can reset its token, in the next. Rejected: a pump task per tee (reads ahead,
  and its sync twin deadlocks split → union) and shielding the in-flight read (a stuck
  upstream holds the close behind an unbounded shield). Superseded by C5 (user,
  2026-12-10; built 2026-12-12): a hosted tee has one on-demand reader task
  (`AsyncTee._serve_reads`), woken per read with no read-ahead (pull counts
  unchanged), that also closes the source, so the source sees one task across its
  reads and its close, as an unhosted single consumer does. It replaced the per-read
  tasks, the copied `_read_context`, and the separate idle-close task; the pump
  rejection stands, since the pump reads ahead.
- Completed hosted tee close (user, 2026-12-09): with a hosted read in flight,
  `AsyncTee.aclose` cancels that read's scope and waits, unshielded, for its done
  event; the read task closes the source on its way out. Since C5 that task is the
  tee's one reader: `aclose` stops it with a read in flight, wakes an idle one to close
  the source uncancelled, and closes in place when nothing was read. Without a host the
  close is still deferred to the reader, which hands it to the execution's closer target
  when there is one. Principle: adapters own what they read; the run is a safety net
  whose later close finds the source already closed.
- One hosted-task record (user, 2026-12-09): `HostedTask` (`riko/bado/_util.py`)
  holds a hosted task's cancel scope and done event, and its `stop()` cancels the
  scope and waits. `HostedStream`, `_PoolStream`, `FanInBranch`, `AsyncTee`'s
  reader task, and the driver's `_LeafHost` (which shields the stop) each hold one, so
  the stop-a-hosted-task shape exists once. A fan-in branch closes its source through
  `HostedStream` through `aauto_close`, which does not retry a cancelled close
  (user, 2026-12-12, reversing this ruling's retry); a close failure in the puller is
  held and raised from the branch's `aclose`. `Driver._unwind` unwinds one
  `AsyncExitStack` over `resources`, `work`, and the leaf stop, and also serves an
  unstarted driver's stop, so a failed unwind is latched for every later call either
  way.
  `HostedTask` is not the dropped stop-gap's `TaskHost`: it owns no task group,
  starts nothing, and holds no failure; each host still starts its own task. Keep it
  that way: a held failure is never a field on `HostedTask`, which would rebuild the
  rejected failure latch. A hosted task's body is named for its work (`_run`, `_pull`,
  `AsyncTee._serve_reads`).
- One hosted stream before C5 (user, 2026-12-09; built 2026-12-09 as `HostedStream`,
  `riko/bado/_concurrent.py`): `FanInBranch` and `_HostedFlatMap` fold onto one concrete
  stream class that owns the memory-object pair made at first read, the `HostedTask`,
  the held read and close failures, `__anext__`, and `aclose`; the hosted task's body is
  the shared `_host`, and each reader hands it only what its task sends (`send_each`,
  which the merge and map-stream drains share too, for a fan-in branch, which adds
  admission through the `_on_start`/`_on_end` hooks; `_send_pooled` for the pool since
  C6), each
  named for its work. The take-clear-raise of a held failure lives once inside it, with
  no separate helper. Two agreements land first: a read failure raises only from
  `__anext__`, never from `aclose` (the 12-08 fan-in rule now also holds for the hosted
  map, whose `CancelledCallError` drop at close goes with it), and an unread hosted
  map's `aclose` closes its own source (adapters own what they read; the execution's
  `aauto_close` stays the safety net). `HostedTask` stays bare (its five holders handle
  failure five ways) and `_PoolStream` stays out (scoped: its task group delivers its
  failures, and extending it was rejected). Order: the two agreements, then the fold,
  then C5, which keeps today's failure routing rather than the async close helper's
  and closes the source through `aauto_close`, deleting `CloseOnce` (user,
  2026-12-12).
- Ordered sliding-window map: a hosted ordered pool for the execution only; the windowed
  ordered map keeps its window shape (2026-11-27). The public
  `async_map_stream(ordered=True)` runs its windows through the pool host (C2,
  2026-12-05); the ordered `async_flat_map` runs one task per item (2026-12-15), and
  `gen_windows` remains the generator path for a direct async pipe call. It is its own
  slice, R7.ordered-window (`scheduled_after = ["M1"]`, user, 2026-12-08), which owns
  the `[map-window]` tripwire (the ordered-map cancelled-source tripwire passes since
  2026-12-15). It also leaves the ordered source one closer; C5 already deleted
  `CloseOnce` (`riko/bado/_concurrent.py`), so it owes no deletion (user, 2026-12-12).
- Closer seam (C5; user, 2026-12-12; built 2026-12-12; closer-keyword ruling below): one
  `ContextVar` per colour, `run_closer` in `riko/base/_iterutils.py` and
  `start_async_closer` in `riko/bado/_aiterutils.py`, which the execution sets in
  `_redirecting_closers()` and each wrapper reads when built, so it covers wrappers
  modules build themselves. Owed closes run in the host (the sync owner at once in the
  handing thread, the async owner in the driver), not in a list drained at exit.
  Rejected: an explicit `owe=` at about 20 sites, and a bounded shield on the process
  timeout, which ignores the per-execution timeout and fails the split-source tripwire.
  Reversed (user, 2026-12-14; built 2026-12-14): the recount is about 12 sites, all
  built by the execution or by `split` through `ExecutionExtras`, so `Tee`, `AsyncTee`,
  `to_async`, and the public `aauto_close` (keyword-only) take the target explicitly and
  both context variables go. A tee a third-party module builds logs its deferred close
  failure; a sync execution nested in an async one inherits no async target (the
  inherited one would start tasks in the outer driver's group from the portal-loop
  thread); closers still run at once in the host. Closer keywords (user, 2026-12-14):
  `aauto_close` and `to_async` take `start_soon` (the AnyIO/Trio name, and `AsyncTee`
  already takes one), which the async execution fills with `_start_closer`; the sync
  `Tee` takes `on_failure` (the `sys.unraisablehook`/`threading.excepthook` shape; a
  failure is a held-back exception), which both executions fill with `_record_failure`,
  and `split` gets it as `ExecutionExtras.tee_on_failure`. An execution `AsyncTee` stays
  unhosted at a concurrency of 1, and its late reader raises a close failure from its
  own read instead of handing the closer off: hosting every tee cost about 1.35x on a
  concurrency-1 fan-out (two loop turns per read for the task handoff, against one), and
  a concurrency-1 run reads from one task, so a host buys nothing there. The async
  seed's tee follows the same rule (user, 2026-12-19): hosted only above a concurrency
  of 1, so a seed that holds its own cancel scope and is closed early at a concurrency
  of 1 still raises the cancel-scope `RuntimeError`, pinned by the strict xfails
  `test_closing_a_run_early_closes_a_seed_that_holds_a_cancel_scope[asyncio-one]` and
  `[asyncio-one-scoped-reads]`. An async reader always has a live awaiter; a sync reader
  can be a worker thread whose result was abandoned, which is why the sync tee keeps the
  hook. Rejected: hosting every execution tee; a reader that reads one item ahead
  (breaks no-read-ahead); switching to a reader task mid-stream (breaks the source's one
  task). `_redirecting_closers` became `lending_threads(reservation)`, which only sets
  `_enclosing`. A hosted read that waits on its reader skips its leading yield
  (`checkpoint_if_cancelled`).

Open, for the sub-slice that needs each (planner's recommendation first):

- Sync fan-in: not in R7.fan-in; it is its own slice, R7.sync-fan-in (user,
  2026-12-13), which also decides the `Tee` lock. The changelog's fan-in bullet names
  async runs only.
- `Tee` lock: keep it until R7.sync-fan-in decides (see its lead-in).

Landed from this list: per-task thread holdings (C6, 2026-12-13). A run that would
exceed the budget minus its holder's holdings raises (flipped
`test_async_run_beside_own_open_stream_of_another_execution_raises`). The two-task
deadlock, which fail-fast cannot see, has its own strict xfail,
`TestThreadBudget::test_async_tasks_waiting_on_each_others_threads_raise`, owned by
R7.pubsub.

Risks: counting demand per edge still over-counts diamonds other than a sync-only
splitter's branches into one fan-in, which C6 counts exactly (U + k), and may newly
reject such plans near the budget. A mapped stored workflow costs `nested × limit`, so
a high concurrency can refuse at start a plan that a lower one runs.

A cancelled `aauto_close.aclose()` on an `inline=False` wrapper cannot start its
remaining worker-run sync closes, since a cancelled scope never starts a worker; async
and inline closes are still called (triage 2026-11-25), but in the cancelled scope: a
closer that releases in `finally` (or without awaiting) is closed, while one that awaits
before releasing is interrupted. That is the forceful-close contract; a caller that
needs a graceful close shields and bounds its own call. C5 hands only those skipped
worker closes to the wrapper's closer target (user, 2026-12-12): inside an execution the
driver runs them under its one shared shield, bounded by `shutdown_timeout`, with no
pending-list interim; with no owner they are still skipped. A closer whose await was
cancelled is never handed over, since an abandoned worker close finishes on its own
thread. C5 also removed the unbounded `CancelScope(shield=True)` around `self.aclose()`
on the failed or cancelled read path of `aauto_close.__anext__`, which now closes
through `aclose_noting` in the read's own scope (the execution owns the close). Both
behaviours are pinned by the `[worker-owned]` and `[worker]` rows of
`tests/internal/test_stream_helpers.py::TestAutoClose::test_a_cancelled_aclose_still_calls_every_later_close`.

`AsyncTee.aclose()` and `AsyncTee._aclose_source` used to shield the source close
without a bound, so under an execution unwind a slow source close outlasted
`shutdown_timeout` (external audit, triage 2026-11-27). C5 removed both shields. An
unhosted tee hands a deferred source close to its owner, which runs it in the driver
under the shared shutdown bound; a hosted tee's one reader task closes its source
unshielded in its own task, since a shield there breaks a source that holds its own
cancel scope. Flipped
`tests/internal/test_plan_closes.py::TestAsyncPlanClose::test_arun_bounds_a_split_source_close_by_the_shutdown_timeout`.

A Tee source close deferred to the reading thread (a `close()` requested during another
thread's read) has no caller of its own to raise to. Since 2026-12-14 the reading thread
passes its failure to the tee's `on_failure` hook: inside an execution it joins the
execution's cleanup errors, so `raise_failures` reports it under the one cleanup-error
rule; with no hook the failure is still logged
([fanout-topology.md §7](fanout-topology.md#7-split-is-streaming-fan-out)). An unhosted
`AsyncTee`'s reader raises the failure from its own read, and a hosted `AsyncTee` defers
nothing: its reader closes the source, holds a close failure, and raises it from
`aclose` (after a failed read it is noted on the read error instead; a cancellation is
never that primary). Pinned by
`tests/internal/test_tee.py::TestTee::test_a_deferred_source_close_failure_reaches_on_failure`
and `TestAsyncTee::test_a_deferred_source_close_failure_reaches_the_reader`. Seven
hand-written close-and-note sites now call one sync and one async helper over
`raise_failures`: `close_noting` from `to_sync.__next__` in `riko/execution/_adapt.py`,
`auto_close.__next__` in `riko/base/_iterutils.py`, and `_close_streams` in
`riko/execution/_sync_execution.py`, and `aclose_noting` from `aauto_close.__anext__`
and `maybe_aclosing.__aexit__` in `riko/bado/_aiterutils.py`, `AsyncTee._aclose_source`
in `riko/bado/_async_tee.py`, and `_aclose_streams` in
`riko/execution/_async_execution.py`. `aclose_noting` counts no cancellation as the
primary, since its scope discards the note. The sync tee's `Tee._close_source`
(`riko/base/_tee.py`) closes the source directly and logs a close failure through
`log_failures`; a helper with fewer than three callers is exempt from the
single-use-helper rule here (user, 2026-11-27).

**R7.pool-hosting: Task-hosted pool helpers.** The public pool helpers ride R7.fan-in:
`async_map_stream`/`async_merge` become async context managers that host their worker
task group in the `with` scope (user, 2026-11-27;
[execution-semantics.md Appendix A](execution-semantics.md#concurrent-map-and-merge-streams)).
The unordered async map path spawns tasks too: an `ordered=False` concurrent run maps
through `async_flat_map_unordered` (once `async_flat_map`), whose task group once stayed
open across each `yield` in the consumer's task, so a bare `break` out of `async for`
cancelled the caller (triage 2026-11-27). C3b hosted it in a root task of its own
(`_HostedFlatMap`), which flipped
`tests/public/test_pipeline_stream.py::TestAsyncPipelineStream::test_bare_break_leaves_the_callers_cancel_scope_intact[asyncio-unordered]`;
since C4 stage 1 it runs in a task the execution's driver starts. Tripwire:
`tests/internal/test_stream_helpers.py::TestAsyncMapStream::test_aclose_from_another_task_stops_the_stream`
(its `[merge]` row flipped with C3a and its `[map]` row with C2, 2026-12-05; the
`[map-window]` row remains, owned by the ordered sliding-window map). The cross-task
test closes inside the caller's `fail_after` scope, so the caller's scopes stay intact,
and checks that every worker call that entered also exited.

Shape (repository audit 2026-11-21): the port and run builders (`_build_splitter_ports`,
`_register_port`, `_build_node_ports`, and `build_envelope_stream`, which absorbed
`_build_run` on 2026-11-22, and their async twins) are hand-copied across
`SyncExecution`/`AsyncExecution` (about 230 same-logic lines per side;
`_register_port`'s parameter order had already drifted, realigned that day). When
R7.fan-in rewrites them, the mode-independent decisions — interface choice and
adaptation, active ports and reader counts, tee isolation and `max_lag`, the seed's root
envelopes, the endpoint pop — move into one plan walk on `_BaseExecution` beside
`_resolve_node_inputs`/`_select_embed`, and each class keeps only its own leaves
(`Tee`/`AsyncTee`, `_wrap`/`_awrap`, `auto_close`/`aauto_close`, the close and unwrap
helpers). That stays within the two-explicit-classes ruling below (2026-10-05): share
the walk, keep the leaves per mode; no strategy object. Helper for checking the
remaining twin pairs: `.claude/skills/drafts/twin_diff.sh`.

**R7.pubsub: Object-first publish/subscribe.** Object-first publish/subscribe, with the
event-sink failure rule (events §6) and subscriber offload (execution-semantics,
Subscriber scheduling). Publish and subscription lifecycle payloads ride the R4B
`EventSink` transport. Queue bounds follow the shipped bounds rule (user, 2026-11-17):
a bound is a `Limit` (whole number of at least 1, or `math.inf`), never `None` or `0`
for unbounded. The shipped generator-coroutine decorator and `receive`'s
`register_receiver` still take `maxlen=None` for an unbounded `deque`; the rewrite
renames it `buffer: Limit = inf` under the bound/count naming policy (user, 2026-12-05;
a queue capacity is a `buffer`), with a `docs/CHANGES.rst` rename line since it shipped
in v0.77.3. Tripwire: `TestReceiverQueue` in `tests/internal/test_modules.py`.

Commit subjects call it Slice D.

**R7.output-types: Per-module-type wrapper outputs.** The wrapper call types still
carry `WrapperOutput | SplitterWrapperOutput`: in `riko/types/_wrappers.py`,
`WrapperMeta.__call__` (which `ModuleWrapper` inherits) returns it, `PreparedCall`
parametrizes `NodeCall` with it, and `SyncModuleWrapper.__call__`/
`AsyncModuleWrapper.__call__` return per-color unions; `Module._call_direct`
(`riko/modules/_decorators.py`) and `_call_plain`/`prepare_call`
(`riko/definitions/_wrapping.py`) return or take the same union. The target is a return
type chosen by module type, a stream for single-output pipes and a cascade for
splitters, with no union.

**Docstring-rule ratchet (user, 2026-11-22).** Each R7 slice also retires part of the
pydocstyle `ignore` list in `pyproject.toml`; the stages and the slices they ride are
the `docstring-ratchet` lane in §5.

Deliver:

- `Publisher[T]`, `Subscription[T]`, `Channel[T]` runtime protocols;
- `Pipeline.subscribe(name, ..., func=...)` local declaration;
- `pipeline.publish(subscription_or_publisher, isolate=True)`;
- external `Subscription` accepted as a seed (`pipeline(subscription)`,
  `subscription | pipeline`);
- execution-owned local branches and cleanup, with every subscriber/branch/merge task
  created under one execution-owned task group, which R7 introduces (R4B removed its
  unused eager group because entering it in the consumer's task made a bare
  `async for … break` cancel the consumer). The group must not stay entered in the
  consumer's task across a `yield`: host it in a dedicated execution task behind a
  bounded channel or scope it to `Pipeline.open()`; the bare-break regression in
  `tests/public/test_pipeline_stream.py` guards this;
- prove failure-induced cancellation of execution-spawned tasks (moved here from R4B's
  external- resource proof along with the task group);
- concurrent pulling of fan-in branches under the `with_execution(concurrency=)`
  ceiling, with bounded per-source buffers (execution-semantics §8.2), restoring what
  `SyncCollection(parallel=True)` did for multi-source fetching. Built for async runs in
  R7.fan-in C4 (flipped `TestAsyncPipelineFanInParallel` in
  `tests/public/test_pipeline_execution.py`): each input of a `union`/`join`
  (`sequential_inputs`) node is read ahead one item by its own task, at most the
  concurrency ahead of the consumer; sync runs still pull branches one at a time. It
  changed the async node-thread budget: `ExecutionPlan.get_thread_demand` now sums the
  `limit` busiest incoming edges of a `union`/`join` instead of taking their max
  (`limit=1` keeps the max for sync runs and async runs without concurrency, pinned by
  `test_async_sequential_fan_in_needs_only_its_deepest_input`), while a sync-only node
  still scores one plus the max of its inputs because it reads them one at a time
  (`test_async_interleaved_fan_in_fits_its_thread_budget`). Since R7.fan-in C6 a
  sync-only splitter's branches into one fan-in count exactly (U + k), while other
  diamonds still over-count. The caller-level case has no node thread at all: one task
  holding an open stream of one `Pipeline` run while it opens another run, across
  separate executions, waited forever when the budget was short (2026-12-01 deep audit).
  C6 counts holdings per task, so that run now raises (flipped
  `tests/internal/test_thread_budget.py::TestThreadBudget::test_async_run_beside_own_open_stream_of_another_execution_raises`).
  Two tasks that each hold a stream and open a second run still deadlock at a budget of
  2; fail-fast cannot see that, so this slice owes a cross-task decision (strict xfail
  `TestThreadBudget::test_async_tasks_waiting_on_each_others_threads_raise`, user,
  2026-12-13);
- a one-call fluent fan-in, `Pipeline.union(*pipelines)` (fanout-topology §11), wiring
  each operand's default output into one `union` node's `in`, `in:1`, … — the native
  replacement for `SyncCollection(mod, srcs)`, which today needs a hand-wired `union`
  `Workflow` (assigned by triage 2026-10-26; tripwire
  `TestPipelineFanIn::test_union_merges_pipelines` in `tests/public/test_pipeline.py`).
  Shape decided 2026-11-14: an instance method `def union(self, *others)`, which shadows
  the module-name chaining `pipeline.union(...)` that `__getattr__` provides today (the
  tripwire `TestSplit::test_union_of_split_branches_reads_the_upstream_once` also waits
  on it);
- multiple same-name local subscriptions distinguished by object identity;
- multiple publishers complete a subscription only after all attached publishers finish,
  derived structurally from incoming `PublishEdge`s and owned sender endpoints (tripwire
  `TestPipelineSubscriptions::test_a_finished_publisher_leaves_the_subscription_open`);
- no PENDING/DONE/sender-id markers in the data stream (until then the
  `StatefulItem`/`StreamState` marker types the built-in `receive` yields stay off the
  supported type surface; 2026-10-30 surface triage);
- per-subscription order guarantees;
- buffer default `0`, overflow `block`, drop-oldest only on a buffered subscription
  (decided 2026-11-14, above);
- receive-time `func=` semantics in sync and async together: run at subscription
  delivery/materialization time, discard the return value, and preserve the original
  item; the migrated subscriber resolves `func`'s accepted keyword names once at
  subscription (the legacy `receive` module now does so once per receiver in
  `_get_func_kwargs`; it used to call `inspect.signature(func)` per received item,
  2026-11-09 triage), and binds the received item positionally (or positional-only) so a
  forwarded keyword named `item`/`func` cannot collide (the legacy
  `func(item, **fkwargs)` in `riko/modules/receive.py` raises "multiple values for
  argument 'item'" when `func_kwargs` holds `item`; triage 2026-11-19);
- an explicit disposition for bounded waiting: the tripwire
  `TestReceive::test_async_receive_without_a_publisher_stops_after_max_wait` in
  `tests/public/test_modules.py` exercises the legacy `receive` module this phase
  deletes, and the object-first subscription contract specifies no `max_wait` equivalent
  yet, so this phase either keeps bounded waiting on the new subscription API and
  migrates that regression test, or retires the legacy timeout and closes its issue
  as superseded; the tripwire does not simply vanish with the module (gameplan audit
  triage 2026-11-05). Decided 2026-11-14: retire it and close the issue as superseded
  (above). The strict xfail is satisfied by its own `fail_after(1)` backstop firing, not
  by a bounded wait, so the phase must replace it rather than flip it (test audit
  2026-11-24);
- Slice 1 (`R7.ports`), landed 2026-11-14:
  `split()` reads its upstream once, keeps only the branches something reads, and is
  bounded and never lossy: the splitter's input is teed once (`Tee`/`AsyncTee`, capped
  at `RIKO_BRANCH_BUFFER`), the run keeps a stream only for each output port with a
  reader and closes the rest at once (`SyncExecution._build_splitter_ports` and its
  async twin), a port with several readers is teed again into isolated copies
  (`_register_port`), and a branch that falls more than `RIKO_BRANCH_BUFFER` items
  behind fails the run rather than dropping items
  (`TestPlanRun` in `tests/internal/test_plan_runs.py`:
  `test_run_fans_out_every_item_to_each_consumer`,
  `test_run_reads_one_split_branch_without_buffering_its_sibling`,
  `test_run_fails_a_branch_lagging_past_the_branch_buffer`, whose `one-port` rows
  cover the lag of a port teed to several readers, and their `TestAsyncPlanRun`
  twins);
- Slice 1 (`R7.ports`), landed 2026-11-14:
  a splitter's `splits` count fixes its output ports (`PreparedSplitter.output_ports`:
  `out`, `out:1`, …), and a graph that reads `out:N` beyond that count fails when the
  plan is built (`ExecutionPlan._validate_port_wiring`, `riko/execution/_prepared.py`)
  rather than reaching an undefined branch (row `split-port-past-its-count` in
  `BUILD_REJECTIONS`, `TestExecutionPlan::test_build_rejects_an_invalid_graph` in
  `tests/internal/test_execution_plan.py`, triaged on 2026-11-05);
- Slice 1 (`R7.ports`), landed 2026-11-14:
  port-keyed execution steps replaced the R4B refusal of splitter nodes (the removed
  `require_single_output` pipe validator) and the removed default-output-port guard;
  splitter nodes now run as a `PreparedSplitter`. The async splitter wrapper accepts an
  async input stream (`TestSplitter::test_async_splitter_accepts_an_async_input_stream`
  in `tests/internal/test_modules.py`), and the splitter wrapper resolves an execution
  `context` into its parser's `inputs`/`test`/`resources` as processors and operators do
  rather than forwarding the raw `Context`
  (`TestSplitter::test_splitter_resolves_the_context_for_its_parser`);
- Slice 1 (`R7.ports`), landed 2026-11-14:
  the execution types the splitter/stream distinction by module type: port-keyed
  dispatch hands a cascade to the port router and a stream to every other node through
  separately typed interfaces (`PreparedNode.sync_interface` is a
  `SyncInterface[Iterator[object]]`, `PreparedSplitter.sync_interface` a
  `SyncInterface[Cascade]`, with async twins), and the single-output call sites no
  longer cast the wrapper output. The union-only `AsyncModuleWrapperOutput` alias is
  gone, and the async splitter's output is typed as async branches
  (`AsyncSplitterWrapperOutput` is `AsyncWrapperStream[AsyncStream, AsyncCascade]`), so
  `AsyncCascade` (`riko/types/_streams.py`) is that type. The wrapper protocols still
  return the union; retyping them is `R7.output-types` (audit triage 2026-10-05);
- branch/route port behavior from the R4A contract. In the execution layer a generic
  splitter's output is a `Cascade` of `Stream`s, one per output port, not tee branches,
  so the tee term stays with `Tee`/`AsyncTee`, the `split` module, `Pipeline.split`,
  and `RIKO_BRANCH_BUFFER`: the splitter helpers became `_gen_owned`/`_agen_owned` and
  `PreparedSplitter.validate_branches` became `validate_streams` (`riko/execution/`),
  while the adapters keep their `_adapt_interface`/`_aadapt_interface` names. The sync
  side no longer conflates three shapes: the adapted async-only splitter yields `_Owned`
  streams that close their async source on the portal instead of `(stream, closer)`
  pairs, and `_build_splitter_ports` dropped its `native` flag, so every stream closes
  with its port in both colors (triage 2026-11-19);
- Slice 1 (`R7.ports`), landed 2026-11-14:
  one input router: both executions share `_BaseExecution._resolve_node_inputs`
  (`riko/execution/_execution.py`, extracted 2026-10-13), keyed on the source port: it
  pops one stream per incoming edge from the `PortKey`-keyed steps table, then sends
  `in` to the primary source, `in:N` to the ordered `others` list, and named ports into
  the call kwargs. The executions differ only in the envelope streams they store in the
  steps table;
- Slice 1 (`R7.ports`), landed 2026-11-14:
  port-keyed dispatch rewrote the node-dispatch code in place across
  `riko/execution/_execution.py` (the shared base and input-binding/build-order cores),
  `_sync_execution.py` (`SyncExecution`), and `_async_execution.py` (`AsyncExecution`).
  It stays two explicit execution classes, never a generic executor/strategy hierarchy
  (audit triage 2026-10-05).
- no cleanup dependency on draining branch output;
- remove legacy `send` / `receive` Python modules when the object-first surface lands
  rather than retain low-level compatibility modules.

`func` is intentionally retained rather than renamed to `on_receive`: its
materialization timing is part of subscription semantics and differs from ordinary
downstream UDF evaluation timing.

Coverage triage (2026-10-15): `register_receiver` in `riko/modules/receive.py` still
takes keyword-only `on_receive`/`on_complete` parameters, leftovers from the dropped
`on_receive` API. No caller passes them (the `receive` pipe passes only `func`), so the
both-arguments `TypeError` guard and the `on_receive(item)` call never run. They are
left untested on purpose; delete them when this phase replaces the legacy
`send`/`receive` modules.

Feed-native send/receive/split implementation migration belongs in this phase rather
than being deferred to R10; only the useful mechanics survive behind the new API.

Naming (2026-10-10 naming triage): the async hub's `publish`/`complete`/`_get_or_create`
(`riko/runtime/_pubsub/_async.py`) are deleted with the hub lifecycle, so they were not
renamed. The R7 protocols should use one vocabulary for both colors (today the sync hub
says `send`/`notify_complete` where the async hub says `publish`/`complete`), give a
coroutine an `a` prefix only when it has a sync twin, avoid `get_` on a method that
creates channel state, and say *subscribe*/*attach*, never *bind*, for a sender's
receiver association (the sync hub's docstrings say "bound to" today).

Audit note (2026-10-10 structural audit): `riko/runtime/_pubsub/_types.py` holds two
aliases whose three importers are all `TYPE_CHECKING`-only and consumed from `modules`;
merge it into `riko/types/_streams.py` when this phase reshapes the hub types rather
than moving it twice. The sync hub's `coroutine` receiver decorator
(`riko/runtime/_pubsub/__init__.py`) has one consumer, `riko/modules/receive.py`
(2026-10-23 move audit); delete it with that module unless the new subscribe API reuses
it.

Typing note (2026-10-27 `Any`/`cast` audit): the router's `Any` constraint and
pipe-output casts are gone (port-keyed dispatch, 33c481e4a). The `Acquisitions` map
(`dict[Resource[Any], Acquisition[Any]]`) stays existential: `Resource` is invariant, so
`Resource[object]` rejects the typed call sites until `_aacquire_entry` returns a type a
generic `_acquire_entry_once[R]` can carry. Still open: the `Resource(value: Closable)`
overload leaves `T` unbound (a method-scoped `[C: Closable]` with
`cls: type[Resource[C]]` is inconsistent with the `__new__` implementation under
pyright), so `Resource(client)` with no cleanup types as `OneShotResource[Unknown]`.

Typing note (2026-10-30): the splitter exit retypes call outputs by module type, not by
color. `PreparedInterface` (`riko/execution/_prepared.py`) is one record for both
colors: its `pipe` is `AnyModuleWrapper`, its `native` flag is relative to the running
execution, and `NodeCall.__call__` returns the sync/async output union. So a
single-output call site still needs a color narrowing after this phase. Split the
interface into sync and async variants (a tagged union that `isinstance` narrows, each
with a color-typed call protocol) in the same rewrite of node dispatch. `_run_sync_node`
(`riko/execution/_async_execution.py`) then takes the sync variant by type rather than
by docstring.
Done 2026-11-14 (`R7.ports`): `SyncInterface[O]`/`AsyncInterface[O]` replaced
`PreparedInterface`, and `_run_sync_node` takes `SyncInterface[Iterator[object]]`.
Done 2026-11-20: the sync execution's twin of `_run_sync_node`, the async-interface
branch of `SyncExecution._build_whole_stream`, is extracted as `_run_async_node` with
the matching argument order (TODO triage 2026-11-16). `_build_item_stream`'s branch runs
per item, so it is not the twin.

Audit note (2026-10-31 sibling audit): a sync `receive` closed early stays registered on
its channel, so a later `receive` on that channel with `func=` gets items without `func`
applied. Done 2026-12-12 locally: a closed sync `receive` frees its name, and a second
live receiver under one name raises `DuplicateReceiverError` in both colors (test
`tests/public/test_modules.py::TestReceive::test_receive_closed_early_releases_its_channel`).

**R7.seed-handoff: The execution owns the seed before planning.** A pipeline run
takes its seed only once its execution starts, after the workflow is planned. When
planning fails, nothing owns the seed, so `run_pipeline`/`arun_pipeline` close it
through the shared seed closers before re-raising: a special case that exists only
because planning runs first. Hand the seed to the execution before planning instead, so
one owner closes it on every path, and retire the planning-failure close. The execution
now also closes a seed it has not opened yet when the run fails to start after planning;
that close retires with the hand-off too. Until then, a sync run that cannot be planned
still leaks a seed whose only close is async (see R7.async-seed-close).

**R7.async-seed-close: A sync run closes an unread async-only seed.** Entering
`Pipeline.open` starts the run, so its execution (and the portal that runs async closes)
exists before the first read, and every exit closes the seed once. A plain sync call
that is closed before its first read (`Pipeline()(seed).close()`) never starts an
execution, so a seed whose only close is async has no portal to close on and is left
open. The same holds for a sync run that cannot be planned. Close it through a portal
the stream starts for that one close, or start the run on the close itself, reusing the
existing close-once helpers. Tripwire:
`TestSeedClose::test_closing_an_unread_run_closes_its_async_only_seed`.

**R7.ordered-window: One hosted sliding window for both ordered maps.** The two
source-order concurrent maps, `async_map_stream(ordered=True)` and the ordered
`async_flat_map` behind a mapped node, keep source order with one shared sliding-window
scheduler hosted in a task the map owns, instead of fixed windows (`gen_windows` over
`_gen_batches` in `riko/bado/_map.py` behind `async_map_stream`, and `_send_in_windows`
in `riko/bado/_concurrent.py` behind `async_flat_map`). A reader task reads the source
one item at a time and starts each item's task as soon as it has read that item. A
sender hands on each result once every earlier one is ready, so neither a slow item nor
a slow source read holds back a ready result (user, 2026-12-19). The window bounds
outstanding items, read but not yet handed on, not just running tasks, so finished
results can't pile up behind a slow earlier item. Each map keeps its own interface and
semantics over the shared scheduler: `async_map_stream`'s `buffer` stays the extra
outstanding items beyond `limit` (`math.inf` still reads the whole source), and
`async_flat_map` still streams each item's results as they arrive. Flips the
`[map-window]` and flat-map `[ordered]` rows, and leaves the ordered source one closer.
C5 already deleted `CloseOnce` (user, 2026-12-12), so this slice owes no deletion.
Speculative source prefetch is out of scope; it stays the
[performance.md](performance.md) §6 step 8 spike.
Stop semantics (user, 2026-12-19, replacing the 2026-12-13 rule that no source read may
be in flight at a stop): a source suspended at a `yield` when the consumer stops is
closed without a cancel, so its cleanup runs uncut; a source read in flight is
cancelled, so the close stays bounded. A cleanup that awaits after a cancelled read must
shield itself with a bound (`move_on_after(..., shield=True)`), as AnyIO recommends.
Tripwires (strict xfail), all in `tests/internal/test_stream_helpers.py`:
`TestAsyncMapStream::test_aclose_from_another_task_stops_the_stream`'s `[map-window]`
row, `TestAsyncMapStream::test_early_exit_does_not_cancel_the_source_cleanup`'s
`[map-ordered]` row (its source is idle at the stop),
`TestAsyncMapStream::test_ordered_yields_ready_results_while_a_later_item_runs`, and
`TestAsyncFlatMap::test_yields_a_ready_item_while_the_next_source_read_waits`'s
`[ordered]` row.

**R7.sync-fan-in: Concurrent fan-in for sync runs.** A sync run pulls a `union` or
`join` node's inputs one at a time and keeps each mapped item's output contiguous under
`ordered=False`, where an async run reads its inputs concurrently and interleaves
results across items. This slice gives sync runs puller threads for both, and decides
whether `Tee` keeps its lock: removing it needs these pullers plus narrowing `Tee` to
`itertools.tee`'s "not thread-safe", and a pump thread with bounded queues deadlocks
split → union (moved from R7.fan-in, which left sync fan-in out; user, 2026-12-13).
Until it lands, the changelog's fan-in bullet names async runs only.

**R7.add: Execution-owned publish and subscribe.** Publish/subscribe/split use
execution-owned topology, buffering, task ownership, and lifetime.

**R7.migrate: Mechanics move behind the topology.** Useful send/receive/split mechanics
are Feed-native behind `PublishEdge`, `SubscribeNode`, and the object-first API; wrapper
call types distinguish splitters from single-output pipes by module type, and
single-output execution call sites carry no splitter union and no second narrowing cast.
The 2026-12-08 deep repo audit found the definitions-layer twin:
`Workflow._get_shared_ids` (`riko/definitions/_workflow_definition.py`) recognizes a
split by `node.name == "split"`, so a splitter registered under another name is not
shared by union. The definitions layer cannot resolve modules, so the fix is a role
carried on the node.

**R7.delete: Hub lifecycle and bookkeeping gone.** Legacy `send`/`receive` modules,
global/context-local hub lifecycle, and PENDING/DONE/sender-id stream bookkeeping are
absent.

### R8: Batch execution

Add batching without a parallel BatchPipe hierarchy.

Scope: single-`Pipeline` batch mode and representation negotiation.

**M2: the spike needs only real graphs.** R8 is decoupled from R6's position: declared
conversion costs and the tiebreak order need real graphs before they are fixed, not
durable state.

**M4: full batching follows the Monthly-reports release.** The recorded ordering
decision (§ 3) schedules a negotiation spike after M2 and the full phase after M4.

**R8.spike: Negotiation spike.** The spike runs representation negotiation to gather
the numbers the negotiation decision fixes.

**R8.batching: Full batching.** The batch mode, negotiation, and batch-aware
Feed-native representation optimization below.

**R8.negotiation: Conversion costs and tiebreak order.** Which declared conversion
costs and which stable tiebreak order does negotiation use? The candidate-intersection
and cost model is right in shape.

Deliver:

```python
Pipeline(batch=False)(items)
Pipeline(batch=True, batch_size=...)(items)
```

with capability/conversion-cost backend negotiation rather than a global library
ranking:

```text
candidates = upstream representations ∩ representations the node accepts

1. current representation
2. zero-copy/interchange-backed candidate
3. cheapest supported conversion
4. Python objects (universal fallback)
```

Equal-cost ties resolve through a documented stable order so identical graphs negotiate
identically across processes. Forced unavailable backend raises. `batch_size` is invalid
when `batch=False`. Batches are ordinary logical values, so `.map(func)` receives the
current batch in batch mode.

Batch-aware Feed-native representation optimization lands here; no separate R10 rewrite
is required.

**R8.add: Batch mode on Pipeline.** Batch mode runs on ordinary `Pipeline` with
deterministic capability/conversion-cost representation negotiation.

**R8.migrate: Batch modules share execution.** Batch-aware modules use the same Pipeline
execution path and negotiated Feed-native representations.

**R8.delete: No parallel batch runtime.** None if no parallel batch prototype exists; no
`BatchPipe`, public `BatchPolicy`, or global backend-preference runtime may coexist with
the single-Pipeline model.

### R9: Resumable loops

Extend the existing `loop` module rather than add a LoopNode or agent
execution engine.

Current/default semantics stay unchanged: for each parent, run the embedded
processor/stored workflow once and fold its zero-to-many results according to the
existing `count`/`emit`/`assign` behavior.

Iterative behavior is opt-in by the presence of iterative controls:

```text
loop(embed=...)
    -> current one-run-per-parent behavior

loop(embed=..., max_iterations=N)
    -> iterative fixed-count behavior

loop(embed=..., until=...)
    -> iterative conditional behavior

loop(embed=..., until=..., max_iterations=N)
    -> conditional behavior with a hard bound
```

There is no redundant `iterative=True` or mode enum.

Deliver iterative mode:

- each iteration's single embedded result becomes the next state;
- zero/multiple result → `LoopStateError` in iterative mode only;
- `until(state, iteration)` checked before first iteration;
- `max_iterations=None` default;
- explicit false-at-limit → `LoopIterationError`;
- checkpoint payload `LoopState[T](value, iteration)` through R6;
- explicit stable loop `id=` where cross-revision state identity is required;
- resume counts total iterations across executions;
- Pipeline DAG remains acyclic; feedback is internal loop execution semantics;
- self-embedding stays rejected: `WorkflowResolver.load` refuses a stored workflow that
  names itself, directly or through other stored workflows (user ruling 2026-10-29,
  unboundedness-audit triage). That includes data-driven recursion that would terminate
  (a filter emptying the stream before a self-`loop`); such work moves to
  `until`/`max_iterations`, which carry a hard bound. Do not add a runtime
  recursion-depth limit in its place. Test:
  `tests/internal/test_resolution.py::TestWorkflowResolver::test_require_rejects_a_stored_workflow_that_embeds_itself`;
- the canonical Workflow v2 structural fields for `until`/`max_iterations` (R4A did not
  build them).
- the structural type of `ModuleNode.embed`, settled together with what an embed may
  reference (registered module, processor, stored workflow, or embedded `Pipeline`):
  today the field is typed as the `Embed` TypedDict but stores a `FrozenDict`, so
  `node.embed["conf"] = ...` type-checks yet raises, and its converter list makes
  pyright reject a conf-less embed mapping that the runtime accepts. Give it an honest
  immutable type with typed fields and a single typed converter in the same change.
  The execution-side hook to reshape with it is `_BaseExecution._select_embed`
  (`riko/execution/_execution.py`), which picks the embed's `sync_pipe`/`async_pipe`
  slot for the host pipe's mode at run time and adapts the other through
  `select_embed` (`riko/execution/_adapt.py`); prepare-time embed slots on
  `PreparedNode` were rejected (2026-11-16 triage) because the adapters close over
  execution state and the shape changes when an embed may be a stored workflow or a
  `Pipeline`.

Agent packages compose Pipeline + loop + Publisher/Subscription + StateStore rather than
creating `AgentGraph`/`AgentNetwork` runtime primitives.

Naming (2026-10-10 naming triage): the "subpipe" family names the tag that lets `loop`
run a stored workflow's pipe without conf —
`SubPipe`/`SyncSubPipe`/`AsyncSubPipe`/`SubPipes`, `is_subpipe`, `SUBPIPE_TYPE`, plus
`bind_subpipe` (`riko/modules/_assignment.py`, which builds an embedder, not a resource
binding) and `loop_embed_sync`/`loop_embed_async` (no verb; they resolve the loop
stream). "Subpipe" sits next to the banned "sub-pipeline". Settle the names when the
embed shape is settled: keep the tag or delete it, then rename what survives (e.g.
`build_embedder`, `resolve_loop_stream`) in one pass. The tag is applied by the
`workflow` decorator (`riko/runtime/_workflow_pipes.py`; `@workflow(subtype="source")`
in the `examples/pyworkflows` and `tests/pyworkflows` modules), which returns a tagged
copy rather than altering the pipe in place. If the tag survives, it,
`build_workflow_pipes`, and the `dispatcher` instance need a supported surface:
`riko/ext/workflows.py` exists and exports the `workflow` decorator, but generated
modules still import `build_workflow_pipes` and `dispatcher` from private
`riko.runtime._workflow_pipes` and `riko.runtime._resolver` (2026-10-10 terminology
audit; tripwire
`tests/public/test_workflow.py::TestCompileWorkflow::test_generated_source_imports_no_private_module`).
If the tag survives as its own marker (see the type tag below), name the marker and its
guard after the decorator, but not a bare `.workflow` attribute: `pipeline.workflow` is
a `Workflow`. A tagged pipe's `.name` is still the function's `__name__`
(`pipe`/`async_pipe`), not the `pipe_<id>` the resolver knows, so the keep/delete
decision should also say what `.name` a stored workflow's pipe carries. If `SubPipes`
survives the rename, `build_workflow_pipes` (a free function that builds it) becomes its
`from_workflow`-style classmethod in the same pass (tidy, 2026-10-15).

Type tag (2026-10-11 "type" triage): the tag lives in the wrapper's `.type`
(`SUBPIPE_TYPE == "pipe"`), but `ModuleWrapper.type` is annotated `ModuleType`
(`operator`/`processor`/`splitter`), which `SyncSubPipe`/`AsyncSubPipe` inherit, so the
annotation excludes the value every `build_workflow_pipes` pipe carries; `is_subpipe`
only works through `getattr`. Target: `.type` keeps the real module type (a stored
workflow's pipe is a processor) and the tag moves to its own marker read by its own
guard, rather than a fourth `.type` value (`"workflow"` would repeat the problem).
Decide it with the tag's keep/delete decision above.

Moved (user, 2026-11-22): the subpipe tag's keep/delete decision, the `.type` marker,
the stored-workflow pipe's `.name`, and the supported import path for generated modules
are decided in R4E, before M2, so the extension protocol `riko-msp` targets is frozen
before it is announced. R9 keeps only the renames and the `_loop.py` consolidation that
follow from that decision.

Audit note (2026-10-10 structural audit): `riko/modules/_loop.py` carries twin
sync/async bodies (`loop_embed_sync`/`loop_embed_async`, `_fold_parent`/`_afold_parent`,
`_run_loop`/`_arun_loop`) and one copy has already drifted (`module_name` vs
`op_module_name`). The `count="first"` take no longer drifts (2026-11-23): async uses
`aislice(results, 1)` (`riko/bado/itertools.py`) and sync `_take_first` closes any
closable result through `maybe_closing`. Consolidate the pure logic into one
body behind an iterator adapter (as the execution split did for `_resolve_inputs`) when
this phase settles the embed shape, since the names change then anyway.

**R9.add: Resumable loop iteration.** The existing `loop` module supports
bounded/conditional resumable iteration through R6 state while preserving its default
one-run semantics.

**R9.migrate: Iteration uses ordinary contracts.** Iterative and resumed execution use
the ordinary Pipeline/loop/StateStore contracts.

**R9.delete: No parallel loop runtime.** None if no parallel loop prototype exists; no
`LoopNode`, feedback-graph runtime, `AgentGraph`/`AgentNetwork`, or redundant iterative
mode surface may coexist with this model.

### R10: Feed-native cleanup and parity proof

Finish and prove the Feed-native migration rather than begin it here.

Scope: the final Feed-native legacy-seam cleanup.

Migrations that naturally belong to earlier runtime capabilities move with their owning
phases; R10 finishes what remains.

Rescheduled (user, 2026-11-22): R10's defect tripwires no longer wait for the phase.

**R10.adjacent-colors: Adjacent same-color node streams.** An async-only node
downstream of another async-only node takes the upstream async stream under a sync
execution, and its sync twin under an async execution; the "under a sync execution"
bullet in the list below records it.

**R10.walk-defects: Nested thread demand and mapped-node streaming.** The
nested-thread-demand fix and mapped-node output streaming rode R7.fan-in, because they
edit its shared plan walk; both were built in its C6 sub-slice (2026-12-13).

**M2: parity fixes without waiting for the phase.** The parity batch follows the
announcement release instead of waiting for R10's shim deletions.

**R10.parity-batch: Parity bugfix batch.** The remaining defect tripwires form a parity
bugfix batch.

Its tripwires:

- `tests/internal/test_modules.py::TestSplitter::test_async_splitter_resolves_conf_per_item`;
- `tests/internal/test_modules.py::TestSyncPipeAsyncInput::test_sync_pipe_names_an_async_input`;
- `tests/internal/test_modules.py::TestAsyncProcessor::test_awaiting_the_call_twice_runs_the_parser_once`;
- `tests/internal/test_io.py::TestLoadRssLinks::test_sync_and_async_loaders_reject_inline_html_alike`;
- `tests/internal/test_io.py::TestLoadRssLinks::test_sync_and_async_loaders_reject_an_unsendable_user_agent`;
- `tests/internal/test_execution_plan.py::TestAsyncAdaptEmbed::test_arun_count_first_stays_lazy_for_a_sync_only_embed`.

The batch also carries the ruff policy-ignore audit (user, 2026-11-22): a keep/retire
decision per `pyproject.toml` `ignore` entry that is policy rather than a docs-standard
conflict (`T201`/`T203`, `E731`, `D301`, `S404`/`S602`/`S603`), with per-file
ignores where a tree legitimately needs one; `D203`/`D212` are pair-incompatible with
the selected rules and stay, and `D401`/`D105`/`D107` stay ignored for good.

**R10.fetch-errors: One fetch error family for both colors.** A source that cannot be
opened raises a riko error whose type does not depend on the color. Today each color
raises its backend's own error: a missing file is `URLError(reason=FileNotFoundError)`
in sync and a bare `FileNotFoundError` in async, and an error status is a `requests`
`HTTPError` in sync and an `httpx` `HTTPStatusError` in async (`Fetch` docstring;
`tests/internal/test_io.py` pins the status split). It holds across every fetch-family
pipe (`fetch`, `fetchdata`, `fetchpage`, `fetchtext`, `fetchsitefeed`, `fetchtable`,
`csv`, `xpathfetchpage`, `exchangerate`). The family (user, 2026-12-12) keeps today's
shared `OSError` base, so `except OSError` and `except FileNotFoundError` callers keep
working:

```text
RikoError
└── FetchError (also OSError)
    ├── SourceNotFoundError (also FileNotFoundError)
    └── FetchStatusError (.url, .status)
```

The backend error stays reachable as `__cause__`. The public tests that pin `OSError`
(`tests/public/test_fetch_modules.py`, the `fetch` rows of
`tests/public/test_failure_propagation.py`) tighten to the new types, and the sync
`URLError` and async status rows in `tests/internal/test_io.py` move to them. The family
lands before R10.cleanup merges each fetch pair into one body, so the merged body raises
it once; streaming-fetch in `feed-native-streaming.md` rewrites the async opener and
raises the same types when it lands after. Needs a CHANGES line (a new public error
type) and an `riko` surface entry in `riko/base/_api_surface.py`. Until it lands, the
2026-12-12 triage ruling stands: both colors raise their backend's error, and parity
means both raise.

**R10.parser-protocol: Extension parser-protocol freeze.** The `riko.ext`
parser-protocol change (one selected input view, named inputs in their own mapping) must
have its design and compatibility boundary frozen, since `riko-msp` targets it; only the
shim deletions land in R10 proper.

**R10.decorators-split: Split the module decorators.** `riko/modules/_decorators.py`
outgrew the `manage lint --module-lines` ceiling, which R4L.build's fixes raised to the
file's length (2179 lines), and the private `takes_tee` splitter marker raised again
(2193 lines, user, 2026-12-09). Split it by concern so the ceiling comes back down; the
marker moves with the `splitter` class. It is scheduled right after R4L.build so it runs
next rather than waiting for R10.cleanup.

**R10.cleanup: Shim deletions and the final parity proof.** R10 keeps the shim
deletions and the final parity proof; the bullets below stay as the design record for
the items scheduled earlier.

R10 therefore owns:

- remaining eligible source/composer/module migrations;
- final removal/minimization of the legacy whole-source materialization seam;
- sync/async laziness/order/memory/side-effect timing parity audit;
- cleanup of transitional/internal shims made obsolete by the final execution envelope,
  including the async-wrapper shapes the R3-adjacent operator fix left in place:
  `Awaitable[Stream]` async **processor** wrappers, legacy coroutine-completed iterable
  parsers, and obsolete async-wrapper aliases (async **operators** already return an
  `AsyncIterator` directly);
- proof that genuinely eager operators (`sort`, `reverse`, etc.) are the only
  intentional materialization points.
- the operator/splitter parser input contract: `setup()` hands a parser two lazy views
  (`tuples` and the item stream) over one shared iterator, and a parser that reads both
  interleaves or drops items. Select the one view a parser needs before invoking it and
  share the view-building between operator and splitter; this changes the `riko.ext`
  parser protocols, so it needs a compatibility boundary, frozen before M4 (repo-audit
  triage 2026-10-29, design note, no tripwire; freeze timing user, 2026-11-22). An async
  splitter input currently skips per-item dispatch (static conf only; strict-xfail
  tripwire
  `tests/internal/test_modules.py::TestSplitter::test_async_splitter_resolves_conf_per_item`,
  TODO triage 2026-11-16). Measured 2026-11-18 (repeated-work audit triage): the sync
  splitter `setup` (`riko/modules/_decorators.py:2137-2146`) dispatches every item even
  with a static conf, unlike the operator's `static_casted` path (`:1758`), which is 9.5
  of 30 µs per item for `split`; the shared view-building should carry the static path.
- a typed terminal mapping for the conf parsers: `PreparedModule.resolve_and_cast`
  takes `terminals: Mapping[str, object]` because `setup` forwards every call keyword
  (the named input streams plus `inputs`, `count`, and any other call keyword) and
  `resolve_conf`, `conf_is_dynamic`, `_resolve`, and `is_terminal_ref` accept
  `**terminals: object`. Separate the named input streams from the other keywords
  before they reach the caster, then narrow all five together to one terminal type of
  iterators (`PortMap` does not fit: it holds envelope streams). Triage 2026-12-10, no
  tripwire.
- a sync-only loop embed under an async host honors `count="first"` lazily instead of
  running the child to completion on its worker (strict-xfail tripwire
  `tests/internal/test_execution_plan.py::TestAsyncAdaptEmbed::test_arun_count_first_stays_lazy_for_a_sync_only_embed`;
  the worker-held stream must also enter the node-thread demand).
- a stored workflow's own sync-only nodes enter its parent plan's node-thread demand,
  and its nested run on the same event loop borrows from the parent's reservation
  instead of reserving again (built in R7.fan-in C6, 2026-12-13; flipped
  `tests/internal/test_thread_budget.py::TestThreadBudget::test_nested_stored_workflow_threads_enter_the_parent_demand`).
  A mapped stored workflow costs `nested × limit`, and a `math.inf` item limit with
  nested demand raises `InvalidPipelineError`. The `_on_node_thread` flag and the
  read-from-a-node-thread refusal it drove are gone; the `_enclosing` context variable
  in `riko/execution/_execution.py` carries the parent's reservation into the nested
  run, and `_run_on_node_thread` only runs the step. The old budget-1 nested test became
  the `nested-stored-workflow` row of
  `TestThreadBudget::test_async_chain_over_thread_budget_raises_before_reading`, since
  `arun` now raises the up-front demand error (the 2026-11-12 test audit's warning). It
  stays in `riko/execution/`: `async_runner` in `riko/bado/_util.py` is a generic
  dispatcher and never grows a node-aware option such as a node-thread flag, because
  `bado` sits below `execution` in the layer DAG and the execution owns worker
  adaptation (2026-11-21 triage). The caller-level case, a task's nested run across
  separate executions with no node thread involved, landed with it (holdings per task);
  the two-task deadlock is R7.pubsub's.
- under a sync execution, an async-only node downstream of another async-only node read
  a portal-backed sync view of its input on the portal loop and failed (`portal.call`
  from the loop's own thread raises `RuntimeError`); it now takes the upstream async
  stream without the sync round trip (`_AsyncNodeOutput` in
  `riko/execution/_sync_execution.py`), which also stops the failed close leaving the
  upstream async generator unfinalized ("coroutine method 'aclose' ... was never
  awaited"). The strict-xfail tripwire flipped into the regression test
  `tests/internal/test_plan_runs.py::TestPlanRun::test_run_passes_an_async_only_stream_to_an_adjacent_async_only_node`
  (2026-11-20 triage). Its async twin landed with it: under an async execution, a
  sync-only node downstream of another sync-only node reads the upstream sync stream on
  its worker thread (`_SyncNodeOutput` in `riko/execution/_async_execution.py`) instead
  of a portal round trip per item, pinned by
  `tests/internal/test_plan_runs.py::TestAsyncPlanRun::test_arun_passes_a_sync_only_stream_to_an_adjacent_sync_only_node`
  in the same file. Under a sync run, an async-only node's or splitter's sync inputs are
  now pulled on node threads under the shared `RIKO_NODE_THREADS` budget (`_to_async`,
  `riko/execution/_sync_execution.py`; reservation in `build_envelope_stream`), and
  adjacent same-color holders still count one thread each (over-count deferred; R10 may
  refine it via a primary-edge lookup).
- a sync run under `with_execution(concurrency>1)`, and an async run under any item
  limit (an explicit `concurrency`, `1` included, or an explicit `thread`/`inline`
  executor), stream a mapped node's per-item output instead of collecting it first, so
  an endless per-item source such as `forever` yields its first item there as it does at
  sync `concurrency=1` and under the default async settings (built in R7.fan-in C6,
  2026-12-13; flipped
  `tests/internal/test_concurrency.py::TestSyncPolicy::test_sync_mapped_node_output_streams_before_the_item_completes`
  and the three rows of
  `tests/internal/test_concurrency.py::TestAsyncPolicy::test_async_mapped_node_output_streams_before_the_item_completes`,
  the user ruling of the 2026-11-03 repo-audit triage; the async twin was found by the
  2026-11-14 external audit). Under `ordered=True` item 2's output waits for item 1's to
  end; one result per in-flight item is read ahead, with no setting. The process
  executor still collects each item (user, 2026-12-13). The conversion trigger (user,
  2026-11-23) fired with it: `_PoolLifetime` became `WorkerPool`
  (`riko/execution/_pools.py`), a `concurrent.futures.Executor` that chooses wait or
  terminate from its submitted futures, replacing `track()`, `_active`/`abandoned`, and
  the opener; the generic `flat_map(func, source, *, ordered=True, pool, window)` moved
  to `riko/base/_iterutils.py`, the sync counterpart of `async_flat_map` in
  `riko/bado/_concurrent.py`. The C6 bullet under R7.fan-in has the detail.

Naming (2026-10-10 naming triage): `_materialize_terminal`/`_materialize_terminals`
(`riko/modules/_decorators.py`) drain async terminal sub-sources for the sync conf
parser; they are async-wrapper shims this phase deletes, so they keep their off-table
`materialize` name until then.

Audit note (2026-10-10 structural audit): pipe parser twins with identical bodies are
shim shapes this phase deletes: the `regex.py` sync/async parsers (the sync one alone
wraps `str(rules[0]["field"])`, a drift), the six-line table-reader block repeated
across `csv.py`/`fetchtable.py`, the sync/async pairs in `fetchtext`,
`feedautodiscovery`, `timeout`, `aggregate`, `udf`, and `fetchsitefeed` (R5C deletes
`riko/modules/write.py`), and
`rss/discovery.py`'s `load_rss_links`/`aload_rss_links`. Collapse each pair to one body
as it moves to the Feed-native path. The collapsed table-reader body also owns the one
narrowing from a meza row to `Item`: the local `typings/meza/` stubs type rows as
`dict[str, str | None]` (`read_csv`) or `object` (`read`), which the invariant `Item`
dict union rejects, so `csv.py` and `fetchtable.py` each carry two `cast("Stream", ...)`
today (2026-10-27 typed-boundary triage). The collapsed body also passes meza only its
reader options instead of the whole objconf splat (`{**objconf, **renamed}` today):
meza's `unicsv.reader` happens to filter unknown keys (`url`, `encoding`, `user_agent`)
to its dialect set, so the splat works by accident (2026-11-05 branch audit triage).

Audit note (2026-11-02 triage): the `rss/discovery.py` pair also diverges on input. The
sync `load_rss_links` catches `ValueError` from `Fetch` and parses the string as inline
HTML, but that fallback is accidental: `normalize_url` prefixes `file://` to every
schemeless string, so only a string that happens to contain `://` reaches `urlopen`'s
`ValueError`; `aload_rss_links` has no fallback and raises `FileNotFoundError`. Ruling:
neither loader accepts inline HTML (the module docs say "local or remote"); the
collapsed body drops the `except ValueError` branch. Tripwire (strict xfail):
`tests/internal/test_io.py::TestLoadRssLinks::test_sync_and_async_loaders_reject_inline_html_alike`.
The same branch swallows the `ValueError` an unsendable `user_agent` raises, so both
loaders yield no links instead of raising (2026-11-05 branch audit triage); dropping the
branch fixes it, tripwire:
`tests/internal/test_io.py::TestLoadRssLinks::test_sync_and_async_loaders_reject_an_unsendable_user_agent`.
The same arm also swallows a malformed URL (`requests.InvalidURL` for `"https://"`, or
`ValueError("Invalid IPv6 URL")` for `"http://[bad"`), so sync `fetchsitefeed` and
`feedautodiscovery` yield no links while async raises (2026-12-03 scoped behavior audit
triage); dropping the branch fixes it too, and the existing tripwires cover the arm, so
it gets no new one. Same note, spooling: `seekable()`/`buffer()` (eager spool, text or
bytes, a real `seek(0)` for meza's headerless csv in `csv.py`/`fetchtable.py`) and
`ReplayReader` (lazy spool, bytes only, `replay()`; streamed JSON in
`parsing/documents.py`), both in `riko/io/_sync.py`, overlap. Combining them waits for
this phase's async-fetch streaming (2026-11-01 triage, deferred), since an async replay
would need AnyIO's spool; fold them into one lazy replay helper then, together with the
table-reader collapse above (design note, no tripwire). The fold also renames
`seekable`, `opener`, and `buffer` in `riko/io/_sync.py`, since each borrows a precedent
word for another concept: `io.IOBase.seekable()` is a predicate,
`urllib.request.build_opener` builds an opener object, and `buffer` is the house name
for the read-ahead bound.

Audit note (2026-10-29 repo audit): `_AsyncWrapperStream`
(`riko/modules/_decorators.py`) runs the parser again when one result is awaited twice
or awaited and then iterated, and its `aclose()` cannot reach a stream obtained by
awaiting. This phase deletes the awaitable processor-wrapper shape rather than memoizing
it. Tripwire:
`tests/internal/test_modules.py::TestAsyncProcessor::test_awaiting_the_call_twice_runs_the_parser_once`.

Audit note (2026-10-23 file-split audit): `riko/modules/_decorators.py` (~2050 lines)
has three clean seams — the `Module` base with its option sets and terminal
materialization, the `_Prepared*` call records, and the
`processor`/`operator`/`splitter` classes, which never reference each other. Split it
along those seams once this phase's shim deletions shrink the base, not before:
extracting the base now would move the `_materialize_terminal*` shims this phase
deletes. Repoint every internal importer of `processor`/`operator`/`splitter` in the
same change; `riko.ext` stays the facade authors import.

Audit note (2026-10-31 sibling audit): named input streams reach a node's call as flat
keyword arguments beside the call options and execution extras, so
`ExecutionPlan.validate` keeps a reserved port-name list (`_RESERVED_INPUTS` in
`riko/execution/_prepared.py`), and `count` is reserved on processors only because
operators take it as a port (`in:count` on `truncate`/`tail`). The names a node's pipe
fills by position are reserved too (`ResolvedModule._positional_names`, sized by
`PARSER_POSITIONALS` in `riko/types/_wrappers.py`; rows `plain-pipe-first-parameter`,
`async-pipe-first-parameter`, `splitter-parser-first-parameter`, and
`operator-parser-positional-parameter` in
`tests/internal/test_plan_runs.py::TestPlanRun::test_run_rejects`). Deliver named inputs
in their own mapping as part of the parser input contract above; that retires the
reserved list and the processor-only `count` rule. It changes the `riko.ext` parser
protocol (what `**kwargs` holds), so it shares that contract's compatibility boundary,
whose design freezes before M4 (user, 2026-11-22); only the shim deletions wait for R10.
The two item calls that are not `RunsItems` records (`prepare_call`'s `_call_plain`
partial in `riko/definitions/_wrapping.py` and the `_gen_item_result` partial in
`riko/execution/_prepared.py`) still bind `context=`/`**extra` by keyword at
`riko/execution/_concurrency.py` `build_item_call` and
`AsyncExecution._build_native_call`; giving them the positional `RunsItems.run_item`
shape rides this delivery (triage 2026-11-17).

Audit note (2026-10-31 sibling audit): a sync pipe given async input (an async-only
embed for sync `loop`, an async generator as `union` others or `join` other) fails with
a bare "object is not iterable" `TypeError` instead of an error naming the async input;
the parity work owns the boundary error (tripwire
`tests/internal/test_modules.py::TestSyncPipeAsyncInput::test_sync_pipe_names_an_async_input`).

Audit note (2026-10-31 sibling audit): an empty document has no one policy across
parsers. Empty JSON logs an error and yields nothing, empty XML raises `XMLSyntaxError`,
and an empty feed raises fastfeedparser's `ValueError: Empty content`. Settle it while
the parsers move to the Feed-native path; the proposed rule is an empty stream plus a
warning (the data contract survives an empty input), with any change recorded in
CHANGES. No tripwire (policy, not a defect). The feed parsers also diverge on a
malformed feed (2026-11-03 triage): feedparser returns `bozo=1` with a `bozo_exception`,
while fastfeedparser raises `ValueError` and never sets `bozo`, so `parse_rss`'s bozo
warning branch (`riko/rss/feeds.py`) runs only under feedparser. Settle malformed input
under the same rule.
The two parsers also give different entry keys (2026-12-01 diagnosis): feedparser adds
`summary_detail`, `title_detail`, and `guidislink`, fastfeedparser `content` and
`enclosures`, so installing the `perf` extra changes a `fetch` item's fields. Decide
whether the Feed-native path normalizes them to one key set; no tripwire (policy).

**R10.add: Feed-native path proven.** No new public runtime abstraction;
parity/laziness/memory proofs cover the final Feed-native execution path.

**R10.migrate: Remaining sources migrate.** All remaining eligible sources, composers,
and modules use that path.

**R10.delete: Materialization seam gone.** The legacy whole-source materialization seam
and obsolete async-wrapper/shim shapes are gone; only intentionally eager operators
still materialize.

### R11: Resource seams and lifecycle

Build the resource seams R3 left unbuilt and finish the resource lifecycle that
adapters and providers rely on.

Scope: credential references, the execution-bound resource view, and lazy, ordered,
thread-safe resource acquisition. The adapters, providers, CLI, orchestration, and MCP
integrations that build on these seams belong to their own plans
([connectors.md](connectors.md), [provider-integrations.md](provider-integrations.md),
[cli.md](cli.md), [orchestration.md](orchestration.md), [mcp.md](mcp.md)), and the
releases that ship them wait on those slices directly.

**M2: resource seams may land right after M2.** The resource-seam slice is the first
R11 work: the read-only connector slices M3 needs build on it.

**R11.resource-seams: Credential and resource-view seams.** The core slice builds the
two resource seams R3 left unbuilt (user, 2026-11-22).

Its two seams:

- honor `Resource.credential` (`riko/definitions/_resource_definition.py` documents it
  as not yet honored): a run resolves the credential reference and passes it to the
  resource's factory; flips the strict xfail
  `tests/internal/test_resources.py::TestResourceAcquisition::test_sync_acquire_passes_a_credential_reference_to_its_factory`;
- export `ResourceView` on `riko.ext` so `riko-msp` factories can annotate
  `resources`. It lives in `riko/execution/_resource_view.py` today; factory definitions
  sit in `definitions`, which cannot import `execution`, so it moves to a layer
  `definitions` can reach as it is exported, fixing the supported import path once.

It also renames the public surfaces where "resources" means something other than a
definition (user, 2026-12-04), so the supported spelling is fixed once with the
`ResourceView` export. Only `Context.resources` (the definitions a Context provides)
keeps the name. The renames:

- a node's alias → Context-name map (the binding): `ModuleNode.resources`,
  `CallableNode`'s and `Pipeline.map`'s `resources=`, and `PreparedNode.resources`
  become `bindings`;
- a workflow's declared Context names: `Workflow.resources` becomes
  `resource_names`. It and the node field are workflow-document keys, so they migrate
  with a document version bump;
- the values acquired for one node: the `resources=` keyword a pipe and a factory
  declared `(ctx, resources)` receive (`ExecutionExtras.resources`, the callable-node
  call helpers in `riko/execution/_prepared.py`) takes a name chosen with the export.
  The execution already calls them acquired values internally
  (`_BaseExecution._build_extras(..., acquired, ...)`).

**R11.lifecycle: Lazy, ordered, thread-safe resource acquisition.** The acquisition
rules the resource seams leave open:

- a sync lifecycle resource under async execution is entered and exited on the same
  thread, so thread-affine clients (e.g. `sqlite3` connections) work (strict-xfail
  tripwire
  `tests/internal/test_resources.py::TestAsyncResourceAcquisition::test_async_sync_lifecycle_resource_exits_on_its_entry_thread`);
- the same thread rule keeps a sync-closable seed's `close()` on the event loop, so
  `shutdown_timeout` bounds a blocking seed close only once the entry-thread exit lands
  (tripwire
  `tests/internal/test_seed_closes.py::TestAsyncSeedClose::test_arun_bounds_a_blocking_sync_seed_close`);
- lazy resources acquire on first use rather than at run start, and declared
  resource-to-resource dependencies acquire dependency-first and clean up
  dependent-first (moved from R4B; tripwire
  `tests/internal/test_plan_runs.py::TestPlanRun::test_run_defers_an_unused_lazy_resource`);
- sync first use from several threads is single-flight too: today two threads that
  acquire one resource at once each run its factory (strict-xfail tripwire
  `tests/internal/test_resources.py::TestResourceAcquisition::test_sync_acquire_is_single_flight_across_threads`).

**R11.add: Credential and lifecycle seams.** A run honors `Resource.credential`,
`ResourceView` is exported on `riko.ext` from a layer `definitions` can reach, and lazy
resources acquire on first use, dependency-first, once per execution, on their entry
thread.

**R11.migrate: Factories and callers use the new names.** Factories declared
`(ctx, resources)` receive a `ResourceView`, and the public surfaces where "resources"
meant a binding, a set of declared names, or acquired values use their new names.

**R11.delete: No eager or duplicate acquisition.** Run-start acquisition of an unused
lazy resource, a second factory run for one resource, and the old `resources` spellings
are gone.

## 4a. Contracts that are not frozen yet

Two areas remain deliberately provisional:

- **automatic semantic fingerprinting (R2B).** The best-effort helper may grow or
  shrink. Nothing durable may depend on its completeness; `version=` is the stable
  surface;
- **batch representation negotiation (R8).** The candidate-intersection and cost model
  is right in shape, but declared conversion costs and the tiebreak order need real
  graphs before they are fixed; R8's negotiation spike gathers those graphs.

The decisions that work waits on, open ones first, each detailed in its phase's section:

<!-- planning-decisions: Generated by `manage codegen --planning`. Do not edit manually. -->
| Decision | Phase | Status | Settled |
| --- | --- | --- | --- |
| [R4E.conf-reader · Contract reader](#r4e-module-configuration-contracts) | [R4E · Module configuration contracts](#r4e-module-configuration-contracts) | Open |  |
| [R4E.conf-immutability · Prepared-conf immutability](#r4e-module-configuration-contracts) | [R4E · Module configuration contracts](#r4e-module-configuration-contracts) | Open |  |
| [R4E.legacy-keys · Unread legacy conf keys](#r4e-module-configuration-contracts) | [R4E · Module configuration contracts](#r4e-module-configuration-contracts) | Open |  |
| [R4E.config-docstrings · Config type docstrings](#r4e-module-configuration-contracts) | [R4E · Module configuration contracts](#r4e-module-configuration-contracts) | Open |  |
| [R4E.conf-validator · Conf validator and builder](#r4e-module-configuration-contracts) | [R4E · Module configuration contracts](#r4e-module-configuration-contracts) | Open |  |
| [R8.negotiation · Conversion costs and tiebreak order](#r8-batch-execution) | [R8 · Batch execution](#r8-batch-execution) | Open |  |
| [R7.task-group · Execution-scoped task group](#r7-publish-subscribe-and-split) | [R7 · Publish, subscribe, and split](#r7-publish-subscribe-and-split) | Settled | 2026-11-14 |
| [R7.union-shape · Union as an instance method](#r7-publish-subscribe-and-split) | [R7 · Publish, subscribe, and split](#r7-publish-subscribe-and-split) | Settled | 2026-11-14 |
| [R7.subscription-completion · Structural subscription completion](#r7-publish-subscribe-and-split) | [R7 · Publish, subscribe, and split](#r7-publish-subscribe-and-split) | Settled | 2026-11-14 |
| [R7.drop-policy · Drop only on bounded subscriptions](#r7-publish-subscribe-and-split) | [R7 · Publish, subscribe, and split](#r7-publish-subscribe-and-split) | Settled | 2026-11-14 |
| [R7.branch-buffer · Lossless branch lag buffer](#r7-publish-subscribe-and-split) | [R7 · Publish, subscribe, and split](#r7-publish-subscribe-and-split) | Settled | 2026-11-14 |
| [R7.slice-plan · Topical slices](#r7-publish-subscribe-and-split) | [R7 · Publish, subscribe, and split](#r7-publish-subscribe-and-split) | Settled | 2026-11-16 |
| [R7.definition-split · Managed-execution settings split by layer](#r7-publish-subscribe-and-split) | [R7 · Publish, subscribe, and split](#r7-publish-subscribe-and-split) | Settled | 2026-11-22 |
<!-- /planning-decisions -->

The Workflow v2 topology/normalization decisions, Pipeline/private-execution split,
Target/Format structural model, cache replay semantics, write/action effect model,
state/checkpoint ownership, fanout topology, and additive loop iteration semantics are
treated as settled.

## 5. Parallelizable work

After R0/R1:

- R2A encoding work and most R3 Context/Resource definition work may proceed in parallel
  if their shared `identity_encoder` interface is kept narrow. R2B may proceed beside
  both;
- the remaining generated discoverability work (`module-enums.fluent-discoverability`)
  can proceed independently of R2A/R2B/R3/R4A, provided stubs target final `Pipeline`
  names only when R4A is available and do not preserve the old `Sinks` bucket;
- CLI command registry/Click plugin mechanics can proceed independently, but execution
  commands must wait for R4B.

After R4B/R5A:

- R5B cache replay needs only R2B and runs after it, in parallel with M4's connector and
  provider slices; R5C effects land before M2; R6 state follows R2B on the M4 path. None
  of the three waits on another, and R7 fanout proceeds independently of all of them;
- ordinary Feed-native transforms may migrate as soon as their only missing prerequisite
  is R5A;
- observability consumers may be developed against the R4B `EventSink` contract while
  semantic event types continue to land with their owning phases.

Housekeeping lanes run beside the graph (§5 "Housekeeping lanes").

After the R11 resource seams stabilize, provider import/export scaffolding, operation
repository/model work, and CLI command-provider stubs may proceed in parallel only where
their interfaces are already owned. The first cross-provider compatibility and
orchestration scenarios wait for those seams.

Do **not** parallelize competing implementations of identity, workflow normalization,
resource lifecycle, cache replay, state, pub/sub, effect dispatch, capability
discovery/policy, operation planning, provider waiting, or compatibility ownership. Each
has one authoritative implementation. In particular, no PR after R4B may introduce its
own task group, exit stack, portal, event transport, or executor outside the execution;
R7 adds the execution's async task group, not a parallel one.

### Housekeeping lanes

Scheduled by the user 2026-11-22 so none of this is tracked only outside the repo. Every
slice-shaped item rides a slice in the order; only tooling chores stay on
`/land`/`/wrapup` triggers.

<!-- planning-lanes: Generated by `manage codegen --planning`. Do not edit manually. -->
| Lane | Owner | Trigger | Lands with | Status |
| --- | --- | --- | --- | --- |
| [inline-tables · Inline parametrize-table ceiling](#housekeeping-lanes) | user | next /land after the ceiling-holder tables are folded |  | Complete |
| [announcement-post · M2 announcement post](#housekeeping-lanes) | user |  |  | Planned |
| [docstring-ratchet · pydocstyle ratchet](#housekeeping-lanes) | user | the slice each rider lands with | R4E | In progress |
| [bug-class-guards · Bug-class guards](#housekeeping-lanes) | user |  | R10.parity-batch, R4E | In progress |
| [planning-data · Generated planning data](#housekeeping-lanes) | user |  |  | In progress |
| [policy-ignore-audit · ruff policy-ignore audit](#housekeeping-lanes) |  |  | R10.parity-batch | Planned |
| [skill-tooling · Skill tooling](#housekeeping-lanes) | the skill being touched | next /wrapup or /land touching those skills |  | In progress |
| [type-checker · Type-checker migration](#housekeeping-lanes) | user |  |  | Planned |
<!-- /planning-lanes -->

**docstring-ratchet: pydocstyle ratchet.** Each R7 slice also retires part of the
pydocstyle `ignore` list in `pyproject.toml`, so the docs standard is enforced across
`riko/` by the end of the phase. Count what is left with
`ruff check --select D101,D103 --statistics .`.

**docstring-ratchet.D102: Method and class docstrings.** D102 and the class docstrings
for `ModuleMetadata`, `LinkParser`, and the `timeout` iterators, along with the per-file
D101/D102/D103 ignores for `tests/`, `.claude/`, `benchmarks/`, `examples/`, and
`conftest.py`, where the standard does not apply.

**docstring-ratchet.D103: Function docstrings.** Re-homed from R7.settings by the user
(2026-11-22) and landed with R7.definition: D103 is enforced. Module-local helpers took
a leading `_` (`_reducer` in six modules, `_cast_arg`, `_get_rate`/`_get_cross_rate`,
`_get_string`, `_mean`); the `riko/rss` functions and `runpipe.load_file` gained
docstrings with doctests (`runner` became `_runner`); `riko/cli/benchmark.py` documents
`main`, `get_chunksize`, and its case functions and made its four helpers private.
`map_values` documented its `**kwargs` then; the 2026-12-14 reuse triage dropped them,
since splatting an empty dict into every item call cost about 1.6x, and its two keyword
callers pass a `partial`. `cast_value`'s bag is untouched. D105, D107, and D401 stay
ignored for good, since the documentation standard rules them out. `register_receiver`
carries `# noqa: D103` until `receive.py` is deleted at R7's exit.

**docstring-ratchet.D101: Config type docstrings.** 56 sites; moved from R7.fan-in by
the user (2026-11-22), because these types feed R4E's schema descriptions: the config
`TypedDict`s and config-rule records in `riko/types/modules.py`. Each gets a one-line
concept docstring (declarative types document the concept in prose), unless the user
decides to exempt them in the standard instead (`R4E.config-docstrings`). The parser
`**kwargs` and `Test*`-docstring rulings ride with it.

**docstring-ratchet.kwargs-check: `Keyword Args:`-aware parameter check.** Pinned to R4E
by the user (2026-11-22), beside D101, since R4E redefines the conf and parser
contracts. ruff's D417 reads `Args:` and `Keyword Args:` entries, bare or starred
variadic names alike, but stays silent on a function with no `Args:`/`Keyword Args:`
section and never flags an entry that names no parameter (the gap that let `with_nodes`
keep documenting `node` after its signature became `*nodes`), so it stays ignored.
Promote the untracked draft `.claude/skills/drafts/kwargs_d417.py` into
`manage lint --docstrings` as a check for parameters with no entry and for entries that
name no parameter. First decide whether the 76 `parser`/`async_parser` `**kwargs` bags
join the pipe exception or get documented.

**policy-ignore-audit: ruff policy-ignore audit.** A review of the ruff policy `ignore`
entries in `pyproject.toml`, batched with R10's parity bugfixes.

**inline-tables: Inline parametrize-table ceiling.** The inline parametrize-table
ceiling reached zero; `manage lint --tests` now rejects any such table outright.

**skill-tooling: Skill tooling.** Chores on the `/land`, `/wrapup` and `/wrapup-cost`
skills, done when those skills are next touched.

**skill-tooling.repo-fixture: Shared repo fixture.** A shared `repo` fixture in
`~/.claude/skills/land/tests/conftest.py` (approved 2026-11-22).

**skill-tooling.surface-diff: Surface-diff fold.** Folding
`.claude/skills/drafts/surface_signature_diff.py` into
`.claude/skills/wrapup/surface_diff.py` (approved 2026-11-21). The folded checker must
also catch a name that leaves one module's `__all__` for another's, count only the
unreleased changelog section as covering a change (never a historical mention), and
see keyword-signature breaks on exports that stay.

**skill-tooling.gate-patterns: Per-project gate patterns.** `skill_cost.py`'s `GATE_RE`
and the riko script names in `TIMING_RULES` match only riko's gate commands, so
`--gates` undercounts another repo's gates (meza's `tox -e …`); read the gate commands
from the project's `.claude/land/land.toml` instead (approved 2026-12-01).

**announcement-post: M2 announcement post.** The written post that announces the first
public 0.x release. M2 enables it rather than requiring it: the post follows the
release, and every claim in it must be true on the released wheel.

**type-checker: Type-checker migration.** basedpyright went into maintenance mode on
2026-11-24: no new features, but upstream pyright merges and simple bug fixes continue,
with no end date. Its author recommends pyrefly. riko moves to pyrefly once the slices
below clear its errors; basedpyright stays until then (evaluated 2026-12-10 against
basedpyright 1.40.2, pyrefly 1.5.3, and ty 1.4.0). The lane watches the upstream-merge
promise: `manage lint --external` trips when basedpyright's latest release bundles a
pyright that has been superseded for 30 days or more. When it trips, reconsider the
switch's timing, then raise or remove the watch.

- **Config:** `pyrefly init` translates `[tool.pyright]` itself, including the `tests`
  and `examples` overrides. Its `explicit-any` hits match `.basedpyright/baseline.json`
  file by file (121 entries).
- **Suppressions:** with `permissive-ignores = true` it honours the existing
  `# pyright: ignore[...]` comments.
- **Gaps:** it has no rule for unused private functions or classes
  (`reportUnusedClass`, `reportUnusedFunction`), and its baseline is experimental.
- **Editor:** there is no Sublime `LSP-pyrefly` package yet (sublimelsp/LSP-pyrefly
  does not exist); the switch waits for one. Until then pyrefly can run as a
  hand-written client entry (`pyrefly lsp`) in `LSP.sublime-settings`.
- **ty** cannot replace the gates yet; see `type-checker.ty-switch` below.

**type-checker.optional-fallbacks: Typed optional-dependency fallbacks.** The fallbacks
bound when an optional extra is missing (`CancelScope: type | None = None` and
`AsyncClient: object = None` in `riko/bado/_backend.py`) get a shape that pyrefly and ty
accept as well as basedpyright. basedpyright follows the import that succeeds; the
other two merge in the fallback branch. That one pattern accounts for about 165 pyrefly
errors in `riko/` and 583 in `tests/`.

**type-checker.typeddict-keys: Typed conf key access.** The 47 places that index a conf
`TypedDict` with a plain `str` key get a typed access path, so pyrefly's
`bad-typed-dict-key` and ty's `non-literal-typed-dict-key` stop firing.

**type-checker.coverage-annotations: Annotated public attributes.**
`pyrefly coverage check riko --public-only` reports 98.92% where
`basedpyright --verifytypes` reports 100%. The 17 symbols it counts as untyped are
attributes whose type basedpyright infers: the exception fields in
`riko/base/_exceptions.py`, plus `XML_PARSER` and `HAS_NATIVE_IJSON` in
`riko/parsing/documents.py`. Annotating them lets the coverage check take over the
`--verify-types` gate at a 100% threshold.

**type-checker.pyrefly-switch: pyrefly replaces basedpyright.** Once the remaining
pyrefly errors (about 135 in `riko/` after the slices above) are fixed or triaged, every
basedpyright consumer moves:

- the `[tool.pyright]` block becomes `[tool.pyrefly]` with `permissive-ignores = true`;
- the baseline moves to pyrefly's baseline file;
- `manage lint --check-types` and `--verify-types` (`riko/cli/_lint.py`), the
  `tests/typing` baseline check (`riko/cli/_lint_typing.py`), and the `--escapes`
  ratchet;
- the `.claude/land/land.toml` gates, the CI steps, and the `basedpyright` lint
  dependency;
- the editor and Claude Code language-server plugins, and the CLAUDE.md references.

The switch also waits for a Sublime `LSP-pyrefly` package (sublimelsp/LSP-pyrefly).

**type-checker.ty-switch: ty replaces basedpyright.** ty cannot replace the gates yet.
It has no explicit-`Any` ban (astral-sh/ty#622) and no type-completeness report
(astral-sh/ty#686, which absorbed #2895); the slice waits for both. Its opt-in
`missing-type-argument` rule (astral-sh/ty#2442) covers only part of what
basedpyright's `reportUnknown*` rules catch; astral-sh/ty#5122 tracks the rest. That
gap is checked when the slice starts, not waited on. It is an alternative to
pyrefly-switch, not a successor. If pyrefly-switch lands first, this
slice is deleted or moved rather than deferred.

**planning-data: Generated planning data.** Phase status, order, landing dates, slices,
and tripwire ownership get one source of truth in TOML, and every view of them is
generated; Markdown keeps only prose (user, 2026-11-24). One TOML sits beside each
owning gameplan (`implementation-sequence.toml` for phases, milestones, and lanes; a
sibling `.toml` for each gameplan with its own slice scheme, slice ids namespaced by
file name).

**planning-data.forward-track-links: Located, labelled work items.** Every planning
home records the line its lead-in or heading starts on, and the `--json`
export gives each slice and decision a `line`, a `doc`, its enclosing
heading's text as `section`, and a `plan_url` pinned to the export's commit
(`blob/<sha>/<path>?plain=1#L<line>`; phases and milestones keep their rendered heading
links). The forward-track adapter labels every work item with its ref and title
(`R7.fan-in · Task group and concurrent fan-in`), keeps a rider's tag beside the ref
of the slice it rides, and fills two optional `workItem` fields the schema gains:
`planUrl` and `location` (`implementation-sequence.md › R7 › R7.fan-in`).

**planning-data.html-view: Generated progress view.** An HTML view rendered from the
forward-track JSON, published as an artifact and regenerated on demand, so every slice
shows its status, label, and a link to its paragraph. `manage codegen
--progress` renders the validated JSON through the Jinja
template in `_docs/forward-track/` into one self-contained page: overview, next up,
phases, history, then open work grouped into areas (laid out by their real
dependencies, one card per phase) beside the release gates M1 to M5.

**planning-data.plan-shelf: Plans shelf.** Plan files whose slices ride no phase
show below the areas as a shelf: one row per plan with its slice count, ready
count, and progress bar, opening into its slices laid out by their own
`blocked_by` edges, each naming the work it still waits on. A slice that
lands with a phase stays in that phase's work instead (user, 2026-11-27).

**planning-data.gated-work: Gated work on the board.** Scheduled work is whatever an
accepted milestone waits on, wherever it lives: a plan with slices a milestone waits on
gets a card in Scheduled work, placed by the plan TOML's top-level `area`, and the
shelf keeps only work no milestone waits on. A gated plan without an area is a planning
problem, so gated work cannot fall back to the shelf. Release gates draw one lane box
per gate lane: the longest chain of gates, then a lane per branch, such as M7 after M2
(user, 2026-12-07).

**planning-data.step-1: TOML sources and generated views.** TOML sources beside the
first gameplans with slices (feed-native-streaming, database-transforms,
agent-scenarios, agents, ai-inference, mcp, cli, and connectors), the generated
R-track and P-track tables in [PHASE_CHECKLISTS.md](../PHASE_CHECKLISTS.md),
the §3 graph as a generated Mermaid block, a generated §6 next-slice block, the JSON a
progress view reads (the riko Forward Track artifact is one), and the matching
`/wrapup`, `/triage`, `/tidy`, and `CLAUDE.md` updates; the tracker's evidence notes
split into TOML fields and each phase's prose here.

Each migrated gameplan names its slices by what they deliver
(`database-transforms.pushdown`, not `S3`). A letter-and-number label in the old text
(`S0`–`S5`, `D0`–`D3`, `Slice C`) becomes a name, and its lead-in's following paragraph
records the old label once ("Earlier notes call it S3.") so older prose and commit
subjects still resolve. Exit lead-ins keep `add`, `migrate`, and `delete`.

The rest of the gameplans with slices migrate in five themed batches that alternate
with the coding slices: one batch, then one coding slice, then the next batch (user,
2026-11-27). Related plans share a batch, so their cross-plan
`blocked_by` edges resolve in one pass.

**planning-data.microsoft-tomls: Microsoft and operations plans.** TOML sources for
microsoft-administration, azure-automation, autopilot-provisioning, and
operations-as-code.

**planning-data.provider-tomls: Provider and feed plans.** TOML sources for
provider-integrations, rest-incremental, feed-monitoring, and highergov-feed. It adds
the inbound edge from `azure-automation.operation-handles` (and through it the Microsoft
reconcilers) to provider-integrations' `OperationHandle` and `wait_operation` slice (old
P9).

**planning-data.runtime-tomls: Runtime plans.** TOML sources for fanout-topology,
orchestration, rdp-connect, twisted-protocol-servers, and performance; performance lists
numbered steps rather than labelled slices. Bado-anyio-alignment migrated ahead of the
batch (2026-12-09); retarget its `async-memoize` edge from this slice to rdp-connect's
`mezmorize` replacement once that slice exists. Its `helper-trim` and `reduce-audit`
helper substitutions run ahead of this batch (2026-12-16). It adds the edge from
`microsoft-administration.certificate-lifecycle` to orchestration's scheduling slice.
Work these plans leave without an owner (performance as a whole, orchestration's run
manifest) becomes slices under § Slicing and deferral: scheduled behind its blockers, or
deferred with a revival condition. Performance's adapter and identity-encoder benchmarks
are the ones release-readiness §9 prefers before optimization choices freeze, so the
batch decides whether M5 waits on that slice. Three contract plans in this theme have no
TOML because R-phases build them: execution-semantics, events, and callable-pipes. They
were matched to their R-phases by reference only (2026-12-08), so the batch checks each
open section has an owning slice and records any part without one the same way.

**planning-data.data-tomls: Data and conversion plans.** TOML sources for
artifact-conversion, tabular-interop, entity-resolution, enrichment-modules, and
reference-data. It runs the same section-by-section ownership check on the two contract
plans in this theme that R-phases build: cache (R5B) and effects (R5C).

**planning-data.release-tomls: Release and site plans.** TOML sources for
monthly-dashboard, riko-site, v1-cutover, correctness-audit, and dotdict-parsing, plus a
decision on whether the ordered labels in extensibility, commercialization, and
module-documentation count as slices. It also decides which plan owns the general retry
policy (`RetryPolicy`, an open gap in execution-semantics.md that no slice covers).
M5's acceptance names the release-readiness gates, but no slice schedules their open
work (checked 2026-12-08), so the batch gives release-readiness a TOML whose slices M5
waits on: actionable optional-dependency messages (§6); the wheel smoke gate's missing
`twine check` and CLI `--help` steps; the dev-tooling move to `tools/` that retires the
`manage` entry point; a CI format job that fails on changes instead of applying fixes;
and the latest-compatible dependency lane (the floors lane already runs) (§7); generated
API reference documentation, which no plan owns (§8); and examples that teach only
supported imports (§8): eight top-level `examples/*.py` and three `pyworkflows` probes
import conf types from `riko.types.modules`, which the documented typing surface does
not list, and COOKBOOK and `examples/register_alias.py` import pipes from
`riko.modules`. It names a Core owner for `ResourceError`, which R1 leaves to "most
likely" the provider sessions (§5). It also places module-registry's remaining deltas:
the CI install of `examples/riko-example-ext/` (a release-readiness slice, or part of
`extensibility.external-packages`) and the deferred registry discovery views; its
`pipe_` prefix collision stays with correctness-audit's defect register. As the last
batch, it closes the migration list: dependency-layers, ownership, and upstream-fixes
stay prose with no TOML, because they hold policy or a workaround ledger rather than
scheduled work, and any other gameplan still without a TOML gets one or joins that list.

Six of these plans got their TOML ahead of their batch (2026-12-02) so each GitHub issue
they own has a slice: provider-integrations (with the `azure-automation` edge above),
twisted-protocol-servers, artifact-conversion, enrichment-modules, v1-cutover, and
extensibility, whose labels E1–E7 became slices while E0 and E8 stayed prose. Each batch
still covers its other plans and the commercialization and module-documentation labels.

**planning-data.timing: Commit-derived durations.** A tool records each landed slice's
elapsed days, active commit days, and active session hours from git and the session
transcripts, backfills the landed slices, and feeds scheduling predictions (the TOML
reserves `elapsed_days`, `active_days`, `session_hours`, and `estimate`). It also
re-checks the landing dates dug from git with low confidence: R0 and R1 (2026-09-21),
R4B, P5, P7, P8, and P10, and v1-cutover's step slices (author dates from rebased
commits).

**planning-data.phase-sizing: Equal-effort phases and slices.** Every open phase should
take about the same effort, so each card on the progress view stands for a similar
amount of work (user, 2026-11-27). A phase's size is the sum of its open slices'
`estimate`, or its open slice count until estimates exist; `manage lint --docs` flags a
phase outside 0.5–2× the median, and `/wrapup` asks for a resize whenever the plan
changed. A phase whose slices serve more than one release (R10 and R11 today) is split
into one phase per release. Slices get the same check (user, 2026-12-11): once slices
carry an `estimate`, `manage lint --docs` flags an open slice outside 0.5–2× the median
open-slice estimate, and `/wrapup` asks to split an oversized slice or fold an
undersized one into a neighbor. Slice counts say nothing about slice size, so the slice
check waits on estimates.

**planning-data.step-2: Tripwire ownership and restatement lint.** Each strict xfail
gets exactly one owning slice in TOML, and `manage lint --docs` rejects phase status or
dates restated outside a generated block.

**planning-data.issue-links: GitHub issue links.** Each GitHub issue the plan tracks is
recorded once, as an `issues` list on the slice or phase that owns it; gameplan prose
keeps the rationale but not the issue number. The `/sync-issues` skill labels tracked
issues and queues untracked ones for triage; `/land` suggests `(closes #N)` when a step
turns a listed tripwire into a passing test.

**planning-data.external-waits: External tripwires.** A slice's `waits_for` list names
the outside events it waits for. Each entry holds exactly one key: `issue =
"owner/repo#N"` waits for that issue to close as completed, and `repo = "owner/repo"`
waits for that repository to exist. A waiting slice stays off the ready and next-up
lists until its entry is deleted. A lane's `watch` table (`repo`, `tracks`,
`version_file`, `days`, all required, `days` at least 1) watches how far a downstream
release lags the upstream it bundles. `manage lint --external` reports both.

**planning-data.step-3: Generated as-built view.** [IMPLEMENTED.md](../IMPLEMENTED.md)
becomes a generated file with no prose of its own. What a landed slice built is
described once, in its lead-in in the owning gameplan, rewritten at landing from intent
to what shipped; the generator quotes the lead-ins of complete slices grouped by area,
so a half-landed phase shows exactly its landed slices with no hand-kept Implemented or
Partial notes. Stable guarantees stay in [RUNTIME_CONTRACT.md](../RUNTIME_CONTRACT.md),
which the view links instead of restating, and each file's role comes from its module
docstring, so the per-file table in [KEY_PATHS.md](../KEY_PATHS.md) is generated too.
The slice first classifies every IMPLEMENTED.md paragraph by its home (a slice
lead-in, RUNTIME_CONTRACT.md, a docstring, or deletion because a docstring already says
it); older work with no slice, such as the P-track phases, gets a dated slice in its
owning gameplan's TOML or moves to RUNTIME_CONTRACT.md when it is a guarantee. The
done-phase summaries in [PHASE_CHECKLISTS.md](../PHASE_CHECKLISTS.md) fold into their
phases' lead-ins, history of removed behavior (such as the "Subscription lifecycle"
section) moves to the owning gameplan, and [MILESTONES.md](../MILESTONES.md) is
deleted from the tree, with git history keeping it (the user makes the deletion; ten
files reference it, including the docs lint's file lists). It follows the five
migration batches because most of the prose belongs to gameplans they migrate.

**planning-data.retire-landed: Retired landed plans.** Once every slice of a gameplan
section has landed and its guarantees live in the runtime contract or in docstrings, the
section's design prose leaves the tracked plan. The section keeps the landed lead-ins
that the as-built view quotes, its exit lead-ins, each old-label note, and a short list
of the rulings later work must still respect. The slice records the last commit that
held the prose, and a lookup command prints that prose from git history on request.
The material still under `archive/` leaves the tree the same way, and
`manage lint --docs` fails a fully landed section that grows past a few lines.

**planning-data.empty-focus: Progress view without a focus.** The progress view
requires a focus today, so it cannot be generated once no main-track slice is ready,
whether every one is complete or every one is blocked. This slice makes the focus
optional across the generator, `_docs/forward-track.schema.json`, and the template, and
adds an overview for the completed state. It flips
`TestBuildForwardTrack::test_track_without_a_ready_main_track_slice_has_no_focus` in
`tests/internal/test_planning.py`.

**planning-data.exit-criteria: Exit criteria outside the slices.** An R-phase's ADD,
MIGRATE, and DELETE exit criteria live only in its last three lead-ins, with no
planning-data entry, and count as met when the phase lands. A phase without slices
uses its implicit phase slice, carrying `landed`/`started` at phase level. The progress
view shows each phase's slices, or "Not sliced yet", beside a "Closes when" list of its
exit criteria.

**planning-data.p-track-history: P-track as dated history.** Every P-phase left in the
planning data has landed. P9, P11, and P14 left it; P12 and P13 carry their landing
dates; and their open work became slices in the module-enums, feed-monitoring, testing,
and extensibility plans or R-phase work (R7.pubsub, and the event-payload owners R5B,
R5C, and R6). The testing and module-enums plans got their TOML here, outside the
migration batches.

**planning-data.slicing-and-deferral: Slicing and deferral rules.** Phases are sliced
when they reach the next-slice table, and deferral means no known trigger (§ Slicing and
deferral). R2B gained its slices and took R4C's decorated-or, R5B, R6, and the
Operations as Code scaffolding wait on the one slice they need, and planning validation
reports a complete container that still holds a deferred slice. The extensibility plan
took the preview, dry-run, node-lifecycle-events, and one-store-kind slices from
prose-only `unscheduled` notes, and the docs lint now rejects such notes outside a
deferred slice's lead-in.

**bug-class-guards: Bug-class guards.** One public test per bug class in
`mistake_scan.py`'s `CLASS_HISTORY`, sweeping the class's invariant across every entry
point and both colors where an async one exists, and registered as the class's `guard:`.
A guard is proven by failing at the parents of the class's past fixes
(`fail_first.py --ref`, or `--probe` for trees older than the shared test helpers); a
fix inside a guarded slice later means the guard had a hole, and its row is added.
Guards alternate with the remaining planning-data TOML batches (user, 2026-12-12): one
guard, then one batch, then the next guard, by two-way `scheduled_after` edges, so the
R7 order the batches already alternate with is unchanged. Classes with no shared cause
(`other`) or no runtime invariant (`find-slice`, `hand-parsed-format`, `inert-knob`) get
no guard.

**bug-class-guards.close: Module close guard.** `TestModuleClose`: every listed module's
opened file or URL, embed, or second input closes on early close, unread close, and a
mid-stream error.

**bug-class-guards.failure-propagation: Failure-propagation guard.**
`TestFailurePropagation`: every injected failure that fired is reachable from what the
run raises, and nothing else is raised.

**bug-class-guards.serializer-framing: Append-framing guard.** `TestAppendFraming`:
split appends equal one whole write, including onto files another tool wrote.

**bug-class-guards.mixed-input: Mixed-input guard.** `TestMixedInput`: mixed-type,
empty, and wrong-shape values give a defined result or a `TypeError`.

**bug-class-guards.last-wins: Last-wins guard.** `TestLastWins`: a second registration,
key, alias, or schema under one name raises instead of replacing the first.

**bug-class-guards.truthiness: Falsy-value guard.** `0`, `False`, and `""` in every
optional conf field and item field are kept, never read as missing.

**bug-class-guards.equivalent-spellings: Equivalent-spellings guard.** Case variants,
dotted forms, and NewType twins of each key lookup, group, or count land on one entry.

**bug-class-guards.decode: Chunked-decode guard.** A multibyte character or byte order
mark split across chunk boundaries decodes the same as the unsplit text.

**bug-class-guards.unbounded: Bounded-wait guard.** Each wait, read, and pool against a
source that never answers ends within its bound.

**bug-class-guards.frozen: Frozen-record guard.** Mutating a list, dict, or set a caller
passed in leaves the record unchanged.

**bug-class-guards.conflated-equality: Distinct-equality guard.** `1`/`True`/`1.0` and
`0`/`False`/`-0.0` stay distinct through every equality, set, or key test over user
values.

**bug-class-guards.kwarg-shadow: Keyword-shadow guard.** A keyword named like each bound
parameter passes through every `**kwargs` call path.

**bug-class-guards.stopiter: Empty-source guard.** Every generator, reducer, and
first-item consumer handles an empty source and a zero-width match.

**bug-class-guards.timezones: Timezone guard.** Each date conversion keeps its instant
and zone under two `TZ` values, across a DST change, and with an ambiguous abbreviation.

**bug-class-guards.option-forwarding: Option-forwarding guard.** Each caller-supplied
option reaches the call that consumes it unchanged.

**bug-class-guards.hash-order: Hash-seed guard.** Output order is the same under two
`PYTHONHASHSEED` values.

**bug-class-guards.races: Concurrent-load guard.** Two concurrent loads or registrations
publish one instance.

**bug-class-guards.parity: Sync/async parity guard.** Each sync/async module twin gives
the same output and raises on the same input; it lands with R10.parity-batch so it
asserts the fetch error family R10 settles rather than today's backend errors.

**bug-class-guards.bad-config: Malformed-setting guard.** Each `RIKO_*` variable and
conf number set to a malformed, out-of-range, or infinite value warns and keeps its
default; it lands with R4E, whose conf validator decides which conf values raise
instead.

## 6. Next implementation slice

The next coding work, in order (status: the R-track table in
[PHASE_CHECKLISTS.md](../PHASE_CHECKLISTS.md)):

<!-- planning-next: Generated by `manage codegen --planning`. Do not edit manually. -->
| Slice | Phase | Status | Waiting on |
| --- | --- | --- | --- |
| [planning-data.runtime-tomls · Runtime plans](#housekeeping-lanes) | [planning-data · Generated planning data](#housekeeping-lanes) | Planned |  |
| [R7.pubsub · Object-first publish/subscribe](#r7-publish-subscribe-and-split) | [R7 · Publish, subscribe, and split](#r7-publish-subscribe-and-split) | Planned |  |
| [R5C · Write and action effects](#r5c-write-and-action-effects) | [R5C · Write and action effects](#r5c-write-and-action-effects) | Planned |  |
| [highergov-feed.acceptance-fixtures · Golden outputs and ingestion contracts](highergov-feed.md#revised-roadmap) | highergov-feed | Planned |  |
| [highergov-feed.callable-nodes · Minimal callable Pipeline nodes](highergov-feed.md#revised-roadmap) | highergov-feed | Planned |  |
<!-- /planning-next -->

It is not an Operations as Code, state-store, cache, or pub/sub PR.

The housekeeping lanes in §5 run beside the graph. The Operations as Code scaffolding is
**not** permission to jump around those prerequisites; it starts once the owning
lower-level seams exist.

## 7. Completion criteria

The implementation reconciliation is complete when:

1. `Pipeline` is the only target public pipeline definition and the old Pipe/Collection
   classes are absent rather than wrapped;
2. a `RawWorkflow` normalizes once to a strict `Workflow` consumed by
   serialization, validation, compilation, and execution;
3. during 0.x a serialized `PipeDef` migrates only at the loader boundary, and normal
   1.0 runtime loading is v2-only;
4. each iteration creates independent private execution state;
5. Context contains immutable definitions; execution-created resource values never live
   in Context, while explicitly caller-owned `Resource.from_external(...)` values remain
   process-local and carry no durable serialization guarantee;
6. all durable identity/fingerprints/idempotency/checkpoints share one canonical
   encoder, and durable semantics rest on explicit `version=` rather than on automatic
   callable introspection being complete;
7. reusable owned resource lifecycle is definition/factory based, and every
   execution-owned acquisition, context manager, task, rollback, bridge, and cleanup is
   attached to the execution's lifetime primitives;
8. cache replay uses the finalized Mezmoize-backed CacheNode contract and never
   publishes an incomplete fill;
9. `write`/actions pass records through and report completion through the common
   EventSink; the legacy Python `write` module and the interim fluent `sink()` surface
   are absent;
10. StateStore is the one persistence protocol and all writes are CAS-protected;
11. pub/sub/split lifecycle is execution-owned, bounded, and derived from canonical
    topology rather than hidden DONE/PENDING bookkeeping; legacy `send`/`receive`
    modules are absent and subscriber `func=` retains its receive/materialization-time
    semantics;
12. batch mode does not create a second pipeline hierarchy, and representation is
    negotiated by capability/cost rather than by a global backend ranking;
13. iterative behavior extends the existing loop module and is activated by `until`/
    `max_iterations`, while the default preserves current one-run semantics;
14. Feed-native migration happens with its owning runtime phases and R10 leaves only
    genuinely eager materialization points;
15. generated discovery contains module `Sources`/`Transforms` plus separate
    `Backends`/`Formats`, with no `Sinks` compatibility bucket;
16. external packages can use resources/state/pubsub/targets/actions without core
    changes;
17. the release docs and generated public surface contain none of the superseded
    abstractions listed in §2;
18. the public API's types are proven by the `tests/typing/{valid,invalid}/` type-check
    tier, which pyright checks instead of pytest.
