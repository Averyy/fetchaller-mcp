# Client-rendered page captures

Real pages read anonymously through fetchaller's `fetch_url` on wafer 0.7.22.

- `greypoint_home.html`: https://www.greypointindustries.com/, the 301 target of https://greypointindustries.ca/,
  2026-12-10, HTTP 200, as received. A Vite shell: an empty `<div id="root">` under a full set of metadata
  (it was a Framer site when the salvage code was written).
- `framer_home.html`: https://www.framer.com/, 2026-12-11, HTTP 200, a site built in Framer. Inline scripts,
  styles, SVGs and comments removed (`<link>`s kept) and the body cut at a `<section>` start after its first
  ~100 KB of the 1.8 MB page; its text-to-markup ratio is therefore not the live page's.

Pages that answer 200 without their main content, read on wafer 0.8.4 on 2026-12-24, HTTP 200. Trimmed: scripts
(JSON-LD kept), styles, SVGs, comments, `<link>`s but the canonical, `<meta>`s but the descriptive ones and hidden
input values removed; the text and markup of the body are otherwise as received.

- `beerstore_product_loading.html`: https://www.thebeerstore.ca/beers/busch-light_6-X-Can-473-ml, a loader picture
  and "Loading... Please hold on!".
- `staples_search_empty_main.html`: https://www.staples.ca/search?query=macbook%20pro%2064gb, read after a browser
  solve, an empty `<main>`. The footer, which names a store's address, is removed.
- `staples_collection_empty_main.html`: a staples.ca "MacBook Pro" collection page, a `<main>` holding empty
  containers and its breadcrumbs. Footer removed.
