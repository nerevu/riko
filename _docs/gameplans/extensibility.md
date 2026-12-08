# Extensibility & ecosystem gameplan

> **Scope.** This plan owns the contracts/ecosystem plane: module contracts, plugins,
> canonical workflow serialization, observability integrations, adapter packages,
> optional execution drivers, and GUI integration. Runtime semantics are consumed from
> their owning gameplans rather than redefined here.

Related authoritative plans:

- [execution-semantics.md](execution-semantics.md) — immutable `Pipeline`,
  Context/Resource, execution, identity/idempotency, `FeedState`/`StateStore`,
  checkpoints, batch semantics;
- [fanout-topology.md](fanout-topology.md) — publish/subscribe/split/routing/fan-in
  topology;
- [cache.md](cache.md) — `Pipeline.cache()` / CacheNode replay semantics;
- [effects.md](effects.md) — `write` / action effect semantics and result reporting;
- [connectors.md](connectors.md) — connector/session/credential contracts and concrete
  adapters;
- [cli.md](cli.md) — Click-native CLI extension layer;
- [mcp.md](mcp.md) — capability catalog/execution policy;
- [operations-as-code.md](operations-as-code.md) — operation source-of-truth,
  OperationSpec/Plan, import/compatibility/deployment semantics consumed by
  operation-pack extensions;
- [implementation-sequence.md](implementation-sequence.md) — forward dependency order;
- [release-readiness.md](release-readiness.md) — pre-1.0 Python API
  compatibility/removal policy.

This gameplan also retains the useful conclusions from prior-art research:
Pypes, Mario, RssPercolator, Plagger, Turtle, node-machine, and the later comparison
with Bonobo, petl, Singer, Streamz, Bytewax, and FastPipe.

The organizing rule is **contracts before interfaces**: CLI, GUI, plugins, connectors,
operation packs, and optional drivers consume authoritative
Pipeline/module/resource/state/operation contracts rather than inventing parallel
models.

## 0. Roadmap principles

1. **Contracts before interfaces.** Every extension surface consumes the same semantic
   contracts.
2. **Local semantics are authoritative.** Generated code and optional drivers must
   preserve the in-process Pipeline semantics.
3. **Explicit resources, identity, side effects, and boundedness.** A module declares
   what it needs and what semantic guarantees it provides.
4. **Optional integrations stay optional.** Plugin loading, OpenTelemetry, cloud SDKs,
   databases, and protocol clients do not inflate the minimal install.
5. **Version data, not runtime objects.** Workflow files store serializable
   definitions/references, never live clients, portals, channels, cache contents, or
   private execution objects.
6. **Secure by default.** Loading a workflow or operation pack never installs or
   downloads executable code.
7. **Evidence before optimization.** Optional execution drivers/per-node optimizations
   require measurable benefit without semantic drift.
8. **Extensions specialize owners.** Operation packs, integrations, and CLIs register
   implementations/references; they do not redefine `OperationSpec`, capability policy,
   provider waiting, or Core execution.

## 1. Module contract v1

Extend the existing `ModuleMetadata` / decorator metadata into one self-describing
module contract sufficient for validation, generated documentation, CLI/GUI inspection,
plugin discovery, and execution planning.

A module definition should expose, where applicable:

```text
stable name / contract version
type + subtype/role
sync/async implementation availability
input/output cardinality + declared port contract
configuration schema/defaults/required values
boundedness / ordering / stable-order guarantees
side-effect classification + idempotency support
identity mode when not inferable
Feed-native vs compatibility parser behavior
resource declarations
process/thread/inline adaptation safety
short description/examples/docs/distribution metadata
```

Do not add a second traits/runtime framework when existing decorator/module metadata can
express the same information.

Placement (2026-10-23 file-split audit): `ModuleMetadata`, `ReturnInference`, and
`get_module_provider` sit at the head of `riko/types/modules.py`, whose body is the
per-module `RawConf`/`Conf` TypedDicts that `manage codegen --config` reads. When this
contract grows, give it its own `riko/types/` file (re-exported from
`riko.types.modules` and `riko.ext`, where `ModuleMetadata` is EXTENSION-tier) rather
than growing it inside the conf catalog.

State/checkpoint declarations are references to the common core model, not a
module-specific store:

```text
stateless
stateful owner
checkpoint boundary support
source/observation FeedState production
```

A module does not declare a custom checkpoint protocol or lease mechanism.

Resource requirements use the common `resources=` declaration and execution wrapper
preparation. Resolved resource values never become durable module-definition data.

Port declarations follow the Workflow v2 grammar. Fixed-output modules declare their
ports directly; configurable modules such as split/route derive the declared port set
deterministically from normalized node configuration. Edges connect declared ports;
edges never create ports.

Deliverables:

- extend/normalize module metadata contracts;
- generate configuration JSON Schema from typed configs;
- expose declared input/output port metadata where applicable;
- catalog/describe/schema inspection;
- deterministic built-in/plugin catalog export for docs/GUI;
- conformance helpers for extension authors.

Acceptance: built-ins and plugins validate through the same definition contract; invalid
config or resource/topology requirements fail before source consumption (the config half
is scheduled as R4E in [implementation-sequence.md](implementation-sequence.md));
catalog generation does not import uninstalled optional dependencies unnecessarily.

Open decision (triaged 2026-10-06): `ModuleDefinition(sync_pipe=…/async_pipe=…)` accepts
plain undecorated callables (documented, and run by both executions), but its slots and
`ResolvedModule`'s are typed `SyncModuleWrapper`/`AsyncModuleWrapper`, whose declared
members (`name`, `type`, `subtype`, `subtypes`, `pollable`, `loopable`, `is_async`) a
plain callable lacks. Readers cope with `getattr` defaults, and `gen_registry_catalog`
skips such definitions by catching `AttributeError`. The module contract decides one of:
normalize plain callables at the definition boundary (stamping declared metadata),
reject them, or type the slots honestly. Do not stamp metadata or widen the slot types
ahead of that decision. Since 2026-10-21
`ModuleDefinition.from_module(module, *, name, description)` (which replaced the
`module=` kwarg) reads a module's callables, name, and docstring summary once into a
plain keyword-only record; it is the definition-boundary normalization point this
decision would extend. Since 2026-10-22 a `Pipeline.map` callable node borrows the
built-in `udf` wrapper for this metadata (`_resolve_callable` in
`riko/execution/_prepared.py`; `udf`'s parser never runs), so the ruling covers callable
nodes too: stamping or honest slot types would let a callable node resolve without a
donor module. The same decision settles whether `SyncModuleWrapper`/`AsyncModuleWrapper`
join `riko.ext`; until then a caller registering a plain callable casts to the private
protocol (2026-10-30 surface triage).

## 2. Plugin ecosystem v1

Use Python package metadata entry points:

```toml
[project.entry-points."riko.modules"]
example = "riko_example:modules"
```

The shipped P8 architecture already separates:

```text
ModuleRegistry
    module implementations

WorkflowResolver
    stored workflows

PipeResolver
    compiler-free resolution facade
```

Preserve that separation. Plugin work extends it rather than merging module and
composed-Pipeline resolution again.

Requirements:

- deterministic name conflicts/override policy;
- distribution/version provenance;
- isolated/reportable load failures;
- compatibility checks;
- application allow/deny policy;
- no remote-code installation during workflow load;
- no core edit per healthy external integration.

An installed Python plugin has host-process privileges; package installation is a trust
decision.

The evidence for all of this is one real external package, not another hundred internal
tests. Keep the external-package proof as a hard pre-1.0 release criterion (Core 1.0
waits on `external-packages`): entry-point registration, a declared `Resource`
dependency, a sync-only or async-only implementation adapted in the opposite execution
mode, an external `Publisher`/`Subscription` or `StateStore`, generated discoverability
that includes the extension, and no core edit.

Note the division of labor with R4B: R4B proves the **runtime architecture** can hold
real external resources early. The external-package proof covers the **external package
API**.

## 3. Canonical Workflow v2 specification

Workflow v2 is the single normalized graph/storage contract consumed by validation,
compilation, serialization, CLI/GUI tooling, and private execution preparation.

### 3.1 One normalization boundary

Flexible authoring and migration stop at one boundary:

```text
legacy v1
    -> migrate_v1_to_v2()

v2 authoring sugar
    -> normalize_workflow()

both
    -> strict canonical Workflow v2
    -> validate
    -> compile / serialize / execute
```

No compiler/runtime subsystem independently reinterprets authoring shorthand, old port
names, inline targets, omitted outputs, or legacy v1 shapes.

During the remaining 0.x line, Riko accepts serialized `PipeDef`s (pipe definitions, the
released v1 format) only at the loader/migration boundary, warns when migration occurs,
normalizes immediately to v2, and serializes v2 only. `migrate_v1_to_v2()` is pure and
testable. A `PipeDef` module node named `write` migrates deterministically to canonical
`WriteNode` plus its Target/Format representation; execution never keeps a parallel v1
`write` runtime.

`PipeDef` terminal `_OUTPUT` pseudo-nodes are loader syntax only. `migrate_v1_to_v2()`
consumes the pseudo-node and its terminal wire, translates the producer endpoint to
top-level canonical `outputs`, and drops the pseudo-node before canonical validation. No
canonical node/edge or v2 serializer recreates it.

The v1 loader is intentionally temporary. At **1.0**, normal workflow loading is v2-only
and rejects v1 input. The offline `migrate_v1_to_v2()` utility may remain as a
rescue/conversion tool without making v1 executable. Unreleased branch-only experiments,
including the discarded public `sink()` surface, receive no loader compatibility and are
not accepted as legacy grammar merely because a prototype once existed.

> **Superseded — clean-break policy.** The temporary-0.x-v1-loader framing in this
> section (and the acceptance bullets in §3.10) is superseded by the R4A clean-break
> policy: v1 is **not** a maintained runtime ingress. Each commit deletes the v1
> construct its v2 replacement lands, the v1→v2 cutover completes at **R4B**, and
> `migrate_v1_to_v2()` is a one-shot corpus/offline tool rather than a live loader.
> Authoritative owner + deletion ledger: `implementation-sequence.md` R4A clean-break
> policy.

### 3.2 Canonical graph envelope

Canonical v2 uses top-level `nodes` and `edges` with explicit named outputs and typed
inputs.

Every edge endpoint has the full form:

```json
{"node_id": "normalize-1", "port": "out"}
```

Canonical edge keys are only:

```text
source
target
```

Reject shorthand structural aliases such as `src`/`tgt` and `from`/`to` in canonical v2.

Top-level outputs are explicit references:

```json
"outputs": {
  "default": {"node_id": "normalize-1", "port": "out"},
  "errors": {"node_id": "route-1", "port": "out:invalid"}
}
```

There is no fake `type:"output"` module. Authoring may omit `outputs` only when exactly
one unambiguous leaf exists; normalization materializes `outputs.default`.

A `Workflow` must contain at least one executable node. Top-level `outputs` describe how
a non-empty graph is exposed; they do not make an empty graph meaningful. The bare-bones
DAG (`PipeDag`) reader is `Workflow.parse`, which routes through this normalization
boundary, so `Workflow.parse({"modules": []})` is a definition error rather than an
output-only pseudo-graph — shipped behaviour as of the CLI cutover, raising
`InvalidPipelineError("workflow has no nodes")`.

### 3.3 Node families

Canonical node families are a closed discriminated union:

```text
ModuleNode
ReadNode
WriteNode
CacheNode
ActionNode
SubscribeNode
```

`ModuleNode` covers registered transforms/operators including split, branch, route,
union, merge, join, and loop. Loop remains a specialized registered module, not a
separate LoopNode.

`ReadNode` and `WriteNode` reference serializable Target/Format definitions.
`ActionNode` references a registered provider/action identity. `CacheNode` carries cache
semantic policy but never cache contents. `SubscribeNode` owns subscription policy.

Node field meanings are consistent:

```text
id      graph-instance identity
name    stable registered implementation identity
label   optional human-readable text
conf    registered module configuration; ModuleNode only
embed   the module a loop runs per item, with that module's configuration; ModuleNode only
params  registered action parameters; ActionNode only
```

Other node families use their own typed structural fields rather than `conf`.

**Closed means hand-written (decided 2026-10-12).** The family→class table in
`riko/definitions/_normalize.py` stays an explicit dict guarded by a completeness test
against the `NodeFamily` literal; it is not derived from subclass registration. A
subclass hook (`__attrs_init_subclass__` or `__init_subclass__` on `Node`) earns its
place only if this union is deliberately opened to extensions. If that decision is ever
taken, the table becomes a registry by design and the hook is the right mechanism, with
two constraints: use `__attrs_init_subclass__`, because plain `__init_subclass__` fires
twice for a `slots=True` attrs subclass (once on the discarded pre-slots class), and
give the registry a `replace`-tolerant policy so that double fire or a redefinition
cannot raise at import. The `NodeFamily` literal cannot be derived at runtime, so the
completeness test stays even then. Until that decision, no hook: it would silently admit
any `Node` subclass defined anywhere, tests included, into a set this section declares
closed.

**Landed 2026-09-29:** a loop's embedded module is the node field
`ModuleNode.embed: Embed | None` rather than a `conf.embed` entry, so `conf` means
registered module configuration and nothing else. `WorkflowDocument`s (workflow
documents) carry a node-level `embed` key; `LoopConf` is deleted; loop stays a
registered module (no `LoopNode`); `Pipeline.pipe`/`from_module` take `embed=` and
`options=`.

Resource slots are declared by the owning contract; canonical nodes use a normalized
`resources` mapping. Authoring singular `resource` sugar is allowed only where the
owning contract has exactly one resource slot.

### 3.4 Edge families and topology

Canonical edges are:

```text
StreamEdge
PublishEdge
```

`PublishEdge` connects a producer output to a `SubscribeNode`; publication is
relationship/delivery semantics, not a PublishNode.

Port grammar:

```text
in / out             default port
in:N / out:N         positional port
out:<name>            semantic named output port
```

Legacy stable ports normalize as:

```text
_INPUT   -> in
_OTHER   -> in:1
_OTHER1  -> in:1   (alias of _OTHER; wiring both into one node is rejected)
_OTHER2  -> in:2
_OUTPUT  -> out
_OUTPUT2 -> out:1
_OUTPUT3 -> out:2
```

A source stream port may have many outgoing edges. A target stream port has at most one
incoming StreamEdge. Fan-in operands use distinct `in`, `in:1`, `in:2`, ... ports so
ordering never depends on edge-list/traversal order.

Split uses positional output ports (`out`, `out:1`, ...). Branch/route use semantic
output ports such as `out:matched`, `out:unmatched`, `out:a`. The node/module contract
declares valid ports; edge presence does not define the operator's port set.

Same-name serialized subscription targeting follows the fanout contract; explicit node
ids can select one declaration when necessary.

### 3.5 Node identity

Authoring node `id` is optional; canonical node `id` is required.

Omitted ids normalize deterministically to a readable registered-name/occurrence form:

```text
fetch-1
filter-1
filter-2
write-1
```

Generated ids identify this normalized graph definition. They are not promised stable
across structural edits. Authors provide explicit ids when a logical node/boundary must
survive revisions, for example durable state/checkpoint ownership or external
references.

Graph `id` remains distinct from semantic fingerprint/version identity.

### 3.6 Inputs

Each workflow input has one schema, given under the workflow's top-level
`input_schemas`, and execution values arrive through `Context.inputs`. "Schema" is the
one user-visible term, always named by its owner (an input's schema, a field's schema);
the reserved-terms row in `_docs/DOCUMENTATION_STANDARD.md` owns the wording (ruled
2026-11-08).

Structural references use:

```json
{"input": "customer_id"}
```

The shape is reserved wherever references resolve (node `conf` and `map` keywords): a
mapping whose only key is `input` with a string value is always a reference, so a
literal of that exact shape has no escape there (ruled 2026-11-14 on an audit question;
reproduced with a `regex` `default` of `{"input": "fallback"}`, which
`Workflow.validate` rejects as an unresolved reference to `fallback`). R4E's conf-field
schemas own the only disambiguation: a field whose closed object schema declares an
`input` property reads the mapping as a literal. An open mapping field such as that
`regex` `default` (`dict[str, str]`, no `input` property) and a `map` keyword (no conf
schema) stay reserved after R4E lands, so a literal cannot be written there at all. No
separate escape grammar is planned.

An input's schema is full JSON Schema. Authoring shorthands normalize to that form.
Requiredness is inferred from absence of a default; `default:null` means the input has a
default of null and therefore must also be nullable. Canonical object schemas use
`additionalProperties:false` where the contract is closed.

Infer everything that can be inferred; authors write only what cannot (decided
2026-11-08, owned by R4E, which brings conf-field schemas). A reference in a typed conf
field takes that field's schema, and an input's schema is the merge of what the author
wrote and every field the input feeds. Validation rejects a written schema the field
does not accept, and an input feeding fields no single value satisfies. Serialization
writes the merged schema, so a stored document stays self-describing.
`describe_module()` and the `Workflow.input_schemas` attribute report the merged schema,
whether the input is required, and every field that uses it: one view, never a
module-side and a workflow-side copy. Until R4E, every referenced input needs a written
schema. A migrated `PipeDef` `input` module's v1 cast type maps
into its schema (`int` → integer, `float`/`decimal` → number, `bool` → boolean;
free-form types such as `url` and `date` stay strings the node casts, so a schemeless
host passes the schema and the node turns it into an `http://` URL).

A hand-written workflow module declares the same facts on its pipe (shipped 2026-11-09).
`riko.ext.workflow` tags the pipe; its keyword-only `input_schemas=None` and
`dependencies=None` (beside `subtype="transformer"`, `loopable=True`, and
`is_async=None`) stamp its inputs' schemas (shorthand such as `{"q": "string"}` or full
JSON Schema, normalized as a `Workflow` normalizes them) and its dependencies (sorted,
duplicate-free). `describe_module()` reports what the decorator received, and `None` for
either when omitted; a generated or document-backed workflow's pipe carries its
`Workflow`'s own. A `riko.ext.CompiledInputSchemas` record, built once from the schemas,
gives the pipe the run's input values through `resolve`, each schema's default filled
and the values validated, so a hand-written pipe resolves inputs exactly as a
`Workflow` run does.

### 3.7 Targets and Formats

A `Target` is a destination identified by its `backend`. The base `Target` protocol and
its `SupportsRead`/`SupportsWrite`/`SupportsActions` capability refinements are behavior
contracts (in `riko.types`); concrete `<Backend>Target` adapters implement them (in
`riko.definitions`). `Format` is an immutable serializable interpretation/serialization
spec. Resource bindings to live clients are separate.

Canonical endpoint/provider vocabulary belongs under `Backends` (renamed from `Targets`
for symmetry with `Formats`), for example:

```text
FILE
HTTP
S3
POSTGRES
AIRTABLE
INTUNE
```

Canonical data formats belong under `Formats`, for example:

```text
CSV
JSON
JSONL
GEOJSON
RSS
XML
TEXT
```

Backends use concrete granularity; adapters own behavior. A dedicated `TargetRegistry`
parallels `ModuleRegistry`: it stores one self-describing adapter class per `backend` —
the class is its own factory — exactly as `ModuleRegistry` stores one definition per
name, and `resolve(backend)` returns the adapter class the caller then constructs. Two
configurations of the same backend (prod vs. staging) are two constructions of one
adapter, not two registrations. Sync/async is a session-layer concern, so one adapter
serves both its capabilities.

Read owns acquisition + interpretation. Write owns mutation/reconciliation. Format
resolution order is:

```text
explicit Format
-> Target default
-> path/URL extension
-> target media type
-> error
```

No generic content sniffing is part of canonical resolution. HTTP Content-Type is
secondary to an explicit/path-derived format rather than silently overriding it.

Formats are inline/self-contained in canonical nodes; inferred formats are made explicit
by normalization. Reusable Targets may be top-level declarations referenced by nodes;
inline authoring Targets normalize deterministically.

### 3.8 Loop, checkpoint, cache, and effects structure

Workflow v2 defines the **structure** needed for later runtime phases even when those
phases have not landed yet.

- loop remains a `ModuleNode` with structural `embed` and existing loop-owned options;
- absence of `until`/`max_iterations` means current one-run-per-parent loop semantics;
- presence of either iterative control opts into iterative semantics;
- checkpoint declarations may exist before a resumable owner is bound; compilation later
  resolves every reachable checkpoint to exactly one owner;
- CacheNode contains cache semantic identity/policy, not contents/live backends;
- WriteNode contains serializable target/resource/write-operation fields, not resolved
  resource values;
- ActionNode contains serializable target/resource/`params` fields, not module `conf` or
  resolved resource values;
- SubscribeNode contains subscription policy; PublishEdge structurally defines
  publishers.

### 3.9 Strict canonical validation

Canonical v2 is a closed contract. Unknown structural fields are errors rather than
ignored forward-compatibility bags.

Validation rejects, before source consumption where applicable:

```text
unsupported format_version
empty node set / no executable node
unknown node/edge family
unknown structural field
unknown/undeclared port
duplicate node id
empty or blank node id or module name
missing referenced node
more than one StreamEdge into one target stream port
invalid/missing required fan-in positions
undeclared resource slot
unresolved Target/Resource reference, or an input reference with no schema (none written
and, once conf-field schemas exist, none the field supplies)
invalid registered module conf when the module contract is available (R4E)
invalid registered action params when the action contract is available
invalid registered target configuration when the target contract is available
```

Invalid graph/workflow structure raises `InvalidPipelineError`, a `PipelineError`
subtype, rather than leaking traversal accidents such as `IndexError`/`KeyError`. At the
`PipeDag` reader boundary this now holds: `Workflow.parse({"modules": []})` fails
immediately with that domain-error family, stating that the workflow has no nodes.

Forward compatibility comes from explicit `format_version`, not from an older runtime
silently executing a workflow whose new semantics it does not understand.

Extensions add registered vocabulary — modules, targets, actions, their schemas — rather
than arbitrary graph grammar fields.

### 3.10 Serialization and acceptance

Canonical serialization is deterministic. Array/map ordering is stable for
byte-comparison/golden fixtures, but semantic operator order comes from
ids/ports/contracts rather than incidental JSON array order.

Acceptance:

- every supported Pipeline topology round-trips without losing ports, stateful-owner
  identity, checkpoint placement, Target/Format/resource/input references, named
  outputs, cache/effect nodes, or publish edges;
- normalize(normalize(x)) is stable;
- v1 migration followed by v2 serialization never emits v1-only structure;
- a `PipeDef` `_OUTPUT` pseudo-node migrates to top-level canonical `outputs` and is
  never emitted by v2 normalization/serialization;
- empty v1 DAGs and empty v2 workflows fail with `InvalidPipelineError` before graph
  traversal or source consumption;
- a `PipeDef` `write` module normalizes to canonical `WriteNode` rather than executing a
  legacy module;
- normal v1 loading warns/migrates during 0.x and is rejected at the 1.0 runtime
  boundary, while an offline migration utility may remain;
- GUI/CLI validation consumes the same normalized model as execution preparation;
- a structurally valid node whose runtime capability is not implemented may round-trip,
  while execution fails with a clear unsupported-capability error.

An `OperationSpec` may reference/reuse a `WorkflowDocument`, but this gameplan does not
extend the workflow format with Operations as Code source-of-truth, plan/apply/verify,
import, compatibility, deployment, or drift semantics. Those stay in
`operations-as-code.md`.

### 3.11 Reuse of the shipped graph index

R4A does not reinterpret topology from scratch. One immutable, runtime-neutral graph
index (`GraphIndex`/`GraphEdge` in `riko/types/_workflow.py`) is constructed once by
`Workflow.index` (its v1 builder `parse_pipe_def` was deleted at cutover step 5):
wire-level `edges`/`incoming`/`outgoing` carry full port identity, node-level
`order`/`dependencies`/`dependents`/`roots`/`leaves`/`outputs`/`required` carry
scheduling facts, and `cyclic` names the nodes a cycle passes through. Topology is
interpreted once, deterministically, and frozen. It lives in the definitions layer so
that `Workflow.validate()` and R4B's `ExecutionPlan` read the same index: validation
rejects a non-empty `cyclic` rather than walking the edges itself (folded in 2026-10-05;
the earlier separate `cyclic_nodes` pass is gone).

The v1 legacy artifacts the index once carried (`_OUTPUT` as a real node, verbatim
`_INPUT`/`_OTHER`/`_OUTPUT` ports, dropped orphan nodes) left with the v1 builder: the
index now indexes only canonical `Workflow`s, keeps every declared node, and stores
canonical ports, so disconnection stays a validation question (§3.9). Validation does
not reject a node no output needs: a pure off-output branch is skipped, and an
off-output write node is owned by R5C (implementation-sequence.md § R5C, repo-audit
triage 2026-10-29).

R4B's `ExecutionPlan` consumes the same structural facts
(`order`/`edges`/`dependencies`) and adds execution interpretation — resolved
implementations, resource bindings, sync/async policy. The index holds structural facts
only; execution concepts (resolved callables, portals, resource values, task groups)
never move onto it.

## 4. Observability hooks

Observability extends, rather than replaces, execution semantics.

R4B establishes the minimal execution-owned `EventSink` transport. Feature owners define
their semantic event/result payloads; this section owns ecosystem consumers/integration
rather than a second callback lifecycle.

Useful lifecycle events include:

```text
execution start/finish
node start/finish
item/batch counters
retry/disposition
resource open/close
cache hit/miss/bypass/invalidate
write/action result
publish/subscription lifecycle
checkpoint/state CAS outcome
cancellation/deadline
artifact publication
```

Optional OpenTelemetry integration consumes those events and does not become a required
runtime. Payload logging is opt-in and bounded; secrets and sensitive values are
redacted.

### Core state versus optional distributed state

Earlier drafts deferred all durable checkpointing/recovery to an optional driver. That
is superseded.

Core owns the local semantic durability contract:

```text
FeedState
StateKey / StateRecord
StateStore / AsyncStateStore
CAS-only mutation
checkpoint boundaries
stateful-owner restore/cleanup
identity/generation/idempotency
```

Optional execution drivers may add **distributed coordination mechanics** such as worker
ownership, partition assignment, or remote state-store implementations, but they must
project the same core state semantics. They do not introduce a parallel checkpoint type
or change recovery meaning.

Backpressure/buffering boundaries and bounded concurrency should be inspectable in
execution plans. Finite windows may be ordinary operators where useful; distributed
stream processing is not implied.

## 5. Integrations and connectors

Integration and connector design follows [connectors.md](connectors.md): protocols and
dependencies live in optional packages unless they are broadly useful, small, and
deterministic enough for core.

Useful adapter categories:

```text
file-like / iterable / async iterable
stdin/stdout
subprocess streams
HTTP / object storage / transfer protocols
mail / brokers
provider-specific sessions
Singer/RDP bridges
```

Source/target interoperability includes:

- standardized discovery/config;
- schema/metadata when available;
- declared `Context` resource requirements;
- execution-owned session lifecycle;
- source/target provenance;
- explicit acknowledgement/delivery semantics;
- incremental source state represented through common `FeedState` / `StateStore`.

Singer compatibility maps Singer STATE to the common core state model; RDP may project
it for wire interchange but does not become a second checkpoint owner.

Multi-destination broadcast uses the shared Publisher/Subscription/fanout contract when
the graph actually broadcasts. Multiple independent WriteNodes are ordinary explicit
graph effects. Multi-source fan-in uses `union`/`merge` semantics from execution/fanout
owners.

Provider-native operation import/export/deployment adapters are specialized provider
extensions and follow `provider-integrations.md`; their common normalized
operation/compatibility model remains owned by `operations-as-code.md`.

## 6. Experimental execution drivers

Optional drivers are allowed only after the local semantic contracts are stable.

A driver accepts a validated/prepared Pipeline definition or execution plan and reports
normalized outcomes. It must not reinterpret:

```text
graph topology
module/effect semantics
resource ownership
identity/generation
checkpoint restore position
StateStore CAS
idempotency keys
retry/disposition semantics
fan-out ordering/lifecycle
```

Possible experiments:

- reference local driver over private SyncExecution/AsyncExecution;
- process-pool execution for explicitly process-safe nodes;
- remote worker/scatter-gather for eligible stateless or checkpoint-safe scopes;
- artifact transfer across explicit durable boundaries.

Per-node execution/adaptation hints may optimize particular callables, but ordinary
users should not need to hand-annotate every node. Pipeline-wide execution settings
remain expressed through the common `with_execution(...)` contract.

Non-goals for initial drivers:

```text
hosted scheduler service
workflow database as a core requirement
automatic cloud deployment
transparent execution of arbitrary installed modules on untrusted workers
generic distributed locks/leases in core
exactly-once claims
```

An Operations as Code external deployment target is not automatically a §6 execution
driver. If a GitHub Action, RMM, or Azure Automation job runs a generated artifact out
of process, deployment and run-boundary semantics come from `operations-as-code.md`,
`provider-integrations.md`, and `orchestration.md` respectively.

## 7. Visual tooling and 1.0 ecosystem readiness

A GUI is a separate consumer of exported module/workflow contracts. It should generate
palette, forms, validation, graph views, and help from static catalog/schema data and
execute only through the same service/API paths as Python/CLI.

The GUI must understand:

```text
StreamEdge / PublishEdge
positional + semantic ports
split/route branches
SubscribeNode
read/write/action/cache nodes
loop scopes
checkpoint boundaries
resource/Target/Format/input references
stored workflow outputs
```

It does not need private execution objects to render or validate a workflow.

An Operations as Code/control-plane UI may additionally render `OperationSpec`,
`OperationPlan`, compatibility, approvals, deployments, and drift by consuming
`riko-ops` service contracts. Those are not added to Core's workflow/GUI contract here.

The ecosystem side of 1.0 readiness includes:

- documented module/workflow/plugin contracts;
- compatibility/conformance tests;
- external plugin proof;
- external workflow consumer proof;
- recipe fixtures;
- persisted-workflow migration/cutoff policy;
- benchmark/regression evidence.

Internal Python API compatibility/removal policy and release-package gating remain owned
by [release-readiness.md](release-readiness.md). In particular, target execution
configuration is `with_execution(...)`, not `with_config(executor=...)`.

Do not use this ecosystem plan to settle public/private import-tier cleanup; that work
is maintained separately in the API-surface/release documents.

## 8. Prior-art conclusions

The useful ideas survive, but they map onto the reconciled architecture:

| Project | Borrowed idea | Riko destination | Not copied |
|---|---|---|---|
| Pypes | graph of black-box components / named ports | module/workflow contracts | Stackless/Python-2 runtime assumptions |
| Mario | explicit stream/resource lifecycle | Resource/execution/connector lifecycle | byte-pump as primary data model |
| RssPercolator | async multi-source/multi-destination feeds | connectors + fan-out | feed-specific core runtime |
| Plagger | plugins + declarative recipes | `plugin-ecosystem`/`workflow-v2` | implicit global hooks |
| Turtle | composition/execution boundary + scatter/gather | optional `execution-drivers` | cloud-first runtime / downloaded-code execution |
| node-machine | machine-readable definitions | `module-contract`/`visual-tooling` | overlapping invocation/control APIs |
| Bonobo | explicit injectable services/resources | Context/Resource declarations | service-container-centric architecture |
| petl | targeted table/data-quality primitives | selective high-value modules | full table algebra/dataframe engine |
| Singer | source/target/schema/state interoperability | connectors + core FeedState/StateStore + RDP projection | replication protocol as Riko's primary model |
| Streamz | backpressure/live branching/windows | execution/fan-out metadata/operators | reactive push framework replacing iterator core |
| Bytewax | durable keyed state/recovery + distributed workers | core state semantics + optional distributed driver mechanics | distributed engine/worker coordination in core |
| FastPipe | explicit concurrency/adaptation choices | execution planning / optional node hints | low-level concurrency as primary user API |

### Non-goals

Unless product direction changes materially, prefer adapters/drivers rather than
absorbing:

- distributed worker coordination/partition ownership;
- cluster deployment/hosted workflow management;
- Streamz-style complete reactive dataframe semantics;
- petl-style comprehensive relational/table algebra;
- Singer's complete connector/replication ecosystem;
- Bonobo-style service-container-centric application architecture;
- concurrency primitives as the primary user-facing abstraction.

Durable local checkpoint/recovery is **not** on this non-goal list; its semantic
contract is core.

### Product test

> Does this make Riko better at expressing, inspecting, or executing
> configuration-driven record-stream transformations, or mainly reproduce infrastructure
> another project specializes in?

If the latter, prefer an adapter/driver or higher ecosystem package.

### Dependency ordering

```text
core identity / Context / Resource foundations
    ↓
canonical Pipeline + Workflow v2 definition
    ↓
private execution
    ↓
module/plugin contracts + runtime feature implementations
    ↓
observability/adapters/drivers/GUI consumers
```

Forward runtime dependency order is owned by `implementation-sequence.md`; the slices
below specialize that foundation rather than form a competing core sequence.

## Slices

<!-- planning-slices: Generated by `manage codegen --planning`. Do not edit manually. -->
| Slice | Lands with | Status |
| --- | --- | --- |
| [module-contract · Module contract](#slices) |  | Planned |
| [module-definitions · Context-local module definitions](#slices) |  | Deferred |
| [plugin-ecosystem · Plugin ecosystem](#slices) |  | Planned |
| [workflow-v2 · Canonical Workflow v2](#slices) | extensibility.module-contract | Planned |
| [node-lifecycle-events · Execution and node lifecycle payloads](#slices) |  | Planned |
| [observability · Observability integrations](#slices) |  | Planned |
| [integrations · Integrations and connectors](#slices) |  | Planned |
| [execution-drivers · Experimental execution drivers](#slices) |  | Planned |
| [visual-tooling · Visual tooling](#slices) |  | Planned |
| [external-packages · Extensions outside core](#slices) |  | Planned |
| [preview · Preview to a node](#slices) |  | Planned |
| [dry-run · Dry run](#slices) |  | Planned |
| [one-store-kind · One workflow-store kind](#slices) |  | Deferred |
| [thread-safe-registration · Thread-safe registration](#slices) |  | Planned |
<!-- /planning-slices -->

**module-contract: Module contract.** One self-describing module definition for
validation, docs, CLI and GUI inspection, plugin discovery, and execution planning,
with configuration JSON Schema, declared ports, and catalog export. Decorator metadata,
`describe_module`, and the derived catalog have shipped; the configuration schemas
arrive with typed module configuration.

Earlier notes call it E1.

**module-definitions: Context-local module definitions.** Context-local module
definitions, `with_module()`, and child-Context shadowing are unscheduled. The target
semantics stay in [execution-semantics.md](execution-semantics.md) §Context and
resources and [module-registry.md](module-registry.md). Revive it when one process must
run two implementations of one module name at once, such as concurrent tenants or tests
that cannot use the global `register()`/`reset()` tier.

**plugin-ecosystem: Plugin ecosystem.** Conflict policy, provenance, isolated load
failures, compatibility checks, and allow/deny policy on top of the shipped entry-point
registries, which already discover external modules and targets.

Earlier notes call it E2.

**workflow-v2: Canonical Workflow v2.** The canonical model, normalization, structural
validation, and deterministic serialization have shipped. What remains needs module and
target contract metadata: undeclared-port and fan-in checks, registered conf, params,
and target configuration checks, and format inference from a locator.

Earlier notes call it E3.

**node-lifecycle-events: Execution and node lifecycle payloads.** Execution start and
finish, node start and finish, and per-node input/output counts and active/wait time,
as aggregate per-node counters plus lifecycle events on the one `EventSink`, with the
no-op default so they cost nothing unobserved; [events.md](events.md) §7 lists the
taxonomy. Observability waits on it, since node-level traces are what it exports.

**observability: Observability integrations.** Ecosystem consumers of the execution
event transport, such as optional OpenTelemetry, with bounded, redacted payload logging.

Earlier notes call it E4.

**integrations: Integrations and connectors.** Adapter packages that follow the
connector contracts and keep their protocol dependencies optional.

Earlier notes call it E5.

**execution-drivers: Experimental execution drivers.** Optional drivers that run a
validated plan without changing local semantics, once state, checkpoint, and fan-out
contracts are stable.

Earlier notes call it E6.

**visual-tooling: Visual tooling.** A GUI consumes exported module/workflow contracts
only.

Earlier notes call it E7.

**external-packages: Extensions outside core.** Provider integrations ship as separate
packages, `riko-microsoft` and `riko-ai`, that plug into riko through its entry-point
seam without landing in core. The [Autopilot provisioning](autopilot-provisioning.md)
scenario is the first `riko-microsoft` proof; `riko-ai`'s inference contract is owned by
[ai-inference.md](ai-inference.md). Before Core 1.0 freezes the extension surface, at
least one plugin outside Core proves it with no core edit: entry-point module
registration, a declared `Resource` dependency, a sync-only or async-only
implementation adapted in the opposite execution mode, an external
`Publisher`/`Subscription` or `StateStore`, and generated discoverability
(`module-enums.fluent-discoverability`) that includes the extension and contains no
removed `Sinks`/legacy-module surface. Operations as Code may add a second ecosystem
proof but does not replace this one: Core 1.0 stays extensible without `riko-ops`.

Earlier notes call it P14.

**preview: Preview to a node.** Run a workflow up to a selected node and read a bounded
sample there without running downstream nodes, truncating the graph to the node and its
ancestors before planning, and refusing or stubbing upstream write and action nodes.
[execution-semantics.md](execution-semantics.md) owns the semantics; it waits
on R5C's `WriteNode`/`ActionNode` and module-contract's side-effect classification.

**dry-run: Dry run.** An `ExecutionSettings` knob that plans and walks a workflow
without performing its writes or actions, never a `Context` mode;
[execution-semantics.md](execution-semantics.md) owns the semantics. It waits on the
same R5C nodes and side-effect classification as preview.

**one-store-kind: One workflow-store kind.** An adapter `ModuleStore` wraps a
`DocumentStore`, so `WorkflowResolver` keeps one store slot instead of
`module_store`/`document_store`, as [module-registry.md](module-registry.md) §Open ideas
describes.
Deferred: nothing needs it. Revive it when a third workflow-store kind arrives or the
resolver's two slots and their module-first precedence get in the way.

**thread-safe-registration: Thread-safe registration.** Make registering safe while
other threads resolve or run workflows. Today `ModuleRegistry` register/replace and the
resolver's resolved-workflow cache race an in-flight build: the cache checks the
registry generation only on read (`_resolve_cached_flow` in
`riko/runtime/_workflow_resolver.py`) and stores a freshly built wrapper unguarded. A
build that started before a module registration can therefore publish its old wrapper
under the new generation, and a later unseeded run of that workflow reports a missing
seed. Until then, `register_module`, `register_target`, and `register_workflow_store`
document registration as not thread-safe, like `temporary_registrations`. No tripwire: a
threaded race is not a deterministic probe.

---

## 24. Module registry and plugins

The P8 registry/resolver seam is shipped and retained. Current work should build on:

```text
ModuleRegistry
WorkflowResolver
PipeResolver
entry-point registration
```

Unqualified/built-in namespace reservations and `pipe_` / `pipe:` pipeline-name
reservations must be validated deterministically rather than accepted into a registry
slot that can never resolve.

One-sided module implementations remain valid because execution adapts the missing mode:

```python
@processor
def pipe(item, **kwargs): ...


register(ModuleDefinition(name="example.normalize", sync_pipe=pipe))
```

or:

```python
@processor
async def pipe(item, **kwargs): ...


register(ModuleDefinition(name="example.lookup", async_pipe=pipe))
```

Supplying both sync and async implementations is an optimization when they genuinely
differ, not a parity requirement.

`register_target` returns the registered class (landed with the `riko.ext`
extension-point layout), so `@register_target` is the one-line registration form;
explicit opt-in per class remains the supported alternative to subclass-hook
auto-registration (see §3.3).

## 25. Operation packs and extension registration

Operations as Code creates an additional ecosystem consumer without moving operation
semantics into Core. `operations-as-code.md` remains authoritative for `OperationSpec`,
`OperationPlan`, validate/plan/apply/verify, import/compatibility/deployment, and drift.

A provisional installed-package seam may expose version-controlled operation
definitions:

```toml
[project.entry-points."riko.operations"]
example = "riko_example.operations:definitions"
```

This gameplan owns the **registration mechanics** only. The provider returns
references/serialized operation definitions accepted by `riko-ops`; it does not define
another operation model.

Requirements:

- deterministic operation ID collisions and package/version provenance;
- lazy discovery without opening provider sessions;
- no credential material in package definitions;
- loading a pack never executes an operation or installs remote code;
- compatibility/API-version mismatch is reported before planning;
- operation-pack dependencies may reference provider/capability IDs but do not bypass
  capability discovery/policy;
- external operation packs require no edit to `nerevu/riko` Core.

Provider importer/deployer implementations register through the plugin that ships their
integration; `provider-integrations.md` owns those provider-specific contracts. CLI
operation commands register through `riko.commands`; `cli.md` owns that adapter surface.

Before freezing `riko.operations` as public, prove it with at least one external pack
and one cross-provider scenario. If the proof shows ordinary package/resource registries
are sufficient, reuse them rather than adding a redundant registry.

## Prior-art sources

Research sources retained by this plan:

- Pypes, Mario, RssPercolator, Plagger, Turtle, node-machine;
- Bonobo, petl, Singer, Streamz, Bytewax, FastPipe;
- Python packaging plugin/entry-point specifications;
- JSON Schema;
- OpenTelemetry Python.

Related issues include plugin discovery, benchmarks, pipeline format, GUI, protocol
adapters, and operation-pack distribution.
