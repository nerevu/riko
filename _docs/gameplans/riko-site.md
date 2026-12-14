# Riko site pipeline gameplan

## 1. Mission

Implement a framework-neutral site-generation layer powered by Riko pipelines.

The system must allow Riko to:

1. Fetch data from APIs, files, feeds, or other Riko sources.

2. Normalize and transform records through named Riko modules.

3. Apply AI enrichment and configurable human-review policies.

4. Convert records into versioned `SiteArtifact` objects.

5. Assemble those artifacts into a canonical `SiteSpec`.

6. Export the same `SiteSpec` to:

   * the existing Mithril-based `wei-app`;
   * direct static HTML using htpy;
   * Mithril-powered JavaScript islands;
   * Django;
   * Starlette and FastAPI;
   * Lektor;
   * Pelican;
   * Staticjinja.

The architecture must not make Mithril, Jinja, htpy, Lektor, or Pelican the canonical
site model. `SiteSpec` is the canonical boundary.

Pipeline definition/execution, Context/resource lifecycle, sync/async adaptation, and
source replayability are owned by [execution-semantics.md](execution-semantics.md).
`riko-site` consumes those contracts and does not define a second pipeline lifecycle.

---

## 2. Repositories and package boundaries

Work across three repositories.

### `nerevu/riko`

Branch from `features`.

Riko core owns:

* pipeline execution;
* module discovery;
* export-target discovery;
* sync/async execution;
* context and lifecycle;
* ordinary record transformations.

Only add the minimum generic extension infrastructure required by `riko-site`.

Do not add site-specific domain types to Riko core.

### `nerevu/riko-site`

Create this as a separate distributable package, published to PyPI as a 0.x release
so a consuming site repository pins a released version.

Python package:

```text
riko_site
```

It owns:

* `SiteArtifact`;
* `SiteSpec`;
* site assembly;
* site validation;
* route compilation;
* query evaluation;
* publication/review state;
* approval stores;
* site-related named Riko modules;
* site export format;
* renderer registry;
* Mithril compatibility renderer;
* htpy renderer;
* island manifests;
* server-framework adapters;
* Lektor, Pelican, and Staticjinja adapters.

Suggested extras:

```toml
riko-site[htpy]
riko-site[django]
riko-site[asgi]
riko-site[lektor]
riko-site[pelican]
riko-site[staticjinja]
riko-site[all]
```

### `nerevu/wei-app`

Add only the consumer-side changes needed for:

* generated page and collection definitions;
* initial blog snapshots;
* stale-while-revalidate content loading;
* canonical query execution where practical;
* Mithril island loading;
* compatibility testing.

Do not rewrite the entire application during the compatibility phase.

The application as it is built today (the `pages.json` page and component fields, named
filterers and sorters, the `attrsKey` spread of the current item into components, the
collection populate order, and the local and remote data sources) is described in
`_docs/research/inspiration/wei-app.md`; Phase 0's fixtures and Phase 5's mapping start
from it.

---

## 3. Non-negotiable architecture decisions

Implement these decisions as stated.

### 3.1 Named modules, not arbitrary application callables

Website transformations must use named Riko modules.

Use:

```python
pipeline.sitestructure()
pipeline.siteartifact(...)
pipeline.sitespec(...)
pipeline.siteroutes(...)
pipeline.review(...)
```

Do not add:

```python
pipeline.pipe(callable)
```

Keep `aggregate(func=...)` as an explicit low-level escape hatch, but do not use it in
the canonical examples or implementation.

Use existing modules such as:

```text
rename
filter
sort
strconcat
itembuilder
infer
union
```

for ordinary normalization.

### 3.2 Static-site rendering is an export format

Canonical public API:

```python
result = artifacts.export(
    "site",
    renderer="mithril",
    ...
)
```

or:

```python
result = artifacts.export(
    "site",
    renderer="html",
    engine="htpy",
    ...
)
```

The site export format may accept either:

* a stream of `SiteArtifact` records; or
* a single assembled `SiteSpec`.

This plan owns the site-specific export format and renderer contracts. It does not
redefine the core Pipeline execution API; final placement of export convenience on the
Pipeline surface follows the core export/artifact API when that surface is finalized.

### 3.3 Pipeline definitions are reusable; executions are one-shot

`Pipeline` is an immutable reusable definition. Each `iter(pipeline)` or
`aiter(pipeline)` creates a fresh private one-shot execution; an exhausted execution is
never cached on the definition.

Replayability follows the source itself. A definition backed by replayable inputs may be
executed again. A generator instance or other one-shot source remains consumed and is
never secretly buffered to make the definition replayable.

For multiple render targets, materialize the canonical `SiteSpec` once when that is the
desired boundary:

```python
pipeline = site_artifacts().sitespec(
    conf={"validate": True}
)
site = next(iter(pipeline))

site.render("mithril", ...)
site.render("html", engine="htpy", ...)
```

If the site pipeline itself must be evaluated again, iterate the same definition again
only when its sources are replayable; otherwise provide fresh one-shot sources. Do not
reconstruct the Pipeline definition merely because a previous execution finished.

### 3.4 Component types declare runtimes

Component types remain semantic:

```json
{
  "type": "dashboard"
}
```

Component definitions provide sane runtime defaults.

The compiled `SiteSpec` must always contain a fully resolved runtime:

```json
{
  "type": "dashboard",
  "runtime": {
    "kind": "client",
    "engine": "mithril",
    "load": "visible"
  }
}
```

Instance-level runtime settings may override definition defaults.

### 3.5 htpy is the default direct HTML engine

The direct HTML renderer uses:

```python
renderer = "html"
engine = "htpy"
```

Do not integrate htpy fragments into Lektor or Pelican in the first implementation.

htpy integration is initially limited to:

* direct static HTML;
* Django;
* Starlette;
* FastAPI.

### 3.6 Lektor uses hybrid record ownership

Use record-level ownership:

```text
content/
├── editor-owned pages
└── _riko_generated/
    └── Riko-owned records
```

Use sidecar enrichment for editor-owned records:

```text
databags/riko-enrichment.json
```

One physical field must have one writer.

Riko must never overwrite editor-owned records.

### 3.7 `wei-app` uses hybrid blog materialization

The data API is build-time:

* pages;
* collection structure;
* navigation;
* routes;
* component definitions;
* query definitions.

The content API remains live at runtime for blog posts.

At build time, Riko generates a blog snapshot for:

* SEO;
* first paint;
* offline fallback;
* fast perceived load.

At runtime, Mithril fetches current blog content and replaces or merges the snapshot.

### 3.8 AI publication policy is configurable

Supported policies:

```text
automatic
draft
approval
```

The default approval workflow produces draft artifacts.

Users approve generated content through either:

* an editorial system; or
* a JSON approval store.

Approvals must be tied to content hashes so regenerated output invalidates stale
approvals.

### 3.9 Component rendering is pure

`ComponentContext` provides read-only services and resolvers.

Simple component:

```python
def text(...) -> htpy.Renderable:
    ...
```

Advanced component:

```python
def dashboard(...) -> ComponentRenderResult:
    ...
```

`ComponentRenderResult` may emit:

* rendered node;
* assets;
* metadata;
* island requirements.

It must not emit routes.

Routes must be generated before rendering through `SiteArtifact` records.

---

## 4. Target public API

The implementation should support code shaped like this.

```python
from riko import Pipeline


def site_artifacts() -> Pipeline[SiteArtifact]:
    structure = Pipeline.from_module(
        "fetchdata", conf={"url": "site/structure.json"}
    ).sitestructure()

    programs = (
        Pipeline.from_module("fetchdata", conf={"url": DATA_API, "path": "programs"})
        .filter(conf={"rule": {"field": "active", "op": "is", "value": True}})
        .rename(
            conf={
                "rule": [
                    {"field": "name", "newval": "title"},
                    {"field": "college_name", "newval": "college"},
                ]
            }
        )
        .siteartifact(
            conf={
                "kind": "collection_item",
                "target": "programs",
                "key_field": "id",
                "materialization": "build",
            }
        )
    )

    blog = (
        Pipeline.from_module("fetchdata", conf={"url": CONTENT_API, "path": "objects"})
        .filter(conf={"rule": {"field": "published", "op": "is", "value": True}})
        .infer(
            conf={"field": "body", "prompt": "Write a two-sentence summary."},
            assign="description",
        )
        .review(
            conf={
                "policy": "approval",
                "default_status": "draft",
                "approval_sources": [{"type": "json", "path": ".riko/approvals.json"}],
            }
        )
        .siteartifact(
            conf={
                "kind": "collection_item",
                "target": "blog",
                "key_field": "id",
                "materialization": "hybrid",
            }
        )
        .siteroutes(conf={"collection": "blog", "pattern": "/news/{id}"})
    )

    return structure.union(others=[programs, blog])
```

Mithril compatibility export:

```python
result = site_artifacts().export(
    "site",
    renderer="mithril",
    profile="wei",
    output="wei-app/app",
    pages="data/pages.json",
    collections="data/collections.json",
    snapshots="data/snapshots/{name}.json",
    manifest="data/site-manifest.json",
    publication_statuses=("approved",),
)
```

Direct htpy export:

```python
result = site_artifacts().export(
    "site",
    renderer="html",
    engine="htpy",
    output="dist",
    components="site.components",
    layout="site.layout:page",
    assets="site/assets",
    publication_statuses=("approved",),
    sitemap=True,
    manifest=True,
)
```

Preview build:

```python
result = site_artifacts().export(
    "site",
    renderer="html",
    engine="htpy",
    output="preview",
    components="site.components",
    layout="site.layout:page",
    publication_statuses=("approved", "draft", "rejected"),
    draft_labels=True,
)
```

---

## 5. Core domain model

Use Python 3.12+ typing.

Use frozen, slotted, keyword-only dataclasses where appropriate.

Do not use Pydantic.

Use snake_case in Python and camelCase in canonical JSON serialization.

### 5.1 Required types

Implement at minimum:

```text
JsonValue
SiteArtifact
SiteInfo
SiteSpec
PageSpec
ComponentSpec
ComponentDefinition
CollectionSpec
CollectionItem
QuerySpec
QueryFilter
QueryOrder
RouteSpec
RuntimeSpec
StaticRuntime
ServerRuntime
ClientRuntime
FrameworkRuntime
Materialization
PublicationStatus
ReviewPolicy
PublicationState
ApprovalDecision
BuildResult
AssetRef
IslandSpec
MetadataContribution
ComponentRenderResult
ComponentContext
PageContext
```

### 5.2 Materialization

```python
class Materialization(StrEnum):
    BUILD = "build"
    RUNTIME = "runtime"
    HYBRID = "hybrid"
```

Meaning:

* `BUILD`: data is fully resolved during generation.
* `RUNTIME`: only source and query definitions are generated.
* `HYBRID`: initial snapshot is generated, followed by runtime refresh.

### 5.3 Publication state

```python
class PublicationStatus(StrEnum):
    DRAFT = "draft"
    APPROVED = "approved"
    REJECTED = "rejected"
```

A publication record must include:

```text
status
review_id
content_hash
review_required
reason
```

as applicable.

### 5.4 Runtime resolution

Authoring data may omit `runtime`.

The component registry supplies the default.

The compiled `ComponentSpec` must always contain the resolved runtime.

Validation must fail when:

* a component has no runtime and no default;
* a referenced runtime engine is unavailable;
* a component requests a runtime unsupported by the selected renderer.

---

## 6. Proposed `riko-site` layout

Representative layout:

```text
riko_site/
├── __init__.py
├── py.typed
│
├── types/
│   ├── __init__.py
│   ├── artifacts.py
│   ├── site.py
│   ├── components.py
│   ├── collections.py
│   ├── publication.py
│   ├── routes.py
│   └── rendering.py
│
├── schema/
│   ├── site-spec-v1.json
│   ├── serialization.py
│   └── validation.py
│
├── assembly/
│   ├── __init__.py
│   ├── assembler.py
│   ├── components.py
│   ├── collections.py
│   ├── queries.py
│   └── routes.py
│
├── approvals/
│   ├── __init__.py
│   ├── base.py
│   ├── json_store.py
│   └── composite.py
│
├── modules/
│   ├── sitestructure.py
│   ├── siteartifact.py
│   ├── sitespec.py
│   ├── siteroutes.py
│   ├── review.py
│   ├── sitepublish.py
│   └── siteartifacts.py
│
├── exports/
│   └── site.py
│
├── renderers/
│   ├── base.py
│   ├── registry.py
│   ├── mithril.py
│   ├── html.py
│   ├── lektor.py
│   ├── pelican.py
│   └── staticjinja.py
│
├── html/
│   ├── context.py
│   ├── components.py
│   ├── registry.py
│   ├── htpy_engine.py
│   ├── assets.py
│   ├── metadata.py
│   └── writer.py
│
├── islands/
│   ├── manifest.py
│   └── serialization.py
│
└── adapters/
    ├── django.py
    ├── starlette.py
    ├── fastapi.py
    ├── lektor.py
    └── pelican.py
```

Adapt paths to existing repository conventions, but preserve these responsibility
boundaries.

---

## 7. Implementation phases

Complete one phase per pull request unless a phase is explicitly split.

Do not begin framework adapters before the canonical model and compatibility exporter
are stable.

### Phase 0: Baseline and architecture records

#### Goal

Capture current behavior and lock the agreed decisions before implementation.

#### Tasks

1. Run the full existing Riko test suite.

2. Run Pyright using the repository’s current configuration.

3. Record existing export behavior for:

   * list;
   * tuple;
   * CSV;
   * JSON;
   * GeoJSON;
   * OFX/QIF when dependencies are present.

4. Add architecture documents:

   * `SiteSpec as canonical boundary`;
   * `renderer and runtime model`;
   * `publication approval and content ownership`;
   * `reusable Pipeline definition and private one-shot execution lifecycle`.

5. Record current `wei-app` `pages.json` and collection-loading behavior as
   compatibility fixtures.

#### Acceptance criteria

* Existing tests pass before feature work.
* Compatibility fixtures are committed.
* No runtime behavior changes in this phase.

---

### Phase 1: Generic Riko export-target registry

#### Goal

Replace the hardcoded conversion-function assumption with a generic export-target
abstraction without breaking existing exports.

This is a compatibility refactor over the currently shipped export surface. It must not
introduce a second Pipeline execution/terminal contract; final Pipeline/export placement
remains owned by core.

#### Core API

```python
class ExportFormat(Protocol):
    name: str

    def export(self, items: Iterable[Item], **kwargs: object) -> object: ...
```

```python
class ExportRegistry:
    def register(self, fmt: ExportFormat, *, replace: bool = False) -> None: ...

    def resolve(self, name: str) -> ExportFormat: ...

    def names(self) -> tuple[str, ...]: ...
```

#### Tasks

1. Introduce `ExportRegistry`.
2. Wrap existing conversion functions in a `FunctionExportFormat`.
3. Preserve all current public `export()` signatures and behavior during this registry
   refactor.
4. Add entry-point discovery:

```toml
[project.entry-points."riko.export_targets"]
site = "riko_site.exports.site:target"
```

5. Load entry points lazily.
6. Make duplicate registrations fail unless `replace=True`.
7. Preserve useful invalid-target errors.
8. Add typed overload support for third-party targets where practical without
   overcomplicating core typing.

#### Tests

* Every legacy export returns exactly the previous type.
* File-writing behavior remains unchanged.
* Registered plugin targets appear in `list_formats()`.
* Duplicate registration fails.
* `replace=True` works.
* Broken entry points report the responsible target.
* Plugin discovery happens once and is deterministic.

#### Non-goals

* No site types.
* No renderer registry.
* No `riko-site` code in Riko core.
* No new Pipeline lifecycle or execution API.

---

### Phase 2: Canonical `SiteArtifact` and `SiteSpec`

#### Goal

Implement the versioned framework-neutral site model.

#### Tasks

1. Create the `riko-site` package.
2. Implement immutable domain types.
3. Implement canonical JSON serialization.
4. Add JSON Schema:

```text
site-spec-v1.json
```

5. Implement schema validation.

6. Implement site assembly:

   * site metadata;
   * pages;
   * components;
   * collections;
   * collection items;
   * routes;
   * assets;
   * metadata contributions.

7. Implement component runtime-default resolution.

8. Implement collection materialization metadata.

9. Implement route generation and collision detection.

10. Implement `QuerySpec` validation.

11. Implement a basic query evaluator supporting:

    * equality;
    * inequality;
    * membership;
    * field existence;
    * ascending/descending ordering;
    * limit.

12. Implement `BuildResult`.

13. Implement `SiteSpec.render()` as a convenience wrapper over the site renderer
    registry.

#### Required invariants

* Artifact order does not affect final output except explicit component ordering.
* Duplicate site, page, component, route, or collection keys fail with contextual
  errors.
* Routes are fully known before rendering.
* Compiled components always contain a runtime.
* Canonical serialization is deterministic.
* Re-serializing equivalent specifications produces byte-stable JSON when
  pretty-printing settings match.

#### Tests

* Complete artifact-to-spec assembly.
* Duplicate-key behavior.
* Missing-reference behavior.
* Runtime-default resolution.
* Runtime override behavior.
* Route collisions.
* Query evaluation.
* JSON Schema validation.
* JSON round trip.
* Deterministic output.

---

### Phase 3: Named site modules and publication review

#### Goal

Expose site construction through normal Riko modules.

#### Modules

Implement:

```text
sitestructure
siteartifact
sitespec
siteroutes
review
sitepublish
siteartifacts
```

#### `sitestructure`

An operator that expands one or more declarative structure documents into artifact
records.

It replaces application functions such as `structure_to_artifacts`.

#### `siteartifact`

A processor that wraps normalized records as artifacts.

Example:

```python
pipeline.siteartifact(
    conf={
        "kind": "collection_item",
        "target": "programs",
        "key_field": "id",
        "materialization": "build",
    }
)
```

#### `sitespec`

An aggregator/operator that consumes artifact records and emits one `SiteSpec`.

#### `siteroutes`

Produces route artifacts before rendering.

Example:

```python
pipeline.siteroutes(conf={"collection": "blog", "pattern": "/news/{id}"})
```

#### `review`

Applies publication state after AI or other generated transformations.

Example:

```python
pipeline.review(
    conf={
        "policy": "approval",
        "default_status": "draft",
        "approval_sources": [{"type": "json", "path": ".riko/approvals.json"}],
    }
)
```

#### Requirements

* Use concrete frozen/slotted config dataclasses.
* Do not use `Objconf` in new site modules.
* Infer module config type from parser annotations.
* Do not manually specify stream return kinds where generator/annotation inference is
  sufficient.
* Use the common Pipeline module contract; do not create sync-only site-pipeline APIs.
* Native sync and/or async parser implementations may be supplied as appropriate; the
  common execution bridge provides parity when only one side exists.

#### Tests

* Each module independently.
* Complete chained public Pipeline API in sync and async execution where applicable.
* Parser annotation discovery.
* Generator return inference for `sitestructure` and `siteroutes`.
* Invalid config errors.
* No arbitrary callable required in end-to-end examples.

---

### Phase 4: JSON approval store

#### Goal

Support Git-managed review decisions without requiring an editorial system.

#### Store format

```json
{
  "version": 1,
  "approvals": {
    "article-101:description": {
      "status": "approved",
      "contentHash": "sha256:6dba...",
      "reviewer": "reuben",
      "reviewedAt": "2026-07-19T18:30:00Z",
      "notes": "Checked against the original article."
    }
  }
}
```

#### Rules

1. Every generated field requiring approval gets:

   * stable `review_id`;
   * `content_hash`;
   * `draft` status.

2. A decision applies only when its hash matches.

3. A changed generated value becomes draft again.

4. Missing approvals remain draft.

5. Rejected decisions remain rejected until content changes or the decision is changed.

6. Approval-source precedence follows configuration order.

7. The first valid decision for the current hash wins.

8. Malformed stores fail with clear file and field information.

9. Production exporters exclude drafts and rejected records by default.

10. Preview exporters may include them with visible labels.

#### Store protocol

```python
class ApprovalStore(Protocol):
    def get(self, review_id: str) -> ApprovalDecision | None: ...
```

#### Tests

* Valid approval.
* Missing approval.
* Stale hash.
* Rejected content.
* Multiple approval sources.
* Source precedence.
* Malformed JSON.
* Draft labeling.
* Production exclusion.
* An approval withdrawn after a promotable build was made keeps that record out of the
  next promoted build.

---

### Phase 5: `wei-app` compatibility exporter

#### Goal

Generate data consumable by the existing application without making the legacy schema
canonical.

#### Pipeline

```text
SiteArtifact
→ canonical SiteSpec
→ wei compatibility renderer
→ pages.json and collection artifacts
```

#### Generated outputs

At minimum:

```text
wei-app/app/
├── data/
│   ├── pages.json
│   ├── collections.json
│   ├── site-manifest.json
│   └── snapshots/
│       └── blog.json
```

Adapt paths to the current build system where necessary.

#### Compatibility mapping

Map canonical values into legacy fields:

```text
ComponentSpec.type       → id
ComponentSpec.props      → flattened component fields
QuerySpec.source         → collection
QuerySpec.order_by       → sorter and sorterDir
QuerySpec.limit          → limit
```

Where the existing app requires named JavaScript filter functions, initially emit both:

```json
{
  "filterer": "postIsPublished",
  "query": {
    "where": {
      "published": true
    }
  }
}
```

The compatibility field preserves current behavior while the canonical query evaluator
is introduced incrementally.

#### Blog materialization

Generate:

```json
{
  "name": "blog",
  "materialization": "hybrid",
  "snapshot": {
    "source": "/data/snapshots/blog.json",
    "generatedAt": "..."
  },
  "runtime": {
    "url": "/api/blog",
    "strategy": "stale-while-revalidate"
  },
  "query": {
    "where": {
      "published": true
    },
    "orderBy": [
      {
        "field": "publishedAt",
        "direction": "desc"
      }
    ]
  }
}
```

#### `wei-app` changes

1. Load the generated snapshot immediately.
2. Populate the collection and render.
3. Fetch the live content API in the background.
4. Normalize the response.
5. Apply the generated query.
6. Merge or replace the snapshot.
7. Redraw only when the visible result changes.

#### Snapshot merge rules

Use stable IDs.

For runtime items that match snapshot items:

* runtime source data wins;
* build-only enriched fields may be preserved when the source hash still matches;
* stale enriched values must not be attached to changed source data.

For newly published runtime items:

* use fields supplied by the content API;
* do not run AI in the browser;
* fall back to native excerpt/description fields until the next site build.

#### Tests

* Golden-file test against the current `pages.json` shape.
* Page/component ordering.
* Legacy filter/sort compatibility.
* Snapshot first paint.
* Runtime refresh.
* New runtime item.
* Deleted runtime item.
* Preserved enrichment with matching hash.
* Dropped enrichment with changed hash.
* Draft content excluded from production snapshot.
* A draft or rejected record never appears after runtime refresh.
* No SPA-wide rewrite.

---

### Phase 6: Direct htpy renderer

#### Goal

Render complete static sites directly from `SiteSpec` using typed Python components.

#### Public API

```python
site_artifacts().export(
    "site",
    renderer="html",
    engine="htpy",
    output="dist",
    components="site.components",
    layout="site.layout:page",
)
```

#### Component registry

```python
@component(
    "dashboard",
    default_runtime=ClientRuntime(
        engine="mithril",
        load="visible",
    ),
    assets=(
        AssetRef("css/dashboard.css"),
    ),
)
def dashboard(...):
    ...
```

#### Read-only context

```python
@dataclass(frozen=True, slots=True)
class ComponentContext:
    site: SiteInfo
    page: PageSpec
    routes: RouteResolver
    assets: AssetResolver
    sanitizer: Sanitizer
    environment: BuildEnvironment
```

Do not expose mutable registration APIs through the context.

#### Component return contract

```python
type ComponentOutput = Renderable | ComponentRenderResult
```

```python
@dataclass(frozen=True, slots=True)
class ComponentRenderResult:
    node: Renderable
    assets: tuple[AssetRef, ...] = ()
    metadata: tuple[MetadataContribution, ...] = ()
    islands: tuple[IslandSpec, ...] = ()
```

Normalize simple outputs internally.

#### Raw HTML policy

Ordinary strings are escaped.

Raw HTML must be represented explicitly and passed through the configured `Sanitizer`.

Do not silently trust API-generated or AI-generated HTML.

Use a sanitizer protocol rather than hard-coding a specific third-party implementation
into the domain layer.

#### Renderer responsibilities

* resolve routes;
* render components;
* collect immutable render results;
* deduplicate assets;
* collect metadata;
* write pages;
* copy assets;
* write asset manifest;
* write sitemap;
* write build manifest;
* clean stale generated files only;
* preserve non-generated files.

#### Tests

* Static page rendering.
* Nested components.
* Escaping.
* Explicit raw HTML.
* Sanitizer invocation.
* Missing component implementation.
* Unsupported runtime.
* Asset deduplication.
* Metadata aggregation.
* Stable route output.
* Stale-file cleanup.
* Streaming writer support.
* Draft labels in preview output.

---

### Phase 7: Mithril island activation

#### Goal

Allow htpy-rendered static pages to activate selected Mithril components.

#### Island output

Static HTML marker:

```html
<div
  data-riko-island="dashboard"
  data-riko-props="dashboard-props">
</div>

<script
  id="dashboard-props"
  type="application/json">
  {...}
</script>
```

Manifest:

```json
{
  "dashboard": {
    "module": "/assets/js/islands/dashboard.js",
    "load": "visible"
  }
}
```

#### Supported loading strategies

```text
eager
visible
idle
interaction
media
```

#### Loader responsibilities

* discover island roots;
* load the manifest;
* dynamically import the named module;
* parse props safely;
* mount Mithril into the root;
* report unknown islands;
* avoid loading static components;
* prevent duplicate mounting.

This is activation, not true DOM hydration.

Mithril may replace or redraw the island root.

Do not describe this as hydration unless a real reconciliation layer is later
implemented.

#### Cross-island communication

Use DOM custom events for loose coupling.

For highly coupled components, prefer one larger island rather than a global SPA store.

#### Tests

* Each loading strategy.
* Unknown module.
* Invalid props.
* Duplicate root.
* Multiple islands on one page.
* No island script on static-only pages.
* Runtime blog refresh inside an island.
* Snapshot rendered before runtime fetch.

---

### Phase 8: Django adapter

#### Goal

Reuse htpy layouts and components in Django responses.

#### Requirements

* Render a complete `SiteSpec` page to `HttpResponse`.
* Support static asset and route resolvers provided by Django.
* Support ordinary and streaming responses.
* Do not duplicate component implementations.
* Keep Django request objects out of canonical `SiteSpec`.

Example:

```python
def page_view(request, path):
    page = site.get_path(path)

    return render_django_page(
        request=request,
        site=site,
        page=page,
        components="site.components",
        layout="site.layout:page",
    )
```

#### Tests

* Normal response.
* Streaming response.
* Route resolution.
* Asset URL integration.
* Missing page.
* Client-runtime island output.

---

### Phase 9: Starlette and FastAPI adapters

#### Goal

Reuse the same htpy component system for ASGI applications.

#### Requirements

* `HTMLResponse` support.
* `StreamingResponse` support.
* Request-aware URL and asset resolution.
* Shared implementation for Starlette and FastAPI where practical.
* No FastAPI-specific types in the canonical domain layer.

#### Tests

* Starlette route.
* FastAPI route.
* Streaming body.
* Island output.
* Error handling.
* Async request compatibility.

---

### Phase 10: Lektor exporter

#### Goal

Implement record-level hybrid ownership and sidecar enrichment.

#### Ownership configuration

```python
site_artifacts().export(
    "site",
    renderer="lektor",
    project="lektor-site",
    ownership={"pages": "editor", "news": "riko", "programs": "riko"},
    generated_root="content/_riko_generated",
    enrichment="databags/riko-enrichment.json",
)
```

#### Rules

* Write generated records only beneath the configured generated root.
* Never modify editor-owned records.
* Write AI and computed enrichment for editor records into the sidecar.
* Use stable IDs as sidecar keys.
* Include current paths as metadata, not identity.
* Maintain a generated-file manifest.
* Remove stale generated records only when the manifest proves ownership.
* Lektor editorial approval may act as an `ApprovalStore`.

#### First-release rendering rule

Use Lektor’s native templates and Flow behavior.

Do not render Lektor components through htpy in this phase.

#### Tests

* Generated record creation.
* Editor-owned record preservation.
* Generated deletion.
* Sidecar enrichment.
* Stable ID across path changes.
* Editorial approval source.
* Conflicting JSON/editorial approval precedence.
* Manifest-controlled cleanup.

---

### Phase 11: Pelican exporter

#### Goal

Map publication-oriented SiteSpec content to Pelican pages and articles.

#### Mapping

```text
SiteSpec page                   → Pelican Page
article-role collection item    → Pelican Article
other collection                → generated data/context
assets                          → Pelican static assets
```

#### Requirements

* Article metadata.
* Dates.
* Authors.
* Categories.
* Tags.
* Slugs.
* Summary.
* URL/save paths.
* Feeds.
* Archives.
* Generated-content manifest.
* Draft exclusion.

Use Pelican’s native template system.

Do not embed htpy component rendering in the first release.

#### Tests

* Page generation.
* Article generation.
* Draft exclusion.
* Feed output.
* Categories and tags.
* URL/save path behavior.
* Generated-file cleanup.

---

### Phase 12: Staticjinja adapter

#### Goal

Provide an optional Jinja-based static renderer consuming the same `SiteSpec`.

#### Requirements

* Use the same route compiler.
* Use the same asset resolver.
* Use the same publication filtering.
* Use the same build manifest.
* Use Jinja component templates.
* Keep it optional.
* Do not make Staticjinja a dependency of direct htpy rendering.
* If Phase 14 picks this adapter for template packages, add a small GrapesJS Jinja
  exporter covering only the subset the first templates need.
* If the template package proof picks Jinja, revisit the `staticjinja-exporter` →
  `htpy-renderer` edge and name the shared route, asset, and manifest code it needs.

#### Tests

* Page rendering.
* Component dispatch.
* Routes.
* Assets.
* Draft labels.
* Manifest parity with the htpy renderer.

### Phase 13: Astro data adapter

> **Provenance.** Proposed by the MissionOps website brief, with migration constraints
> from the MissionOps Sites architecture brief; the commercial context is
> [commercialization.md](commercialization.md) "MissionOps website".

#### Goal

Supply a validated `SiteSpec` to an Astro site that owns layouts, presentation, asset
processing, and static HTML generation. Riko does not generate Astro source code or
implement frontend compilation, and Astro does not become the canonical site model.

#### Context

The consuming site launches first as Astro-native: Astro reads Git-backed editorial
Markdown/YAML directly. Its shared components already accept normalized,
provider-independent properties rather than Astro collection entry types. This phase
moves loading, normalization, cross-reference validation, route compilation, and
publication filtering into `riko-site`; the components and rendering stay in Astro.

#### Requirements

* Assemble the **complete** `SiteSpec`: editor-owned content and operational data both
  flow through Riko. A partial `SiteSpec` merged with Astro-loaded content is out of
  scope, because route ownership, publication filtering, ordering, and references would
  then have two assemblers.
* Keep the authoring schema, the canonical `SiteSpec`, and the component property
  contract distinct; the adapter maps `SiteSpec` onto the existing component properties.
* Preserve the site's stable record ids, URLs, and editorial files unchanged.
* One writer per field: generated records and enrichment never overwrite editor-owned
  content (same rule as Phase 10).
* Exclude drafts and rejected records from production output (Phase 4 approvals).
* Final serialization uses the Phase 2 canonical JSON and schema.
* Markdown bodies cross the boundary as raw Markdown, and Astro renders them as it did
  before the migration. `riko-site` renders no editorial HTML for this adapter, so the
  sanitizer applies only to HTML that arrives from a source.
* Media stay repository-relative paths in `SiteSpec`; the site resolves them through
  Astro's asset pipeline. `riko-site` emits no final asset URLs here.
* Astro generates every page from the `SiteSpec` compiled route list and keeps no
  routing of its own; the URLs equal the pre-migration URLs.
* `riko-site` writes canonical `SiteSpec` JSON only. The mapping onto component
  properties is TypeScript in the shared site package: the site repository's shared
  data-bound components until SiteKit is extracted, so M10 never waits on a published
  SiteKit.
* Page enablement is site configuration that `riko-site` reads as input, so the
  compiled route list already omits disabled pages. Appearance configuration (template,
  theme, palette, typography, component variants, section order and visibility) stays
  in the site repository and never enters `SiteSpec` for this adapter; changing it
  never alters record ids, URLs, or records. Phase 14's template-package path puts
  resolved template and component references in `SiteSpec`, and its proof decides the
  production rule.
* An editor-owned record's publication state comes from its authoring field.
  Hash-bound approvals (Phase 4) apply only to generated and AI-produced content, so an
  editorial change never waits on the approval store.
* Exception to the §7 rule that framework adapters wait for the compatibility
  exporter: this phase writes canonical JSON without the export-target registry, so it
  waits only for Phases 2–4, and its migration-parity tests are its stability proof.

#### Prerequisites outside `riko-site`

* A source module that reads Git-backed Markdown with front matter and YAML files.
  None exists in Riko today; per §11.1 it belongs to a connector, not `riko-site`.
* An events source (for example an iCal feed reader); none exists today.

#### Tests

* Migration parity: equivalent Astro-native content and `SiteSpec` inputs produce
  equivalent published routes and component properties.
* Editor-owned content survives a regeneration unchanged.
* An edited editor-owned record stays published without an approval entry, while a
  changed generated record returns to draft.
* Draft and rejected records are absent from production output.
* Broken cross-references fail before Astro builds.
* A source that fails or reports an incomplete result fails the build before Astro
  runs, so no route is removed; a source that reports a complete empty result clears
  only its own records. Completeness is the source's result-scope completeness (R5A),
  read under [feed-monitoring.md](feed-monitoring.md)'s rule that an incomplete
  observation never produces absence-derived deletions.

### Phase 14: Template package proof

> **Provenance.** Proposed by the riko-site supplement brief, which supplements this
> plan and the MissionOps briefs; the commercial context is
> [commercialization.md](commercialization.md) "MissionOps website". Its GrapesJS
> capability claims (HTML import, Symbols, Data Sources, template exporters) are
> unverified and are what the proof verifies; GrapesJS Studio SDK license terms are
> unvalidated. The phased MissionOps Studio plan names the products: Template Studio
> (the internal template tool), MissionOps Studio (the configurator), and SiteKit (the
> shared site package); its ecosystem supplement and the riko-site follow-up add the
> build-cycle, package-format, and dependency-review points below. An earlier hand
> conversion of a static template into components, with its mockup-to-component mapping,
> is recorded in `_docs/research/inspiration/wei-template.md` and `wei-app.md`.

#### Goal

Prove that an imported static HTML template, curated into a versioned template package,
can be built into a complete configurable site from a validated `SiteSpec`. The proof is
separate from the MissionOps Stage 1 Astro launch, which stays independent of
unreleased Riko features, and from Phase 13. Its results choose the production
rendering path for template packages.

#### Ownership

| Owner | Responsibility |
| --- | --- |
| Template Studio (internal template tool) | Imports source files into GrapesJS, curates components and permitted options, exports a catalog release. Not part of `riko-site`. |
| GrapesJS | Visual layout, component tree, styling, nesting, editable props, linked instances, design preview. |
| MissionOps Studio (configurator) | Browses approved templates, saves the template selection and allowed overrides, requests a preview, submits a publish. |
| Editorial CMS and operational systems | Organization copy, media, and operational records. |
| Riko | Acquires, normalizes, joins, and validates source records. |
| `riko-site` | Assembles the complete `SiteSpec`, resolves references, compiles routes, applies publication rules, hands the result to the selected renderer. |
| Renderer and site CI | Render the templates with the supplied records, emit HTML and assets, deploy a successful build. |

The operator workflow (import a static template, curate the page tree into reusable
components and linked instances, declare stable page, slot, and variant ids and exposed
props, bind presentation fields to named collections, then review against the imported
reference and release an immutable version) lives in Template Studio. Claude proposes
component boundaries and flags repeated markup; the operator confirms which parts become
reusable and which settings customers see. The tool's repository is not yet named.

The proof runs once its prerequisites land, because it settles the renderer question.
The full Template Studio waits until Claude-assisted conversion becomes the bottleneck;
its exit is that a new template can be imported, curated, tested, and released into the
catalog without changing MissionOps Studio.

#### Reference tools

GrapesJS Studio SDK is the only tool the proof builds on. The others set the bar or
stay as alternatives:

* **Verify in GrapesJS:** the save-as-component and library workflow in the chosen SDK
  configuration. GrapesJS core exposes Symbols only through an API, so promoting a
  subtree to a linked instance may need a small UI in Template Studio.
* **Layout controls:** Pinegrow's component promotion and editable areas are the bar;
  Pingendo's page → section → column → element navigation is preserved.
* **Source and record preview:** Webstudio's field picker and preview against a real
  record slug are the bar; Softr and Typedream show how few steps a table pick and a
  list-and-detail setup can take.
* **Three views:** like the Astro Component Starter, Template Studio shows the
  composed layout, its structured representation, and copyable code.
* **Generator input precedent:** TeleportHQ's `ProjectUIDL` is the closest precedent
  for separating the editable design from the generated site; use it to judge the
  template package's shape.
* **Alternatives, not used here:** Bootstrap Studio or Pinegrow for preparing plain
  markup; CloudCannon, TinaCMS, or sitereal for Git-backed editing of an Astro site.
  Netlify Visual Editor reaches end of life on February 8, 2027.

Sources: GrapesJS [project storage and export][grapesjs-projects],
[Symbols][grapesjs-symbols], [Data Sources][grapesjs-datasources],
[Handlebars exporter][grapesjs-handlebars], and [template engines][grapesjs-engines];
Pinegrow [reusable components][pinegrow-components] and
[editable areas][pinegrow-areas]; [Pingendo][pingendo]; Webstudio
[CMS and dynamic pages][webstudio-cms]; [Softr][softr]; [Typedream][typedream];
[Astro Component Starter][astro-starter]; TeleportHQ [UIDL types][teleport-uidl];
[Bootstrap Studio][bootstrap-studio]; [CloudCannon][cloudcannon]; [TinaCMS][tina];
[sitereal][sitereal]; [Netlify Visual Editor][netlify-visual-editor].

[grapesjs-projects]: https://app.grapesjs.com/docs-sdk/configuration/projects
[grapesjs-symbols]: https://grapesjs.com/docs/guides/Symbols.html
[grapesjs-datasources]: https://app.grapesjs.com/docs-sdk/configuration/datasources/overview
[grapesjs-handlebars]: https://app.grapesjs.com/docs-sdk/plugins/data-sources/handlebars
[grapesjs-engines]: https://app.grapesjs.com/docs-sdk/configuration/datasources/template-engines
[pinegrow-components]: https://docs.pinegrow.com/tutorials/creating-reusable-navigation-component-in-multi-page-projects/
[pinegrow-areas]: https://docs.pinegrow.com/docs/pinegrow-pro/editable-areas/
[pingendo]: https://pingendo.com/learn.html
[webstudio-cms]: https://docs.webstudio.is/university/foundations/cms
[softr]: https://docs.softr.io/integrations/airtable
[typedream]: https://typedream.com/guide/get-started-with-cms-from-scratch
[astro-starter]: https://astro-component-starter.cc/component-docs/component-builder/
[teleport-uidl]: https://github.com/teleporthq/teleport-code-generators/blob/development/packages/teleport-types/src/uidl.ts
[bootstrap-studio]: https://bootstrapstudio.io/docs/exporting.html
[cloudcannon]: https://cloudcannon.com/documentation/user-articles/edit-your-files/
[tina]: https://tina.io/docs/contextual-editing/astro
[sitereal]: https://sitereal.app/docs/elements
[netlify-visual-editor]: https://docs.netlify.com/manage/visual-editor/get-started/get-started-overview/

The proof uses one representative source fixture. MissionOps owns the allowed catalog
choices and per-site configuration; `riko-site` owns collection contents, publication
approvals, and compiled routes.

#### Artifacts

* **Editable project JSON:** GrapesJS's native document; reopened to revise the design.
* **Versioned template package:** catalog metadata, page templates and route
  declarations, named slots and variants, allowed settings and defaults, binding
  requirements, and the HTML templates and assets the build needs.
* **Per-site configuration:** template id and pinned version, global choices, and
  page-specific overrides, stored in the organization's site repository beside its
  authored content.
* **`SiteSpec` and rendered output:** `SiteSpec` references template and component ids
  and carries the compiled routes and publishable data; the renderer records what
  shipped through the existing build-manifest contract.

#### Requirements

* Feed the package's page and component references, the site configuration, authored
  content, and normalized records into the Phase 2–3 assembly flow, using `SiteArtifact`
  and `SiteSpec` at their established boundaries. Template id and version references
  are a requirement of this proof, not of the shared domain types.
* Resolve configuration in a fixed order: template defaults, then site-wide choices
  where a page exposes that setting, then explicit page overrides. Removing an override
  restores inheritance. Validate variant ids and settings against the pinned package.
* Resolve routes once in `riko-site`, detail URLs generated from collections included;
  templates receive resolved URLs and normalized props.
* Keep bindings narrow: a template may repeat approved records and choose how to show an
  optional field; Riko decides which records qualify, how sources reconcile, and which
  generated content needs approval. Validate bindings against the named collection and
  its fields before rendering, and report errors naming the template, component, and
  binding.
* Build the full-site preview from the same assembly and renderer used to publish, and
  promote that build on publish; only a build made with production publication
  filtering is promotable, and a preview that labels drafts never is. Scheduled or
  event-triggered source changes run through the same publication rules and renderer;
  a failed build leaves the last successful deployment live.
* A build triggered by a source change uses the site's published configuration, never
  an unpublished configuration draft.
* Keep template-engine syntax at the renderer boundary. The export proof uses Studio
  SDK's Handlebars exporter to show loops and field references survive export; if
  production uses Phase 12, a small Jinja exporter covers the subset the first templates
  need.
* Customers get no page builder: self-service covers the published template and its
  exposed settings only.

#### Scope

One representative static template with a home page and an events page: the navigation
promoted to a linked component, two hero variants curated from the template, and a
repeatable event card assembled from smaller elements, seeded with a few event records
(one missing an optional field), plus one generated event detail page and a second site
configuration of the same package. The events collection comes from a spreadsheet or
calendar fixture. The proof's input is built static HTML; a Figma-only design is out of
scope until markup exists.

#### Acceptance

* Desktop and mobile reference screenshots of the source are captured first, and the
  first export, made before any curation, is compared with them.
* The proof checks whether the source's scripts and interactions (the mobile menu, for
  one) survive import and export, and records which dependencies had to be restored or
  adapted.
* The exported project reopens with the nested component tree intact, and editing the
  shared navigation once updates both pages.
* The rendered site keeps the source template's responsive layout and the interactions
  used in the proof; internal links and local assets resolve on both pages.
* List links and the event detail page use the same compiled route in preview and
  production; disabling a page removes it from navigation.
* The second site configuration's content and settings are independent of the first.
* MissionOps Studio shows the authorized variants; a site default and a page override
  both render, and resetting the override restores the default.
* Binding-preserving export renders the event list from real records, with a graceful
  fallback for the missing optional field.
* A source record change updates the next build without the visual editor; a draft
  record stays out of production; a failed build leaves the current deployment live.
* The site rebuilds from the pinned package, saved settings, and inputs alone, using
  only what a client receives (no Template Studio, no private registry); an invalid
  variant, missing required binding, or route collision gives an actionable error.
* Bumping the pinned package version so that a variant disappears or a saved override
  becomes invalid gives an actionable error.

The review records what GrapesJS preserves across import and export, what needed manual
curation and how long it took, which Claude-suggested component boundaries were
accepted and which reworked, and which renderer path the proof supports, and decides
whether a second template family is ready to onboard.

#### Decisions the proof settles

* The production rendering path for template packages (Handlebars, Phase 12 Jinja, or
  Astro), and whether it replaces Phase 13 as the MissionOps Stage 2 adapter. The
  choice stays open until one imported template is configured and rebuilt with changed
  source records. Whichever renderer is chosen must also serve the public preview, the
  client's signed-in preview, and the production site from one implementation, which is
  the shared-rendering criterion in
  [commercialization.md](commercialization.md#missionops-website) "MissionOps website".
  Phase 13 stays M10's adapter until a recorded decision replaces it. A
  replacement must keep the same public URLs, route ownership, publication filtering,
  and component inputs on the parity fixture, and it changes M10's edge in
  `implementation-sequence.toml` in the same change. If Phase 12 is chosen, the decision
  first reviews Staticjinja's current dependencies.
* The production template package format.
* Whether template and variant selection enter `SiteSpec` in production. Phase 13 keeps
  appearance configuration out of `SiteSpec`; this proof puts resolved template and
  component references in it.
* The per-site configuration schema: the `defaults`/`pages` shape and the
  `site.yml`/`appearance.yml` split are both illustrative.

---

## 8. Renderer and extension registries

Use entry points.

```toml
[project.entry-points."riko.modules"]
sitestructure = "riko_site.modules.sitestructure"
siteartifact = "riko_site.modules.siteartifact"
sitespec = "riko_site.modules.sitespec"
siteroutes = "riko_site.modules.siteroutes"
review = "riko_site.modules.review"

[project.entry-points."riko.export_targets"]
site = "riko_site.exports.site:target"

[project.entry-points."riko.site_renderers"]
mithril = "riko_site.renderers.mithril:renderer"
html = "riko_site.renderers.html:renderer"
lektor = "riko_site.renderers.lektor:renderer"
pelican = "riko_site.renderers.pelican:renderer"
staticjinja = "riko_site.renderers.staticjinja:renderer"

[project.entry-points."riko.site_html_engines"]
htpy = "riko_site.html.htpy_engine:engine"
```

Resolution must be deterministic.

Duplicate names require explicit replacement.

Errors must name:

* the requested extension;
* the responsible entry point;
* the import failure;
* the supported alternatives.

---

## 9. Error hierarchy

Add a site-specific hierarchy in `riko-site`.

```python
class SiteError(Exception):
    pass


class SiteValidationError(SiteError):
    pass


class ArtifactConflictError(SiteValidationError):
    pass


class RouteConflictError(SiteValidationError):
    pass


class UnknownComponentError(SiteValidationError):
    pass


class UnsupportedRuntimeError(SiteValidationError):
    pass


class ApprovalError(SiteError):
    pass


class ApprovalStoreError(ApprovalError):
    pass


class RendererError(SiteError):
    pass


class AssetError(RendererError):
    pass
```

Errors must include relevant keys, paths, component types, route values, or filenames.

Avoid generic `ValueError` for domain failures.

---

## 10. Testing strategy

### Unit tests

Cover:

* every dataclass and serializer;
* runtime resolution;
* query evaluation;
* route generation;
* approval decisions;
* each Riko module;
* each registry;
* each renderer component;
* asset and manifest behavior.

### Contract tests

Create public-contract tests that import only supported APIs.

Do not use internal helpers in contract tests.

Examples:

```python
from riko import Pipeline
from riko_site import SiteSpec
```

### Golden tests

Use golden fixtures for:

* canonical SiteSpec JSON;
* WEI `pages.json`;
* blog snapshot descriptor;
* htpy HTML;
* island manifest;
* Lektor records;
* Pelican content files.

Normalize nondeterministic values such as timestamps before comparison.

### Integration tests

At minimum:

1. Fake data API.
2. Fake content API.
3. Riko transformation pipeline.
4. AI stage replaced with deterministic test module.
5. Review stage.
6. Site assembly.
7. Mithril export.
8. htpy export.
9. Runtime blog refresh fixture.

### Type checking

New public code must pass strict Pyright checks.

Avoid broad `Any`.

`Any` is acceptable only at deliberate compatibility boundaries and must be localized.

### Performance tests

Add focused tests for:

* large collection assembly;
* query evaluation;
* multi-page rendering;
* asset deduplication;
* streaming page output;
* snapshot/runtime merge.

Do not require full benchmark infrastructure in the first pull request.

---

## 11. Backward compatibility

### Riko

* Existing export formats must behave identically during the compatibility registry
  refactor.
* Existing dynamic module chaining must continue working while it remains part of the
  shipped API.
* Do not implement or fork core Pipeline lifecycle semantics in these PRs; consume the
  target contract from `execution-semantics.md` as it lands.
* Do not remove `aggregate`.
* Do not add `.pipe(callable)`.
* Do not require site dependencies for base Riko installation.

### `wei-app`

* Existing component IDs remain valid through the compatibility exporter.
* Existing named filterers and sorters continue working initially.
* Existing components should not require rewrites in the first compatibility milestone.
* Canonical runtime/query fields may be added alongside legacy fields.

---

## 11.1 Source and connector boundary

The site pipeline may consume modules supplied by `riko-connect`, `riko-sql`, or
`riko-mcp`, but `riko-site` does not own protocol detection, authentication, database
connections, or document extraction.

For web content:

```text
HTTP connector
→ response record with body/status/content type/final URL
→ named document extraction module
→ SiteArtifact
```

This replaces an implicit `fetchpage(postprocess=callable)` design and keeps component
rendering pure. The document extraction module is owned by
[enrichment-modules.md](enrichment-modules.md) §9b
(`enrichment-modules.document-extraction`). Build manifests should record connector
capability IDs and artifact fingerprints, never resolved credentials or access tokens.

Long-lived feed monitors and webhook servers are orchestration inputs that trigger a
site build; they are not renderers or `SiteSpec` components.

## 12. Explicit non-goals

Do not implement these during the initial sequence:

* a visual page builder (Phase 14's GrapesJS curation lives in an internal operator
  tool outside `riko-site`, and customers only choose exposed template settings);
* true Mithril DOM hydration;
* a two-way Riko/Lektor field synchronization engine;
* client-side AI execution;
* htpy fragments inside Lektor;
* htpy fragments inside Pelican;
* replacing the full `wei-app` SPA with islands;
* a general-purpose CMS;
* MissionOps design conventions or business logic in `riko-site` or Riko core;
* distributed artifact storage before the local-directory implementation works;
* async site rendering before sync renderer contracts are stable;
* automatic publication of approval-required AI content.

---

## 13. Pull request sequence

Pull requests follow the planning slices below, one reviewable slice at a time; do
not combine unrelated core refactors with renderer work. The `wei-app` side is that
repository's own work: generated site data, the hybrid content snapshot, the canonical
query evaluator, and the Mithril island loader.

### Planning slices

<!-- planning-slices: Generated by `manage codegen --planning`. Do not edit manually. -->
| Slice | Lands with | Status |
| --- | --- | --- |
| [baseline · Baseline and architecture records](#planning-slices) |  | Planned |
| [export-target-registry · Export-target registry and entry points](#planning-slices) |  | Planned |
| [site-domain-types · Site domain types](#planning-slices) |  | Planned |
| [site-assembly-and-schema · Site assembly, serialization, and schema](#planning-slices) |  | Planned |
| [site-modules · Named site modules and review](#planning-slices) |  | Planned |
| [approval-store · JSON approval store](#planning-slices) |  | Planned |
| [mithril-wei-renderer · `wei-app` compatibility exporter](#planning-slices) |  | Planned |
| [htpy-renderer · Direct htpy renderer](#planning-slices) |  | Planned |
| [mithril-islands · Mithril island activation](#planning-slices) |  | Planned |
| [django-adapter · Django adapter](#planning-slices) |  | Planned |
| [asgi-adapters · Starlette and FastAPI adapters](#planning-slices) |  | Planned |
| [lektor-exporter · Lektor exporter](#planning-slices) |  | Planned |
| [pelican-exporter · Pelican exporter](#planning-slices) |  | Planned |
| [staticjinja-exporter · Staticjinja adapter](#planning-slices) |  | Planned |
| [astro-data-adapter · Astro data adapter](#planning-slices) |  | Planned |
| [template-package-proof · Template package proof](#planning-slices) |  | Planned |
<!-- /planning-slices -->

**baseline: Baseline and architecture records.** Phase 0: current export behavior and
`wei-app` compatibility fixtures recorded, and the architecture records written, with
no runtime change.

**export-target-registry: Export-target registry and entry points.** Phase 1, the only
Riko core work: a generic `ExportRegistry` over the shipped conversion functions plus
lazy `riko.export_targets` entry-point discovery, plus any generic module-registry
fixes it needs, isolated from site features.

**site-domain-types: Site domain types.** The `SiteArtifact`, `SiteSpec`, component,
query, materialization, and publication types from Phase 2.

**site-assembly-and-schema: Site assembly, serialization, and schema.** The rest of
Phase 2: site assembly, deterministic canonical JSON, the `site-spec-v1.json` schema,
and route and query validation.

**site-modules: Named site modules and review.** Phase 3: `sitestructure`,
`siteartifact`, `sitespec`, `siteroutes`, and `review`, registered through the shipped
`riko.modules` entry-point group.

**approval-store: JSON approval store.** Phase 4: Git-managed review decisions bound to
content hashes, with drafts and rejected records excluded from production output.

**mithril-wei-renderer: `wei-app` compatibility exporter.** Phase 5: `pages.json`,
collection, manifest, and blog snapshot output for the existing `wei-app`.

**htpy-renderer: Direct htpy renderer.** Phase 6: static HTML from `SiteSpec` through
pure htpy components and the sanitizer protocol.

**mithril-islands: Mithril island activation.** Phase 7: island manifests and a loader
for client-side components on htpy pages.

**django-adapter: Django adapter.** Phase 8.

**asgi-adapters: Starlette and FastAPI adapters.** Phase 9.

**lektor-exporter: Lektor exporter.** Phase 10: record-level hybrid ownership with
sidecar enrichment.

**pelican-exporter: Pelican exporter.** Phase 11.

**staticjinja-exporter: Staticjinja adapter.** Phase 12.

**astro-data-adapter: Astro data adapter.** Phase 13: the complete
`SiteSpec`, editorial content included, supplied to an Astro site that keeps its
components and URLs. It is the one framework adapter that does not wait for the
`wei-app` compatibility exporter: it writes the Phase 2 canonical JSON rather than
going through the export-target registry, and its migration-parity tests stand in for
the compatibility exporter as the stability proof.

**template-package-proof: Template package proof.** Phase 14: one imported static
template curated in GrapesJS into a versioned package, configured per site, and built
from a complete `SiteSpec` with an events collection, proving the template-package path
and choosing its production renderer. It waits on the named site modules and the
approval store (draft exclusion) and gates no release; Template Studio and MissionOps
Studio are built outside `riko-site`.

---

## 14. Claude Code execution rules

For every phase:

1. Inspect current repository structure and conventions first.

2. Run baseline tests before editing.

3. State the exact files that will change.

4. Implement only the current phase.

5. Add or update tests in the same change.

6. Run formatting, linting, type checking, and tests using repository-configured
   commands.

7. Report:

   * files changed;
   * public APIs added;
   * compatibility impact;
   * test commands;
   * test results;
   * unresolved issues.

8. Do not silently change agreed architecture.

9. Do not invent a new framework abstraction when an agreed protocol already exists.

10. Do not add dependencies without explaining:

    * why they are needed;
    * whether they are optional;
    * how they affect the base installation.

11. Do not commit generated build output unless it is an explicit fixture.

12. Stop the phase when its acceptance criteria are met.

When implementation details conflict with the current repository, preserve the
architectural intent and document the smallest necessary adaptation.
