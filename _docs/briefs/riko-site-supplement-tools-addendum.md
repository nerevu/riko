# Riko Site supplement addendum

Companion to [riko-site-supplement-brief.md](riko-site-supplement-brief.md). The brief
recommends GrapesJS Studio SDK for the import and authoring proof. This addendum records
the other tools considered and the role each could play.

## Visual editing and template preparation

| Tool | Product model and output | Decision for this work | Source |
| --- | --- | --- | --- |
| **GrapesJS and Studio SDK** | Import HTML/CSS into a nested component tree. Save project JSON and export HTML/CSS or templates that preserve data bindings. GrapesJS Symbols support linked component instances. | **First proof.** Reuse the canvas, component tree, and Data Sources UI. Verify the save-as-component and library workflow in the chosen SDK configuration. GrapesJS core exposes Symbols through an API, so that action may need a small UI. | [Project storage and export](https://app.grapesjs.com/docs-sdk/configuration/projects) · [Symbols](https://grapesjs.com/docs/guides/Symbols.html) · [Data Sources](https://app.grapesjs.com/docs-sdk/configuration/datasources/overview) |
| **Pinegrow Web Editor / Pro** | Edit HTML/CSS visually. Promote selected subtrees to reusable components and control which components can be nested in editable areas. | **Reference for the palette and reuse workflow.** Also a standalone option when ordinary HTML/CSS files are sufficient. The research verified the visual tree and source editing. A built-in structured export retaining component relationships remains unverified. | [Reusable components](https://docs.pinegrow.com/tutorials/creating-reusable-navigation-component-in-multi-page-projects/) · [Editable areas](https://docs.pinegrow.com/docs/pinegrow-pro/editable-areas/) |
| **Pingendo** | Bootstrap-based visual editing with a component palette, responsive columns, and a view of generated HTML and Sass. | **Interaction reference.** Preserve the ability to move from a page to its sections, columns, and elements. | [Pingendo guide](https://pingendo.com/learn.html) |
| **Bootstrap Studio** | Bootstrap-centric drag-and-drop editing for navbars, rows, columns, and components. Exports HTML, CSS, JavaScript, and images. | **Standalone option for preparing Bootstrap layouts.** Use for markup and visual fidelity. Keep the MissionOps settings and Riko bindings in the template package. | [Layout example](https://bootstrapstudio.io/docs/building-a-store.html) · [Export](https://bootstrapstudio.io/docs/exporting.html) |
| **Astro Component Starter** | Component Builder supports nested blocks, visual preview, and copyable Astro and CloudCannon configuration snippets. Its page frontmatter stores an ordered list of components and props. | **Reference for the three views.** Let operators inspect the composed layout, its structured representation, and code they can copy. | [Component Builder](https://astro-component-starter.cc/component-docs/component-builder/) · [Editing a page](https://astro-component-starter.cc/component-docs/editing-a-page/) |
| **CloudCannon** | Git-backed Visual, Data, and Source editors over the starter's authoring files. Editors can configure and reorder sections. | **Alternative editorial setup for an Astro site.** Reuse it if the project calls for visual editing of Git-backed content. The internal importer proof uses the GrapesJS canvas. | [Editing interfaces](https://cloudcannon.com/documentation/user-articles/edit-your-files/) · [Astro integration](https://docs.astro.build/en/guides/cms/cloudcannon/) |
| **sitereal** | Element-level canvas and layer tree. Supports component reuse, a code view, structured content, and external data sources. Writes ordinary Astro project files. | **Developer-side alternative for Astro design.** Strong fit for editing real files alongside the canvas. The reusable artifact for this proof is editable project JSON plus a binding-preserving HTML template package. | [Elements](https://sitereal.app/docs/elements) · [Code view](https://sitereal.app/docs/code-mode) · [Content sources](https://sitereal.app/docs/content) |
| **TinaCMS + Astro** | Git-backed block editing with structured forms and visual previews for native Astro components. | **Alternative editorial system.** Useful when the component library and schema are already in place. The raw-template importer is a separate concern. | [Block editing](https://tina.io/docs/editing/blocks) · [Astro visual editing](https://tina.io/docs/contextual-editing/astro) |

## Data binding and publishing references

| Tool | What to reuse or learn from it | Decision | Source |
| --- | --- | --- | --- |
| **Webstudio** | HTTP Resources, a field expression picker, and dynamic page preview with a real record slug. Its serialized `Build` stores the editor's pages, instances, styles, and resources. | **Primary reference for binding and record preview.** Webstudio can also consume normalized Riko collections as a frontend. Its static export omits dynamic pages. Use the internal GrapesJS path for the raw-template proof. | [CMS and dynamic pages](https://docs.webstudio.is/university/foundations/cms) · [Build schema](https://github.com/webstudio-is/webstudio/blob/main/packages/project-build/src/schema.ts) · [Export](https://docs.webstudio.is/university/self-hosting) |
| **TeleportHQ** | `ProjectUIDL` is a structured input to open-source code generators. The hosted editor connects to external CMS collections and previews a specific record in a detail template. | **Closest structural precedent for a portable generator input.** Use it to evaluate the separation between the editable design and the generated site. Code export targets depend on the project features. | [UIDL types](https://github.com/teleporthq/teleport-code-generators/blob/development/packages/teleport-types/src/uidl.ts) · [Collection previews](https://help.teleporthq.io/en/article/how-to-use-cms-collection-pages-wg4y7w/) · [Export](https://help.teleporthq.io/help/teleporthq-if-you-are-a-developer) |
| **Softr** | Pick an Airtable base, table, and optional view, then map records into list, grid, and detail blocks. | **Reference for source selection.** Its documented workflow is useful for evaluating the clarity of the field and table picker. | [Airtable integration](https://docs.softr.io/integrations/airtable) · [Detail blocks](https://docs.softr.io/classic/item-details-block) |
| **Typedream** | Map Notion database columns to collection and item templates, then preview the resulting site. | **Reference for simple collection setup.** Useful for seeing how few steps a list-and-detail workflow can take. | [CMS setup and preview](https://typedream.com/guide/get-started-with-cms-from-scratch) |

## Rendering and build targets

| Tool or target | Decision | Source |
| --- | --- | --- |
| **Astro** | Current MissionOps Stage 1 presentation plan. The later Riko adapter consumes the complete `SiteSpec` and its compiled routes. The import proof accepts HTML, so it can proceed independently of the production renderer decision. | [MissionOps site brief](https://github.com/nerevu/riko/blob/phase-22/_docs/briefs/MissionOps-sites.md) · [Astro adapter plan](https://github.com/nerevu/riko/blob/phase-22/_docs/gameplans/riko-site.md#phase-13-astro-data-adapter) |
| **Handlebars** | Use the existing Studio exporter in the proof to verify that loops and field bindings survive an export. Treat renderer selection as a separate decision. | [Studio Handlebars exporter](https://app.grapesjs.com/docs-sdk/plugins/data-sources/handlebars) |
| **Staticjinja / Jinja** | Planned templated HTML target. If chosen for the imported-template path, build a small Studio exporter for the Jinja bindings the first templates need. | [Staticjinja plan](https://github.com/nerevu/riko/blob/phase-22/_docs/gameplans/riko-site.md#phase-12-staticjinja-adapter) · [Studio exporter hook](https://app.grapesjs.com/docs-sdk/configuration/datasources/template-engines) |
| **htpy** | Planned direct HTML renderer for Python-defined components. It remains a useful option for sites whose components are authored in Python. | [Direct HTML plan](https://github.com/nerevu/riko/blob/phase-22/_docs/gameplans/riko-site.md#phase-6-direct-htpy-renderer) |
| **Mithril / `wei-app`** | Existing site-specific page and collection format and a planned compatibility export. Keep it as a precedent for snapshots and runtime refresh in the existing app. | [`wei-app` compatibility plan](https://github.com/nerevu/riko/blob/phase-22/_docs/gameplans/riko-site.md#phase-5-wei-app-compatibility-exporter) |
| **Lektor** | Planned exporter for native content models, Flow Blocks, and separately owned editorial and generated records. | [Lektor exporter plan](https://github.com/nerevu/riko/blob/phase-22/_docs/gameplans/riko-site.md#phase-10-lektor-exporter) |
| **Pelican** | Planned publication-oriented exporter for pages, articles, and related template data. | [Pelican exporter plan](https://github.com/nerevu/riko/blob/phase-22/_docs/gameplans/riko-site.md#phase-11-pelican-exporter) |

## Other tools screened during research

| Tools | Relevance | Sources |
| --- | --- | --- |
| **Uniform, WeWeb, Plasmic** | Other precedents for connecting external records and mapping their fields into visual components. | [Uniform Data Resources](https://docs.uniform.app/docs/guides/composition/connect-external-data/data-resources) · [WeWeb and Supabase](https://supabase.com/partners/catalog/weweb?tab=weweb) · [Plasmic data queries](https://www.plasmic.app/blog/data-queries-evolved) |
| **Pory, SpreadSimple, Framer** | Useful narrower examples of Airtable-backed portals, Sheets-backed sites, and syncing Airtable records into a site CMS. | [Pory for Airtable](https://pory.io/airtable) · [SpreadSimple site creation](https://help.spreadsimple.com/en/article/how-to-create-a-website-67rm0w/) · [Framer Airtable plugin](https://www.framer.com/marketplace/plugins/airtable/) |
| **Storyblok, Builder.io** | Visual editing and reusable blocks driven by a platform content model. Useful for CMS integration patterns. | [Storyblok Astro guide](https://www.storyblok.com/docs/quickstarts/astro) · [Builder content model](https://www.builder.io/c/docs/how-builder-works-technical) |
| **Sight, Piny, GreenLight, Avocado Studio** | Examples of developer-focused Astro visual editing, ranging from a component palette and typed props to direct file edits and live draft previews. | [Sight](https://github.com/0xtsotsi/sight) · [Piny](https://docs.pinegrow.com/docs/piny/) · [GreenLight](https://marketplace.visualstudio.com/items?itemName=GreenLight.greenlight-vs) · [Avocado Studio](https://www.avocadostudio.dev/astro) |
| **Netlify Visual Editor / Stackbit** | Precedent for linking a visual editor to the original content source. Netlify has announced end of life on February 8, 2027. | [Netlify status](https://docs.netlify.com/manage/visual-editor/get-started/get-started-overview/) |

**Existing MissionOps service stack.** The parent brief owns the Pages CMS versus
Sveltia CMS evaluation, POINT for volunteer operations, Givebutter for donations and
fundraising, and the Git/CI/static hosting stack. Airtable, Notion, Google Sheets,
Contentful, and Strapi came up as examples of source systems in the editor comparisons.
Use one representative source fixture in the proof.
[MissionOps website brief](https://github.com/nerevu/riko/blob/phase-22/_docs/briefs/MissionOps-sites.md)

## Decision to carry into the proof

Use **GrapesJS Studio SDK** to prove import, reusable components, editable JSON, and
copyable or binding-preserving HTML. Use **Pinegrow** as the bar for layout controls and
**Webstudio** as the bar for picking and previewing a source record. MissionOps owns the
allowed catalog choices and per-site configuration. Riko Site owns the collection
contents, publication approvals, and compiled routes. Keep
**production renderer selection open** until one imported template can be configured and
rebuilt with changed source records.
