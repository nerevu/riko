# MissionOps — Managed Nonprofit Website Brief

## 1. Overview

MissionOps is Nerevu's managed digital operations offering for small, volunteer-led and
lightly staffed nonprofits that cannot justify dedicated IT, data, web and systems
teams.

The website offering primarily targets organizations starting from scratch or without an
established digital infrastructure. Rather than simply building a website, MissionOps
establishes a connected environment for managing volunteers, donors, organizational
content and operational data.

**Value proposition:** A professional nonprofit website that stays current through the
systems the organization already uses to operate.

The objective is to establish a repeatable, low-maintenance website architecture that
generates recurring service revenue without requiring bespoke development for every
organization.

This brief covers the Stage 1 site and its migration to Riko. Two companion briefs
extend it: `MissionOps-sites-architecture.md` (the MissionOps Sites product: template
catalog, visual configurator, commercial model and architecture) and
`MissionOps-sites-differentiation.md` (competitive strategy). Where they differ, the
architecture brief is current. `riko-site-supplement-brief.md` proposes a separate
proof of GrapesJS-curated template packages for the SiteSpec-driven stage.

## 2. Technology Stack

| Layer                | Technology                        | Responsibility                                                 |
| -------------------- | --------------------------------- | -------------------------------------------------------------- |
| Presentation         | Astro                             | Static site generation, layouts, routing and SEO               |
| Editorial CMS        | Pages CMS (provisional, §5)       | Organization-specific content and media                        |
| Volunteer management | POINT                             | Volunteers, opportunities and engagement                       |
| Donor management     | Givebutter                        | Donors, donations, campaigns and fundraising                   |
| Workspace            | Google Workspace or Microsoft 365 | Collaboration, calendars, documents and operational records    |
| Data integration     | Riko                              | Data acquisition, normalization, transformation and enrichment |
| Site assembly        | riko-site                         | Canonical site model and controlled publishing                 |
| Interactivity        | Mithril                           | Advanced client-side components, where needed                  |
| Frontend language    | TypeScript                        | Custom frontend functionality                                  |
| Build tooling        | Vite                              | Integrated through Astro                                       |
| Source control       | GitHub                            | Content, configuration, source code and version history        |
| Hosting              | Static hosting                    | Cloudflare Pages or equivalent                                 |
| Automation           | GitHub Actions or equivalent      | Scheduled builds, validation and deployment                    |

### Architectural principles

- Static-first, with no dedicated production application server.
- No separate CMS database.
- No React, Django or PHP in the website implementation.
- Prefer native provider integrations over custom implementations.
- Minimize recurring software licensing costs.
- Maintain a clear path for client ownership and handoff.
- Keep Riko independent of the presentation framework.
- Do not require unreleased Riko functionality to launch the initial website.

## 3. Content Ownership

Each category of information must have an authoritative source. Avoid requiring staff to
maintain the same information across multiple systems.

| Content                        | Source of truth                            |
| ------------------------------ | ------------------------------------------ |
| Mission, vision and values     | Pages CMS                                  |
| Organization history           | Pages CMS                                  |
| Homepage copy                  | Pages CMS                                  |
| Program descriptions           | Pages CMS                                  |
| Staff and board biographies    | Pages CMS                                  |
| News and announcements         | Pages CMS                                  |
| Impact stories                 | Pages CMS                                  |
| Branding and media             | Pages CMS                                  |
| Volunteer opportunities        | POINT                                      |
| Volunteer activity and hours   | POINT                                      |
| Fundraising campaigns          | Givebutter                                 |
| Donation processing            | Givebutter                                 |
| Fundraising events             | Givebutter                                 |
| General organizational events  | Designated shared calendar                 |
| Public documents and resources | Pages CMS or designated workspace folders  |
| Computed impact metrics        | Riko-generated data                        |
| Navigation and page layouts    | Website configuration and shared templates |

Pages CMS provides a minimal editorial interface backed by Git-managed Markdown and
structured content files.

Clients edit content and choose among the supported design options of their template
(through the visual configurator in the architecture brief), never free-form layouts.
Nerevu maintains the underlying templates, components and integrations.

## 4. Standard Website Structure

The starter website should support the following pages and collections. Individual
sections can be enabled or disabled according to organizational needs.

| Page           | Purpose                                                                    |
| -------------- | -------------------------------------------------------------------------- |
| Home           | Introduce the organization, highlight its mission and encourage engagement |
| About          | Mission, vision, history and organizational background                     |
| Programs       | Directory of programs and services                                         |
| Program detail | Individual program information and participation requirements              |
| Our People     | Staff, leadership and board members                                        |
| Volunteer      | Volunteer opportunities and registration through POINT                     |
| Events         | Upcoming organizational, volunteer and fundraising events                  |
| Donate         | Donation and fundraising functionality through Givebutter                  |
| Impact         | Organizational outcomes, metrics and success stories                       |
| News           | Announcements, articles and organizational updates                         |
| Article detail | Individual news and editorial content                                      |
| Resources      | Documents, community resources and useful links                            |
| Contact        | Contact information and inquiry mechanisms                                 |
| Privacy        | Organization-specific privacy information                                  |

Do not generate empty pages simply because they exist in the template. Navigation should
reflect the sections enabled for each organization.

## 5. Editorial CMS

Configure Pages CMS through a reusable `.pages.yml` configuration.

### Singleton content

- Organization profile
- Homepage content
- About content
- Contact information
- Branding and social links
- Default SEO metadata

### Content collections

- Programs
- People
- News and articles
- Resources
- Impact stories
- Testimonials
- Media

### Editorial requirements

- Rich-text editing.
- Image and document uploads.
- Required fields and schema validation.
- Stable identifiers and slugs.
- Draft and published states.
- Publication dates.
- Featured content selection.
- Alternative text for images.
- Content-specific SEO overrides.
- Version history through Git.

Where Pages CMS does not provide a native publishing or approval feature, implement the
minimum necessary content fields and build-time validation rather than creating a
separate administration application.

### Client editing experience

The Git-backed CMS is already the client's facade over Git. Clients sign in at a
designated administration URL, fill in forms and a rich-text editor, and publish; Git
commits and the rebuild happen behind the scenes. They never interact with Astro,
GitHub, Riko, deployment or hosting.

At onboarding the client receives three applications: the CMS for website content,
POINT for volunteers and Givebutter for donations and fundraising. Configure the CMS
so it shows only what the client manages, for example:

```text
Website Content
├── Homepage
├── About Us
├── Programs
├── Staff & Board
├── News
├── Resources
├── Impact Stories
├── Contact Information
└── Media Library
```

Adding a program is: sign in, open Programs, choose New Program, enter its name,
description, eligibility and image, then save and publish; the site rebuilds itself.
Volunteer opportunities and fundraising campaigns are created in POINT and Givebutter
and reach the website through native widgets (Stage 1) or Riko publishing (Stage 2).
The client never enters the same information in the CMS.

Do not build a facade over the CMS: it would recreate the custom administration
interface this architecture exists to avoid. The one client-facing addition is the
constrained appearance configurator from the architecture brief, which edits supported
design options, not content. A unified portal has three levels:

| Level | Implementation                                       | Recommendation     |
| ----- | ---------------------------------------------------- | ------------------ |
| 1     | Bookmarked links to the CMS, POINT and Givebutter    | Stage 1 default    |
| 2     | Branded MissionOps launchpad linking to all services | Useful enhancement |
| 3     | Unified administration integrating all systems       | Defer              |

A launchpad (Website, Volunteers, Fundraising, Reports, Workspace, Support) is a
navigation layer only: no CMS, backend or unified authentication. It can live in the
client's Google Workspace or Microsoft 365 environment. Consider it once clients
regularly use several of the applications.

This describes the intended configured experience, not one validated out of the box;
the CMS evaluation tests it.

### CMS evaluation

Pages CMS is the provisional default. Before the starter site is built, a
one-working-day evaluation decides whether Pages CMS or Sveltia CMS (including Sveltia
CMS Additions) becomes the default editorial interface for MissionOps nonprofit
websites.

**Scope.** Configure both CMS options against the same minimal Astro website and shared
Markdown/YAML content schemas, covering organization settings, programs, staff profiles,
news and media. Evaluate:

- **Git-free editing:** Can a nontechnical nonprofit executive director manage their
  website without understanding or encountering Git concepts (repositories, commits,
  branches, pull requests, Markdown)? Test this with an actual nontechnical user, not
  by inspection.
- **Client experience:** Editing, media uploads, mobile usability, access without
  GitHub accounts (Pages CMS email invitations; Sveltia CMS Additions password or
  emailed sign-in link) and where the editor lives (Pages CMS is a hosted application;
  Sveltia can sit at the organization's own `/admin` URL, which feels integrated).
- **Administration:** Client onboarding, offboarding, multi-site management and account
  recovery.
- **Security:** MFA, role-based access, repository permissions and tenant isolation.
- **Editorial workflow:** Drafts, approvals, deployment previews and externally
  generated pull requests. Pages CMS saves straight to the chosen branch; Sveltia can
  offer draft, review and publish steps without exposing pull requests. The
  architecture brief requires draft, preview and explicit publication rather than
  publishing on every save.
- **Configurator integration:** Whether the candidate can host the post-launch visual
  configurator directly, and otherwise the smallest authenticated integration needed.
- **Content portability:** Stable UUIDs, cross-references, structured fields and
  compatibility with future riko-site integration.
- **Operating costs:** Free-tier limitations, infrastructure requirements, licensing and
  administrative overhead at 1, 10 and 50 client websites.
- **Maintainability:** Project maturity, dependency footprint, configuration complexity
  and vendor independence.

**Constraints.**

- Use identical content files and Astro components for both implementations.
- Do not introduce CMS-specific content models or a generic CMS abstraction.
- Do not require Riko or implement SiteSpec assembly.
- Prefer free tiers and minimize infrastructure maintenance.
- Verify capabilities against current documentation and working prototypes rather than
  vendor comparison articles.

**Deliverables.**

- Working CMS configurations for both candidates.
- Side-by-side evaluation matrix.
- Security and operational limitations.
- Recommended default CMS with supporting rationale.
- Documented migration path between the two.

**Exit criteria.** Select the CMS that provides the best balance of client usability,
security, editorial governance and recurring operational costs. Pages CMS remains the
default unless Sveltia demonstrates sufficient benefits to justify its additional
authentication infrastructure.

Timebox the evaluation to one working day. Do not expand it into a production website
implementation.

## 6. Shared Design System

Build a reusable Astro component library that can also serve Nerevu's company website
and custom client websites.

### Layouts

- Default page
- Landing page
- Collection directory
- Collection detail
- Article
- Campaign
- Resource directory

### Components

- Header and navigation
- Footer
- Hero section
- Rich-text section
- Call to action
- Program card and grid
- Person card and directory
- Event card and calendar
- Article card and list
- Resource card and directory
- Impact metric
- Testimonial
- Image gallery
- Partner and sponsor logos
- Donation widget
- Volunteer widget
- Contact information
- Newsletter signup
- Charts and maps

### Branding

Support organization-specific configuration for:

- Logo and favicon
- Primary, secondary and accent colors
- Typography
- Organization name and contact information
- Social media links
- Photography and imagery
- Navigation
- Calls to action
- Enabled sections
- Provider identifiers

Use CSS custom properties and reusable design tokens. Avoid client-specific component
forks wherever possible.

Components must accept normalized properties rather than retrieve data directly from
individual providers.

## 7. POINT and Givebutter Integration

Use POINT and Givebutter as the standard operational platforms provided during
MissionOps onboarding.

### POINT

Prefer native functionality for:

- Volunteer opportunity listings
- Volunteer registration
- Volunteer event information
- Volunteer portal access
- Volunteer activity management

### Givebutter

Prefer native functionality for:

- Donation forms
- Fundraising campaigns
- Fundraising progress indicators
- Event registration and ticketing
- Donor management
- Newsletter signup

Use the native POINT–Givebutter integration where supported rather than implementing
duplicate contact synchronization.

Confirm feature availability, subscription requirements and API access before
implementation.

Provider widgets should have accessible fallback links and should not prevent the
surrounding website from functioning when a provider is unavailable.

Do not build a custom donor CRM, volunteer platform, payment processor or registration
system.

## 8. Riko and riko-site Integration

The long-term architecture combines editorial content with operational data through a
framework-neutral publishing pipeline.

```text
Pages CMS / Git content
POINT
Givebutter
Workspace records
Shared calendars
External data sources
        |
        v
Riko pipelines
        |
        +-- Fetch
        +-- Normalize
        +-- Combine
        +-- Validate
        +-- Enrich (optional)
        |
        v
SiteArtifact records
        |
        v
Publication review
        |
        v
SiteSpec
        |
        v
Astro
        |
        v
Static website
```

### Responsibilities

**Riko** owns data acquisition and transformation.

**riko-site** owns canonical site assembly, route validation, publication state and
export contracts.

**Astro** owns layouts, presentation, asset processing and static HTML generation.

The Astro integration should consume validated SiteSpec data without requiring Riko to
generate Astro source code or implement frontend compilation.

Preserve SiteSpec as a framework-neutral boundary. Astro must not become the canonical
site model.

### Content ownership boundaries

- Editors own manually authored content.
- Riko owns generated records and computed fields.
- Generated data must never overwrite editor-owned content.
- Enrichment should be maintained separately where necessary.
- Each field should have exactly one authoritative writer.
- Use stable record identifiers rather than filenames as identity.

Consult the existing Riko site-generation gameplan:

`nerevu/riko/_docs/gameplans/riko-site.md`

The Astro export integration is a proposed extension to that gameplan, not currently
shipped functionality.

### Assembly decision: Astro-native in Stage 1, SiteSpec-driven in Stage 2

Use Astro-native content collections for Stage 1, and transition to full SiteSpec-driven
assembly in Stage 2.

Keep three contracts distinct. They have different responsibilities and need not share a
JSON representation:

- **Authoring schema** — what editors write in Pages CMS.
- **Canonical site model** — SiteSpec, owned by riko-site.
- **Presentation contract** — the normalized properties shared components accept.

**Stage 1** must not depend on Riko or implement a provisional SiteSpec assembler. Astro
reads Pages CMS-managed Markdown and structured files directly, validates content,
resolves references and generates routes. No intermediary JSON export is needed.

**Stage 2:** Riko consumes both editor-owned content and operational data and assembles
the complete SiteSpec. SiteSpec becomes authoritative for site-wide assembly, routes,
cross-references and publication filtering. Astro remains responsible for presentation
and static generation. Pages CMS keeps working exactly as before.

Do not adopt a permanently split model in which Astro merges Pages CMS content with a
partial, Riko-generated SiteSpec. It leaves Astro resolving conflicts between two
independently assembled representations, and it blurs route ownership, publication
filtering, collection ordering and references between authored and generated records.

#### Contracts to establish in Stage 1

| Contract        | Stage 1 requirement                                                            |
| --------------- | ------------------------------------------------------------------------------ |
| Record identity | Stable IDs independent of filenames and slugs                                  |
| Record types    | Consistent semantic types for programs, people, articles, events and resources |
| Field naming    | Consistent with planned riko-site conventions where applicable                 |
| Relationships   | References using stable record IDs                                             |
| Publication     | Explicit publication state                                                     |
| Routing         | Consistent slug and URL conventions                                            |
| Ownership       | Separate editor-owned and generated content                                    |
| Components      | Accept normalized, provider-independent properties                             |
| Branding        | Separate configuration from editorial content                                  |

Not established in Stage 1: full SiteSpec serialization, SiteArtifact envelopes,
renderer and runtime registries, generic query evaluation, hash-bound approval
infrastructure, or a TypeScript implementation of the site assembler. The only design
work brought forward from riko-site is record identity and semantic content conventions.
The final SiteSpec serialization and the Astro data adapter remain Stage 2 decisions.

#### The migration seam

Shared components accept normalized properties and never depend on Astro collection
entry types. A program component takes:

```ts
interface Program {
  id: string
  slug: string
  title: string
  description: string
  image?: string
  contactId?: string
}
```

not `CollectionEntry<"programs">`. Collection-specific loading and normalization stay at
the page or data-loading boundary.

| Responsibility             | Stage 1            | Stage 2       |
| -------------------------- | ------------------ | ------------- |
| Content loading            | Astro collections  | Riko          |
| Source normalization       | Astro loader       | Riko modules  |
| Cross-reference validation | Astro build checks | riko-site     |
| Route compilation          | Astro              | riko-site     |
| Publication filtering      | Astro loader       | riko-site     |
| Component properties       | Shared contract    | Same contract |
| Rendering                  | Astro              | Astro         |

The migration replaces the data-loading and assembly layer without changing editor-owned
content, URLs, CMS configuration or shared presentation components. The
one-writer-per-field rule holds throughout: Riko never overwrites editor-owned content.

#### Stage 2 handoff decisions

- Markdown bodies reach Astro as raw Markdown, and Astro renders them as in Stage 1.
- Media stay repository-relative paths that Astro's asset pipeline resolves.
- Astro generates every page from the SiteSpec route list and keeps no routing of its
  own. URLs equal the Stage 1 URLs.
- riko-site writes canonical SiteSpec JSON. The mapping onto component properties is
  TypeScript in the shared site package.
- An editor-owned record's publication state comes from its CMS field. Hash-bound
  approvals apply only to generated and AI-produced content.
- The first Riko-driven release reads public calendar feeds only, runs in the site
  repository's CI, and installs riko-site from PyPI.

Migration acceptance tests must show that equivalent Stage 1 content and Stage 2
SiteSpec inputs produce equivalent published routes and component content.

## 9. Repository Architecture

Use one repository per organization with shared templates and components maintained
centrally.

Illustrative structure:

```text
missionops-site/
├── .github/
│   └── workflows/
│       └── deploy.yml
├── .pages.yml
├── content/
│   ├── organization.yml
│   ├── homepage.yml
│   ├── about.md
│   ├── programs/
│   ├── people/
│   ├── news/
│   ├── resources/
│   └── impact/
├── generated/
│   ├── events.json
│   ├── metrics.json
│   └── site-spec.json
├── pipelines/
├── public/
│   └── media/
├── src/
│   ├── components/
│   ├── layouts/
│   ├── pages/
│   ├── styles/
│   └── content.config.ts
├── astro.config.ts
├── package.json
└── README.md
```

The `generated/` and `pipelines/` directories become active as Riko integration is
introduced.

### Shared versus organization-specific code

| Shared                        | Organization-specific |
| ----------------------------- | --------------------- |
| Astro components              | Editorial content     |
| Page layouts                  | Branding              |
| Design system                 | Media                 |
| CMS configuration template    | Provider identifiers  |
| Provider widget components    | Enabled sections      |
| Content schemas               | Domain configuration  |
| Build and validation logic    | Publication policies  |
| Standard pipeline definitions | Data source mappings  |

Distribute shared functionality through versioned packages or reusable integrations.
Avoid permanently duplicating the full implementation across client repositories.

## 10. Implementation Stages

### Stage 1 — Connected Website

Deliver a usable nonprofit website without waiting for riko-site.

- Build the reusable Astro template and design system.
- Define validated content collections.
- Configure Pages CMS.
- Integrate POINT and Givebutter using native widgets.
- Configure static hosting, deployment and custom domains.
- Provide organization-specific branding.
- Establish documentation and client onboarding procedures.

At this stage, Astro reads editor-owned content directly.

### Stage 2 — Automated Website

Introduce Riko-powered publishing.

- Load and normalize one or more operational data sources.
- Assemble SiteArtifact records and SiteSpec.
- Export validated site data for Astro.
- Generate event listings and approved impact metrics.
- Support scheduled rebuilds.
- Introduce hash-bound publication approvals.
- Monitor builds and retain the last successful deployment on failure.

The existing website should not require a redesign to adopt these capabilities.

### Stage 3 — Intelligent Website

Introduce advanced integration and enrichment where commercially justified.

- POINT and Givebutter API adapters.
- Cross-platform impact reporting.
- Automated organizational summaries.
- AI-assisted news and impact stories.
- Searchable directories.
- Interactive dashboards and visualizations.
- Content-to-newsletter workflows.
- Additional provider integrations.

AI-generated editorial content must require human approval before publication.

## 11. Quality, Security and Operational Requirements

### Accessibility and SEO

- Target WCAG 2.2 AA.
- Responsive, mobile-first layouts.
- Semantic HTML and keyboard navigation.
- Static HTML for indexable content.
- Page titles, descriptions and canonical URLs.
- Open Graph metadata.
- XML sitemap and RSS feed.
- Structured data where appropriate.
- No Prerender.io dependency.

### Security and privacy

- Store credentials outside public content and generated artifacts.
- Use read-only provider access wherever possible.
- Explicitly allowlist public fields.
- Sanitize externally sourced HTML.
- Never publish donor identities, private volunteer records or internal staff
  information without authorization.
- Exclude drafts and rejected content from production builds.
- Invalidate approvals when approved content changes.
- Keep preview content out of public deployments.

### Deployment and maintenance

- Automatically rebuild after CMS content changes.
- Support scheduled data refreshes.
- Validate schemas, routes and references before deployment.
- Prevent overlapping builds from publishing stale content.
- Retain the last successful deployment when a build fails.
- Notify Nerevu of integration or deployment failures.
- Support rollback.
- Pin and periodically review dependencies.

## 12. Commercial Boundaries

The website is a managed service, not an unlimited web development subscription.

### Recurring service

- Website hosting and availability monitoring
- Editorial CMS access
- Routine maintenance
- Standard provider integrations
- Scheduled data synchronization
- Automated publishing
- Shared template and component updates
- Publication and integration troubleshooting

### Separately scoped project work

- Initial website implementation
- Major redesigns
- Existing content migration
- Custom page types and components
- Bespoke provider integrations
- Significant data remediation
- Custom application functionality

The managed website is a flat-priced recurring add-on available with every MissionOps
package (Essential, Standard and Premium); see the architecture brief's commercial
model.

## 13. Non-Goals

- General-purpose page builder.
- Proprietary CMS.
- Custom administration facade over the Git-backed CMS, or a unified administration
  portal across the CMS, POINT and Givebutter. The constrained appearance configurator
  is in scope.
- Custom donor or volunteer management platform.
- Arbitrary client-designed page layouts.
- Dedicated backend server for every organization.
- Multi-tenant hosted website management platform for the initial release.
- Two-way synchronization between generated website content and source systems.
- AI inference in the browser.
- Automatically publishing approval-required AI content.
- Implementing functionality already adequately provided by POINT or Givebutter.
- Supporting every potential CMS, hosting provider or frontend framework.

## 14. Initial Acceptance Criteria

The initial implementation is complete when:

- A new nonprofit website can be provisioned from the shared template without modifying
  shared components.
- Organization-specific content and branding can be configured independently.
- A nontechnical user can edit content and upload media through the chosen CMS without
  encountering Git concepts, confirmed with an actual nontechnical user.
- Clients manage volunteer and fundraising data only in POINT and Givebutter, never
  re-entering it in the CMS.
- Published content changes trigger a successful deployment.
- Visitors can donate through Givebutter and register for volunteer opportunities
  through POINT.
- The website is accessible, responsive and indexable.
- Optional sections can be disabled without leaving broken navigation or empty pages.
- The website runs on static hosting without a dedicated application server.
- Deployment and maintenance procedures are documented.
- The architecture provides a clear migration path to riko-site without duplicating
  content models or rebuilding the presentation layer.

## 15. Instructions for Claude

Before implementation:

1. Review existing Nerevu website architecture, frontend conventions and reusable
   components.
2. Review the Riko site-generation gameplan and commercialization strategy.
3. Identify existing components and utilities that can be reused.
4. Confirm the editorial CMS chosen by the CMS evaluation (§5), and verify POINT and
   Givebutter integration capabilities and licensing constraints.
5. Propose the smallest maintainable implementation that satisfies Stage 1.
6. Identify architectural decisions that need to be made now to accommodate Stage 2
   without prematurely implementing it.

Produce:

- Recommended architecture and package boundaries.
- Repository and shared component structure.
- Content schemas and CMS configuration.
- Standard page and component inventory.
- Deployment and onboarding workflow.
- Phased implementation plan.
- Acceptance tests.
- Dependencies, trade-offs and unresolved decisions.

Prioritize simplicity, repeatability, accessibility, low operating costs and long-term
maintainability. Avoid speculative abstractions and do not implement the entire
riko-site roadmap as part of the initial website.

The brief deliberately separates the
**revenue-ready starter website from the future Riko integration**. It also treats Pages
CMS, static hosting and a shared Astro component package as proposed defaults rather
than irreversible dependencies. Provider licensing and the Astro export contract still
need validation.
