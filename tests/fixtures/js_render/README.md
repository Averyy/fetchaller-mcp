# Client-rendered page captures

Real pages read anonymously through fetchaller's `fetch_url` on wafer 0.7.22.

- `greypoint_home.html`: https://www.greypointindustries.com/, the 301 target of https://greypointindustries.ca/,
  2026-12-10, HTTP 200, as received. A Vite shell: an empty `<div id="root">` under a full set of metadata
  (it was a Framer site when the salvage code was written).
- `framer_home.html`: https://www.framer.com/, 2026-12-11, HTTP 200, a site built in Framer. Inline scripts,
  styles, SVGs and comments removed (`<link>`s kept) and the body cut at a `<section>` start after its first
  ~100 KB of the 1.8 MB page; its text-to-markup ratio is therefore not the live page's.
