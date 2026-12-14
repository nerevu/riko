# Commercialization gameplan

## 1. Mission

Document how the **Riko ecosystem** can create commercial value without changing the
scope or licensing expectations of Riko Core.

Riko Core remains the configurable pipeline engine. Commercial products, managed
services, provider packs, Operations as Code tooling, hosted control planes, training,
and vertical solutions may be built **on** Core, but this plan does not make those
products part of the `riko` package or turn roadmap ideas into shipped product promises.

This plan exists so architectural work can preserve useful commercial seams while
technical gameplans remain authoritative for implementation contracts.

Related authoritative plans:

* `execution-semantics.md` — Core Pipeline/Context/execution/state/identity semantics;
* `extensibility.md` — plugins, workflow serialization, adapter packages, and ecosystem
  seams;
* `provider-integrations.md` — provider adapters and provider-specific import/export
  hooks;
* `operations-as-code.md` — Git-first operations, planning, deployment drift,
  import/normalization, compatibility, and migration semantics;
* `orchestration.md` — external scheduling/runners and durable run boundaries;
* `mcp.md` — capability catalog, execution policy, and approval;
* `azure-automation.md` / `microsoft-administration.md` — Microsoft execution and
  administration;
* `rdp-connect.md` — data-integration protocol/Connect direction;
* `riko-site.md` — framework-neutral site generation;
* `ai-inference.md` / `agent-scenarios.md` — AI and bounded agent-oriented workflows.

## 2. Ownership boundary

This plan owns **commercial strategy vocabulary and packaging hypotheses only**:

```text
commercial product families
service-led adoption motions
managed/hosted product opportunities
vertical solution packaging
small-nonprofit service packages
training/support/partner strategies
commercial validation gates
```

It does not own or redefine:

```text
Pipeline / Context / execution             execution-semantics.md
OperationSpec / OperationPlan              operations-as-code.md
CapabilityInfo / CapabilityPlan / policy   mcp.md
provider import/export mechanics           provider-integrations.md
scheduling / runners                       orchestration.md
Microsoft ChangePlan                       microsoft-administration.md
site model / SiteSpec                      riko-site.md
technical implementation order             implementation-sequence.md
```

Commercial language must not be used to bypass those boundaries. A feature is not a
technical promise merely because it is commercially attractive.

## 3. Commercial architecture

The preferred model is analogous to successful developer-infrastructure ecosystems: keep
the engine useful and independently adoptable, then monetize the organizational layer
around it.

```text
Riko Core
    configurable Pipeline engine
        ↓
ecosystem packages
    Connect / providers / Microsoft / MCP / AI / Site / Operations as Code
        ↓
commercial delivery
    managed services / operation packs / support / hosted control plane / private runners
        ↓
vertical products
    MSP / nonprofit / public-sector / data / digital-experience offerings
```

The important boundary is that
**Core powers the outcomes; Core is not the entire commercial product**.

A commercial control plane should normally treat Git/version-controlled definitions as
canonical when Operations as Code is in use. The control plane can manage collaboration,
policy, approvals, runs, evidence, environments, and deployment status without becoming
the authoring source of truth.

## 4. Primary product families

The current strategic product families are:

### Nerevu Data Automation

Built primarily from Core, Connect/RDP, connectors/providers, transformations,
artifacts, and orchestration. Candidate outcomes include managed data pipelines,
integrations, reporting hubs, data migration/enrichment, monitoring, and embedded
data-processing services.

### Nerevu IT Automation

Built primarily from Core, provider integrations, Microsoft adapters/administration,
Operations as Code, monitoring, and orchestration. Candidate outcomes include managed
Microsoft/Google standards, employee/device lifecycle automation, compliance evidence,
security-posture reporting, and repeatable MSP operations.

### Nerevu Intelligent Automation

Built primarily from Core, MCP/capabilities, AI inference, agent scenarios, policy, and
approval. The commercial distinction is controlled automation: AI may
propose/select/interpret while validated capabilities, policy, approval, deterministic
execution, and verification remain separate.

### Nerevu Digital Experience Automation

Built primarily from Core, `riko-site`, Connect/providers, artifacts, and optional AI
enrichment. Candidate outcomes include managed data-driven websites, public
program/resource directories, automated publishing, document/data experiences, and
integrated reporting. It spans both the templated MissionOps website (§7) and
content-driven custom client websites on an extensible CMS such as Payload.

These names are working strategy labels, not package names or Core API commitments.

### Offering portfolio

> **Provenance.** Proposed by the Nerevu marketing plan. Messaging, keyword research,
> channels, tools, and campaign figures are kept outside this plan; MSP Marketing Edge
> subscription terms (AI processing, adaptation, reuse across offerings) are
> unvalidated.

Each offering is a managed-service hypothesis tested with its own landing page before
any dedicated software is built; paying demand decides which one earns a product.

| Offering | Audience | Commercial model |
| --- | --- | --- |
| MissionOps | small nonprofits | packaged managed services (§7) |
| Managed IT Services | established organizations | recurring managed IT contracts (§5) |
| BidOps | government contractors | opportunity-matching subscription |
| GrantOps | grant seekers | funding-matching subscription and advisory |
| BoardOps | governing boards | managed governance services |
| MemberOps | membership organizations | managed membership services |
| ImpactOps | mission-driven organizations | managed analytics and impact reporting |

Launch order: MissionOps and Managed IT Services first, because both are existing
revenue that needs no new Riko work; then BidOps, GrantOps, BoardOps, MemberOps, and
ImpactOps as parallel experiments with working demos on sample or fictional records.
Managed IT Services is the step up from MissionOps as an organization's technology
grows, so a client never switches providers. BidOps builds on the HigherGov pipeline
([highergov-feed.md](highergov-feed.md)) and GrantOps reuses its collection and detail
views; neither publishes HigherGov-derived records until commercial data-use rights are
confirmed, and every other public demo uses fictional or authorized data.

The landing pages live in the Nerevu marketing site, separate from the product
repository that delivers client websites. They are SiteKit's first internal consumers:
Nerevu-original components built as the pages need them, Astro for static pages, Mithril
for interactive demos, and no dependency on unreleased Riko capabilities.

Growth is measured across all offerings with one analytics implementation, one CRM, and
one content hub, comparing cost per qualified lead and paid-pilot conversion first and
return on ad spend once revenue accrues, with recurring revenue counted separately from
contracted annual value. Two internal Riko use cases follow (C0 in §11), each consuming
existing contracts rather than defining new ones: marketing data integration
(advertising spend, analytics, CRM, and revenue reconciled into a performance report)
and content-pack processing, where each downloaded MSP Marketing Edge pack is extracted,
classified, branded, scheduled, and queued for human approval before publishing.
Automated portal downloads wait for an authorized access method. The measure is
profitable customer acquisition, not publishing volume.

## 5. MSP client-facing opportunities

Riko can support client-visible managed products rather than remaining invisible
automation behind helpdesk work. Candidate offerings include:

* a client operations portal spanning users, devices, licenses, backups, security,
  service health, and open actions;
* compliance-evidence and security-posture reporting with verified remediation history;
* managed Microsoft 365 or Google Workspace standards and identity/access reviews;
* employee onboarding/offboarding and device-provisioning operations;
* a client automation catalog exposing approved, policy-controlled operations;
* executive technology briefings, lifecycle/budget planning, and incident-readiness
  packs;
* managed reporting/data hubs across operational systems;
* managed website/data services and AI-assisted publishing;
* grant/program reporting automation for nonprofit and public-sector clients.

The common commercial value is not "Riko automation" as a feature. It is a repeatable
managed outcome implemented with shared Riko contracts.

## 6. Operations as Code commercial motion

Operations as Code creates several adoption and monetization paths while remaining an
ecosystem capability rather than a Core promise.

### Managed collaboration/control plane

Potential paid capabilities include repository/environment views, plan history,
approvals, execution history, operation-version deployment status, automation drift,
evidence retention, policy/governance, observability, and secret-provider integration.

### Private and customer-hosted runners

Regulated or private environments may execute approved operations on
customer/MSP-controlled runners while a hosted service coordinates metadata and policy.
Runner semantics remain technical concerns of the operations/orchestration/provider
plans rather than this commercial plan.

### Operation and provider ecosystem

Reusable operation packs, certified integrations, private catalogs/registries, provider
packs, and vendor-sponsored integrations can become commercial distribution channels.
Technical registration and compatibility contracts remain in their owning gameplans.

### Migration and automation portability

Automation-estate assessment and migration are strategic adoption levers:

```text
inventory proprietary automations
→ preserve source artifacts
→ normalize where semantics are known
→ report target compatibility/lossiness
→ migrate approved operations
→ establish Git/version control as the future source of truth
```

This can support RMM-to-RMM, workflow-platform-to-runner, or vendor-library-to-Git
migrations. **Portability is a goal and assessment result, not a promise that every
vendor artifact has a lossless equivalent.** `operations-as-code.md` owns that technical
honesty requirement.

### Services, support, and education

Potential revenue channels include Operations as Code assessments,
implementation/migration projects, managed deployment, enterprise support/LTS,
architecture advisory services, workshops, training, and later certification. Workshops
are useful early because the methodology can be taught before every hosted/product
feature exists.

### Enterprise governance and evidence

Policy, approvals, private runners, audit evidence, retained run history,
SSO/organization controls, and controlled deployment are natural enterprise layers. They
consume technical policy/evidence contracts; this plan does not define another policy
engine.

### Partnerships and embedding

Vendor-sponsored providers, certified integrations, marketplace partnerships,
OEM/embedded use, and supported distributions may extend reach. Riko Core's open
licensing should remain compatible with independent embedding; commercial value should
come from maintained ecosystem/services rather than artificial restrictions on Core.

## 7. Small-nonprofit strategy: MissionOps

A particularly good vertical is the small, volunteer-led or lightly staffed nonprofit
that needs a professional digital operating environment but cannot justify separate IT,
data, web, and systems teams.

The working service concept is **MissionOps**:

```text
website
+ Microsoft 365 or Google Workspace administration
+ identity/security basics
+ donor-system integration
+ volunteer management/integration
+ forms and workflow automation
+ reporting
+ support/advisory
```

The strategy is integration-first. Do not build a donor CRM or volunteer platform merely
because Riko can process the data. Prefer established systems when they fit, and use
Riko to normalize, integrate, automate, report, and publish across them.

Likewise, Microsoft 365 and Google Workspace are supported operating environments, not
competing Riko products. BYOD-heavy organizations may remain on Google Workspace or a
lightweight Microsoft configuration; organization-owned-device maturity can trigger
stronger endpoint-management options later.

### Packages

MissionOps is sold as three packages for organizations with one to five users. Prices
and competitor benchmarks are set outside this plan; it records only what each package
includes.

| Service | Essential | Standard | Premium |
| --- | --- | --- | --- |
| Cloud security and backup | Yes | Yes | Yes |
| Workspace management | Yes | Yes | Yes |
| Remote support | Yes | Yes | Yes |
| Reporting and analytics | Yes | Yes | Yes |
| Volunteer management | | Yes | Yes |
| AI adoption and optimization | | Yes | Yes |
| Workflow automation | | Yes | Yes |
| Donor management | | | Yes |
| Application integration | | | Yes |

The managed website is a separate add-on available with every package (below). The
package sets Nerevu's ongoing operational responsibilities, not what the website can do:
Standard adds ongoing POINT administration, and Premium adds ongoing Givebutter
administration and cross-application integration.

Large website redesigns, major migrations, custom applications, substantial data
remediation, and bespoke integrations remain project work rather than being silently
absorbed into a recurring package.

### MissionOps website

> **Provenance.** Folded from the MissionOps Sites briefs (product and architecture,
> competitive strategy, the Stage 1 site, the template-package proof, the phased
> MissionOps Studio plan and its ecosystem supplement, and the riko-site follow-up).
> Their tool choices are proposed defaults; template licensing,
> provider licensing, and API access are unvalidated.

**MissionOps Sites** is a managed nonprofit website service between DIY builders
(Squarespace, Wix) and web design agencies. Positioning: *configured by you, built and
managed by us.* A prospect picks a professionally designed template, configures it, and
buys a package; Nerevu prepares the content, applies the branding, provisions the
operational platforms, deploys, and maintains the site. It targets organizations
starting without established digital infrastructure, so the site is the entry point into
MissionOps, not a standalone build. It is a configurable managed service, not a
general-purpose builder: no blank-canvas pages, drag-and-drop layouts, client-designed
components, proprietary donor or volunteer platforms, or per-client application servers.

**Launch first, then replace stand-ins.** The first paying client never waits on a
Nerevu-built product. Each product starts as a stand-in built from existing tools and is
replaced only when the stand-in becomes a demonstrated bottleneck, never a hypothetical
one:

| Product | Mission | Stand-in | Transitional | Final |
| --- | --- | --- | --- | --- |
| Template Studio | create the design | licensed templates, Claude-assisted conversion | GrapesJS plus conversion scripts | internal template preparation and catalog tool |
| MissionOps Studio | configure the design | live template demos plus a selection form | Studio Lite, a preset configurator | full visual configurator |
| SiteKit | render the design | the template's own components | shared components and configuration package | reusable template rendering toolkit |
| `riko-site` | assemble the site content | Astro content collections and routes | Astro reading normalized source records | complete `SiteSpec` assembly and publication |
| Riko | process the data | native provider widgets, manual imports | scheduled scripts or released Riko capabilities | reusable operational data pipelines |

Astro, the editorial CMS, POINT, Givebutter, and static hosting stay permanent
third-party dependencies with no Nerevu replacement: Nerevu owns the integration and the
product experience, not the whole stack.

Template Studio and SiteKit carry no MissionOps business logic, so they also serve
Nerevu's own sites and custom client websites. SiteKit accepts content from any source
(sample fixtures, Astro content collections, Git-backed editorial files, Payload, or
`riko-site`) and renders it; it does not author templates, acquire or transform data,
run editorial workflows, set publication policy, assemble the canonical site, or deploy.

**Commercial model.** The website is a flat-priced recurring add-on, identical across
packages, plus a one-time standard setup fee waived with an annual commitment. Essential
can be bought directly; Standard and Premium lead to an engagement request; existing
clients can add the website alone. Standard setup covers the template license,
configuration and implementation, existing branding, guided content preparation, basic
POINT and Givebutter provisioning, standard integrations, CMS setup, and domain,
hosting, and deployment. Website conversion, full copywriting, photography, brand
identity, extensive migration, custom design, custom components, custom integrations,
and managed content updates are billed separately, and the setup-fee waiver never covers
them. Standard configuration, including compatible design changes after launch, is
included; custom work and a move to another licensed template are billable. Prices are
not yet set and are never hard-coded.

**Customer journey.** The target journey: browse the template catalog, configure it,
preview it on desktop, tablet, and mobile, then continue to the package selector with
the website add-on preselected; the template, its version, and the configuration carry
into checkout or the engagement request. It arrives in steps: the pilot client picks a
design in a consultation, the template catalog adds live demo sites and a selection
form, and MissionOps Studio Lite adds the configure-and-preview step.
Between purchase and launch, Nerevu runs a guided implementation
engagement (the standard setup above). After launch the client gets the editorial CMS,
an integrated visual configurator for standard design changes, the operational
platforms, preview and publish controls, and ongoing support.

**Templates.** Third-party designs
([ThemeForest](https://themeforest.net/category/site-templates/nonprofit) HTML/Figma,
Webflow, and similar catalogs) are converted progressively, starting with a small
diverse set, by *faithful adaptation*: the visual identity, typography, colors, and
compositions survive, while the implementation moves onto shared Astro foundations with
better accessibility and responsiveness. Those foundations grow from working sites. The
pilot site keeps its licensed template's own layout, navigation, section, and styling
components, and shares from the start only the Nerevu-original data-bound components
(program, people, news, and event lists and details, and the POINT and Givebutter
embeds), because their properties are the contract the Stage 2 adapter maps onto.
SiteKit later extracts navigation, layout, design tokens, configuration resolution, and
preview rendering once the templates and the configurator show what repeats.
Conversion is semi-automated (Claude-assisted,
tested, human visual review) and produces a versioned template package with its layouts,
components, variants, tokens, theme presets, configuration options, demo content,
license provenance, tests, and visual baselines. Every template supports one standard
nonprofit page set (Home, About, Programs, People, Events, News, Volunteer, Donate,
Contact) over one shared content model. A third-party template's components stay in that
template; only Nerevu-original components and open-source primitives are shared across
templates. The plan assumes Nerevu may convert a design and host a non-downloadable
preview of it before any client license is bought, and buys a client's license only once
that client commissions a site; that assumption is unconfirmed. License negotiation is
handled outside this plan, but catalog publication and client deployments wait on
confirmed rights. An alternative path for the SiteSpec-driven stage is under proof: an
internal operator imports a static HTML template into GrapesJS, curates it into a
versioned package of slots, variants, and bindings, and `riko-site` builds the
configured site from it (`riko-site.md` Phase 14, the `template-package-proof` slice).
Template Studio, the internal workbench built on that path, waits until Claude-assisted
conversion becomes the bottleneck; its exit is that a new template can be imported,
curated, tested, and released into the catalog without changing MissionOps Studio.
Stage 1 stays on Astro either way.

**Configurator.** MissionOps Studio is the configurator. A constrained configurator
reads each template package's declared
capabilities rather than hard-coding options: themes, palettes, font pairings, section
variants, section order and visibility, and enabled pages, with site-wide defaults and
page-level overrides only; individual records carry content, never design. The public
configurator uses fictional content, needs no account, and is a sales and requirements
tool; the post-launch configurator reuses it on the client's real content with drafts,
preview, publication, and rollback. The public preview, the post-launch preview, and the
production site share one rendering implementation, and equivalent output for the same
configuration and content is the critical acceptance criterion. Changing appearance
never alters record ids, URLs, editorial records, or operational data. Page enablement
is site configuration (`site.yml`) that Stage 2's `riko-site` reads, so the `SiteSpec`
route list already omits disabled pages; on the Astro path, theme, variants, and section
order are appearance configuration (`appearance.yml`) that only Astro reads. Preview,
checkout, provisioning, and rebuilds resolve settings in the same order: template
defaults, then site-wide choices, then page overrides. Credentials never appear in site
configuration or published assets.

Its first version, **Studio Lite**, is the public pre-sale configurator: templates,
predefined palettes and font pairings, supported section variants, section order and
visibility, and a responsive live preview, with the selected configuration exported into
checkout or the engagement request. Mithril drives the controls and the existing Astro
templates render; static preview variants and client-side switching are tried before any
shared preview backend. Studio Lite has fictional content only: no accounts, logo
uploads, organization content, custom branding, or deployment controls. Its exit:
Nerevu can reproduce a prospect's design from the exported configuration alone.

**Stack and stages.** Proposed defaults: Astro renders, Mithril drives the
configurator, TypeScript and Vite throughout, design tokens as CSS custom properties,
Pages CMS or Sveltia CMS (decided by `cms-evaluation` below) over Git-managed
Markdown/YAML/JSON, POINT for volunteers, Givebutter for donors and fundraising, static
hosting, and CI builds. The component foundation, preview mechanism, hosting, and
checkout provider are still to be evaluated. Static-first, with no per-client
application server or CMS database. The offering is staged so revenue never waits on
unreleased Riko work:

```text
Stage 1  connected website   Astro reads the CMS content directly; native
                             POINT/Givebutter widgets; no Riko dependency
Stage 2  automated website   Riko assembles the complete SiteSpec from editorial
                             content and operational data; Astro renders it
Stage 3  intelligent website provider API adapters, cross-platform impact reporting,
                             approved AI-assisted content, interactive directories
```

Stage 1 establishes only record identity and semantic content conventions compatible
with riko-site (stable ids, record types, references, publication state, route
conventions, ownership with one writer per field, public-field allowlists,
provider-independent component properties), plus stable
template and variant ids and a pinned template version, which the later configurator
and reproducible builds rely on. It does not reproduce SiteSpec.
Stage 2 replaces the data-loading and assembly layer without
changing editor content, URLs, CMS configuration, appearance configuration, or
presentation components; the technical contract is `riko-site.md` (Astro data adapter
phase) and its release is M10 in `implementation-sequence.md`.

**Ownership and operations.** Each client has an independent repository that depends on
its selected template and pinned shared packages, never the whole catalog or per-client
component forks. Clients own their content, media, and delivered implementation, subject
to template licenses; Nerevu owns its shared libraries, original designs, configurator,
and tooling. On cancellation the client receives enough source, configuration, content,
assets, and rights to run the site independently, so handoff never depends on a
subscriber-only package registry. Publishing is draft, preview, then explicit publish,
keeping the last good site on failure and supporting rollback; managed updates ship
compatible fixes and options but need approval for significant visual changes.
Recurring service covers hosting, CMS and configurator access, maintenance, standard
integrations, scheduled synchronization, automated publishing, and shared template
updates.

Design and data change independently and meet at the same rendering and deployment
path. An approved appearance change re-renders without refetching operational data,
though a page-enablement change re-runs site assembly and route validation. An
editorial or operational change rebuilds with the currently published configuration, so
updating an event or a metric never opens the configurator, and a scheduled data build
never publishes an unfinished appearance change. Each build records its template
version, configuration revision, content revision, `SiteSpec` hash when there is one,
renderer version, and output revision, which preview promotion, reproducible rebuilds,
and rollback rely on; the site repository's CI keeps that record.

Repositories are created when needed, never empty: the product repository first, a
client repository at each client's onboarding, and separate SiteKit or Template Studio
repositories only when extracting them from the product repository pays off.

**Client experience and positioning.** The Git-backed CMS (Pages CMS or Sveltia) is
already the user-friendly facade over Git: clients fill in forms and publish, never
touching repositories, commits, Astro, or deployment. Nerevu builds no further editorial
interface over it. The one client-facing addition is the constrained appearance
configurator above, which edits supported design options, not content. Beyond that, once
clients regularly use several applications, a branded launchpad may link the CMS,
configurator, POINT, Givebutter, reporting, workspace, and support, with no backend of
its own; a unified administration interface across those systems is deferred.

The intended editing flows, which still need validating with a real nontechnical user:

* **Onboarding:** the client receives three applications: the CMS for website content,
  POINT for volunteers, and Givebutter for donations and fundraising. They sign in to
  the CMS at a designated administration URL; Git commits and the rebuild happen behind
  the scenes.
* **CMS menu:** the CMS shows only what the client manages, for example Homepage, About
  Us, Programs, Staff & Board, News, Resources, Impact Stories, Contact Information, and
  Media Library.
* **Adding a program:** sign in, open Programs, choose New Program, enter its name,
  description, eligibility, and image, then save and publish; the site rebuilds itself.
  Volunteer opportunities and campaigns are created in POINT and Givebutter and reach
  the site through native widgets (Stage 1) or Riko publishing (Stage 2), never
  re-entered in the CMS.
* **Editing levels:** level 1, bookmarked links to the CMS, POINT, and Givebutter, is
  the Stage 1 default; level 2, a branded launchpad linking every service (navigation
  only, no backend or unified sign-in), is a useful enhancement; level 3, unified
  administration integrating all systems, is deferred.

The contrast with a content-driven custom client website, backed by an extensible CMS
such as Payload (blocks, drafts and versions, live preview wired to Astro, custom
collections and relationships, users and permissions), is editorial freedom, not ease
of use:

| | MissionOps | Custom client website |
| --- | --- | --- |
| Selling | Managed digital operations | Custom digital platform |
| Design | Licensed templates; client picks supported variants | Bespoke; client arranges available blocks |
| CMS | Lightweight editorial interface, predefined forms | Extensible application backend |
| Client autonomy | Content plus supported design configuration | Content and application-level |
| Operational data | Standardized: POINT, Givebutter | Client-specific collections |
| Publishing latency | Build and deploy time | Immediate with SSR; rebuild with SSG |
| Maintenance | Nerevu | Nerevu or the client's technical team |
| Revenue | Primarily recurring | Primarily project plus maintenance |
| Scalability | High | Moderate |

MissionOps deliberately restricts what clients manage; the custom website gives them
more autonomy. Custom client websites belong to Digital Experience Automation project
work (§4), not a MissionOps package.

**Competitive strategy.** Wired Impact is the benchmark for managed nonprofit websites;
Firespring and NonprofitWebsites are the other direct competitors, and DIY builders,
WordPress, freelancers, agencies, and AI site generators compete indirectly. AI is
making initial site creation cheap, so MissionOps differentiates on what happens before
and after generation: configure and preview before buying, professional templates
without bespoke design cost, connected nonprofit operations, a site kept current by
operational data, client ownership and portability, controlled flexibility, and
transparent purchasing. It competes on total first-year cost against managed providers,
never on subscription price against DIY builders, and accepts weaker design freedom,
marketing depth, and bespoke flexibility rather than chasing parity. Templates attract
customers; managed services retain them; operational integration and automation make the
offering defensible. Unreleased automated publishing is never marketed as existing.
Prices and competitor benchmarks are set outside this plan.

**Unresolved decisions.** Checkout must validate pricing and configuration server-side
and verify payment before provisioning, which sits awkwardly with static-first and no
application server; the checkout provider decides how. Also open: the component
foundation, the preview mechanism (which Astro components can re-render in the
browser), how each CMS candidate hosts the post-launch configurator, template licensing
and GrapesJS Studio SDK license terms, and the Stage 2 renderer for template packages
(Astro, Handlebars, or Jinja), which the template-package proof decides.

**Site-repository plan.** The product's own plan, to live in a `missionops-sites`
repository that is not yet created, holds its slices and phases. Managed delivery comes
before self-service, so revenue comes first, the design experience second, and
automated maintenance third:

```text
0   managed website pilot    one licensed template, manual configuration; first paying client
1   template catalog         three distinct templates with live demos and a selection form;
                             a second client onboarded without new frontend architecture
2   MissionOps Studio Lite   the public pre-sale configurator above
3   SiteKit                  shared rendering, components, and configuration extracted from
                             the working templates; a shared fix reaches several client
                             sites through a package upgrade
4A  Template Studio          when conversion is the bottleneck (see Templates above)
4B  riko-site integration    M10 in implementation-sequence.md
5   integrated ecosystem     provisioning, managed package upgrades, configuration
                             migration, deployment monitoring, post-launch configuration
6   advanced sites           Stage 3 above, plus expanded self-service branding
```

4A and 4B are independent: template conversion is not a prerequisite for data-driven
publishing. The pilot, the CMS evaluation, the pilot site, and publishing (preview,
deployment, rollback) make the minimum commercial release. Only the two slices below
are tracked here, because Riko's M10 depends on them; the catalog, MissionOps Studio,
SiteKit, the funnel, and provisioning stay off the M10 path, and `riko-site.md` tracks
the template-package proof.

#### Planning slices

<!-- planning-slices: Generated by `manage codegen --planning`. Do not edit manually. -->
| Slice | Lands with | Status |
| --- | --- | --- |
| [cms-evaluation · MissionOps CMS evaluation](#planning-slices) |  | Planned |
| [missionops-site · MissionOps connected website](#planning-slices) |  | Planned |
<!-- /planning-slices -->

**cms-evaluation: MissionOps CMS evaluation.** A one-working-day timebox that picks the
default editorial interface for Stage 1: Pages CMS or Sveltia CMS (with Sveltia CMS
Additions), each configured against the same minimal Astro site and shared Markdown/YAML
schemas. Its first criterion is whether a nontechnical nonprofit executive director can
manage the website without understanding or encountering Git concepts, tested with an
actual nontechnical user. It also compares client experience (including whether the
editor lives at the organization's own `/admin` URL), administration, security,
editorial workflow (drafts, preview, and explicit publication rather than publishing on
every save, which counts against Pages CMS's save-to-branch model), content
portability (stable ids and riko-site compatibility), operating costs at 1, 10, and 50
sites, and maintainability. Each candidate is scored on one publishing task with the
nontechnical user: save an incomplete item, preview it privately, publish it, and check
the public page. Integration with the post-launch configurator (directly, or the
smallest authenticated integration) is recorded but does not decide the choice. It
delivers both configurations, an evaluation matrix, the recommendation, and a migration
path between the two. Pages CMS stays the default unless Sveltia's benefits justify its
extra authentication infrastructure. Both candidates use identical content files and
components, with no CMS-specific content model or abstraction and no Riko or `SiteSpec`;
free tiers are preferred, capabilities are verified against documentation and working
prototypes rather than vendor articles, security checks cover MFA, roles, and tenant
isolation, and the evaluation never expands into a production implementation. It needs
no Riko work and gates no Core release; M10 waits on it only through `missionops-site`.

**missionops-site: MissionOps connected website.** Stage 1, to be built in a
`missionops-sites` repository that is not yet created, with no Riko work: the managed
pilot on one licensed Astro template, keeping that template's own layout, navigation,
section, and styling components; the shared Nerevu-original data-bound components
(program, people, news, and event lists and details, and the POINT and Givebutter
embeds); validated content collections over the shared nonprofit content model; the
chosen CMS's configuration; native POINT and Givebutter widgets; static hosting and
deployment; per-organization branding; and onboarding documentation, proven by one
production client site. Its content schemas fix the stable record ids, record types,
references, publication field, and URL rules, and its shared data-bound components fix
the normalized property interfaces. A shared component library beyond those (SiteKit),
the template catalog, MissionOps Studio, the commercial funnel, and provisioning
automation are outside it. It waits on `cms-evaluation` because the CMS choice shapes
its configuration and onboarding. Its exit: a site is provisioned from the licensed
template without changing the shared data-bound components;
content and branding are configured independently; a nontechnical user edits and uploads
media through the CMS without meeting Git; visitors donate through Givebutter and sign
up to volunteer through POINT with no data re-entry; a published change deploys; the
site is accessible, responsive, and indexable; optional sections disable cleanly; it
runs on static hosting with no app server; procedures are documented; and the template
selection and configuration are captured at onboarding and reused by MissionOps Studio.
`riko-site.astro-data-adapter` waits on it: the adapter maps `SiteSpec` onto those
interfaces, and its migration-parity tests compare against this site.

## 8. Nonprofit data and automation opportunities

MissionOps can converge fragmented operational data without requiring a monolithic
replacement system. Useful canonical business concepts include people/organizations,
donors/donations, campaigns, volunteers/activities, programs, events, grants, documents,
interactions, and form submissions. The technical schemas belong to future vertical
packages, not this strategy plan.

High-value standard operations include staff onboarding/offboarding, donor
acknowledgements, volunteer intake, volunteer-hours reporting, contact routing,
staff/board directory synchronization, content-to-newsletter drafts, and recurring
leadership reports.

A managed website is especially valuable when it becomes an output of the same operating
data: programs, staff, events, resources, impact metrics, donations, volunteer
opportunities, and news can flow through reviewed pipelines into `riko-site` rather than
being maintained as disconnected copies.

## 9. Public-sector and nonprofit expansion

The same ecosystem can support larger public-sector/nonprofit engagements around digital
modernization, accessibility-aware web publishing, compliance evidence, managed
Microsoft administration, data/reporting infrastructure, grant/program reporting,
monitoring, and integration. Vertical packs should encode repeatable domain knowledge
while keeping customer-specific policy and credentials outside reusable source
definitions.

## 10. Commercial validation gates

Before describing a future strategy as a mature product, require evidence appropriate to
the claim:

```text
working technical contract in the authoritative gameplan/package
production-quality provider coverage for the target use case
repeatable deployment and verification
security/redaction/policy tests
documentation and upgrade path
real customer/internal operating evidence
supportable observability and failure handling
```

MissionOps Sites proves its differentiators commercially through funnel conversion
(catalog visitor to configuration, configuration to package selector, selector to
purchase), delivery efficiency (template conversion hours, implementation hours, time
from purchase to launch, monthly support hours per client), and economics and retention
(first-year contribution margin under the setup-fee waiver, website add-on attachment,
package upgrades, client retention, automated content adoption). Baselines come from the
first client engagements before any numeric target is set and before catalog expansion
or a price decision.

The other offerings (§4 "Offering portfolio") each have one demand signal: paid annual
service commitments (MissionOps), qualified assessment bookings (Managed IT Services),
paid matching subscriptions (BidOps, GrantOps), boards adopting the managed portal
(BoardOps), associations migrating or integrating member records (MemberOps), and paid
engagements with recurring reporting obligations (ImpactOps).

A hosted control plane additionally needs tenancy isolation, identity/access management,
evidence retention policy, runner security, billing/entitlement design, and operational
support. Those are not requirements for Riko Core itself.

## 11. Commercial sequencing

A pragmatic sequence is:

```text
C0  Nerevu internal dogfooding + client-specific managed automations
C1  repeatable service packs, assessments, workshops, and migrations
C2  maintained operation/provider packs + managed Operations as Code
C3  collaboration/control-plane features, private runners, governance, evidence
C4  enterprise support, partner/certified ecosystem, training/certification
C5  broader OEM/embedded and marketplace distribution where validated
```

This sequence is commercial, not the technical implementation dependency graph.
`implementation-sequence.md` remains authoritative for implementation order.

## 12. Definition of done

1. Riko Core remains independently useful and is not redefined as the commercial
   platform.
2. Ecosystem product families map cleanly to technical owners rather than inventing
   parallel APIs.
3. Operations as Code supports commercial migration/governance opportunities without
   promising universal lossless portability.
4. MSP offerings are expressed as client outcomes, not as a list of internal Riko
   features.
5. The small-nonprofit strategy keeps the Essential, Standard, and Premium packages,
   with the managed website as an add-on, without embedding transient pricing in
   architecture docs.
6. Commercial plans can evolve without forcing changes to Core runtime contracts.
