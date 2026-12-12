# MissionOps Sites — Product & Architecture Brief

## 1. Product Vision

MissionOps Sites is a managed nonprofit website service that bridges the gap between DIY
website builders such as Squarespace and traditional web design agencies.

It primarily targets small, volunteer-led and lightly staffed nonprofits starting from
scratch or lacking established digital infrastructure.

**Positioning: Configured by you. Built and managed by us.**

Prospective clients explore professional website designs, configure their preferences,
preview the results and select a MissionOps service package. Nerevu handles
implementation, organizational content preparation, branding, operational integrations,
deployment and ongoing maintenance.

The website is an entry point into the broader MissionOps offering, not an isolated web
design product.

### Objectives

- Deliver professionally designed websites without bespoke design work for every client.
- Reduce sales, discovery and implementation costs through a visual configurator.
- Offer a broad catalog of nonprofit-specific website designs.
- Establish recurring revenue through managed services.
- Connect websites to the systems nonprofits use to operate.
- Preserve client ownership and portability.
- Progressively automate template conversion, website provisioning and data-driven
  publishing.

## 2. Product Boundaries

MissionOps Sites is a configurable managed website service, not a general-purpose
website builder.

| MissionOps Sites | Not MissionOps Sites |
|---|---|
| Professionally designed templates | Blank-canvas website creation |
| Constrained visual configuration | Arbitrary drag-and-drop layouts |
| Guided content preparation | Unlimited copywriting |
| Compatible component variants | Client-designed components |
| Managed operational integrations | Proprietary donor and volunteer platforms |
| Structured editorial CMS | General-purpose application backend |
| Static-first architecture | Dedicated application server per client |
| Portable websites | Proprietary hosting lock-in |

The product should provide meaningful design flexibility without evolving into
Squarespace, Wix or Webflow.

## 3. Commercial Model

### Existing MissionOps packages

The managed website is an optional, flat-priced recurring add-on available across all
MissionOps packages.

Current annual package pricing for organizations with 1–5 users:

| Service | Essential | Standard | Premium |
|---|---:|---:|---:|
| Annual subscription | $948 | $1,188 | $1,428 |
| Monthly equivalent | $79 | $99 | $119 |
| Cloud Security & Backup | Yes | Yes | Yes |
| Workspace Management | Yes | Yes | Yes |
| Remote Support | Yes | Yes | Yes |
| Reporting & Analytics | Yes | Yes | Yes |
| Volunteer Management | | Yes | Yes |
| AI Adoption & Optimization | | Yes | Yes |
| Workflow Automation | | Yes | Yes |
| Donor Management | | | Yes |
| Application Integration | | | Yes |

Website design quality, template availability and standard configuration capabilities do
not vary by package.

### Website pricing

- Identical recurring website add-on fee across all packages.
- One-time standard website setup fee.
- Standard setup fee waived with an annual commitment.
- Direct purchase available for Essential.
- Standard and Premium lead to an engagement request.
- Existing MissionOps customers can purchase the website add-on independently.

The actual website add-on and setup prices remain to be determined. Do not hard-code
provisional prices into the application.

### Standard website setup

- Applicable template licensing.
- Website configuration and implementation.
- Application of existing organizational branding.
- Guided content preparation using existing organizational materials.
- Content organization, formatting and light editing.
- Basic POINT and Givebutter provisioning.
- Standard provider integrations.
- CMS configuration.
- Domain, hosting and deployment configuration.

### Additional paid services

| Add-on | Billing |
|---|---|
| Website conversion | One-time |
| Full copywriting | One-time |
| Photography | One-time |
| Brand identity development | One-time |
| Extensive content migration | One-time |
| Custom website design | One-time |
| Custom component development | One-time |
| Custom application integrations | One-time and/or recurring |
| Managed content updates | Recurring |

The annual commitment setup-fee waiver does not extend to separately scoped
customization engagements.

**Commercial principle: Standard configuration is included. Custom work is billable.**

## 4. Customer Journey

### Public pre-sale experience

1. Browse the MissionOps template catalog.
2. Select a professionally designed nonprofit website.
3. Configure available design preferences.
4. Preview the configured website on desktop, tablet and mobile.
5. Confirm the preferred configuration.
6. Proceed to the MissionOps package selector.
7. Review package features, website add-on pricing and applicable setup fees.
8. Purchase Essential directly or request an engagement for Standard or Premium.
9. Begin guided onboarding.

The managed website add-on is automatically selected when entering the package selector
through the configurator.

The selected template, version and configuration must carry forward into checkout or the
engagement request.

### Implementation engagement

Nerevu:

- Collects organizational materials and requirements.
- Purchases the applicable template license.
- Provisions the client website repository.
- Applies the selected configuration.
- Prepares and incorporates organizational content.
- Applies existing branding.
- Configures POINT, Givebutter and the CMS.
- Prepares the website for client review.
- Deploys the approved website.

### Post-launch experience

Clients receive:

- An editorial CMS for website content.
- An integrated visual configurator for standard design changes.
- Access to relevant operational platforms.
- Preview and publish controls.
- Ongoing maintenance and support.

Clients may purchase additional managed content updates or customization engagements.

## 5. Template Sourcing Strategy

Separate template sourcing from the engineering component foundation.

### Primary sourcing candidates

- ThemeForest HTML and Figma templates.
- Webflow templates.
- Other providers with substantial nonprofit catalogs and suitable commercial
  arrangements.

The original template's framework must not dictate the MissionOps implementation stack.

### Licensing assumptions

Assume Nerevu can negotiate permission to:

- Access selected designs before purchasing individual client licenses.
- Convert those designs into MissionOps-compatible implementations.
- Host non-downloadable interactive previews.
- Maintain converted templates for future licensed client deployments.
- Purchase the applicable license when a client commissions a website.

Licensing negotiations are being handled separately.

Do not spend this implementation effort researching or negotiating provider agreements.
However, actual catalog publication and client deployments must remain subject to
confirmed rights.

### Licensing boundaries

- Each third-party template retains its own licensing provenance.
- Third-party design components remain restricted to their originating template.
- Do not extract and recombine proprietary design components across different
  third-party templates.
- Independently designed Nerevu-original components may be shared across compatible
  templates.
- Open-source technical primitives may be shared subject to their licenses.
- Track separate rights for bundled images, fonts, illustrations and other assets.
- Do not expose downloadable proprietary template source through the public
  configurator.

## 6. Template Conversion

### Conversion strategy

Use progressive conversion rather than bulk speculative conversion.

Begin with a small representative set of templates, establish a repeatable conversion
workflow and progressively expand the catalog.

Prioritize:

- Diversity of visual designs.
- Suitability for nonprofit organizations.
- Conversion effort.
- Client interest.
- Accessibility and responsive quality.
- Compatibility with the shared architecture.

### Design fidelity

Use **faithful adaptation**, not pixel-perfect reproduction.

Preserve the original template's:

- Visual identity.
- Typography and color schemes.
- Layout compositions.
- Imagery treatments.
- Overall aesthetic.

Standardize implementation using shared technical foundations while improving
accessibility, responsiveness and maintainability where appropriate.

### Automation

Conversion is initially semi-automated, using Claude-assisted implementation,
standardized tooling, automated tests and human visual review.

Progressively automate repeated conversion steps once stable patterns emerge.

Each conversion produces a versioned template package containing:

- Standard page layouts.
- Template-specific design components and variants.
- Compatible Nerevu-original component declarations.
- Design tokens and theme presets.
- Available configuration options.
- Representative demonstration content.
- Licensing and source provenance.
- Responsive and accessibility tests.
- Visual regression baselines.
- Production-ready Astro implementation.

## 7. Standard Website Page Set

Every converted template supports the same standard nonprofit website structure.

| Page | Associated functionality |
|---|---|
| Home | Organization introduction and calls to action |
| About | Mission, history, vision and values |
| Programs | Program directory and individual program pages |
| People | Staff, leadership and board directories with biographies |
| Events | Event listings and detail pages |
| News | Article listings and detail pages |
| Volunteer | POINT integration |
| Donate | Givebutter integration |
| Contact | Contact information and inquiry mechanisms |

If the source design lacks a required page, implement it using Nerevu-original
components styled to match the template.

Optional pages and sections can be disabled. Navigation must reflect enabled pages.

Collection detail pages use consistent layouts rather than independently designed pages
for every record.

All templates share a common nonprofit content model.

## 8. Design System Architecture

Separate the following layers:

| Layer | Responsibility |
|---|---|
| Technical primitives | Buttons, cards, grids, menus and forms |
| Nerevu-original components | Independently designed reusable nonprofit sections |
| Template-specific components | Licensed design-specific layouts and sections |
| Template packages | Complete website designs and supported configuration options |
| Themes | Compatible styling presets |
| Appearance configuration | Client-selected options and permitted overrides |
| Content | Organization-specific editorial and operational information |

### Terminology

- **Template:** A complete website design package, potentially subject to an individual
  third-party license.
- **Theme:** A compatible visual styling preset within the selected template.
- **Component variant:** An alternative implementation of a defined semantic section.
- **Configuration:** The selected template, theme, component variants and permitted page
  overrides.

Switching a compatible theme does not constitute switching to another third-party
template.

### Component ownership

| Component type | Availability |
|---|---|
| Third-party template component | Originating template only |
| Nerevu-original component | All explicitly compatible templates |
| Open-source primitive | All compatible implementations |
| Client-specific component | Client-specific unless reuse rights are established |

Nerevu-original components should inherit template design tokens so that they appear
visually consistent with the selected design.

Do not create a generic component marketplace or unrestricted component composition
system.

## 9. Visual Configurator

Build a constrained configurator that discovers available options from template
metadata.

### Public configurator

The public configurator is primarily a sales and requirements-gathering tool.

Supported capabilities:

- Browse and filter available templates.
- Preview the standard multipage website.
- Select compatible themes.
- Switch predefined color palettes.
- Switch predefined font pairings.
- Swap compatible navigation, footer and section variants.
- Enable or disable predefined pages and sections.
- Rearrange predefined sections.
- Preview desktop, tablet and mobile layouts.
- Reset selections to template defaults.
- Preserve and transfer the selected configuration into checkout.

The public configurator uses standardized fictional nonprofit content.

Explicitly exclude:

- Organization-specific content editing.
- Logo uploads.
- Organization-specific photography uploads.
- Arbitrary custom colors or fonts.
- Custom branding.
- Freeform page creation.
- Custom CSS and scripting.
- Website deployment.
- Mandatory accounts before checkout.

Shareable configurations are desirable, provided they do not require unnecessary
authentication or backend infrastructure.

### Post-launch configurator

Reuse the public configurator within the authenticated website administration
experience.

Differences:

- Uses actual client website content.
- Loads the client's existing configuration.
- Supports draft configuration changes.
- Allows preview before publication.
- Persists approved configuration changes.
- Supports rollback.

Standard compatible design changes are included in the managed website subscription.
Custom design work and conversion to another licensed template remain separately scoped.

### Configuration granularity

Use global defaults with constrained page-specific overrides.

| Level | Configurable options |
|---|---|
| Website | Theme, palettes, typography, navigation and footer |
| Page | Section variants, visibility and ordering |
| Collection | Consistent layout for collection detail pages |
| Individual record | Editorial content only |

Avoid arbitrary nested layouts, page-specific styling systems and per-record design
configurations.

## 10. Configuration Contract

Template packages declare their capabilities. The configurator presents those
capabilities rather than hard-coding options for individual templates.

The configuration model should support:

- Stable template identifiers and versions.
- Compatible theme identifiers.
- Predefined palettes and typography presets.
- Global component selections.
- Standard page definitions.
- Page-specific section ordering and visibility.
- Compatible component variants.
- Template defaults.
- Configuration schema versions.

Illustrative configuration:

```yaml
schemaVersion: 1

template:
  id: community-01
  version: 1.2.0

appearance:
  theme: contemporary
  palette: ocean
  typography: editorial

components:
  navigation: centered
  footer: expanded

pages:
  home:
    enabled: true
    sections:
      - type: hero
        variant: split-image
      - type: about
        variant: editorial
      - type: programs
        variant: grid
      - type: impact
        variant: counter-band
      - type: volunteer
        variant: featured
      - type: donate
        variant: banner

  events:
    enabled: true

  people:
    enabled: false
```

This is illustrative, not a finalized schema.

Page enablement (`pages.<name>.enabled`) is site configuration and belongs in
`site.yml`, not `appearance.yml`: in Stage 2, riko-site reads it so the SiteSpec route
list already omits disabled pages, while theme, palette, typography, component variants
and section order stay appearance configuration that only Astro reads.

Validate configurations against the selected template's declared capabilities. Reject
incompatible combinations and preserve compatible selections when switching templates.

Changing appearance must not alter content IDs, editorial records, URLs or operational
data.

## 11. Technology Stack

| Layer | Technology |
|---|---|
| Static website rendering | Astro |
| Configurator interactivity | Mithril |
| Frontend language | TypeScript |
| Build tooling | Vite through Astro |
| Component foundation | To be selected through evaluation |
| Styling | Design tokens and CSS custom properties |
| Editorial CMS | Pages CMS or Sveltia CMS |
| Content storage | Git-managed Markdown, YAML and JSON |
| Source control | GitHub |
| Volunteer management | POINT |
| Donor management | Givebutter |
| Collaboration | Google Workspace or Microsoft 365 |
| Future data integration | Riko |
| Future site assembly | riko-site |
| Production hosting | Static hosting, preferably Cloudflare Pages or equivalent |
| Deployment automation | GitHub Actions or equivalent |

### Constraints

- No React in the public website or configurator.
- No Django or PHP.
- No dedicated CMS database.
- No separate application server per client.
- No dependency on the source template's original framework.
- Prefer free software tiers.
- Avoid premature infrastructure and abstractions.

The component library, CMS, hosting implementation and checkout provider require
evaluation before final selection.

## 12. Shared Rendering Architecture

The public configurator, post-launch configurator and production websites must share the
same rendering implementation.

```text
Third-party design sources
          |
          v
Template conversion workflow
          |
          v
Versioned template packages
          |
          +--------------------------+
          |                          |
Shared technical primitives   Nerevu originals
          |                          |
          +------------+-------------+
                       |
             Shared Astro renderer
                       |
          +------------+-------------+
          |            |             |
       Public      Post-launch   Production
       preview       preview      website
```

Mithril manages reactive configurator state and controls.

Astro owns website rendering.

Prefer static previews and client-side configuration updates wherever practical. Colors
and fonts can update through CSS custom properties. Structural changes may use
pre-rendered variants or another lightweight mechanism.

Evaluate the preview architecture rather than assuming all Astro components can be
dynamically rendered in the browser.

Introduce shared preview infrastructure only if necessary.

**Critical acceptance criterion:** Preview and production must use the same component
implementations and produce equivalent layouts for the same configuration and content.

## 13. Editorial CMS

Use an existing Git-backed CMS as the client-facing editorial interface.

Do not require clients to interact directly with GitHub, repositories, branches, commits
or Markdown.

Evaluate Pages CMS and Sveltia CMS, including Sveltia CMS Additions.

### Singleton content

- Organization profile.
- Homepage content.
- About content.
- Contact information.
- Branding and social links.
- Default SEO metadata.

### Content collections

- Programs.
- People.
- News.
- Events, where manually managed.
- Resources.
- Impact stories.
- Media.

### Required capabilities

- Nontechnical client access.
- Structured forms and rich-text editing.
- Media management.
- Stable record identifiers.
- Cross-references.
- Draft content.
- Preview and explicit publication.
- Version history and rollback.
- Secure tenant isolation.
- Integration with the visual configurator.

The CMS owns editorial authoring, not website rendering or canonical site assembly.

Do not build a proprietary CMS or introduce a generic CMS abstraction framework.

If a candidate cannot support the integrated configurator directly, evaluate the
smallest authenticated integration necessary.

## 14. POINT and Givebutter

Provide POINT and Givebutter as standard operational platforms during website
onboarding.

Basic account provisioning and website integration are included in standard setup across
all MissionOps tiers.

| Capability | Website add-on | Standard package | Premium package |
|---|---|---|---|
| Initial POINT provisioning | Yes | | |
| Initial Givebutter provisioning | Yes | | |
| Website widgets and links | Yes | | |
| Ongoing POINT administration | | Yes | Yes |
| Ongoing Givebutter administration | | | Yes |
| Cross-application integration | | | Yes |

Prefer native provider functionality and integrations.

Do not build custom donation processing, donor CRM, volunteer registration or volunteer
management systems.

A lower-tier client can still use the full native website integrations. The package
determines Nerevu's ongoing operational management responsibilities.

Verify provider capabilities, free-tier limitations and account ownership requirements
before implementation.

## 15. Riko and riko-site Migration

The initial product must be commercially viable without waiting for riko-site.

### Stage 1 — Connected website

```text
Pages CMS / Sveltia
        |
Markdown / YAML / JSON
        |
Astro content collections
        |
Validation and normalization
        |
Shared Astro components
        |
Static website
```

POINT and Givebutter use native website integrations.

Astro initially owns content loading, route generation, cross-reference validation and
publication filtering.

### Stage 2 — Automated website

```text
Editorial content       Operational data
       |                       |
       +---- Riko pipelines ---+
                    |
              SiteArtifact
                    |
           Publication policies
                    |
                 SiteSpec
                    |
            Astro data adapter
                    |
          Shared Astro components
                    |
              Static website
```

Riko eventually consumes both editor-owned content and operational data. riko-site
assembles the complete canonical SiteSpec.

Astro remains responsible for presentation and static generation.

### Migration constraints

- Establish stable IDs independently of filenames and slugs.
- Use consistent semantic content types.
- Keep component properties independent of Astro content collection entry types.
- Preserve source ownership and publication state.
- Keep generated records separate from editor-owned records.
- Never overwrite editor-owned fields.
- Preserve existing URLs and editorial content during migration.
- Keep appearance configuration independent of data acquisition.
- Do not implement a provisional TypeScript SiteSpec assembler.
- Do not require editorial schemas to reproduce the complete SiteSpec serialization.

The migration should replace the content-loading and assembly layer, not the
presentation layer or CMS.

Consult `nerevu/riko/_docs/gameplans/riko-site.md` and the current Riko roadmap before
implementation.

Treat the Astro exporter and proposed MissionOps integration as planned capabilities
rather than existing shipped functionality.

## 16. Repository and Package Architecture

Use independent client repositories with shared, versioned packages.

### Shared MissionOps infrastructure

```text
missionops-sites/
├── apps/
│   └── configurator/
├── packages/
│   ├── components/
│   ├── nerevu-originals/
│   ├── content-schemas/
│   ├── configuration/
│   ├── renderer/
│   └── provider-integrations/
├── templates/
│   ├── community-01/
│   ├── fundraising-01/
│   └── institutional-01/
├── tooling/
│   ├── conversion/
│   ├── provisioning/
│   └── validation/
├── fixtures/
│   └── nonprofit-demo/
└── tests/
```

### Individual client repository

```text
client-website/
├── content/
├── public/
│   └── media/
├── configuration/
│   ├── appearance.yml
│   └── site.yml
├── generated/
├── pipelines/
├── src/
├── astro.config.ts
├── package.json
├── CMS configuration
└── deployment configuration
```

These structures are illustrative. Final package boundaries should follow demonstrated
needs.

Each client repository depends only on its selected template and required shared
packages, not the entire template catalog.

Avoid duplicating shared source across every client repository.

## 17. Publishing and Managed Updates

### Publishing workflow

Use preview and publish rather than immediate publication on every save.

- Save editorial and design changes as drafts.
- Preview drafts without affecting production.
- Explicitly publish a validated revision.
- Allow multiple changes to be published together.
- Retain the last successful website on deployment failure.
- Support restoration of previous published revisions.
- Prevent concurrent builds from publishing stale revisions.

Formal multi-reviewer approval workflows are deferred.

Future AI-generated editorial content must require human approval before publication.

### Managed updates

- Pin client template and package versions.
- Distribute compatible security, accessibility and performance fixes.
- Make new compatible configuration options available.
- Require approval for significant visual changes.
- Test upgrades against representative client configurations.
- Provide rollback.
- Avoid introducing breaking changes through automatic updates.

## 18. Ownership, Security and Portability

Clients own their organizational content, media and delivered website implementation,
subject to third-party licensing terms.

Nerevu retains ownership of its shared libraries, original reusable designs,
configurator, conversion tooling and infrastructure.

Upon cancellation, provide sufficient source code, configuration, content, assets,
dependency access and applicable usage rights for the client to continue operating the
website independently.

Handoff must not depend indefinitely on access to a private package registry available
only to active MissionOps subscribers.

### Security requirements

- Isolate client repositories and access permissions.
- Keep provider credentials outside public content and builds.
- Use read-only operational data access wherever possible.
- Explicitly allowlist publishable fields.
- Do not publish private donor or volunteer records.
- Protect unpublished previews.
- Validate checkout pricing and configuration server-side.
- Verify payments before triggering provisioning.
- Maintain licensing records and deployment history.

## 19. Website Quality Requirements

All templates and supported configurations must meet a common quality baseline:

- Target WCAG 2.2 AA.
- Responsive layouts.
- Semantic HTML.
- Keyboard-accessible interactions.
- Valid color contrast.
- Static, indexable primary content.
- Canonical URLs and SEO metadata.
- XML sitemaps and appropriate structured data.
- Optimized images and fonts.
- Minimal unnecessary JavaScript.
- Accessible fallback links for provider widgets.
- Visual regression testing.
- No Prerender.io dependency.

Restrict configuration options that produce inaccessible or visibly broken designs.

## 20. Evaluation Slices

Complete focused technical evaluations before committing to the final architecture.

| Slice | Objective |
|---|---|
| Component foundation | Select the best Astro-compatible component and styling foundation |
| Template conversion | Validate faithful adaptation and reusable conversion tooling |
| Configuration contract | Establish template metadata, compatibility rules and appearance schemas |
| Shared rendering | Prove live previews can reuse production Astro components |
| CMS evaluation | Compare Pages CMS and Sveltia, including integrated configurator requirements |
| Publishing | Establish drafts, preview, publication and rollback |
| Commercial funnel | Transfer configuration into tier selection, add-ons and checkout |
| Provisioning | Establish repeatable client repository and website creation |
| Package management | Validate managed updates, license isolation and portable handoff |
| Riko integration | Establish the future SiteSpec-to-Astro migration seam |

### Component foundation candidates

- WebcoreUI Free.
- daisyUI.
- CloudCannon Astro Component Starter.
- Astro Components Kit.
- Other materially stronger Astro-compatible options identified during evaluation.

Evaluate these independently of third-party template sources.

Prioritize:

- Native Astro compatibility.
- Mithril interoperability.
- Commercial reuse rights.
- Design fidelity.
- Theming flexibility.
- Accessibility.
- Dependency footprint.
- Conversion effort.
- Maintainability.

Do not select a library primarily because it includes attractive website templates.

## 21. Proposed Implementation Sequence

### Phase 1 — Technical foundation

Establish the component foundation, semantic content contracts, configuration schema and
representative converted templates.

### Phase 2 — Public configurator

Deliver the interactive template catalog, multipage previews, compatible design
configuration and responsive preview controls.

### Phase 3 — Commercial funnel

Connect selected configurations to MissionOps tier selection, optional add-ons, pricing,
Essential checkout and higher-tier engagement requests.

### Phase 4 — Managed website delivery

Establish guided onboarding, repository provisioning, CMS configuration, provider setup,
deployment and client handoff.

### Phase 5 — Client administration

Deliver integrated post-launch configuration, draft previews, explicit publication and
rollback.

### Phase 6 — Operational scaling

Expand the catalog, progressively automate template conversion and provisioning, and
establish centralized managed updates.

### Phase 7 — Data-driven publishing

Introduce Riko and riko-site integration, operational data synchronization and
approval-controlled automated content.

Determine final dependencies and release boundaries through the evaluation slices. Avoid
implementing later phases speculatively.

## 22. Acceptance Criteria

The initial commercial offering is viable when:

- Several visually distinct third-party designs have been faithfully adapted.
- Every converted template supports the standard nonprofit page set.
- Prospects can browse, configure and preview templates without an account.
- Compatible themes, palettes, fonts and section variants work without modifying source
  code.
- Third-party design components remain isolated to their originating templates.
- Nerevu-original components work across declared compatible templates.
- Selected configurations transfer accurately into pricing and checkout.
- Essential supports direct purchase.
- Standard and Premium support engagement requests.
- Client websites can be provisioned without per-client component forks.
- Nontechnical staff can manage editorial content without understanding Git.
- POINT and Givebutter integrations function correctly.
- Preview and production rendering are equivalent.
- Client websites remain accessible, maintainable and portable.
- Standard website delivery does not depend on unreleased Riko functionality.

## 23. Instructions for Claude

Review this brief against existing Nerevu repositories, development conventions,
MissionOps service definitions and the Riko site-generation gameplan.

Do not immediately implement the entire product.

First produce:

1. A proposed technical architecture.
2. Repository and package boundaries.
3. A dependency-aware implementation gameplan.
4. Focused evaluation slices with explicit acceptance criteria.
5. A recommended first commercial release boundary.
6. Known risks, dependencies and unresolved decisions.
7. A strategy for minimizing implementation and recurring operational costs.

Distinguish confirmed product requirements from proposed technical implementations.

Treat template licensing negotiations as an external dependency being handled
separately.

Avoid speculative abstractions, generic page-builder functionality, proprietary CMS
development and premature multi-tenant infrastructure.

The guiding principles are:

- Configured by the client, implemented by Nerevu.
- Standard configuration is included; customization engagements are billable.
- Professional design without per-client design work.
- Shared engineering foundations with independently licensed templates.
- Static-first, portable and maintainable websites.
- Connected nonprofit operations rather than isolated websites.
- Commercial viability before advanced automation.
