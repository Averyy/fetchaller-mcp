# DuckDuckGo and Brave captures (2026-12-10)

Captured live on 2026-12-10 (21:38-21:40 UTC) through fetchaller's own provider
functions and sessions (wafer 0.7.22, macOS), one request per call, each host
spaced at least 12 s. Bodies are as received, except the Brave scrub below.

DuckDuckGo (`html.duckduckgo.com/html/`, `kp=-2`):

- `ddg_page1.html`: GET, `Python asyncio documentation`, 10 results. Its Next
  form is `s=10`, `dc=11`.
- `ddg_page2.html`: page 1's Next form POSTed in the same session. 14 results,
  the first (`asyncio-dev.html`) repeated from page 1. Previous `s=0`, Next `s=25`.
- `ddg_page3.html`: page 2's Next form POSTed. 15 results, none repeated.
  Previous `s=10`, Next `s=40`.
- `ddg_no_results.html`: GET, `site:example.invalid wafer-search`, DDG's
  "No results found" block, no Next form.
- `ddg_example_com_page1.html`: GET, `site:example.com`, 3 results and a Next
  form (`s=3`). A result snippet quotes bingbot's address, not ours.
- `ddg_anomaly_202.html` (+ `.headers.json`, status and headers): HTTP 202,
  DDG's image-CAPTCHA "anomaly" page, the answer to `site:example.com` page 1's
  Next form POSTed from a new session (no Referer). DDG was not asked again.

Brave (`search.brave.com`, one session):

- `brave_cloaked_page1.html`: GET `/search?q=Python asyncio documentation&source=web`,
  19 organic results, every link cloaked as `/go/v1/<token>`, one video cluster.
- `brave_link_302.json`: the first result's `/go/v1/<token>?r=1`, in the same
  session: 302 to `https://docs.python.org/3/library/asyncio.html` (status, the
  headers fetchaller reads, body).
- `brave_no_results.html`: GET, `site:example.invalid wafer-search`, Brave's
  "Not many great matches" banner and no organic result.

Both Brave pages carried the capture machine's IP-derived location in their
page data (`postal_code`, `city`, `state`, `user_location_label`,
`geoLocation`); those values are scrubbed to `[scrubbed]` / `0.000x0.000`.
