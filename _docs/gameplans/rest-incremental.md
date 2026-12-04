# REST & incremental source gameplan

## 1. Mission

Add a richer declarative REST-source layer to Riko with first-class pagination,
authentication references, dependent endpoints, incremental cursors, source-side filter
pushdown, and explicit source state.

The objective is not to turn Riko into a warehouse-loading framework. The objective is
to make REST acquisition as composable and configuration-driven as Riko's transformation
pipes while preserving Riko's existing record-stream model.

This plan is informed particularly by dlt's `rest_api` source, Singer's tap/state
conventions, and Riko's connector and monitoring plans.

Tabular conversion is intentionally **not** specified here. Pandas, Arrow, and Polars
boundaries are owned by `tabular-interop.md` and the single-Pipeline batch contract in
`execution-semantics.md`.

## 2. Positioning

```text
dlt
    declarative extraction, schema normalization, incremental state, destination loading

Singer
    interoperable tap/target protocol and replication state

riko
    configurable record-stream processing, branching, joins, feed/web processing,
    sync/async/local-parallel execution
```

Riko should borrow strong source-side ideas without adopting destination-centric schema
loading as its primary abstraction.

## 3. Relationship to existing gameplans

This gameplan extends `connectors.md`.

`connectors.md` remains authoritative for:

* integration boundaries;
* credential references and secret resolution;
* HTTP session lifecycle;
* source resolver contracts;
* response metadata and size/redirect limits;
* optional protocol and SaaS integrations.

This plan owns higher-level **REST collection semantics** built on top of that
transport.

`execution-semantics.md` is authoritative for `FeedResult`, `FeedState`, `StateStore`,
`StateKey`, checkpoint/CAS behavior, identity/generation, and execution-owned resource
lifecycle. `feed-monitoring.md` owns monitoring-specific observation/change/dedupe
policy and the generic `Change` / `ChangeFeedSemantics` change-feed envelope. This plan
defines how REST requests and responses encode/decode source cursors and push
source-supported filters; REST cursor and change state must use those shared contracts
rather than defining a second `SourceCheckpoint` system or a second change model.

`tabular-interop.md` remains authoritative for Pandas/Arrow/Polars conversion.

## 4. Non-goals

Do not add to core:

* automatic warehouse table creation as the primary output model;
* destination-specific schema migration;
* a Singer-compatible process protocol unless separately justified;
* embedded plaintext secrets in serialized pipeline configuration;
* a second HTTP client stack;
* a monolithic `fetch` function that guesses every API convention;
* provider-specific change-feed semantics in this plan;
* DataFrame/Arrow conversion semantics in this plan;
* a REST-specific persistence/checkpoint protocol.

## 5. REST source plan

Represent REST acquisition declaratively and separately from execution.

```python
@dataclass(frozen=True, slots=True, kw_only=True)
class RestSourcePlan:
    base_url: str
    path: str
    method: Literal["GET", "POST"]
    params: Mapping[str, JsonValue]
    headers: Mapping[str, str]
    credential: str | None
    data_path: str | None
    paginator: PaginatorPlan | None
    incremental: IncrementalPlan | None
    source_filter: SourceFilterPlan | None
    dependencies: tuple[EndpointDependency, ...]
```

The plan is serializable, inspectable, and fingerprintable. Credentials remain
references resolved through declared `Context` resources and execution-owned connector
sessions.

## 6. First-class REST source

REST is a first-class Riko module rather than an overload of RSS-oriented `fetch`:

```python
pipeline = Pipeline.from_module(
    "rest", conf={"base_url": "https://api.example.com/", "path": "events"}
)
```

Serialized form:

```json
{"type": "rest", "conf": {"base_url": "https://api.example.com/", "path": "events"}}
```

A resolver-backed `source`/`fetchauto` entry point may still select the same REST
service when connector architecture is available, but the canonical Python/serialized
module is `rest`. Existing RSS `fetch` semantics must not change silently.

The same definition runs under sync or async execution; do not create separate public
`SyncPipe`/`AsyncPipe` REST APIs.

## 7. Response record selection

Support configured extraction from common REST envelopes:

```json
{
  "results": [...],
  "paging": {"next": "..."}
}
```

```python
"data_path": "results"
```

Requirements:

* one normalized path traversal implementation;
* explicit missing-path behavior;
* object payloads may emit one record;
* arrays emit records lazily where parser support permits;
* response metadata stays in `FeedResult.metadata`/item observation rather than being
  merged into each user record.

## 8. Pagination vocabulary

Common pagination should require no custom Python.

Initial strategies:

```text
next_url
page_number
offset_limit
cursor_param
header_link
```

Examples:

```python
"paginator": {
    "type": "next_url",
    "path": "paging.next",
}
```

```python
"paginator": {
    "type": "page_number",
    "param": "page",
    "start": 1,
    "stop_when": "empty",
}
```

Requirements:

* next URLs obey configured origin policy;
* page/record maxima are configurable;
* repeated-cursor detection prevents loops where the pagination strategy defines
  comparable cursor identity;
* cancellation closes active response/session resources;
* pagination state is observable;
* a paginator cannot silently override auth or other security-sensitive configuration.

GraphQL-over-HTTP endpoints (added 2026-10-04 for the M3 monthly-invoicing release,
which reads SuperOps `getAssetList`) are ordinary REST sources: a `POST` whose JSON body
carries `query` and `variables`. `page_number`, `offset_limit`, and `cursor_param` may
therefore target a body variable path (for example
`"in": "body", "param": "variables.input.page"`) instead of a query parameter, and
`stop_when` may read a response path such as `data.getAssetList.listInfo.hasMore`.
GraphQL needs no separate source module or paginator family.

An opaque incremental resume token is **not** automatically a pagination cursor and must
not be compared merely to detect a loop. Pagination and source-resume state may be
distinct.

## 9. Authentication references

REST configuration references connector credentials:

```python
"credential": "apis/github"
```

Provider-facing lifecycle such as OAuth status/refresh/revoke belongs to
`provider-integrations.md`; storage/resolution of credential material belongs to
`connectors.md`.

The REST source consumes a declared resolved credential/session resource and must not
implement a parallel secret or token store.

## 10. Incremental extraction

Incremental extraction answers:

> Which cursor should the next REST request use after the previous successful handoff?

Example:

```python
"incremental": {
    "cursor_path": "updated_at",
    "initial_value": "2026-01-01T00:00:00Z",
    "request_param": "since",
}
```

The candidate cursor is represented as source state using the common `FeedState` /
`StateStore` contract. It is not written through a REST-specific checkpoint API.

Rules:

* derive a candidate cursor while processing responses;
* final finite-source state becomes committable only after `FeedResult.items` completes
  successfully;
* infinite/repeated polling uses explicit incremental checkpoint boundaries;
* comparison semantics (`max`, ordered token, opaque cursor) are explicit;
* equal-cursor records require a tie-break strategy when ordering is not strict;
* initial/full-refresh behavior is explicit;
* cursor state is backend-serializable and inspectable;
* a failed page/handoff cannot move committed state past unprocessed records;
* state mutation uses the shared CAS contract and conflicts propagate rather than
  silently reloading/rerunning;
* when the source returns a terminal/batch resume cursor, that cursor remains a
  candidate until every required record through that response boundary has completed
  durable handoff.

### 10.1 Opaque cursor rule

For `opaque_token`, REST machinery may only:

```text
extract token from configured response location
→ store token as JsonValue in FeedState
→ inject the same logical token into the configured next/resume request location
```

Generic code must not:

```text
increment the token
parse an embedded timestamp/offset
numerically compare it
lexicographically compare it
infer ordering from its string/JSON representation
canonicalize it into a different semantic value
```

If request serialization necessarily turns structured JSON into a transport
representation such as a query string, the source adapter owns that reversible encoding.
The `FeedState` checkpoint still stores the source-level JSON value.

This directly follows the opaque cursor lifecycle owned by `feed-monitoring.md`.

## 11. Cursor strategies

Support multiple source-position patterns:

```text
monotonic_value
    numeric or timestamp max cursor

opaque_token
    server-issued resume token; round-trip only, never generically ordered

compound
    timestamp + stable-id tie breaker

page_checkpoint
    page/offset only when the API guarantees stable paging
```

Compound example:

```json
{
  "updated_at": "2026-08-09T12:00:00Z",
  "id": 4821
}
```

This avoids loss when several records share the same boundary timestamp.

`opaque_token` deliberately has fewer generic operations than `monotonic_value` or
`compound`. A source can expose replay/order guarantees through `ChangeFeedSemantics`;
they must not be guessed from the token.

## 12. Source-side filter pushdown

A REST source may support server-side filtering that reduces records before transfer.
Treat this as an acquisition optimization/selection contract, not as a replacement for
Riko's ordinary `filter` pipe.

Possible configuration:

```python
"source_filter": {
    "strategy": "query",
    "params": {
        "status": "open",
        "updated_since": {"cursor": True},
    },
}
```

or when the API requires a structured POST body:

```python
"source_filter": {
    "strategy": "json_body",
    "body": {
        "selector": {...},
    },
}
```

Rules:

* filtering is used only when the upstream API explicitly supports equivalent semantics;
* the source filter is serializable/inspectable in the plan;
* GET query, POST body, header, or provider-specific named strategies may be supported
  by adapters;
* the source adapter owns the syntax and validates which fields/operators are supported;
* filter pushdown may reduce acquisition cost but must not silently change the logical
  workflow result compared with the declared source-selection semantics;
* the adapter distinguishes a snapshot selection (a stable membership predicate such
  as `tenant_id=123` for which the provider guarantees a complete listing) from an
  incremental selection (a cursor, watermark, or change-window predicate such as
  `updated_since=...`, which establishes no complete membership); the presence of
  `source_filter` alone never implies snapshot completeness
  ([feed-monitoring.md § 9.3](feed-monitoring.md#93-tombstones));
* security-sensitive request fields cannot be introduced through an unvalidated filter;
* a provider-specific executable filter language is not promoted into generic Riko core;
* downstream `pipeline.filter(...)` remains available for transformations that cannot or
  should not be pushed to the source.

The plan/introspection layer should distinguish:

```text
source filter
    executed by the upstream API before records reach Riko

pipeline filter
    executed by Riko after acquisition
```

For change feeds, a source-side filter narrows which source changes are observed. The
adapter must document whether changing that filter invalidates/requires resetting the
existing `FeedState` checkpoint.

## 13. Dependent endpoints

One REST resource may parameterize another:

```text
GET /issues
    ↓ each issue.number
GET /issues/{number}/comments
```

Declarative shape:

```python
{"name": "comments", "endpoint": {"path": "issues/{resources.issues.number}/comments"}}
```

Map this to existing Riko topology rather than a second execution engine:

```text
parent records
→ bounded flat-map dependent request
→ child records
```

Requirements:

* dependency edges appear in workflow introspection;
* bounded async concurrency is reused;
* parent identity/provenance can be projected into child metadata when configured;
* child generation is deterministically derived from parent/source identity;
* N+1 behavior is visible in plans/metrics;
* rate/concurrency limits are explicit;
* dependencies serialize in `WorkflowDocument`s (workflow documents).

## 14. Request rate limits and backpressure

REST request concurrency is distinct from downstream CPU parallelism.

```python
"requests": {
    "concurrency": 10,
    "rate": 5,
    "per": 1.0,
}
```

Requirements:

* reuse bounded execution concurrency;
* honor `Retry-After` where appropriate;
* expose throttling metrics;
* reuse execution-owned sessions rather than opening one per item;
* cancellation stops queued requests;
* retries are bounded and policy-driven;
* retry reuses the same execution-derived idempotency/provenance identity where the HTTP
  operation is side-effecting.

Generic retry semantics remain aligned with execution/orchestration contracts; this
section only specializes HTTP rate-limit behavior.

## 15. Schema observations

REST acquisition may report observed record shape for diagnostics:

```text
field presence statistics
type observations
schema fingerprint
schema drift event
optional JSON Schema validation hook
```

Strict schema validation/drift policy remains with the schema/HigherGov plans. REST
sources must not automatically mutate warehouse schemas.

## 16. Source versus transformation responsibilities

```text
REST source owns
    HTTP request
    declared credential/session resource use
    pagination
    REST cursor extraction/transport encoding
    response record extraction
    supported source-filter pushdown

execution/state contract owns
    FeedResult / FeedState
    StateStore CAS
    persisted source position
    opaque cursor semantic rules
    checkpoint boundaries
    identity / generation
    commit ordering

monitoring owns
    Change / ChangeFeedSemantics
    dedupe
    change detection
    observation policy

Riko pipes own
    filtering after acquisition
    mapping
    joins
    explicit fan-out
    enrichment
    aggregation
    validation hooks
    anomaly/change processing

tabular-interop owns
    Pandas / Arrow / Polars boundaries

sink/connectors own
    destination protocol and delivery semantics
```

## 17. dlt/dltHub lessons

Borrow from dlt:

* declarative REST resources;
* paginator strategy vocabulary;
* dependent endpoint resources;
* incremental cursor configuration.

Its broad Python/tabular input ergonomics are relevant, but implementation belongs in
`tabular-interop.md`, not this REST plan.

Borrow from dltHub conceptually:

* deployment/scheduling belongs above the extraction library;
* persisted source state should survive scheduled runs when a persistent `StateStore` is
  configured.

Do not copy destination/schema-loading as Riko's primary execution model.

## 18. Singer lessons

Borrow:

* explicit replication/source state;
* clean source/destination capability separation;
* resumability expectations.

Do not require newline-delimited Singer messages or tap/target subprocess boundaries for
ordinary in-process execution.

## 19. Interaction with monitored and change feeds

Periodic incremental REST source:

```text
periodic finite poll
→ REST cursor extraction
→ FeedState / StateStore lifecycle
→ optional dedupe / changed
→ anomaly / filter
→ explicit fan-out
```

Repeated acquisition uses the shared poll vocabulary:

```python
Pipeline.poll(source, interval=60)
```

REST-backed change feed:

```text
resume from shared FeedState checkpoint
→ REST request/response cursor encoding
→ normalize source changes into Change
→ apply declared ChangeFeedSemantics
→ dedupe/routing/changed
→ durable handoff
→ CAS-commit source state
```

If an API has a reliable cursor, dedupe may still be required when the source declares
`replay="possible"`. If the source version changes, `changed()` may still suppress a
business-level event when selected business fields did not change.

Incremental extraction, source-emitted change identity, and business change detection
are not synonyms.

## 20. Interaction with workflow documents

REST plans, paginator configuration, endpoint dependencies, cursor configuration, and
source-filter pushdown are serializable in full `WorkflowDocument`s.

Dependency extraction should report:

```text
external HTTP origins
credential references
parent REST resources
dependent endpoint edges
stateful owner/checkpoint identities
source-filter strategy
```

Compiled Python must retain equivalent source semantics.

## 21. Tabular interoperability

REST remains record-oriented by default. Batch mode is enabled through the ordinary
`Pipeline` contract rather than REST-specific frame conversion or a parallel
`BatchPipe`:

```python
pipeline = Pipeline.from_module("rest", conf=conf, batch=True, batch_size=1000)
```

The negotiated representation/backend and Pandas/Arrow/Polars conversion details belong
to `tabular-interop.md` / `execution-semantics.md`.

## 22. Observability

Emit metrics/events for:

* requests attempted/succeeded/failed;
* pages fetched;
* records emitted;
* source-filter strategy and whether pushdown was applied;
* retries and rate-limit delay;
* candidate cursor before/after;
* state/checkpoint commit outcome through the shared `StateStore` layer;
* dependent-resource request count;
* response bytes;
* schema fingerprint changes.

Opaque cursor values may be sensitive/provider-specific; events should prefer
fingerprints or redacted summaries when logging full cursor values is not safe or
useful.

Tabular materialization metrics belong to `tabular-interop.md`.

Never expose authorization headers or credential values.

## 23. Testing strategy

Required deterministic fixtures:

1. JSON object source;
2. array source;
3. nested `data_path` extraction;
4. next-URL pagination;
5. page-number pagination;
6. offset/limit pagination;
7. repeated pagination-cursor loop detection;
8. bearer/API-key credential resolution without serialized secret;
9. monotonic timestamp cursor resume using `FeedState` / `StateStore`;
10. compound timestamp/id tie handling;
11. opaque JSON/string cursor round-trips without generic comparison/coercion;
12. source-issued terminal cursor remains uncommitted after failed handoff;
13. query-parameter filter pushdown;
14. structured POST-body filter pushdown;
15. pushdown plan remains distinct from downstream `filter`;
16. changed source filter detects/documented checkpoint-reset requirement where
    applicable;
17. CAS conflict leaves committed state unchanged and propagates;
18. dependent parent/child endpoint execution;
19. bounded child-request concurrency;
20. `Retry-After` / rate-limit behavior;
21. serialized workflow compiles and preserves REST semantics;
22. an expired or source-invalidated cursor follows the documented reset path and never
    degrades into a silent full refresh, and an unchanged response (conditional fetch
    or equal cursor) commits observation metadata without moving a derived cursor,
    while a source-issued opaque token is still stored as returned.

Frame/batch representation tests live in `tabular-interop.md`.

## 24. Phases

<!-- planning-slices: Generated by `manage codegen --planning`. Do not edit manually. -->
| Slice | Lands with | Status |
| --- | --- | --- |
| [source-plan · REST source plan](#24-phases) | R11.read-only | Planned |
| [rest-module · First-class REST module](#24-phases) | R11.read-only | Planned |
| [record-selection · Response record selection](#24-phases) | R11.read-only | Planned |
| [pagination · Pagination strategies](#24-phases) | R11.read-only | Planned |
| [credential-references · Connector credential references](#24-phases) | R11.read-only | Planned |
| [incremental-cursors · Incremental cursor extraction](#24-phases) |  | Planned |
| [cursor-strategies · Compound and opaque cursor strategies](#24-phases) |  | Planned |
| [filter-pushdown · Source-side filter pushdown](#24-phases) |  | Planned |
| [dependent-endpoints · Dependent endpoints](#24-phases) |  | Planned |
| [rate-limits · Request rate limits and backpressure](#24-phases) |  | Planned |
| [schema-observations · Schema observations](#24-phases) |  | Planned |
<!-- /planning-slices -->

**source-plan: REST source plan.** The serializable, inspectable, and fingerprintable
`RestSourcePlan` that describes REST acquisition apart from execution, with credentials
kept as references.

Earlier notes call it R0.

**rest-module: First-class REST module.** The `rest` module, canonical in Python and in
serialized form, that runs one definition under sync or async execution and leaves the
RSS `fetch` module unchanged.

Earlier notes call it R1.

**record-selection: Response record selection.** One `data_path` traversal that selects
records from common response envelopes, with explicit missing-path behavior and
response metadata kept out of user records.

Earlier notes call it R2.

**pagination: Pagination strategies.** The `next_url`, `page_number`, `offset_limit`,
`cursor_param`, and `header_link` paginators, including GraphQL body-variable
pagination, with origin policy, maxima, and repeated-cursor detection.

Earlier notes call it R3.

**credential-references: Connector credential references.** REST configuration names a
connector credential and consumes the resolved credential or session resource, with no
parallel secret or token store.

Earlier notes call it R4.

**incremental-cursors: Incremental cursor extraction.** Derives a candidate cursor from
responses and stores it as `FeedState` through `StateStore`, committable only after a
successful handoff, under the opaque-cursor rule.

Earlier notes call it R5.

**cursor-strategies: Compound and opaque cursor strategies.** The `monotonic_value`,
`opaque_token`, `compound`, and `page_checkpoint` source-position patterns, so shared
boundary timestamps lose no records.

Earlier notes call it R6.

**filter-pushdown: Source-side filter pushdown.** Serializable source filters the
upstream API executes before transfer, kept distinct from the `filter` pipe and from
snapshot completeness.

Earlier notes call it R6a.

**dependent-endpoints: Dependent endpoints.** One REST resource parameterizing another,
mapped onto ordinary bounded flat-map topology with deterministic child provenance and
visible N+1 behavior.

Earlier notes call it R7.

**rate-limits: Request rate limits and backpressure.** Bounded request concurrency and
rate, `Retry-After` handling, throttling metrics, and execution-owned sessions reused
across requests.

Earlier notes call it R8.

**schema-observations: Schema observations.** Field-presence, type, and fingerprint
observations reported for diagnostics and drift integration, never mutating a
destination schema.

Earlier notes call it R9.

## 25. Definition of done

1. Common REST APIs can be ingested without custom pagination loops.
2. `Pipeline.from_module("rest", ...)` and `{"type":"rest", ...}` are the canonical
   module forms.
3. Credentials remain references resolved through declared resources.
4. REST cursor state uses `FeedState` / `StateStore` and commits only at valid lifecycle
   boundaries.
5. Opaque source cursors round-trip without generic interpretation/comparison.
6. Compound cursors prevent timestamp-boundary data loss where configured.
7. Source-supported filters can be pushed into REST acquisition without replacing Riko's
   downstream filter semantics.
8. REST-backed change feeds normalize into `Change` / `ChangeFeedSemantics` owned by
   `feed-monitoring.md` rather than defining another event model.
9. Dependent endpoints are represented as ordinary Riko topology with deterministic
   provenance.
10. REST request concurrency and rate limits are bounded and observable.
11. REST source configuration works in Python and `WorkflowDocument`s.
12. Pandas/Arrow/Polars behavior is referenced, not duplicated, from
    `tabular-interop.md`.
13. Riko remains a record-processing library rather than a destination-first loader.
