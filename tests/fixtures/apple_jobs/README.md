Real jobs.apple.com answers captured on 2026-12-10 with wafer 0.7.22's
ordinary `AsyncSession` (no cookie, no login).

- `api_search_toronto.json`: `POST /api/v1/search` with the body
  `search_api_page(search="", location="toronto-TOR", locale="en-ca")` sends.
  Whole body: four postings, `totalRecords` 4.
- `search_page_toronto.html`: `GET /en-ca/search?location=toronto-TOR`, the
  same search as the server-rendered page. Trimmed to its one
  `window.__staticRouterHydrationData` `<script>` element, kept verbatim.
- `details_114438004.html`: `GET /en-ca/details/114438004/ca-specialist`,
  trimmed the same way. Its hydration literal carries escaped quotes inside
  content.

The same day `engineer` in `toronto-TOR` answered `totalRecords: 0` from both
the API and the page, which echoed the Toronto filter as applied: Apple had no
engineering posting in Toronto, so a no-keyword Toronto search was recorded.
