---
source: ../../../../icc/wei-template/README.md
---

# ICC WEI site template

Static HTML mockups for the Illinois Community College Consortium's Workforce Equity
Initiative (WEI) website. The thirteen pages are hand-written Bootstrap 4 markup with
placeholder copy and one shared stylesheet. They are the design reference for the
`wei` template of the `wei-app` single-page application, which rebuilds each page from
components and live data and reuses this stylesheet's class names.

## Usage

There is no build step. Open `home.html` in a browser, or serve the folder:

```bash
python3 -m http.server 8000
open http://localhost:8000/home.html
```

The pages load Bootstrap 4.4.1, jQuery 3.4.1 (slim), Popper, Font Awesome, and the
Pragati Narrow and Open Sans fonts from CDNs, so they need a network connection.

## Pages

Every page repeats the same navigation bar and footer markup; there are no includes.

| Page | Sections (by `<section>` class) | Shows |
| --- | --- | --- |
| `home.html` | `home-header`, `demand`, `left-content`, `home-visualizations`, `recent-news` | hero heading, four high-demand field icons with a "Get Started" box, overview copy with visualization placeholders, three news cards |
| `high-demand-fields.html` | `hdf-header`, `left-content` | hero heading and a list of fields, each an image beside a description (`field-container`) |
| `college-program.html` | `left-content` | one program: description plus "Skills Required", "Salary Range", and "Training & Education" boxes (`grey-well`) |
| `participating-colleges.html` | `left-content`, `accordion-sections` | a Bootstrap accordion with one card per college |
| `community-business.html` | `left-content`, `accordion-sections` | a Bootstrap accordion of partners by college |
| `program-selector.html` | `left-content` | two dropdowns, "Search By Career" and "Search By School", each revealing a matching detail block |
| `student-spotlight.html` | `spotlight-header`, `left-content` | hero heading and student stories |
| `consortium-resources.html` | `consortium-header`, `left-content`, `recent-news` | hero heading, resource articles, news cards |
| `recent-news.html` | `left-content`, `pagination` | news cards with page links |
| `single-news-story.html` | `news-header`, `left-content` | one news article under a hero image |
| `coaches-staff.html` | `left-content`, `coaches` (twice) | staff and coach headshots with names and titles |
| `contact.html` | `left-content` | a name, email, and message form beside the administrative contact |
| `search-results.html` | `left-content`, `pagination` | search hits (`search-output`) with page links |

### Shared layout

* **Navigation** (`nav.navbar`): the logo and a toggler; a top bar (`#top-navigation`,
  `.navbar-top`) with News, Contact, and a search box that links to
  `search-results.html`; and the main bar (`#primary-navigation`, `.blue-nav`) with the
  seven section pages.
* **Footer**: `.consortium-info` lists the fifteen colleges in columns
  (`.school-columns`) beside the grant's purpose, and `.wei-contacts` gives the
  consortium lead's address and the administrative contact.
* **Hero**: each hero section sets its background inline as a dark gradient over an
  image: `linear-gradient(to bottom, rgba(0, 0, 0, 0), rgba(0, 0, 0, .7)), url(...)`.

### Behavior

The only script is `js/program-select.js` (jQuery), used by `program-selector.html`.
Choosing an option in one dropdown resets the other, hides every `.details` block, and
shows the block whose `id` equals the option's value (`manufacturing`, `healthcare`,
`CLC`, `ICC`, ...). Accordions and the mobile menu use Bootstrap's own JavaScript.
The contact form has no `action`, and the search box does not search.

## Styles

`css/custom.css` (about 1,070 lines of plain CSS, no preprocessor) is loaded after
Bootstrap and overrides it.

| Aspect | Value |
| --- | --- |
| Primary (blue) | `#00426D` |
| Secondary (green) | `#5FB746` (hover `#469E2D`) |
| Greys | `#555555` text, `#F7F7F7` and `#F9F9F9` backgrounds, `#EDEDED` borders |
| Heading font | Pragati Narrow |
| Body font | Open Sans |
| Breakpoints | `max-width` 1199px, 991px, 767px, and 575px |

Class groups:

* typography: `h1`–`h6`, `.lead`, `.disclaimer`
* navigation: `.navbar-top`, `.navbar-primary`, `.blue-nav`, `.main-nav`,
  `.secondary-nav`, `.nav-form`, `.logo-container`
* heroes: `.home-header`, `.hdf-header`, `.spotlight-header`, `.consortium-header`,
  `.news-header`
* content: `.left-content`, `.demand`, `.content-block`, `.field-container`,
  `.field-image`, `.field-description`, `.grey-well`, `.salary-range`, `.coaches`,
  `.search-output`, `.selection-box`, `.sidebar-image`
* news: `.recent-news`, `.news-card`, `.news-image`, `.news-blurb`, `.news-button`,
  `.article-title`
* footer: `.consortium-info`, `.school-columns`, `.wei-contacts`
* controls: `.btn-default`, `.btn-secondary`, `.btn-link`, `.custom-select`,
  `.pagination`, `.card`, `.card-header`, `.form-control`
* visualization placeholders: `div[class^="vis"]`

## How `wei-app` uses these mockups

`wei-app` ports `css/custom.css` to Sass (`app/styles/_templates/wei/template.scss`)
with the colors moved to a palette file, and renders each mockup page from a list of
components declared in its `app/data/pages.json`:

| Mockup | `wei-app` page | Components that replace the markup |
| --- | --- | --- |
| `home.html` | `/` | `header`, `demand`, `text`, `dashboard` (for the visualization placeholders), `home-news` |
| `high-demand-fields.html` | `/fields` | `header`, `articles` |
| `college-program.html` | `/fields/<id>` | `header`, `field-profile`, `programs-accordion` |
| `participating-colleges.html` | `/colleges` | `text`, `college-accordion` |
| `community-business.html` | `/partners` | `text`, `partners-accordion`, `excerpts` |
| `program-selector.html` | `/program-selector` | `selector` |
| `student-spotlight.html` | `/spotlight` | `expandable-articles`, `pagination` |
| `consortium-resources.html` | `/resources` | `header`, `full-articles`, `dashboard`, `home-news` |
| `recent-news.html` | `/news` | `articles`, `pagination` |
| `single-news-story.html` | `/news/<slug>` | `header`, `text`, `comment` |
| `coaches-staff.html` | `/staff` | `text`, `staff` |
| `contact.html` | `/contact` | `text`, `contact` |
| `search-results.html` | `/search?q=` | `search-results`, `pagination` |

The repeated navigation and footer became the template's `navbar` and `footer` views,
built from the page list and the college data. The inline hero gradient became the
section wrapper's `background` option. The hard-coded dropdown options, college lists,
news cards, and staff became collections loaded from the WEI data API and the blog.

## Known issues

* Every page links to `wei-overview.html`, which does not exist.
* The pages load Font Awesome over plain `http://`, which browsers block on an
  `https://` page.
* The copy is placeholder text in places, and the visualizations are placeholder
  images from `placehold.it`.
