Real captures from `fetchaller.discovery.observe.capture()`: wafer 0.7.22's
hardened launch configuration, branded Chrome on macOS, headless, a persistent
profile that had visited each origin's root first.

2026-12-10:

- `netflix_careers_engineer.json`: `https://explore.jobs.netflix.net/careers?query=engineer`.
  `tests/test_eightfold.py` also reads its listing exchange (order 13).
- `meta_jobs_engineer.json`: `https://www.metacareers.com/jobs?q=engineer`,
  which redirected to `/jobsearch/?q=engineer`.

2026-12-11 (`nudge=False`):

- `uber_jobs.json`: `https://jobs.uber.com/en/jobs/`.
- `uber_jobs_engineer.json`: `https://jobs.uber.com/en/jobs/?query=engineer`.
  Uber ignored `query`: this page, and one for `?query=sommelier` (not kept),
  rendered the same default listing as `uber_jobs.json`.

Edited only to scrub: in `meta_jobs_engineer.json` the image host's edge
label (`scontent-<pop>.xx`, chosen from the capturing IP) reads `scontent.xx`.

Trimmed:

- `html` (the settled DOM) has its `script`, `style`, `svg`, `noscript` and
  `template` blocks removed, and in the Uber pages its `iframe` (a chatbot
  whose URL carries the capturing machine's screen size). `ranking.visible_text()`
  drops all of those anyway, and ranking produced identical scores, order and
  verdicts before and after.
- Only the exchanges the tests read are kept, under their original `order`.
  Netflix: the page document, and the board's insights, listing, branding and
  selected-position calls. Meta: both document hops (`301` then `200`, the
  `200`'s body emptied), the first `bulk-route-definitions`, and the filters,
  filter-bar, locations and results GraphQL calls. Uber: the page document,
  body emptied.
- Request headers and bodies are dropped (cookies and telemetry), and only
  `content-type` is kept of the response headers. `captured` is the date only.
- Dropped for privacy: the visitor-geolocation answers
  (`geolocation.onetrust.com`, `ipapi.co`), OneTrust's consent ruleset (chosen
  by that geolocation), Google Analytics beacons (their URLs carry the
  machine's screen size, OS version and a client id), and the reCAPTCHA and
  logging calls.
