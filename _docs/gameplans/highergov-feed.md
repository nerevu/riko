# HigherGov feed gameplan

> **Provenance.** Authoritative detail for the HigherGov-first production path and the
> Feed/schema integration it depends on. Core execution semantics are owned by
> [execution-semantics.md](execution-semantics.md), callable-node behavior by
> [callable-pipes.md](callable-pipes.md), and tabular boundaries by
> [tabular-interop.md](tabular-interop.md).

## Mission

Ship Riko's first production use — the HigherGov ingestion pipeline — by implementing a
reusable vertical slice of the eventual architecture rather than the whole protocol
stack. The path combines:

1. HigherGov schema contracts and drift detection;
2. mode-neutral callable `Pipeline` nodes for bounded concurrent I/O;
3. existing pandas transformations where vectorization is still the right tool;
4. Feed-native async sources/results where incremental I/O matters;
5. explicit SQL/Airtable/Pipedrive durable boundaries.

HigherGov is an application consumer of the core execution/state/batch contracts. It
must not freeze transitional `SyncPipe` / `AsyncPipe` behavior into the target
architecture.

## HigherGov critical path

Issue #176 moves schema work into the HigherGov minimum viable integration. HigherGov
should not begin bulk transformation, scraping, or API processing until the applicable
ingestion boundary has been checked against a version-controlled contract. The issue
covers HigherGov CSV/API/scrape output and Airtable metadata, including distinguishing
an empty field from a removed field.

The target critical path is:

```text
HigherGov acceptance fixtures
→ schema contracts and drift detection
→ callable Pipeline nodes
→ HigherGov bounded-concurrency integration
→ Feed-native streaming where useful
→ shared state/batch/RDP projections as later needs require
```

RDP remains an interchange/protocol projection; it does not need to block this
application vertical slice.

## Core execution shape

HigherGov code should be written against the final mode-neutral Pipeline definition:

```python
pipeline = (
    Pipeline()
    .map(processor)
    .with_execution(executor="thread", concurrency=workers, ordered=False)
)

result = pd.DataFrame(list(pipeline(dataframe.to_dict("records"))))
```

For an expanding callable:

```python
pipeline = Pipeline().flat_map(processor)
stream = pipeline(items)
```

The same definition may run through async iteration when the surrounding application is
async:

```python
answers = [answer async for answer in pipeline(items)]
```

There is no target `pipeline.collect()` execution terminal and no separate final
`SyncPipe.map` / `AsyncPipe.map` contract. `with_execution(...)` owns execution-wide
concurrency/executor/order settings; step configuration remains fixed when the step is
declared.

## Migration principles

### 1. Do not use `itembuilder` as the callable bridge

A Pipeline already has a source and callable nodes. Most HigherGov functions are
one-input to one-output and use `map`; one-to-many operations use `flat_map`.

Do not add artificial `itembuilder`, `.output`, or a requirement that every callable
return an iterator.

### 2. Do not rewrite vectorized pandas transformations initially

Retain the existing vectorized functions:

```python
process_grant_data(...)
process_sled_data(...)
process_fed_data(...)
process_forecast_data(...)
```

Insert schema validation immediately after each CSV load and before
renaming/transformation. Moving dataframe-wide/vectorized work into Python dict
processing increases migration surface, risks behavior drift, and may reduce
performance.

Row-oriented processing can be revisited only when measurements justify it.

### 3. Preserve batch-level Selenium lifecycle initially

The current implementation partitions a DataFrame into chunks, creates one driver per
chunk invocation, signs in, processes that chunk, and quits the driver. The first Riko
migration maps **chunk items**, not individual opportunities:

```python
items = [{"records": chunk.to_dict("records")} for chunk in dataframe_chunks]


def scrape_chunk(item, **kwargs):
    frame = pd.DataFrame(item["records"])
    result = _scrape_highergov(frame)
    return {"records": result.to_dict("records")}
```

Riko replaces outer executor orchestration while HigherGov initially retains browser
creation and cleanup inside the chunk callable. A later declared `Resource` may own a
reusable browser if the performance/lifecycle tradeoff proves worthwhile.

### 4. Preserve the existing redirect batch operation

Keep the authenticated Selenium batch operation, including driver recreation after
failures. Map the existing batch function; do not replace Selenium with `requests`
unless independently tested and proven equivalent.

### 5. Keep `highergov.utils.riko` small

The first application adapter should contain only thin helpers around ordinary Pipeline
use, for example:

```python
def parallel_map_dataframe(...): ...
def parallel_map_batches(...): ...
def fetch_content_parallel(...): ...
def call_api_parallel(...): ...
```

Do not create a HigherGov-specific runtime, resource manager, DataFrame DSL, or
checkpoint layer.

---

## Revised roadmap

<!-- planning-slices: Generated by `manage codegen --planning`. Do not edit manually. -->
| Slice | Lands with | Status |
| --- | --- | --- |
| [acceptance-fixtures · Golden outputs and ingestion contracts](#revised-roadmap) |  | Planned |
| [callable-nodes · Minimal callable Pipeline nodes](#revised-roadmap) |  | Planned |
| [schema-drift-core · Schema contract and drift core](#revised-roadmap) |  | Planned |
| [source-schema-adapters · Source-specific schema adapters](#revised-roadmap) |  | Planned |
| [integration · HigherGov integration](#revised-roadmap) |  | Planned |
| [drift-sentinel · Drift sentinel](#revised-roadmap) |  | Planned |
| [feed-native-integration · Feed-native streaming integration](#revised-roadmap) |  | Planned |
| [execution-hardening · Execution hardening driven by production](#revised-roadmap) |  | Planned |
| [row-stream-csv · Optional row-stream CSV migration](#revised-roadmap) |  | Planned |
| [shared-projections · State, batch, and RDP projections](#revised-roadmap) |  | Planned |
<!-- /planning-slices -->

**acceptance-fixtures: Golden outputs and ingestion contracts.** Representative
fixtures for each HigherGov CSV type, API result, scrape source, Airtable table, and
Pipedrive field-definition and record response, plus before-and-after outputs for the
functions moving to `Pipeline` execution.

Earlier notes call it HG-0.

**callable-nodes: Minimal callable Pipeline nodes.** The mode-neutral `Pipeline.map`
and `Pipeline.flat_map` HigherGov needs, on the common decorator and preparation model.
`Pipeline.map` ships; `Pipeline.flat_map` remains.

Earlier notes call it HG-1.

**schema-drift-core: Schema contract and drift core.** Draft-07 JSON Schema as the
authoritative contract, with `inspect_schema`, `diff_schema`, `validate_schema`, and a
structured `SchemaDriftReport`.

Earlier notes call it HG-2.

**source-schema-adapters: Source-specific schema adapters.** Schema checks at the
HigherGov CSV header, the API preflight, normalized scrape output, the Airtable
Metadata API, and Pipedrive field definitions.

Earlier notes call it HG-3.

**integration: HigherGov integration.** Moves content fetching, API calls, redirect
batches, Selenium chunk scheduling, and document API calls onto bounded `Pipeline`
execution.

Earlier notes call it HG-4.

**drift-sentinel: Drift sentinel.** `validate_ingestion_sources()` checks each source at
its earliest inspectable boundary and routes one combined report through HigherGov
alerting.

Earlier notes call it HG-5.

**execution-hardening: Execution hardening driven by production.** Production findings
on in-flight bounds, cleanup, retries, concurrency budgets, and metrics feed the common
execution owners rather than a HigherGov runtime.

Earlier notes call it HG-6.

**row-stream-csv: Optional row-stream CSV migration.** Benchmarks row-stream CSV
processing against pandas and migrates only row-local transformations.

Earlier notes call it HG-7.

**feed-native-integration: Feed-native streaming integration.** HigherGov's async I/O
paths use Feed-native sources and parsers through the common `Pipeline` execution
bridge. It follows the
[M9 release](implementation-sequence.md#m9-highergov-streaming-release), which ships the
Feed-native sources it adopts.

Earlier notes call it HG-8.

**shared-projections: State, batch, and RDP projections.** Adopts `FeedState` and
`StateStore`, single-Pipeline batch mode, and RDP interchange once the vertical slice
is stable and a need justifies each.

Earlier notes call it HG-9.

### Golden outputs and ingestion contracts

Capture representative fixtures for each HigherGov CSV type, opportunity API results,
scrape output by source type, Airtable Opportunities/Documents/NIGP metadata, and
Pipedrive lead/deal/person/organization field definitions with representative records.

Record expected fields, required fields, types, nullability, stable external IDs where
available, and representative payloads. Also capture before/after output fixtures for
functions being moved to Pipeline execution.

Explore before fixing contracts: query the [HigherGov MCP](#highergov-mcp) from an AI
assistant to learn which searches, filters, and fields the application actually needs,
then write the matching REST calls and capture their fixtures. Exploration only picks
what to capture; fixtures and contracts always come from REST, CSV, scrape, and Airtable
output, never from MCP responses.

### Minimal callable Pipeline nodes

Implement only the callable functionality HigherGov needs, using the common
decorator/preparation model described by `callable-pipes.md`.

Conceptually:

```python
@processor(emit=True, boundedness="preserve", ordering="preserve")
def pipe(item, fn, objconf, **kwargs):
    return fn(item, **kwargs)
```

`flat_map` declares unknown/potential expansion semantics.

Target usage:

```python
Pipeline().map(fn)(items)
Pipeline().flat_map(fn)(items)
```

The public `Context` remains immutable environment/resource configuration. Callables
receive prepared arguments through the existing wrapper mechanism; do not add
`CallableContext`, signature injection, or mutable per-item context state.

For blocking functions under async execution, adaptation occurs through the common
execution bridge. For sync execution, native sync implementation wins. HigherGov code
does not choose between separate public pipe classes.

### Schema contract and drift core

Continue using raw Draft-07 JSON Schema as the authoritative contract. Do not make
Pandera the source of truth.

```python
OPPORTUNITY_CSV_SCHEMA = {
    "$schema": "http://json-schema.org/draft-07/schema#",
    "type": "object",
    "properties": {
        "Source ID": {"type": ["string", "null"]},
        "Title": {"type": ["string", "null"]},
        "Due Date": {"type": ["string", "null"]},
    },
    "required": ["Source ID", "Title"],
    "additionalProperties": True,
}
```

Minimal Riko API:

```python
observed = inspect_schema(columns=dataframe.columns, dtypes=dataframe.dtypes)
report = diff_schema(expected=OPPORTUNITY_CSV_SCHEMA, observed=observed)
validate_schema(report, on_missing="error", on_extra="warn", on_type_change="error")
```

```python
class SchemaDriftReport(TypedDict):
    source: str
    added: list[str]
    removed: list[str]
    renamed: list[Rename]
    type_changes: list[TypeChange]
    nullable_changes: list[NullableChange]
    computed_field_errors: list[str]
```

Rename behavior: Airtable stable field IDs can identify authoritative renames. CSV/API
sources report removed + added; fuzzy similarity may be advisory only and must never
remap automatically. The generic review-not-merge rule is owned by
[entity-resolution.md](entity-resolution.md).

Added columns normally warn. Removed required columns fail before transformation.
Removed optional columns warn unless a source-specific contract requires them.

### Source-specific schema adapters

**HigherGov CSV** — inspect the header before transformation. Replace repeated
per-mapping-key checks with one structured validation result.

**HigherGov API** — validate one representative live/metadata result before bulk
execution, then validate each returned item for required fields and normalize optional
missing keys to `None`.

**HigherGov scrape output** — validate normalized output from each source-specific
scraper (`sled`, `sled_forecast`, `grant`, `sam`, `forecast`). Normalize expected keys
before validation so an empty scrape result differs from a missing field.

**Airtable** — use Metadata API before fetching records. Compare field ID, name, type,
computed-field configuration, and linked-table information. Reindex record DataFrames
against metadata fields so an entirely empty column still exists. Treat `.errorType` as
computed-field health failure where applicable.

**Pipedrive** — read `/api/v2/{deal,person,organization}Fields` (leads share deal
fields) before reading or writing records. Key the contract on `field_code`, which never
changes, so renames are authoritative and type changes cannot occur. Compare enum/set
option labels and IDs as well as fields; a custom field missing from a record response
is drift, a present `null` is an empty value. The application may also create missing
fields from the contract (see [Pipedrive boundary](#pipedrive-boundary)).

### HigherGov integration

1. **Content fetching** — stateless, I/O-bound, easy to compare.
2. **API calls** — input schema -> API preflight -> bounded map -> output validation ->
   DataFrame.
3. **Redirect batches** — retain current batch callable/browser lifecycle; replace outer
   executor.
4. **Selenium scrape chunks** — use Riko only for chunk scheduling initially.
5. **Document API calls** — later low-risk map/flat-map target after opportunity API
   processing.

### Drift sentinel

Add `validate_ingestion_sources()` at the earliest inspectable boundary:

| Source | Earliest validation point |
|---|---|
| Airtable | pipeline start via Metadata API |
| Pipedrive | pipeline start via field definitions |
| HigherGov API | before bulk API calls |
| HigherGov CSV | immediately after each CSV download |
| Scrape output | first normalized result and subsequent result validation |

The sentinel returns one combined report routed through existing HigherGov alerting.

### Execution hardening driven by production

Production findings feed the common execution owners rather than a HigherGov-specific
runtime:

- bounded in-flight work and reorder buffers;
- early-close/cancellation cleanup;
- retry/disposition policy;
- shared concurrency budgets, including provider budgets counted in cost units rather
  than requests (Pipedrive charges each call a documented token cost against a
  company-wide daily budget, plus a per-token burst limit);
- metrics/events;
- process-safe configuration where process execution is actually required.

These semantics belong to `execution-semantics.md` and `implementation-sequence.md`.

### Optional row-stream CSV migration

Only after schema and concurrency integration is stable: evaluate row-stream CSV
processing, benchmark against pandas, migrate only row-local transformations, and retain
vectorized/dataframe- wide operations in pandas.

### Feed-native streaming integration

`Feed = AsyncIterable[Item]` remains the async stream vocabulary. This slice uses
Feed-native source/parser support through the common Pipeline execution bridge for
HigherGov's async I/O paths.

Relevant common work includes:

- source normalization;
- bounded async concurrency;
- cancellation/timeout composition;
- FeedResult metadata/state propagation;
- Feed-native module migration.

See `feed-native-streaming.md` rather than defining an application-specific async
runtime.

### State/batch/RDP projections as needed

After the application vertical slice is stable, adopt common facilities when justified:

- `FeedResult` / `FeedState` / `StateStore` for durable source progress;
- single-Pipeline batch mode and negotiated tabular backends;
- RDP schema/transport/manifests for interchange;
- integrations for reusable external-system semantics.

Do not reintroduce RDP-owned generic checkpoint/state semantics.

---

## HigherGov-first definition of done

This is HigherGov's adoption of the
[M7 release](implementation-sequence.md#m7-highergov-production-release), which it
follows rather than gates. The first production Riko milestone is complete when:

1. `Pipeline.map()` / `flat_map()` cover the selected HigherGov callables.
2. HigherGov has no direct executor orchestration in the migrated functions.
3. CSV, API, scrape, Airtable, and Pipedrive boundaries have explicit schema contracts.
4. Removed required fields fail before transformation.
5. Added fields produce structured warnings.
6. Airtable empty fields and removed fields are distinguishable through metadata.
7. Selenium drivers are always closed.
8. Existing worker/deployment limits remain unchanged unless deliberately tuned.
9. Golden output fixtures match the pre-Riko implementation.
10. Schema drift and processing failures are reported separately.
11. The same Pipeline definitions are not forked into separate SyncPipe/AsyncPipe
    application APIs.

---

## Async/Feed integration

HigherGov uses Feed-native sources/results as the
**asynchronous I/O layer between DataFrame-oriented boundaries**, not as a replacement
for pandas or for the entire application pipeline.

```text
SQL / CSV / Airtable
        ↓
schema validation
        ↓
DataFrame or paginated source
        ↓
Pipeline / Feed-native source
        ↓
bounded concurrent I/O processing
        ↓
Pipeline / FeedResult
        ↓
DataFrame / batch sink
        ↓
existing pandas transforms, SQL, or Airtable
```

### 1. OpenAI processing

An async source can yield items lazily:

```python
async def entry_feed(entries: pd.DataFrame):
    for row in entries.itertuples(index=False):
        yield {
            column: value for column, value in zip(entries.columns, row, strict=True)
        }
```

and the same Pipeline abstraction handles the async callable:

```python
pipeline = (
    Pipeline()
    .map(analyze_entry)
    .with_execution(concurrency=MAX_CONCURRENT, ordered=False)
)

answers = [answer async for answer in pipeline(entry_feed(entries_df))]
```

Recursive document summarization remains sequential **within one document** when later
chunks depend on earlier summaries; concurrency is across independent documents.

HTTP/provider retries should not be multiplied by an independent application retry loop.
Use the common `RetryPolicy` and provider hints at the correct failure boundary.

### 2. Webpage-content fetching

Blocking functions can run through the common async adaptation path:

```python
pipeline = (
    Pipeline()
    .map(fetch_finder_content)
    .with_execution(executor="thread", concurrency=3, ordered=False)
)
stream = pipeline(finder_opportunity_feed(dataframe))
```

This provides bounded submission and cancellation without a separate `AsyncPipe` API.

### 3. HigherGov API calls

The per-row body remains an ordinary callable:

```python
def call_highergov_api(item: dict, **kwargs) -> dict:
    result = _api_call_single_item(item)
    return result if result is not None else item


pipeline = (
    Pipeline()
    .map(call_highergov_api)
    .with_execution(executor="thread", concurrency=4, ordered=False)
)
stream = pipeline(dataframe_feed(cleaned_higher_df))
```

If the callable later becomes native async, the Pipeline definition shape remains the
same and the matching native implementation wins.

Input schema validation occurs before yielding source records; output records are
validated before downstream transformation.

### 4. HigherGov document fetching

```text
opportunity
    ↓ flat_map
fetch document metadata -> document
    ↓
extract text -> chunk document -> summarize -> clean/hash
    ↓
bounded batch database write
```

```python
pipeline = (
    Pipeline()
    .flat_map(fetch_documents)
    .map(normalize_document)
    .map(extract_document_text)
    .map(summarize_if_needed)
    .map(hash_document)
    .with_execution(concurrency=MAX_CONCURRENT, ordered=False)
)
stream = pipeline(opportunity_feed(logic_mapped))
```

One opportunity may expand to multiple documents, hence `flat_map`. Do not flatten
summary chunks into independent records when chunk order/state is internal to one
document summarization.

Cheaper summaries: the HigherGov MCP's `get_opportunity_documents` tool returns
documents *and extracted text*. Before building `extract_document_text`, check whether
the REST document endpoint returns the same extracted text. If it does, summarize from
that text and drop local extraction (and the download, whose `download_url` expires
after 60 minutes); keep local extraction only for documents that arrive without text.
The pipeline still calls REST, not the MCP (see [HigherGov MCP](#highergov-mcp)).

### 5. Airtable pagination and updates

A Feed-native source may validate authoritative metadata before emitting records
page-by-page. Writes remain bounded batches. When common Pipeline batch mode is used,
batches are ordinary values and backend negotiation follows `execution-semantics.md` /
`tabular-interop.md`.

Do not define an Airtable-specific batch pipeline hierarchy.

Pipedrive has no batch or upsert writes: a source pages with a cursor
(`updated_since`, up to 500 per page), and writes are a bounded `map` of per-record
create/update calls keyed through an application id-mapping table. The bound is the
provider budget above, not a batch size. Do not define a Pipedrive-specific batch
hierarchy either.

### 6. Selenium scraping

Represent each scrape chunk as one input item and execute the blocking callable with
bounded thread execution. Browser ownership can remain inside the callable initially; if
later promoted to a Riko resource, declare it through `Resource`/`resources=` and let
the execution own cleanup.

### 7. URL redirect resolution

Use a source of batches and map the existing redirect batch callable. A final ordinary
reducer can combine result dictionaries/failure lists. Do not reduce the operation to
one browser invocation per URL merely to make it look row-oriented.

---

## Feed and schema drift

Feed-native sources should establish schema validity before normal downstream processing
when the source exposes enough metadata to do so.

**CSV source** — validate header before first row.

**Airtable source** — Metadata API -> validate field IDs/types -> normalize empty fields
-> emit.

**Pipedrive source** — field definitions -> validate field codes/types/options -> page
records by cursor -> emit.

**API source** — validate input boundary -> call API -> validate returned payload ->
emit.

**Scrape source** — validate normalized output shape/field health after each scrape
result.

A missing expected output key is schema drift. A present key whose value is `None` is an
empty result.

---

## Where Pipeline/Feed should not replace pandas

Keep pandas for whole-dataset operations such as:

- `combine_first` / DataFrame joins;
- global duplicate detection;
- masks depending on the entire dataset;
- vectorized date/string transformations;
- source-specific CSV transformations;
- schema reports requiring the complete column set.

A valid boundary is:

```text
Pipeline/Feed
→ explicit finite DataFrame materialization
→ pandas transformation
→ optional Pipeline.from_frame(...)
```

The concrete tabular conversion contract belongs to `tabular-interop.md`.

Keep SQL/Airtable/object storage as durable application/run boundaries rather than
trying to carry one live stream through every HigherGov script before
checkpoint/orchestration requirements justify it.

---

## Pipedrive boundary

HigherGov is moving its human workflow from Airtable to Pipedrive; the application
repository owns that plan (`docs/PIPEDRIVE_MIGRATION.md` in nerevu/highergov). What
changes at this plan's boundaries:

- **Three boundaries, not one.** Bulk opportunity and document data moves to
  PostgreSQL, the durable application boundary. Pipedrive holds the human workflow:
  opportunities as leads, partner engagements as deals. Airtable becomes a read-only
  mirror for readers without a Pipedrive seat; the pipeline overwrites it from
  PostgreSQL, except three human-edited document fields it reads back.
- **Schema adapter:** Pipedrive field definitions join the Airtable Metadata API (see
  Source-specific schema adapters). The application also provisions its fields from the
  contract, so the contract is both the check and the source.
- **Drift sentinel:** Pipedrive is checked at pipeline start, like Airtable.
- **Writes:** per-record create/update through a PostgreSQL id-mapping table, bounded
  by Pipedrive's daily token budget and burst limit (see Execution hardening).
- **Read-back:** `updated_since` cursor polling into PostgreSQL; enrichment selects
  biddable records from that copy instead of Airtable views.
- **Ownership:** the pipeline writes only fields it owns. Its only workflow-state
  changes are reversible expiry rules (untriaged leads past their bid date; deals past
  their expected close date before a proposal is submitted). Those rules are
  application logic, not riko features.

No riko slice changes: these are application adapters over the generic schema and
execution contracts. The provider-budget item in execution hardening is the one
riko-side input.

---

## HigherGov MCP

HigherGov ships a remote, read-only MCP server (`https://www.highergov.com/mcp/`,
Streamable HTTP, the REST API key as a bearer header). Its documented tools search
opportunities, contract/IDV/grant/sub-award awards, awardees, and NSN/DIBBS data, and
fetch opportunity documents with extracted text. Read 2026-12-07 from
`docs.highergov.com/import-and-export/highergov-mcp`.

It is **not an ingestion source** for this plan: the docs give no parameter names,
return schema, or pagination, so its output cannot be held to a schema contract.
Ingestion stays on REST, CSV, scrape, and Airtable.

Constraints on any use:

- **Quota.** Every subscription gets 10,000 records/month. The docs imply, but do not
  state, that MCP and REST share that allowance; confirm with HigherGov before
  `integration` tunes API volume, and cap and cache any MCP lookups.
- **No fixed shape.** MCP results can feed advisory enrichment, never schema-checked
  boundaries.
- **Read-only.** No documented tool writes; Pipedrive and Airtable stay the write
  boundaries.
- **Repeatability.** Agent-driven lookups vary run to run; record the tool calls and
  keep derived scores advisory, like fuzzy rename candidates.

Adopted uses: exploring before fixing contracts (Golden outputs and ingestion
contracts), cheaper document summaries (§4 HigherGov document fetching), and, on the
riko side, a remote test target plus an MCP-tool source in [mcp.md](mcp.md), delivered
by the [M8 release gate](implementation-sequence.md#m8-highergov-mcp-source-release).

### Additional research areas

Research only: none is a slice until a demonstrated application need justifies it.

- **Incumbent and competitor enrichment.** Give `analyze_entry` bounded tool access to
  look up prior awards on the same agency and NAICS (`search_federal_contracts`,
  `search_federal_idvs`), the likely incumbent's profile (`get_awardee_detail`), and
  related sub-awards, for better-informed bid/no-bid scoring and recompete detection.
  This is an application change in the HigherGov repository with a per-run lookup cap.
- **Teaming-partner research.** `search_awardees` by capability, NAICS, UEI, or CAGE as
  a per-opportunity "who could we team with / who usually wins this" enrichment.
- **Analyst self-service.** The BD team queries HigherGov directly from an AI assistant
  instead of requesting new pipeline features.
- **New data sources.** NSN/DIBBS, IDV, and sub-award data are not ingested today; use
  the MCP to judge whether any earns a REST integration.
- **Serving curated output.** Readers already get enriched records through the
  read-only Airtable mirror. A riko MCP server over the same data (the `mcp-server`
  slice in [mcp.md](mcp.md)) is worth it only if readers want to query it from an AI
  assistant.

---

## Minimal core functionality HigherGov actually needs

```text
Pipeline[T]
    immutable definition
    sync or async iteration
    map / flat_map
    with_execution(...)

Feed = AsyncIterable[Item]
    Feed-native sources/parsers

Execution
    bounded concurrency
    native sync/async selection
    thread adaptation for blocking callables
    cancellation / early close

Context / Resource
    immutable definitions
    execution-owned resolved resource values

Schema
    boundary inspection/diff/validation
```

HigherGov does **not** initially require distributed leases, a second checkpoint
protocol, an agent runtime, or the entire RDP/Connect feature set.

The practical architecture is:

```text
pandas for dataset logic
Pipeline/Feed for bounded concurrent I/O
schema contracts at source boundaries
SQL/Airtable for durable boundaries
```

---

## Schema-drift implementation

> Salvaged from the retired `productionizing.md`; this is application-enabling schema
> work, not a parallel execution phase.

### `riko/types/schema.py`

Add report types:

```python
class SchemaField(TypedDict, total=False):
    type: str | list[str]
    nullable: bool
    required: bool
    external_id: str


class FieldTypeChange(TypedDict):
    field: str
    expected: object
    observed: object


class SchemaDriftReport(TypedDict):
    source: str
    added: list[str]
    removed: list[str]
    rename_candidates: list[dict[str, str]]
    type_changes: list[FieldTypeChange]
    nullable_changes: list[str]
    computed_field_errors: list[str]
```

### `riko/schema.py`

Start with one simple module:

```python
def inspect_records_schema(...) -> dict: ...
def diff_schema(...) -> SchemaDriftReport: ...
def validate_schema(...) -> SchemaDriftReport: ...
```

Expected schema is a Draft-07 mapping or boolean schema.

Behavior:

- missing required field -> error;
- added field -> warning by default;
- removed optional field -> warning by default;
- incompatible type change -> error;
- rename similarity -> advisory candidate only;
- stable external field IDs -> authoritative rename detection.

Do not require pandas in this module. HigherGov can provide DataFrame dtype/column
information through an adapter.

### HigherGov repository adapters

In HigherGov, add:

```text
data_enrichment_pipeline/schema/contracts.py
data_enrichment_pipeline/schema/airtable.py
data_enrichment_pipeline/schema/pipedrive.py
data_enrichment_pipeline/schema/dataframe.py
data_enrichment_pipeline/schema/preflight.py
```

These files:

- convert DataFrame dtypes to generic schema observations;
- inspect CSV headers;
- query Airtable Metadata and Pipedrive field definitions;
- report `.errorType` computed-field failures;
- call generic Riko schema functions.

This satisfies nerevu/highergov#176 without making pandas, Airtable, or Pipedrive part
of Riko core.
