---
source: ../../../../icc/wei-app/README.md
---

# ICC WEI webapp

This is a [Mithril.js](https://mithril.js.org/) SPA written in
[CoffeeScript](http://coffeescript.org/) and built with [Brunch](http://brunch.io).

It is the public site of the Illinois Community College Consortium's Workforce
Empowerment Initiative (WEI): high-demand fields, training programs, participating
colleges, partners, staff, news, events, and a statistics dashboard. Pages are not
hand-written views. Each page is a list of components declared in
`app/data/pages.json`, and each component draws its items from a named collection
loaded from the WEI data API or the Ghost content API.

## Usage

*Install [nvm & node](https://github.com/nvm-sh/nvm#installing-and-updating)*

`package.json` requires node `~24.11` and npm `~11.6`.

```bash
# macOS
brew install nvm
nvm install 24.11
nvm use 24.11

# linux
sudo apt-get install nodejs npm
nvm install 24.11
nvm use 24.11
```

*Install dependencies*

```bash
npm install
```

`npm install` runs `postinstall`, which regenerates `app/assets/sitemap.xml` from the
production data API (`bin/update-sitemap`).

*Run dev server and watch files for changes*

```bash
npm start
open http://127.0.0.1:3333
```

### Scripts

| Script | What it does |
| --- | --- |
| `npm start` | `brunch watch --server` in development on port 3333 |
| `npm run start:staging` | the same with `NODE_ENV=staging` |
| `npm run build` / `build:prod` | one-off Brunch build into `public/` (`--production` minifies, gzips, and cache-busts) |
| `npm run serve` / `serve:staging` | serve `public/` with the Express server (`server.coffee`) |
| `npm run serve:prod` | serve behind nginx (`bin/start-nginx`, from the nginx buildpack); Heroku's `Procfile` runs this |
| `npm run lint` | coffeelint on `app/`, eslint on `vendor/` and `cypress/`, and `jq .` on `app/data/pages.json` |
| `npm run prettify` | prettier on `brunch-config.js`, `app/**/*.js`, and `vendor/**/*.js` |
| `npm test` / `test-headless` | Cypress (`cypress open` / `cypress run`); Cypress is a peer dependency |

*Refresh the local data files*

`bin/load-local`, `bin/load-remote`, and `bin/load-remote-stage` download the data API
(and, for the remote scripts, the Ghost posts) into `app/dev_data/`. The remote scripts
read `GHOST_CONTENT_API_KEY` from the environment.

```bash
bin/load-remote-stage
```

## Configuration

### Environment variables

Copy `.env.example` to `.env`. Brunch inlines these at build time
(`process-env-brunch`), so a change needs a rebuild.

| Variable | Used for |
| --- | --- |
| `PORT` | server port (default `3333`) |
| `NODE_ENV` | `development` (default), `staging`, or `production` |
| `STAGE` | `true` forces the staging environment |
| `APP_DATA_SRC` | `local` reads `app/dev_data/`, `remote` (default) calls the APIs; development always reads local files (`debug.localFile` in `app/devconfig.js`) |
| `GHOST_CONTENT_API_KEY` | Ghost content API key for the blog |
| `GOOGLE_ANALYTICS_ID` | enables gtag page views |
| `REPLYBOX_SITE_ID` | enables ReplyBox comments on news posts |
| `EMAILJS_USER_ID` | EmailJS account for the contact form and error reports (uncaught browser errors are emailed with a stack trace, then the app routes to `/500`) |
| `CONTACT_MESSAGE_SERVICE_ID`, `CONTACT_MESSAGE_TEMPLATE_ID` | EmailJS service and template for contact messages |
| `ERROR_NOTIFICATION_SERVICE_ID`, `ERROR_NOTIFICATION_TEMPLATE_ID` | EmailJS service and template for uncaught-error reports |
| `CLOUDINARY_URL` | Cloudinary account; in staging and production, `/images/...` backgrounds are served from Cloudinary at the viewport width |

`app/config.js` also reads `GOOGLE_MAPS_KEY`, `GOOGLE_ADWORDS_ID`,
`GOOGLE_DISPLAYADS_ID`, `GOOGLE_PLUS_ID`, `GOOGLE_CALENDAR_ID`, and
`CLOUDINARY_CLOUD_NAME` (used when `CLOUDINARY_URL` is unset). No view reads the maps,
AdWords, display-ads, or Google+ ids, and `GOOGLE_CALENDAR_ID` only feeds the
`calendar` component, which no page uses.

### `app/config.js`

Site-wide settings shared by the browser bundle and the build:

* `site`: name, title, description, logo, contact details, social links, and the
  active `template` and `theme` (both `wei`).
* `themes`: each theme names a color scheme and a font (see [Styles](#styles)).
* `templateDefaults`: per-template layout defaults, such as the section class every
  component gets and the elements the hamburger menu toggles (`burgerConfig`).
* `collections`: the collections fetched at startup, in populate order (`programs`,
  `fields`, `colleges`, `includes`, `blog`, `events`).
* `defaults.pageName`: the page shown at `/` (`home`).

### `app/devconfig.js`

Per-environment settings:

| Key | development | staging | production |
| --- | --- | --- | --- |
| `urls.app` | `//127.0.0.1:3333` | `//staging.illinoiswei.org` | `//www.illinoiswei.org` |
| `urls.api` (Ghost) | `//127.0.0.1:2368/v3/content` | `//cms-stage.illinoiswei.org/ghost/api/v3/content` | `//wei-ghost.herokuapp.com/ghost/api/v3/content` |
| `urls.data` (WEI API) | `//127.0.0.1:5000/v1` | `//api-stage.illinoiswei.org/v1` | `//api.illinoiswei.org/v1` |
| `time.cache` (minutes) | 5 | 15 | 60 |
| `time.timeout` (seconds) | 60 | 60 | 60 |
| `limit` | 128 | 1024 | 8192 |

## How it works

### Boot and routing

`app/initialize.coffee` mounts the router on `#container` with no route prefix, so
URLs are plain paths. `app/routes.coffee` maps them:

| Route | Renders |
| --- | --- |
| `/` | the `home` page |
| `/:pageName` | the page with that id, as a collection page |
| `/:pageName/:modelId` | one item of the page's collection, as a model page |
| `/404`, `/500` | error pages with a "contact us" mail link |

Every route renders through `app/application.coffee`, which creates the site
controller (`app/controllers/site-controller.coffee`) once. The controller holds the
UI state as Mithril streams (page name, search text, form state, burger menu) and one
instance of every collection. On startup the application fetches `pages` and every
collection in parallel, then runs each collection's `populate` step, redrawing as each
finishes. `app/layout.coffee` then wraps the page body in the template's header and
footer, or shows a loading section until `pages` arrives. An unknown page or model id
redirects to `/404`.

Query parameters carry the rest of the UI state: `?q=` for search, `?page=` for
pagination, and each accordion's own parameter (`?collapsed=` plus, for example,
`?article=`) for which panel is open.

### Pages (`app/data/pages.json`)

`pages.json` is the site's structure: `{"objects": [page, ...]}`. Its order is the
navigation order.

| Page field | Meaning |
| --- | --- |
| `id` | the URL path (`/fields`) and lookup key |
| `title` | navigation label and document title |
| `collection` | the collection whose items the page's components show, and whose items `/:pageName/:modelId` looks up |
| `collections` | several collections merged into one item list (the `search` and `program-selector` pages) |
| `filterer`, `sorter`, `sorterDir` | page-wide defaults for the component fields of the same names |
| `components` | the components rendered on the collection page, top to bottom |
| `modelComponents` | the components rendered on a model page (`/news/<slug>`) |
| `topNav` | shows the page in the top bar instead of the main navigation |
| `hidden` | keeps the page out of navigation; it is still routable |
| `href` | top-bar link target instead of `/<id>` |
| `icon` | stored on the page; no view reads it |

The home page never appears in navigation.

Each component is an object whose `id` names the view to render. The other fields:

| Component field | Meaning |
| --- | --- |
| `id` | view name (see [Components](#components)) |
| `title`, `description`, `html` | copy shown by the view; `html` is inserted unescaped |
| `collection` | the collection this component reads, overriding the page's |
| `filterer` | name of a controller predicate that keeps an item (`fieldHasPrograms`, `postIsNews`, `employeeIsCoach`, ...) |
| `sorter`, `sorterDir` | item field(s) and direction(s) for lodash `orderBy`; both may be lists (`["featured", "publishedAt"]`, `["desc", "asc"]`); `sorterDir` defaults to `asc` |
| `limit` | keep only the first N items after filtering and sorting |
| `components` | child components; a `wrapper` uses this to build grid rows |
| `sectionClass`, `containerClass`, `container` | classes for the `<section>` and its inner container; `container: false` drops the container `div` |
| `background` | background image URL, or `{"attrsKey": "<field>"}` to take it from the component's attributes |
| `image` | an image rendered above the component |
| `scroll` | adds a "Learn more" button that scrolls to the next component |
| `attrsKey` | name of a layout attribute whose fields are merged into the component's attributes; `"model"` spreads the current item's fields, so a model page's `header` shows the post's title and feature image |
| `attrs` | literal attributes merged last; `{"html": null}` blanks an inherited field |
| `hidden` | `true` skips the component on a model page; the field-conditional forms (`"featureImage"`: hide when the item has a feature image; `{"featureImage": null}`: hide when it has none) are intended and never hide anything today |
| `charts`, `dataSource`, `isDashboard`, `sizes` | dashboard and header options |

Each component's `<section>` gets the id `component-<pos>-<id>-section`, so pages can
link and scroll to a component.

**Item selection.** A component's items come from, in order of precedence, the page's
`collections`, the component's `collection`, or the page's `collection`. The items are
the collection's list, kept when the named `filterer` and the search filter both pass,
then ordered by `sorter`, then cut to `limit`. A filterer must be one of the controller
methods that `app/layout.coffee` passes to views (`ctrlKeys`); adding a filterer means
adding a method to the controller and its name to that list. The search filter only
applies on the `search` page, where it keeps the lunr matches for `?q=`.

**Example.** The `fields` page lists the fields that have programs as paged cards, and
`/fields/<id>` shows one field with its colleges and an accordion of its programs:

```json
{
  "id": "fields",
  "title": "Fields",
  "collection": "fields",
  "filterer": "fieldHasPrograms",
  "components": [
    {
      "id": "header",
      "title": "Available Fields",
      "sectionClass": "header",
      "background": "/images/server-woman.jpg"
    },
    {
      "id": "articles",
      "sectionClass": "left-content",
      "sorter": "order",
      "attrs": {"btnText": "LEARN MORE", "itemsPerPage": 16}
    }
  ],
  "modelComponents": [
    {
      "id": "header",
      "sectionClass": "header",
      "attrsKey": "model",
      "background": {"attrsKey": "featureImage"}
    },
    {
      "id": "field-profile",
      "attrsKey": "model",
      "attrs": {"template": "Colleges offering WEI programs in <%= id %>:"},
      "sectionClass": "left-content"
    },
    {
      "id": "programs-accordion",
      "attrsKey": "model",
      "attrs": {"title": "Available programs"},
      "sectionClass": "accordion-sections"
    }
  ]
}
```

To add a page, add an object to `pages.json`; no code changes are needed unless the
page needs a new component view (add `app/views/wei/<id>.coffee`) or a new filterer
(see Item selection below).

**Model pages.** On `/:pageName/:modelId` the item is passed to each of the page's
`modelComponents`; components that set `attrsKey: "model"` render its fields. Model
pages do no item selection, so `filterer`, `sorter`, and `limit` have no effect there:
the `fields` model page's `programs-accordion` lists every program of the field.

### Components

`app/views/components/component-section.coffee` renders every component. It looks up
the view by id, first in `app/views/components/<id>`, then, because the site uses a
custom template, in `app/views/<template>/<id>` (`app/views/wei/`), which wins when
both exist. It wraps the view in a `<section>` (`app/views/components/section.coffee`)
that applies the section classes and background, and shows the collection's error or a
loading spinner instead of the view until the items are ready. The header and footer
come from the template folder alone (`app/views/wei/navbar.coffee`,
`app/views/wei/footer.coffee`), with no fallback to `app/views/components/`.

The navigation is built from `pages.json`: the top bar lists the `topNav` pages plus a
"Programs" link to `/program-selector` (except on the home page), and the main
navigation lists every other page that is not `home` or `hidden`, in file order. On
small screens the main navigation also carries the top-bar pages and a "Find a
Program" link.

View folders:

| Folder | Contents |
| --- | --- |
| `app/views/components/` | generic, template-independent components (`wrapper`, `pagination`, `comment`, `video-gallery`, `accordion`, dashboard widgets) |
| `app/views/wei/` | the WEI template: navigation, footer, and site-specific components |
| `app/views/elements/` | small building blocks (`link`, `button`, `card`, `image`, `list`, `select`, `fa-icon`, `iframe`) |
| `app/views/inputs/` | form inputs (`email`, `name`, `hidden`) |
| `app/views/charts/` | D3 chart mounts (`bar`, `gauge`, `hexgrid`) used by `widget` |
| `app/views/pages/` | the collection, model, and error page views that walk the component lists |

Components used in `pages.json`:

| Component | Folder | Shows |
| --- | --- | --- |
| `header` | `wei` | hero heading over the section background |
| `text` | `wei` | heading plus `html` or `description`; with `showCollection`, the item titles as a comma list |
| `wrapper` | `components` | nothing itself; renders its child components (used for grid rows and columns) |
| `dashboard` | `wei` | a row of statistic widgets (see [Dashboards](#dashboards)) |
| `demand` | `wei` | field icons linking to `/fields/<id>`, four per row, beside a "Get Started" box |
| `demand-text` | `wei` | each field with up to nine of its high-demand programs that some college offers, linking to `/fields/<id>?program=<id>` |
| `end-text` | `wei` | closing copy plus a link to the first `href` found in the first item's HTML (the outcomes summary PDF) |
| `selector-button` | `wei` | heading and a "Find a Program" button linking to `/program-selector` |
| `selector` | `wei` | the program selector: pick a field, college, or city (`?key=&value=`), then tabs list the related items of the other two kinds |
| `articles` | `wei` | paged cards linking to each item's model page (`?page=`, `itemsPerPage`) |
| `expandable-articles` | `wei` | full posts with a read more/less toggle; `?<param>=<id>` (for example `?article=`) opens and scrolls to one |
| `full-articles` | `wei` | every post in full with its posted or updated date; `?id=<slug>` scrolls to one |
| `excerpts`, `home-news` | `wei` | post excerpt cards |
| `pagination` | `components` | page links for `?page=` (default 10 items per page, `itemsPerPage` overrides) |
| `event` | `wei` | one event with its dates, location, and links |
| `comment` | `components` | ReplyBox comments for the current post |
| `contact` | `wei` | the EmailJS contact form beside an administrative contact address and photo, both written into the view rather than read from `config.site` |
| `college-accordion`, `programs-accordion`, `partners-accordion` | `wei` | accordions whose panel body is a college, program, or partner profile |
| `field-profile` | `wei` | the colleges offering a field, with a lodash `template` heading |
| `video-gallery` | `components` | Plyr video players |
| `staff` | `wei` | employee profile cards |
| `search-results` | `wei` | one paged list of search hits, each with a type badge and a link to where the item lives (`/fields/<id>`, `/news/<slug>`, `/colleges?college=<id>`, `/spotlight?article=<slug>`, `/resources?id=<slug>`, or a post's canonical URL) |

### Collections and data loading

Every collection extends `app/models/base/collection.coffee`. A collection knows its
remote resource, the response key holding its records, its model class, and which
fields to index for search. `fetch` either reads a bundled JSON file or calls the API;
`populate` then links records across collections; `initLunr` builds the search index.

| Collection | Resource | Source | Response key | Model |
| --- | --- | --- | --- | --- |
| `pages` | `pages` | always `app/data/pages.json` | `objects` | `Page` (with `Component` children) |
| `programs` | `program` | WEI data API | `data` | `Program` |
| `fields` | `sector` | WEI data API | `data` | `Field` |
| `colleges` | `college` | WEI data API | `data` | `College` |
| `includes` | `college?include=...` | WEI data API | `included` | `Include` |
| `blog` | `posts/` | Ghost content API (`include=authors,tags`) | `posts` | `Post` |
| `events` | `events` | always `app/data/events.json` | `objects` | `Event` |

With local data, the API collections read `app/dev_data/<resource>.json` instead
(`program.json`, `sector.json`, `college.json`, `include.json`, `posts.json`).
Remote requests send JSON:API headers; the data API pages with `page[number]` and
`page[size]`, Ghost with `page` and `limit` (`limit=all` for everything).

**Populate order.** `populate` runs in `config.collections` order, so each step can rely
on the ones before it:

1. `programs` indexes programs by title.
2. `fields` attaches each program to its field and counts programs per field.
3. `colleges` links colleges, programs, and fields both ways and counts colleges per
   program.
4. `includes` sorts the related records by type (objectives, populations, communities,
   partners, videos, locations, employees) onto their colleges and builds three
   collections that are not in `config.collections`: `locations`, `cities`, and
   `employees`. The `staff` page reads `employees` and the program selector reads
   `cities`.
5. `blog` groups posts by featured flag, author, and primary tag.

**Search.** Each collection builds a lunr index over its configured fields with
per-field boosts (for example a college's title ×10, description ×5). The search box
routes to `/search?q=<text>`, and the `search` page's `search-results` component
shows the matches from `fields`, `colleges`, and `blog`. Matching is a prefix search
(`<text>*`), lowercased. The page asks for the results sorted by `score`, but the page
filter never sets a score on the items, so they keep collection order.

### Data

#### Inputs

* **WEI data API** (`urls.data`): JSON:API documents. `GET /program`, `/sector`, and
  `/college` return records under `data`, each with `id`, `attributes`, and
  `relationships` (`{"programs": {"data": [{"id": ..., "type": ...}]}}`).
  `GET /college?include=objectives,populations,communities,partners,videos,locations,employees`
  returns the related records under `included`, each with a `type` and a
  `relationships.college` or `relationships.colleges` link.
* **Ghost content API** (`urls.api`): `GET /posts/?key=...&include=authors,tags`
  returns `{"posts": [...], "meta": {...}}`.
* **Bundled files**: `app/data/pages.json` and `app/data/events.json`, both
  `{"objects": [...]}`. Events are edited by hand in that file.

#### Records

Each model renames API attributes to camelCase; the fields views read:

| Model | Id | Fields (from API attributes unless noted) |
| --- | --- | --- |
| `Program` | API id | `title` (`name`), `description` (`summary`), `environment`, `medianPay`, `employmentChangeValue` (parsed float), `employmentChangeStart`, `employmentChangeEnd`, `highCount` (`high_demand`); linked: `field`, `colleges`, `collegeCount`, `hasColleges` |
| `Field` | kebab-case of `name` | `title` (`name`), `description`, `order`, `featureImage`, `altImage`, `faIcon`; linked: `programs`, `programNames`, `programCount`, `highCount`, `colleges`, `cities` |
| `College` | API id | `title` (`name`), `slug`, `description`, `highlight`, `enrollmentGoal`, `funding`, `featureImage`, `canonicalUrl`, `weiUrl`, `visible` (not `hidden`); linked: `programs`, `fields`, `cities`, `locations`, `objectives`, `populations`, `communityNames`, `partners`, `videos`, `employees` |
| `Post` | `slug` | `title`, `html`, `excerpt` (cut to 256 characters), `customExcerpt`, `featureImage`, `featured`, `primaryTag` (tag slug), `primaryAuthor` (author name), `createdAt`/`updatedAt`/`publishedAt` (dayjs), `canonicalUrl`, `commentId`, `readingTime`, and the Open Graph, Twitter, and meta title/description/image fields |
| `Event` | `id` | `title`, `name`, `description`, `startDate`, `endDate`, `location`, `address` (HTML), `links` (`[{"href", "title"}]`); derived: `dates`, `eventStatus` |
| `Employee` | API id | `name`, `title`, `email`, `department`, `order` (default 1), `profileImage`, `company` (the college) |
| `Location` | API id | `title` (`name`), `altTitle`, `address`, `lat`, `lng` |
| City | kebab-case of the location `name` | `title`; linked: `colleges`, `fields` |
| Partner, video | API id | `title` (`name`), `url` |

`objective`, `population`, and `community` includes become name lists on their
college; `program_url` includes are skipped.

#### Derivation rules

* A program is high-demand when `employment_change_value >= 0.03`; a field's
  `highCount` counts its high-demand programs. Every field is marked high-demand.
* A field without a description shows placeholder "Lorem ipsum ..." text.
* An event is `current-event` when today falls between its start and end dates,
  `future-event` when either date is after today, and `past-event` otherwise. Its
  `dates` text collapses shared parts: "May 27, 2026", "May 27 & 28, 2026",
  "May 27—29, 2026", or full dates across months and years.
* A post without a primary tag or author logs a console warning.

Filterers are predicates on the controller:

| Filterer | Keeps |
| --- | --- |
| `itemIsVisible`, `eventIsVisible` | `visible`, or else not `hidden` |
| `fieldIsHighDemand` | fields marked high-demand |
| `fieldHasPrograms` | fields with at least one program |
| `programHasColleges` | programs offered by at least one college |
| `collegeHasVideos`, `collegeHasPartners` | colleges with videos or partners |
| `postIsNews` | posts tagged `news` or `in-the-news` |
| `postIsInTheNews` | posts tagged `in-the-news` |
| `postIsFeaturedInTheNews` | featured posts tagged `in-the-news` |
| `postIsVideo`, `postIsSpotlight`, `postIsHighlight`, `postIsResource` | posts tagged `video`, `spotlight`, `success-highlight`, `resource` |
| `postIsOutcomes` | posts whose title contains "outcomes" and whose HTML has a link |
| `employeeIsCoach`, `employeeIsAdmin` | employees in the `coach` or `admin` department |
| `employeeIsStaff` | employees in the `admin` or `staff` department |
| `employeeIsICCBStaff`, `employeeIsICCStaff` | staff of the college titled "Illinois Community College Board (ICCB)" or "Illinois Central College" |

`postIsBrochure` is listed in `app/layout.coffee` but not defined on the controller;
`pages.json` does not use it. A filterer name that is not a controller method makes
the page throw when it renders.

### Dashboards

A `dashboard` component names a data module (`dataSource: "wei"` →
`app/data/wei.coffee`) and a list of `charts`. Each chart's `dataId` (or its `id`)
selects a function in the data module that returns the widget items; the chart's `id`
selects the widget view in `app/views/components/` (`gauge`, `number`, `stat-box`), and
its `widgetOptions` become the widget's attributes. The WEI figures (enrollment, goals,
completions, wages, funding) are constants in `app/data/wei.coffee`.

### HTML shell

`app/assets/index.html` is the only HTML file. It holds the favicon and manifest links,
loads `vendor.css`, `font.css`, and `app.css`, and defines the mount point
`#container` plus a D3 tooltip, a backdrop used by the search overlay, and a hidden
`#colorTest` element. `vendor.js`, `data.js`, and `app.js` load deferred. Page titles,
Open Graph, and Twitter meta tags are written at runtime by the controller. Everything
in `app/assets/` is copied to `public/` as is.

### Styles

The Sass entry points are `app/styles/custom.scss` (→ `stylesheets/app.css`) and
`app/styles/custom-font.scss` (→ `stylesheets/font.css`). They import stylesheets by
bare name (`palette`, `theme`, `font`, `font-variable`, `template`), and
`brunch-config.js` resolves those names through Sass include paths chosen from the
active template and theme:

| Include path | Selected by | Provides | Shipped |
| --- | --- | --- | --- |
| `app/styles/_colors/<colorScheme>/` | `themes[site.theme].colorScheme` | `palette.scss`: brand colors (`$primary`, `$secondary`, greys, transparencies) | `wei` |
| `app/styles/_fonts/<font>/` | `themes[site.theme].font` | `font.scss` (web font import) and `font-variable.scss` (`$font-family-custom`) | `pragati-narrow`, `system` |
| `app/styles/_templates/<template>/` | `site.template` | `template.scss`: the template's layout and component styles, importing its own `_variables.scss` and then Bootstrap 4 | `wei` |
| `app/styles/_templates/<template>/_themes/<theme name>/` | `themes[site.theme].name` | `theme.scss`: maps the `bg-theme-*-color` and `theme-text-color` classes used in the markup onto Bootstrap colors | `wei/_themes/default` |

So a theme is a color scheme plus a font, and a template is a layout stylesheet plus
the matching `app/views/<template>/` components. The `wei` theme combines the `wei`
color scheme with Pragati Narrow headings. `app/styles/_variables.scss` sets the shared
Bootstrap overrides (font stacks and sizes, greys, spacers up to `9`), and the partials
`_typography.scss`, `_floating_labels.scss`, `_hamburger.scss`, and `_ribbon.scss` add
utility classes. `config.js` also lists other themes (`deepblue`, `charcoal`,
`darkdash`, ...) and template defaults (`default`, `dashforge`, `xpider`), but only the
`wei` theme's color scheme and template ship here (plus the `system` font), so
selecting another theme or template fails the Sass build.

The `wei` template's class names (`.demand`, `.left-content`, `.news-card`,
`.coaches`, `.content-block`, ...) follow the static mockups in the `wei-template`
repository.

### Build output

Brunch writes `public/`:

| File | Built from |
| --- | --- |
| `javascripts/app.js` | `app/**/*.coffee` and `app/**/*.js` |
| `javascripts/data.js` | `app/data/*.json`, plus `app/dev_data/*.json` with local data |
| `javascripts/vendor.js` | npm packages and `vendor/` |
| `stylesheets/app.css`, `font.css`, `vendor.css` | the Sass entry points above, and Font Awesome and Plyr CSS |

Production builds add terser, clean-css, autoprefixer, image optimization, Cloudinary
upload, cache-busting (`public/asset-manifest.json`), and gzip and brotli copies.

### Serving

`server.coffee` is an Express server that serves `public/` with history-API fallback
(every path returns the app), prerender.io for crawlers, a request timeout, and
compression. In staging and production it also forces HTTPS, sets Helmet headers,
serves the precompressed `.br`/`.gz` files, and gives versioned JS and CSS a one-year
immutable cache (images and JSON one month). In production it listens on a socket
behind nginx (`nginx.conf.erb`, Heroku nginx and Node buildpacks in `.buildpacks`).
Logs go to the console and `server.log`.

## Known issues

* `npm run load` runs `bin/load-data`, which does not exist; use the `bin/load-*`
  scripts directly.
* The `bin/load-*` scripts do not produce the full local data set: `load-local` and
  `load-remote` skip `program.json` and `include.json`, and `load-remote-stage` writes
  `included.json` where the app reads `include.json`.
* `bin/fetch` (address geocoding) does not run: it never imports `requests`, never
  defines `colleges`, and calls `code_colleges` with an argument it does not take.
* `app/models/component.coffee` copies a fixed list of fields, so `scrollText`,
  `scrollClass`, and a dashboard's `sourceCollections` are dropped. Scroll buttons
  always read "Learn more", and dashboards render without waiting for the collections
  they name.
* On model pages, `hidden` only skips a component when it is `true`. The conditional
  forms in `pages.json` (`"hidden": "featureImage"`, `"hidden": {"featureImage": null}`)
  never hide anything (`app/views/pages/model.coffee`).
* `app/application.coffee` fetches with `ctrl.limit`, which the controller never
  sets, so `devconfig.limit` is never applied: the data API is fetched without a page
  size and Ghost with `limit=all`. Only the first page of each API is requested.
* Search results are not ordered by relevance (see
  [Collections and data loading](#collections-and-data-loading)).
* `bin/update-sitemap` reads sectors from `objects`, but the data API returns them
  under `data` (as the `fields` collection reads them), so field pages can be missing
  from the sitemap.
* The `/sitemap.xml` route in `server.coffee` sends an undefined `sitemap`; the static
  `public/sitemap.xml` is served first, so the route is unused.
* There is no `cypress/` directory, so `npm test` has no specs.
* `config.js` lists themes and template defaults whose style folders are not in the
  repo; only `wei` builds.
* `package.json` declares the MIT license, but `LICENSE` reserves all rights.

## License

Copyright (c) 2020 Nerevu Group, LLC. All Rights Reserved.
