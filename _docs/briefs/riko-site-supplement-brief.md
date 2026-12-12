# Riko Site supplement brief

## Objective

Give Nerevu a repeatable way to turn a raw website template into a configurable
MissionOps site. An internal operator imports the template, curates its components in
GrapesJS, and exports a versioned package. A MissionOps customer picks a package,
configures the choices it exposes, and previews the resulting site. Riko Site builds the
complete website from that configuration, authored content, and approved operational
records.

This brief supplements the Riko Site gameplan and the MissionOps website brief. The
existing MissionOps Stage 1 Astro launch stays independent of unreleased Riko features.
Treat imported HTML templates as a separate proof of concept for the SiteSpec-driven
stage. Select the production rendering adapter after the proof.
[Riko Site gameplan](https://github.com/nerevu/riko/blob/phase-22/_docs/gameplans/riko-site.md)
·
[MissionOps website brief](https://github.com/nerevu/riko/blob/phase-22/_docs/briefs/MissionOps-sites.md)

## Ownership

| Owner | Responsibility |
| --- | --- |
| Internal template tool | Import source files, open the design in GrapesJS, curate reusable components and permitted options, and export a catalog release. |
| GrapesJS | Visual layout, component tree, styling, nesting, editable props, linked component instances, and design preview. |
| MissionOps configurator | Browse approved templates, save a site's template selection and allowed overrides, request a preview, and submit a publish. |
| Editorial CMS and operational systems | Own organization copy, media, and operational records. Nerevu handles organization-specific content and branding during onboarding through the appropriate authoring workflow. |
| Riko | Acquire, normalize, join, and validate source records. |
| Riko Site | Assemble the complete `SiteSpec`, resolve record references, compile routes, apply publication rules, and hand the result to the selected renderer. |
| Renderer and site CI | Render templates with the supplied records, emit HTML and assets, and deploy a successful build. |

Use GrapesJS Studio SDK for the internal canvas. Its Data Sources UI already handles
field bindings, repeaters, and display conditions. Give it named collections and
representative records from Riko. Keep decisions about which records qualify for
publication in Riko and Riko Site. A different presentation tool can consume the same
normalized collections in the future.
[GrapesJS components](https://app.grapesjs.com/docs-sdk/configuration/components/overview)
·
[GrapesJS Data Sources](https://app.grapesjs.com/docs-sdk/configuration/datasources/overview)

## Internal template workflow

1. **Import a static template.** Start with a local folder or ZIP containing built HTML,
   CSS, fonts, images, and JavaScript. Treat each selected HTML source page as a
   GrapesJS page. Preserve page metadata, stylesheet order, local asset references, and
   the script dependencies required for the template's behavior. Use the existing
   GrapesJS HTML and CSS parsers.
   [GrapesJS parser](https://grapesjs.com/docs/api/parser.html) ·
   [GrapesJS pages](https://app.grapesjs.com/docs-sdk/configuration/pages)
2. **Curate the page tree.** Use a palette and an editable tree to select, configure,
   move, and nest elements. Promote an existing subtree to a reusable component or
   assemble one from individual elements. Compose sections from components and pages
   from sections. Use linked instances for shared elements such as the navigation and
   footer. Use GrapesJS Symbols for linked reuse and add a save-to-library action only
   if the chosen editor configuration needs one.
   [GrapesJS Symbols](https://grapesjs.com/docs/guides/Symbols.html)
3. **Declare the customer choices.** Give pages, slots, and component variants stable
   IDs. Mark which slots are configurable, which variants each slot accepts, and which
   props are exposed. Use variants from the selected template. The operator decides that
   an imported subtree is the site navigation, a hero option, or a repeatable card. The
   parser supplies the selectable tree that makes those decisions quick.
4. **Bind and preview.** Bind presentation fields to named data supplied by Riko. For
   example, an event card can bind `title`, `startDate`, and `url` from a record. Reuse
   the editor's existing collection controls. Show the visual preview, the structured
   component tree or JSON, and copyable HTML. For a data-backed section, make it
   possible to inspect the template source with bindings preserved and preview it with
   real records.
5. **Review and release.** Compare the first exported pages against the imported
   reference at representative mobile and desktop widths. Verify navigation, styles,
   assets, and interactive elements such as a mobile-menu toggle. Review any differences
   before putting the package in the customer catalog. Save the editable project
   separately and release an immutable template version.
   [GrapesJS project storage and export](https://app.grapesjs.com/docs-sdk/configuration/projects)

## Template and site contracts

| Artifact | Contents and use |
| --- | --- |
| Editable project JSON | Internal GrapesJS document with pages, nested components, styles, and linked instances. Reopen this to revise the design. |
| Versioned template package | Catalog metadata, page templates and route declarations, named slots and variants, allowed settings and defaults, binding requirements, and the HTML templates and assets needed to build the site. |
| Per-site configuration | Template ID and version, global choices, and page-specific overrides. Store it in the organization's independent site repository alongside its authored content. |
| `SiteSpec` and rendered output | Riko Site's validated publication model and the site built from it. `SiteSpec` references template and component IDs and carries the compiled routes and publishable data. The renderer produces HTML, CSS, and assets and records what shipped through the existing build-manifest contract. |

Keep the editable project in GrapesJS's native format. The published package exports the
selected templates and stable references Riko Site needs. A customer site's
configuration pins a package version, giving each site an explicit upgrade path. Shared
renderers and configuration tooling can be maintained centrally and versioned across
independent site repositories.

Illustrative per-site configuration. The final field names should follow the owning
schema.

```yaml
template:
  id: community-programs
  version: "1.0.0"
defaults:
  navigation: simple
  hero: centered
pages:
  home:
    hero: split
  events:
    eventList: compact
```

Apply template defaults first, then site-wide choices where a page exposes that setting,
then explicit page overrides. Removing an override restores inheritance. Validate
variant IDs and settings against the pinned package. Offer the same template choices in
the configurator and in preview. Customer-facing self-service covers the published
template and its exposed settings. Organization copy, logo uploads, and custom design
work use the existing editorial or managed-service workflow.

## Riko Site integration

- Feed the package's page and component references, client configuration, authored
  content, and normalized records into the site assembly flow defined in the gameplan.
  Use `SiteArtifact` and `SiteSpec` at their established boundaries. Resolve routes once
  in Riko Site, including detail URLs generated from collections. Templates receive
  resolved URLs and normalized props. Keep the import and editor integration in the
  internal tool.
- Keep data bindings narrow. GrapesJS can repeat approved `events` and decide how to
  display an optional image. Riko decides which events to include, how records from
  different sources are reconciled, and which generated content requires approval.
  Validate bindings against the named collection and its fields before rendering. Report
  errors with the template, component, and binding involved.
- Provide a fast design preview in the internal editor and a full-site preview from the
  same assembly and renderer used to publish. Build the customer preview from the
  selected package and saved overrides. Promote that build when the customer publishes
  the preview. Scheduled or event-triggered source changes run through the site's
  publication rules and the same renderer. Keep the last successful deployment live
  after a failed build.
- For the export proof, use Studio SDK's existing Handlebars exporter to verify that
  loops and field references survive export. If production uses the planned Staticjinja
  adapter, add a small Jinja exporter for the subset the first templates need. Keep
  template-engine syntax in the renderer boundary and use existing serialization and
  validation in Riko Site.
  [GrapesJS Handlebars plugin](https://app.grapesjs.com/docs-sdk/plugins/data-sources/handlebars)
  ·
  [Custom template exporters](https://app.grapesjs.com/docs-sdk/configuration/datasources/template-engines)
  ·
  [Staticjinja plan](https://github.com/nerevu/riko/blob/phase-22/_docs/gameplans/riko-site.md#phase-12-staticjinja-adapter)

## First implementation slice

Use one representative static template with a home page and an events page. Promote the
navigation to a linked component, curate two hero variants from the same template, and
assemble a repeatable event card from smaller elements. Seed the editor with a few event
records, including one with an optional field missing. Export the editable project,
copyable HTML, and the publishable template package. Wire the MissionOps configuration
to the output and build the site with an events collection sourced from a spreadsheet or
calendar fixture.

Use the following acceptance criteria for the slice.

- The exported project reopens with the nested component tree intact. Editing the shared
  nav once updates both pages.
- The rendered site retains the source template's responsive layout and the interactions
  used in the proof. Internal links and local assets resolve on both pages.
- The configurator displays the authorized variants. Both the site default and a page
  override render correctly, and resetting the override restores the default.
- The editor can inspect the layout and copy HTML. Binding-preserving export renders the
  event list with actual records, including a graceful fallback for the missing optional
  field.
- Saving a source record change updates the next site build independently of the visual
  editor. A draft record stays out of production, and a failed build leaves the current
  deployment available.
- The site can be rebuilt independently from the pinned template package, saved site
  settings, and inputs. An invalid variant, missing required binding, or route collision
  produces an actionable error.

For the review, bring the sample source template, the editable project, the versioned
export, the site configuration, and the resulting preview. Record what GrapesJS
preserves across import and export, what required manual curation, and which renderer
path the proof supports. Use those results to decide whether a second template family is
ready to onboard.
