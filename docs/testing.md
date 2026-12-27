# Testing Guide

## Home Depot gateway recovery

Fetchaller 3.9.8 pins published wafer 0.8.6. Omit `--wafer-path` to test
the installed release; the override below is only for wafer development.

```bash
uv run --no-sync python scripts/verify_homedepot_recovery.py \
  --wafer-path ../wafer --output /tmp/fetchaller-hd-local
uv run --no-sync python scripts/verify_homedepot_recovery.py \
  --wafer-path ../wafer --docker-image fetchaller-mcp:test \
  --output /tmp/fetchaller-hd-docker
```

The main-guarded probe starts the actual stdio MCP server and calls `fetch`.
It first makes one unsolved product GET through the gateway's own wafer
session, preserves the site's issued cookies, waits five seconds, then lets
the ordinary gateway request run. This is an intentional challenge trigger,
not a production warmup. It never fabricates cookies or responses. It requires
a real 206, the audited solver's product-page embedder, browser product 200,
cookies without browser response passthrough, and HTTP 200 with product
204279858 / DCD771C2. It also checks the rendered MCP product and browser
dispatch/egress audits. Rejected third-party destinations remain rejected.
Each run saves `server.log`, `product.md` and `summary.json`; no cookie values
are logged. A direct 200 leaves recovery unverified and exits nonzero.

On 2026-11-06 the local Linux/amd64 image, with fetchaller source and the
wafer working tree mounted read-only, reproduced the full sequence at
09:29 and 09:32 EST. Recovery took 14.79 and 15.44 seconds, importing 17
cookies before the successful HTTP retry. The verified run recorded one
audited browser dispatch, 17 allowed connections and nine denied third-party
connections. Evidence: `/tmp/fetchaller-hd-20261106/docker-verified/`.
The release image with published wafer 0.7.14 repeated the full recovery at
09:51 EST in 16.48 seconds (17 cookies, one dispatch, 17 allowed and eight
denied connections). Evidence: `/tmp/fetchaller-hd-0714-docker/`.
Native macOS reads (short and canonical product URLs) returned the correct
product directly; they did not verify native recovery.

Fetchaller's suite against local wafer passed 4,839 tests with six skips;
wafer's suite passed 3,196 with 25 skips. Both lint checks passed. Fetchaller
also reported PyMuPDF deprecation warnings.

## Writing Tests

**Every test must assert a meaningful outcome.** No useless tests.

- **Assert behavior, not existence.** Don't write `assert result is not None` or `assert len(x) > 0`. Assert the actual value, content, or effect.
- **Don't test constants.** Never assert that a default config value equals a hardcoded number — there's no logic to verify.
- **Don't test internal state.** Assert observable outcomes (return values, side effects), not private flags like `obj._running`.
- **Include negative cases.** If testing a lookup, also test that wrong keys return None/error.
- **Merge trivial tests.** A "register" test and a "get" test for the same store should be one test that does both.
- **Test through the pipeline.** For site-specific cleanup, prefer tests that go through `clean_html()`/`html_to_markdown()` with a URL (verifying detection + cleanup together) over tests that call a postprocessor in isolation.

### Real captures only, in every suite

This covers **every** test suite, not only grocery (decided for 3.9.0). A test that fakes what an external site sends replays a real recorded response, trimmed, and scrubbed of personal data and visitor location (`geoLocation`, `locationBias`, `lastUserLocation`, IP-derived postal codes or coordinates) and nothing else. Never edit a recorded value, build a site's response inline, replay one request's answer as another's, or wrap real data in HTML the site never sent.

Allowed without a capture:

- **Status-only transport fakes:** a status with an empty body, a wafer exception, a `challenge_type`.
- **Attack inputs in security tests:** SSRF targets, XSS payloads, decompression bombs, entity expansion, malformed or oversized input meant to break a parser.
- **A real error page requested on purpose** (a bogus id, an unknown category, a nonsense search): that is a capture.
- **Pure-logic tests whose literal inputs are not site responses:** URL parsing, config, argument validation, rendering our own data structures.

When no real example of a behaviour can be captured within the load budget, delete the test and report the behaviour as untested. Never delete a security test (SSRF, XSS, header, credential or Referer handling, egress guard): those use attack inputs and stay.

### Time and pacing: never sleep, never read the wall clock

- **Limiters are zeroed for you.** Every `DomainRateLimiter` registers itself (`ratelimit.all_limiters()`), and the autouse `_zero_rate_limiters` fixture in `tests/conftest.py` zeroes each one's interval, jitter, last request and 429 hold before every test and restores them after. `conftest.py` loads every grocery site module first, so their limiters exist by then. To assert an interval as shipped, read `SHIPPED_INTERVALS[id(limiter)]` from `tests.conftest`. To show consecutive reads fit `fetch`'s default timeout, install `shipped_limiter(limiter)` (a new limiter at the shipped interval, its jitter fixed at the most it adds) and call the handler with `HANDLER_TIMEOUT` (9.5 s: what `fetch` hands a grocery handler at its default 10 s), under `virtual_clock`.
- **Pacing and deadlines take `virtual_clock`.** With that fixture, `time.monotonic` (the event loop's clock too) stands still while any task can run and jumps to the next timer when all are waiting. Set the limiter's interval inside the test and assert elapsed `time.monotonic()` in virtual seconds. Not for code waiting on a real thread or socket while a timer is pending: patch that `asyncio.to_thread` to run inline (`test_queued_limiter_caller_expires_without_late_fetch`), or hold the thread on an `Event` until after the deadline when the jump is what the test asserts. Never make the fixture wait for executor work.
- **Grocery fakes** are in `tests/food_fakes.py`: `resp()` is a recorded answer, `FakeSession(*responses)` replays answers in order (`urls()` lists what was asked), and `runner(module)` installs the session on the module's transport and calls its handler. A transport with no installed session fails the test (autouse `_no_real_grocery_sessions`) instead of going live. Every recorded answer follows the real-captures rule above; the transport paths status-only fakes reach are tested once, in `test_food_base.py`.

## Live Testing Against Protected Sites

**NEVER rapid-fire requests during development.** Alibaba, AliExpress, Amazon, and similar sites have aggressive WAFs (TMD, ACW, Cloudflare) that will block you after a few fast requests, wasting time and making further testing impossible.

Rules for live testing:
- **One request at a time.** Verify the response before making the next request.
- **Wait 5+ seconds between requests** to the same domain. Use `asyncio.sleep()` or just wait between manual tests.
- **Always go through `fetch_url()`** — never make raw HTTP requests outside wafer.
- **Save HTML responses to files** during development (`/tmp/alibaba_search.html`, etc.) and test parsing against saved files instead of hitting the site repeatedly. This is the fastest way to iterate on extraction code.
- **Guard standalone scripts.** Put `asyncio.run(main())` under `if __name__ == "__main__":`. Isolated parsing forks workers from a forkserver that preloads `fetchaller.tools.fetch` (Linux and macOS) and re-imports a script's main module; an unguarded script can run its live requests again in each worker and bypass process-local pacing. Prefer the stdio MCP smoke harness for acceptance checks.
- **When blocked, stop.** Don't retry — you'll make it worse. Switch to saved HTML, fix the code, and try again after 10+ minutes.
- **Test against the MCP tool** (not direct Python) when checking end-to-end — the MCP tool goes through wafer and has proper cookie caching.

## Manual Testing Required

**ALWAYS manually test every new feature, site, or support added.** Before committing, fetch real pages through the pipeline and verify the output is clean. Unit tests alone are not sufficient — real HTML varies wildly from test fixtures.

For each new site module:
1. Fetch at least one real page through `fetch_url()` or the MCP tool
2. Verify the output is clean (no leaked nav, ads, or boilerplate)
3. Fix any noise that leaks through, then re-test
4. Only commit after manual verification passes

For a deployed HTTP server, run the protocol/readiness/OAuth smoke after every
restart and use `--all-tools` for the release gate so each non-exempt tool must
return semantically useful live data. `--url` must be the server's
`MCP_SERVER_URL` (`http://localhost:6000` in `docker-compose.local.yml`):
OAuth refuses any other `resource` with HTTP 400.

```bash
uv run python scripts/http_smoke_test.py \
  --url http://localhost:6000 \
  --api-key "$MCP_API_KEY" \
  --oauth-client-state /tmp/fetchaller-oauth-smoke.json \
  --all-tools
```

The same semantic suite must also pass through a real stdio MCP client against
the exact candidate image. `SMOKE_STDIO_COMMAND` is a JSON argument array, not
a shell command:

```bash
SMOKE_STDIO_COMMAND='["docker","run","--rm","-i","--platform","linux/amd64","fetchaller-mcp:test","python","-m","fetchaller.main"]' \
  uv run python scripts/smoke_test.py
```

On an Apple Silicon Mac, `--platform linux/amd64` runs the image under
emulation, and bot checks answer it differently: on 2026-12-10 DataDome
refused every emulated load, stock Chrome with no wafer included, while a
native linux/arm64 container was served; homedepot.com refused every local
container, native arm64 included. A refusal seen in a local container is not
a fact about the deploy host: retry it in a native arm64 build before
reporting it, and say where it ran.

For the New Reddit release gate, first run the independent legacy-contract and
offline fixture gate:

```bash
uv run pytest -q \
  tests/test_reddit_legacy_contract.py \
  tests/test_reddit_parity_corpus.py \
  tests/test_reddit.py
```

Then run the separate live route corpus. It records raw MCP bodies and a
timestamped/hash-addressed cold/warm/recreated report, paced by at least five
seconds:

```bash
SMOKE_STDIO_COMMAND='["docker","run","--rm","-i","fetchaller-mcp:candidate","python","-m","fetchaller.main"]' \
  uv run python scripts/reddit_parity.py \
    --strict \
    --include-unstable \
    --output /tmp/fetchaller-reddit-parity
```

Fixture-only routes never run live, including with `--include-unstable`; they
are restricted to inherently non-public access states and to surfaces Reddit
itself retired or refuses to logged-out clients (every comment stream, gilded
listings, post collections,
the gold-only directory, a subreddit's randomrising, `r/a+b`, wiki
discussions and wiki diffs), whose offline reason
records Reddit's actual answer.
A retired surface is never rebuilt from an archive to pass live.
`--include-unstable` dynamically discovers current real
post/comment, revision, multireddit and live IDs, records the
discovery bodies, and requires every such entry. Comment IDs (for `/by_id`
comments and `morechildren`) are read off the permalinks of the discovered
thread as fetchaller renders it, since Reddit refuses the thread's `.json` to
logged-out clients. A live thread is found through
Reddit's own search for posts linking one (`url:reddit.com/live`, newest first;
r/worldnews opens one a day) and an update ID is read off that thread; the web
search it replaced indexes almost none. Strict mode requires stable
live targets and any live class explicitly selected by `--include-unstable`.
Every corpus route is an anonymous public read and needs no configuration, but
the live Reddit gates are waived on GitHub's hosted runners
(`SMOKE_SKIP_REDDIT: '1'`), where Reddit answers the anonymous solve origin with
403 to both the HTTP client and a real headful Chrome. That one flag gates both
the smoke gates and the parity gate, every waived run is annotated, and the
offline contract still runs. Run the command above locally to exercise Reddit
for real. The runner injects a fresh host-directory bind beneath `/app/data`,
sets `BROWSER_PREFLIGHT=0` (the image's startup Chrome launch otherwise sends
Chrome's own background traffic through the guarded proxy, so the recreated
zero-egress audit could never pass),
aligns the container UID/GID to its host owner, verifies wafer's owner-only
`reddit-app.state` (the app install and anonymous token) after warm and
recreated stages, plus an unexpired owner-only Reddit cookie file whenever the
web bootstrap wrote one, requires
that after recreation the session read with no app-token mint, no web
verification and no browser attempt (both wafer's anonymous app token and its
anonymous cookies came from the cache), and separately requires zero
guarded-browser connections. It rejects a
conflicting cache/ownership environment or `--env-file`, so evidence cannot use
ambient cookies or silently re-solve. No Reddit credential is ever forwarded,
because fetchaller holds none; wafer mints its own anonymous app token. `report.json` derives its publication denominator from
the corpus and lists every offline entry and reason separately.

## How an image is published

- A push to main (`docker.yml`) runs the tests, builds the image, runs the live
  gates over stdio and HTTP, then pushes that image as `latest` and the
  commit's first seven characters. When a newer push to main has already
  published, `latest` stays with it and the run says so in a warning.
- A `v*` tag (`release.yml`) builds and tests nothing. It checks the tag against
  the project version and for a dated `CHANGELOG.md` section, waits for main's
  build of the same commit, and gives that image the version number, so `3.9.4`
  and its commit's tag share one digest. It fails if main's build failed or never
  ran (`[skip ci]`): re-run main's build, then the release job.
- Once the image has its version, `release.yml` publishes the version's
  `CHANGELOG.md` section as the GitHub release (`scripts/release_notes.py`) and
  lists `server.json` in the MCP registry, signed in as this repo's workflow.
  Bump `server.json` with `pyproject.toml` (`tests/test_registry_listing.py`
  checks): the registry never lets a published version change. Either job can be
  re-run alone.
- A live gate that fails is called once more after 65 s, which outlasts the 60 s
  hold a search provider gets after a 429 (a 403's or DDG's 300 s hold still
  fails the build). `fetch` caches pages, so its retry helps after an error, not
  after a wrong page. Two failures fail the gate. A pass on the retry keeps the
  first answer in the log and puts a warning on the run: the same gate warning
  again and again is a bug to find, not noise.

## Waived live gates on GitHub runners

Three live gates are waived in `container-validate.yml`. Each is a separate
env flag, each annotates every run it waives, and each is re-armed by setting
its flag to `'0'`:

| Flag | Waives | Reason |
|---|---|---|
| `SMOKE_SKIP_REDDIT` | `browse_reddit`, `search_reddit`, and the parity gate | Reddit answers the anonymous solve origin with 403 from hosted runners, to the HTTP client and a real headful Chrome alike |
| `SMOKE_SKIP_ALIBABA` | `search_alibaba`, `get_alibaba_product` | Alibaba-group tmd gate |
| `SMOKE_SKIP_ALIEXPRESS` | `search_aliexpress`, `get_aliexpress_product` | Same tmd gate, reached through AliExpress's MTop path |
| `SMOKE_SKIP_BRAVE` | the `brave` gate and opening a Brave link (`all` still needs Google and DDG) | Armed; for a Brave outage |

The two tmd waivers are about *release blocking*, not capability. The gate is
intermittent on a timescale of minutes and fails from ordinary networks too,
not just hosted runners -- `search_alibaba` failed locally on wafer 0.4.5 after
170.1s on the same day it passed in CI. wafer's own notes say this gate
"should be validated across a window rather than a single run", which a gate
with one retry cannot do, so it does not gate publishes.

Waived does not mean untested. Run the smoke locally with every gate armed,
and use a throwaway cache directory so the challenge actually fires instead of
being skipped by a warm `x5sec` cookie:

```bash
WAFER_CACHE_DIR=$(mktemp -d) \
  SMOKE_SKIP_REDDIT=0 SMOKE_SKIP_ALIBABA=0 SMOKE_SKIP_ALIEXPRESS=0 SMOKE_SKIP_BRAVE=0 \
  .venv/bin/python scripts/smoke_test.py
```

Check `BROWSER_DISPATCH_SUMMARY` in the output. A `total=0` line means no
challenge was triggered and the run proves nothing about solver behavior --
a warm-cache `search_alibaba` returns in ~2s, a real cold solve takes ~55s.

## Test Organization

- `test_site_detection.py` — Tests `_detect_site()` directly (URL-based, HTML-based, priority rules)
- `test_fetch_integration.py` — Integration tests for `fetch_url()` with mocked wafer sessions replaying recorded answers (forum threads not replaced by their feeds, feed discovery, Reddit URL transforms and explicit `.json`, content types and sniffing, an empty extraction is an error, errors; an unvalidated final host is refused and named; a real fccid.io filing is not taken for its Continue cookie gate and a real Reddit page not for Reddit's 2xx "Server error" page, though neither the gate nor that error page is tested, having no capture; a challenge that spent the budget with a browser available says to raise the timeout, one with budget left or no browser does not; Vacuum Wars tool URLs are read from the lean host, with a disclosed fallback; Brave result links are resolved before they are read); a failed homedepot.com browser solve holds homedepot.com pages (the next read sends nothing) while a challenge with no browser attached holds nothing; the fetch session carries each shop's display-locale cookie (Amazon's marketplace currency always, AliExpress/Alibaba only when `SHOPPING_*` is set) on every hop and on the render fallback after an emptied jar, and no other site gets one
- `test_timeouts.py` — A single request exceeding its wafer session limit (`WaferTimeout`, a `TimeoutError` subclass) is reported as that request, not as the tool's whole budget running out; the budget itself still says so (end to end through `search_oracle_jobs`)
- `test_dispatch_verification.py` — Site selectors (Reddit's only in Reddit mode) and structured-data readers apply to their own site only, through the pipeline
- `test_<site>_postprocessor.py` — Per-site regex postprocessor unit tests
- `test_search.py` — Captured Google Docs JSON responses (two disjoint pages and a valid empty response), strict schema/XSSI parsing, varint cursors, server-cursor preference, randomized document selection, cooldown/failover, global 429 backoff, bounded transient retries (a Google 500 retried on other documents), required provider dispatch, source attribution, all-provider deduplication, Google fallback, cache isolation, output limits and cancellation; existing DDG Next-form walks (an empty page 1 asked exactly once more, paced, including at the start of a walk; a second "No results found" reported as DDG's failure, never an empty result, which an explicit DDG search reports as failed and Google's fallback passes on to Brave), DDG and Brave titles and snippets keeping the page's own spacing around bolded terms (DDG had run them together, Brave had spaced punctuation) and Brave HTML extraction. Fixtures in `tests/fixtures/google_docs/` were captured live from 2026-10-25 to 2026-12-10, the DDG pages and cloaked Brave page in `tests/fixtures/search/` on 2026-12-10 (each directory's README dates them). The disjoint Brave pages (`tests/fixtures/brave_page*.html`, 20 + 20 results, zero overlap) were captured live on 2026-10-25. Local HTTP replay tests exercise the actual wafer client and verify that 503s do not trigger hidden retries and subsequent wire requests remain at least six seconds apart. Concurrent-call tests cover shared explicit/all/fallback pacing and 429/403/202 cooldowns, including Retry-After and recovery. The smoke suite calls the unified tool with `google`, `ddg`, `brave` and `all`; each gate requires its selected provider's results, so fallback cannot hide a Google failure.
- Brave integration coverage also verifies reuse only with the same injected solver, separation from Google/DDG, direct/all/fallback propagation, ownership at cleanup, transport/body limits, a longer recovery budget, cancellation that holds the gate until wafer finishes, and queued-call cooldowns for identified challenges including HTTP 200. Server tests verify that search receives the audited solver bound to the egress guard.
- `test_reddit.py` — Strict Reddit host recognition; normal URL→structured routing
  (scopes, sorts, cursors, transfer bounds, sticky, wiki, `by_id`,
  `morechildren`); a recorded listing (image and gallery links, locked and
  edited flags, the score once) and thread (deleted, mod-removed, nested and
  giphy comments) rendered; comment-boundary budgets; hostile wiki page names
  and decoy or foreign New Reddit wiki trees refused; access-state mapping;
  browse/search link parity; shared session/limiter behavior; pagination,
  timeouts and backoff (Retry-After, structured vs unstructured 403, the
  session gate's short pause); strict same-origin JSON redirects and
  nonexistent-community state; the anonymous `WikiPageRevisionsV2` page tree
  (CSRF, fixed route, identity); post search (`SearchPosts`; any sort but
  relevance asks for every word, Reddit's own syntax sent as typed), directory search,
  the `SubredditFeedSdui` feed, wiki pages and revisions, and the refusals with
  no logged-out source; a collection's own failure (HTTP 500) reported with one
  read and no archive lookup, and the gold-only directory's redirect named as
  the premium page; retired gilded listings answer what Reddit answers (400, or
  a redirect to the profile, named and not followed) with one read, and an
  opaque 403 there still backs off; a cross-origin redirect is never named;
  malformed payloads (non-boolean state flags, a malformed 2xx never rendered
  as empty, counts matching the rendered items). Untested, with no capture: a
  post id repeated within one duplicates listing rendered and counted once,
  distinct posts kept
- `test_reddit_graphql.py` — The reads Reddit serves logged-out clients only
  over the app's GraphQL (since 2026-10-20): `RequestBlocked` is final (no
  gate retry, no backoff, also when returned under `max_rotations=0`); the
  persisted POST carries no headers and an answer the app route did not carry,
  a refused app token, 429 and a block are each reported; the comment
  forest nests by `parentId`, maps only fields GraphQL returned (no invented
  `controversiality`), renders deleted/removed comments as Reddit does, and
  gives "more" stubs their cursor and count; a malformed forest is an error; a
  thread is `/by_id` plus `PostComments`, an `after` page heads itself from the
  forest, a refused comment read is reported once; a post's other discussions
  are the search for its link, without the post itself, with results of another
  link counted and `crossposts_only`, `after` and the other options applied; a
  text post gives Reddit's count of its crossposts, a post Reddit does not show
  is missing; a link loses its share codes and keeps what names the page;
  profiles map the karma split, a substituted account is an error, and a
  profile-less account is dated by its cake day; a refused comment stream says
  so; `redditComments`:
  `"fast"` reads once and points at `"more"`, which stops at a full budget or a
  near deadline; live shapes: an id-less `DeletedComment` is placed by depth
  and gets its id back from a reply, `PostsByIds` cards keep score, ratio,
  flair and gallery, and a post Reddit returns nothing for is named in a
  `/by_id` read;
  `redditSort` maps `best` to Reddit's confidence sort, wins over the URL's
  `?sort=`, stays on the canonical URL, never re-sorts a listing, and rejects
  values outside its six
- `test_reddit_parity_corpus.py` — Checked-in zero-gap corpus coverage for every
  routed representation, access-state contract, and fixture gating; the Reddit
  session audit is parsed from the line the server's own
  `_log_reddit_session_audit` renders (the two drifted apart in 3.3.1 and the
  strict gate could not pass until 3.8.2) and covers both of wafer's routes:
  cold must mint an app token or run the web bootstrap itself, recreated must
  do neither, and neither may use the browser; a short final page needs no
  continuation cursor while a full one does. Live discovery (including the
  live thread found through Reddit's own search) has no offline test
- `test_reddit_legacy_contract.py` — Independent versioned Old Reddit surface
  inventory; detects omissions from both corpus and production routing; missing
  route/schema/renderer/MCP fixture coverage
- `test_amazon_postprocessor.py` — Amazon URL detection and regex postprocessor unit tests; `a-price` normalisation (one amount per price, and the decimal point rebuilt from the split parts when Amazon ships `$8249` for $82.49)
- `test_alibaba_postprocessor.py` — Alibaba.com URL detection and regex postprocessor unit tests
- `test_alibaba_product.py` — Alibaba product extraction from `window.detailData` (tiered pricing, MOQ, supplier info, malformed and oversized data bounded)
- `test_alibaba_search.py` — Alibaba search extraction (embedded JSON, product listing formatting, the "pro search" shell recognised); the keyword listing page as the one-request read, and a query its slug cannot carry sent to `/trade/search`, retried past the "pro search" shell, then to the spaced listing page as a disclosed last resort; `pricef`/`pricet` and `prodSold180` as the site names them; price sorts ordering the returned page locally with a note. Untested, with no capture: Alibaba's own zero-result page, a listing page that searched a different keyword or answered 404, and every route failing
- `test_aliexpress_postprocessor.py` — AliExpress URL detection and regex postprocessor unit tests
- `test_aliexpress_product.py` — AliExpress MTop product API extraction (pricing, specs, reviews; the browser fallback renders in the configured `SHOPPING_*` currency and names itself on a `Source:` line; a failed reviews call prints `Reviews: unavailable`; a bare `$` reads `US $`; a long review is cut at a word with its count, never dropped)
- `test_aliexpress_search.py` — AliExpress search extraction (HTML parsing, Chrome fallback; a UK session's fullwidth `￡` prices, abbreviated `8K+ sold` counts, welcome-deal prices labelled new-shopper, `zero_result` rendered empty only when it counts 0 matches (with AliExpress's own `searchTips` answer) and otherwise reported with the count, the shopping-locale cookie re-added before every search). Untested, with no capture: the `zero_result` tip for a query at the 512-character limit
- `test_shopping_locale.py` — `SHOPPING_COUNTRY`/`SHOPPING_CURRENCY` parsing, each Amazon marketplace's own currency (`i18n-prefs`, every recognised marketplace has one), AliExpress `aep_usuc_f` and Alibaba `sc_g_cfg_f` sent only when pinned and only to their own hosts
- `test_aliexpress_mtop.py` — MTop client unit tests (token lifecycle, MD5 signing, JSONP stripping, issued TMD solves, and a solve that leaves the jar without the signing token re-bootstrapping before the retry)
- `test_soylent_postprocessor.py` — Soylent URL detection, inventory extraction, regex postprocessor tests
- `test_vacuumwars.py` — Vacuum Wars URL/compare-path detection, `window.vwProducts` extraction, tested-vs-untested reporting, colour-variant collapsing (including the untested-listing case where measurements alone cannot tell two robots apart), names, ranks and "from" prices, routing to the lean host, dataset detection, card de-duplication, regex postprocessor tests. Untested, with no real page: the app-shell warning, and an ordinary article under `/compare/` getting none
- `test_craigslist_postprocessor.py` — Craigslist URL detection and regex postprocessor unit tests
- `test_craigslist_sapi.py` — Craigslist SAPI client: URL detection, area ID extraction/caching, SAPI item parsing (URL construction, title/price/location/posted time), total count, area name extraction, relative time formatting, search result formatting
- `test_kijiji_api.py` — Kijiji GraphQL API client: URL detection, price formatting (amounts in cents, "Please Contact"), listing/search formatting, error handling
- `test_ebay_api.py` — eBay Browse API, on eBay's recorded answers: which URLs map to the API and which go to the page, `fetch` without a key, a refused key reading the page with a note, a search (facts per result, the spelling notice, the likely category, a list price, 240 results in two calls), a listing, one with several versions, an auction that ended without a bid, two that do not or may not ship to the buyer, a description that did not convert, a link shared from eBay's app, ten listings at once, the postal code
- `test_chatgpt.py` — ChatGPT share links through `fetch`, on real answers in `tests/fixtures/chatgpt/`, cut to the fields the reader uses: a conversation with code runs (also from the old host and behind a shortener), spoken answers, product cards and videos, hidden prompts, progress notes and the suggestions for the visitor left out, sources, links and pictures from their markers, pictures ChatGPT made linked, a conversation over `maxTokens` read on from its next message without a second request, a layout as lines and one that computes left as written, a canvas with its device header, a chat from Codex with its answer before the files it changed, a scheduled task, a deleted conversation and a private address
- `test_claude.py` — Claude links through `fetch`, on real answers in `tests/fixtures/claude/`, cut like ChatGPT's: a published artifact (also embedded and from its first address), a published component as code, a newer artifact with its menus and with the headers its host asks for, the viewer in its place as an error, raw source without Claude's viewer code, a data file and an upload of an artifact, a document with its tabs, footnotes and left-out charts, slides from the address of their newest version with sections, notes and a skipped one, slides with one missing as an error, a design with its script, raw slides and a raw document, a type without a reader as its list of files, a whiteboard as an error that names the login, a conversation with sources and the address of its next page, artifacts made, changed and linked in a conversation, a stopped answer, a missing artifact, a private one and a private address; and that a message's words cannot pass for another message or a source, on pages of ChatGPT's conversations too. Untested, with no capture: a page with more than about 100 files, whose listing leaves them out, and tabs that are stored in another order than they are shown
- `test_ebay_postprocessor.py` — eBay URL detection, JSON-LD extraction, an auction's current bid and a sold one's final bid, regex postprocessor unit tests
- `test_ebay_search_extraction.py` — eBay search URL detection; recorded search pages in both card designs (one German, one French): each card's lines and clean link, eBay's notices above the results they cover, unit prices, a search with no matches, an unknown card design, carousels left out, and only the results returned
- `test_molex_postprocessor.py` — Molex URL detection, JSON-LD extraction (additionalProperty specs), regex postprocessor unit tests
- `test_digikey_postprocessor.py` — DigiKey URL detection and regex postprocessor unit tests
- `test_digikey_api.py` — DigiKey API client: URL parsing, token manager (refused credentials, token reuse), an empty search, error handling, and `fetch` reading the recorded page when the API is rate limited
- `test_mouser_postprocessor.py` — Mouser URL detection, and on the recorded product page: the part details kept, the messages the page keeps hidden left out, and the longer default timeout
- `test_mouser_api.py` — Mouser API client: URL parsing, the request each search sends (key and keyword; part numbers piped into one request), a refusal or no parts said plainly, error handling, and `fetch` reading the recorded page when the API is rate limited
- `test_facebook_marketplace_graphql.py` — Facebook Marketplace URL detection (search/listing/browse/reserved paths), price filter extraction, GraphQL variable building (search + listing), response parsing (search + listing detail + images), search result formatting
- `test_facebook_marketplace_page.py` — Facebook Marketplace request form (every GraphQL call carries `__a`/`__comet_req`), body decoding (one document; a non-object), the withheld-results guard (cursor counts matches but no edges → error; genuine empty and unreadable cursors → no alarm), page reading (search page: resolved coordinates, radius, doc_id and streamed result; browse page: top-picks + streamed feed listings, CAD `amount_with_offset` scaled, a reduced single listing keeping its was-price), and the fetch path end to end (streamed result needs no second request, unstreamed search replayed with the page's own doc_id, empty browse feed is an error, no-page fallback sends whole-unit URL prices as cents)
- `test_marketplace_search.py` — Unified marketplace search: Craigslist location resolution (exact/alias/fuzzy/province), Kijiji location cross-check, cross-platform alias mapping (sort/category/condition completeness + resolution), orchestrator tests (all-succeed, partial-fail, all-fail, exception handling, platform filtering, price headers, FB location disambiguation for Canadian cities)
- `test_dayforce.py` — Dayforce URL detection (posting + board), `__NEXT_DATA__` parsing, posting render (metadata, postingLocations, jobPostingAttributes, the job description, skipped internal handles), board render (header, posting lines, link construction, snippets on one line, an empty board)
- `test_dayforce_whitelabel.py` — White-label Dayforce detection: `extract_dayforce_canonical_board_url()` parses `__NEXT_DATA__` from Dayforce's candidate portal (a real portal page; another Next.js site and a page without `__NEXT_DATA__` rejected; wrongly typed `BASE_URL`, `clientNamespace`, `careerSiteXRefCode` or `locale` fail closed)
- `test_cornerstone.py` — Cornerstone (CSOD) URL detection (posting + board, hyphenated tenants), `csod.context` parsing, posting render (header with corp, metadata, primary location, externalDescription, skipped internal handles), board render (header, location formatting, link construction), and the board's SSRF guard (an internal cloud refused, the official cloud pinned, the page session never reused for its token)
- `test_workday.py` — Workday URL detection (board + posting, with/without language segment, underscored sites, nested job paths, rejection of stripped-lang ambiguity), `WKQ0` layout-span stripping in description HTML, board render (grouping, link construction, bulletFields), multi-location postings (a count summary expanded from the detail endpoint, surviving a failed expansion, long lists capped with the remainder named), a location-value sample names what it leaves out, req ids, the requested location's places first, and board diagnosis (gated board, wrong site id or host, server error, unreachable host)
- `test_bamboohr.py` — BambooHR URL detection (board + posting, hyphenated tenants, non-numeric ID rejection), widget embed detection (a real careers page, none, a `data-domain` on another host refused), posting render (location flattening, description, an all-null location record left out), board render (department grouping, atsLocation/location fallback)
- `test_jazzhr.py` — JazzHR URL detection (board + posting, with/without slug, hyphenated tenants, short ID rejection), multi-tenant embed extraction (every tenant, in page order), posting render (JSON-LD field passthrough, @context/@type top-level skip), board render (department grouping), multi-board render (per-tenant `##` sections)
- `test_indeed.py` — ca.indeed.com: recorded search cards and the board's count, a 200 without the job-card container is not "no jobs" (a genuinely empty result is), a failed probe keeps the primary results, salary bands (missing endpoints, malformed numbers), boolean boundaries, hostile input (unterminated JSON-LD, Mosaic and `_rootProps` assignments do not stall; a hostile jobkey never becomes a URL; an over-long description says it was cut), postings read from the JSON the results page opens them with (recorded 2026-12-24: a live and an expired one), and from the posting page when that is refused (recorded 2026-12-10: pay, age as the posted value, no invented expiry), the sign-in wall and Indeed's 404 are no posting, an unknown key is not found rather than declined, and `fetch` reads a posting link
- `test_gojobs.py` — gojobs.gov.on.ca: form state and postback paging, JSON-array facets, the cold page's city list, result rows and posting fields bounded by their labels, place resolution, one search per session at a time, result URLs rebuilt; a long detail field shown whole, and an over-budget one cut at a word with a "(cut: N more characters)" marker. Untested, with no capture: `parse_job` keeping a 600+ character field whole, and the marker on a posting body past 20,000 characters
- `test_teamtailor.py` — Teamtailor: host/board/posting URL detection (regional `*.na.teamtailor.com`, locale prefixes, Teamtailor's own non-tenant hosts, lookalike rejection), page markers (another company's careers page is not a Teamtailor board), query-parameter classification (empties and `split_view` dropped, known filters vs forwarded unknowns vs ignored paging), salary formatting (yearly and monthly ranges with their currency, none when absent), RSS parsing (namespaced multi-location, U+202F in a role), both paging modes (unfiltered `next_url` + RSS sized by `per_page`; filtered `page=N` at 20 with no `next_url`, stopping on a short page; no extra request for an unfiltered board of exactly 20; an off-host `next_url` is not followed), the join (location, remote status and role; an incomplete read says what is unknown; a republished posting shows both dates), `remote: none (not set)`, the office street address never rendered, the posting page (escaped JSON-LD, header badge added only when the facts omit it, a related-job card's badge ignored), the preflight, and a custom-domain board through `_fetch_url_impl` including the unreadable-feed note
- `test_ashby_postprocessor.py` — Ashby posting extraction from `__appData`, board-index rendering, the oversize budget, and the board fetch's REST → hosted-GraphQL fallback (`TestFetchAshbyBoardGraphqlFallback`: REST 200 never asks GraphQL; REST 404 + board → rendered with the GraphQL `source` and `note` lines; REST 404 + null board → `None`; GraphQL errors/transport failures → `None`; team-chain → department/team mapping, cycle guard). Live regression: `fetch("https://jobs.ashbyhq.com/evenup")` must render ~40 postings including `Senior Financial Analyst, Corporate Consolidation & G&A` at `Toronto (hybrid)` (verified 2026-09-12)
- `test_ashby_embed_script.py` — Ashby script-tag embed detection (`<script src="https://jobs.ashbyhq.com/{org}/embed">`) on a real careers page and its absence, and embed resolution refusing an internal chunk URL and pinning the secondary chunk's DNS with redirects off
- `test_realtor.py` — realtor.ca: URL detection (listing/SEO/map, EN `/real-estate/` + FR `/immobilier/`), filter encodings (range, sort/property/building/ownership inversion, place-from-slug), `/map` kwarg parsing (bbox + hash, rent params), agent/brokerage extraction (EN "Brokerage" / FR "Bureau de courtage" / no-keyword fallback), listing-HTML parsing (price/address/beds/rooms/agent/MLS/coords, French prices and MLS numbers), search + listing-detail rendering, wafer errors named by type, and origin clearance (the front page loaded once per session before the first api2 call, a block mid-session re-cleared once and replayed, a second one reported)
- `test_ubiquiti.py` — ui.com: URL detection (locale store subdomains, techspecs, guides, lookalike-domain rejection), Next.js route dispatch incl. the collection product routes and the unknown-category soft 404 (the store answers 200 with its home page), spec-tree rendering (group nesting via `parentId`, absent flags as `—`, multi-line values, compare-grid skipped on products / used as badges on categories), price (currency exponent — JPY is not /100 — surcharge naming, `from` for multi-variant), availability with sold-out/restock dates, guide discovery for both runtime generations, the JS-literal asset parser (bare identifier keys, an unpaired surrogate escape dropped), SVG reconstruction (CSS class inlining, gradient flattening, dangling paint refs → `none` per SVG 1.1, structural `clip-path` left alone), per-page failure isolation, and slug path-traversal safety
- `test_workatastartup_postprocessor.py` — Work at a Startup: any on-site URL is handled and the Inertia component decides; postings keep every raw field and section; the job list (total, rows, links, role links, no logo/sign-up noise), company page (record, founders, jobs, other companies) and home page (jobs and hiring companies, no marketing modules) are rendered; an unknown component falls through to HTML
- `test_costco_grs.py` — Costco catalogue search: page-config parsing from escaped RSC text (endpoint, per-site `client_id`/locale, request template, locator credentials, default location; a failed config read is not cached), nearest warehouse skipping business centres, `refine` mapping with unapplied segments reported, `sortBy` `+` surviving query parsing, a category slug kept inside its filter, results joined to inventory rows, rendering (location line, sale was-price, cart-only prices not invented, a promotion as text, next page, facets without `category_uri`, redirect disclosure), the redirect flow, the Fusion fallback's failures named, and no silent fallback for a category; both catalogue reads get the browser solver, location reads use the cookie-free session, neither service session shares `cache_dir`, and a Kasada refusal says whether a browser was available without claiming a signed call, names `TZ` only when `TZ` names UTC, and says to raise the timeout when the refused call used it up; every call shares the caller's one deadline (the limiter's wait included), a spent budget starts no call, and the Fusion fallback is skipped with too little left (keeping the catalogue's reason) and ends before the deadline
- `test_costco_search.py` / `test_costco_api.py` — Costco URL detection and parameter extraction, the Fusion fallback's formatter, and its client: the API key read from the page, cached and refreshed, and malformed answers skipped. Untested, with no capture: a Fusion answer's items parsed, an unknown category rendered, and a successful disclosed Fusion fallback
- `test_homedepot_content.py` — homedepot.com HTML-path pages: header and footer removed; one-line breadcrumb without the repeated current page; deduplicated tags; table-of-contents step numbers, slideshow counters and See/Show More gone while slides stay; landing pages rendered from `__APOLLO_STATE__` in slot order (rich text, cards and spotlights keeping their words and links), paid placements and chrome kept out; hostile navigation links and labels cannot escape or run; Contentful rich text (paragraphs and links)
- `test_homedepot.py` — The Home Depot: URL classification for both storefronts (US product/reviews/store/search/browse incl. `Nao`, `sortby`, `lowerbound`/`upperBound`, unknown sorts, pages left to the HTML path; Canadian product/search/category in English and French), `with_param` paging links, US price lines (`original == value` is not a sale, the was-price of a sale, unit price), fulfilment lines, product render (store named, link bullets kept as links), listing render (filters, store prices, pickup stock, next page, unknown sort, redirect disclosure), pooled variant reviews (statistics from the URL's own `Id`, sibling reviews marked), store services, gateway error paths (the refusal hold that fails reads at once and doubles or releases on its probe, an in-flight burst joining one hold, a refusal wafer raises (`ChallengeDetected`/`RateLimited`, with or without its response) holding the gateway the same way, the page being read as every gateway call's Referer (a followed redirect's target page; www origin, no fragment, root when unprintable), a gateway session built without wafer's solver cookie cache, a gateway error that is not a refusal, zero-padded store ids, keyword redirect followed with the caller's paging), shopper text that cannot become Markdown structure or an unsafe link, Canadian not-found skeleton, price lines (French `chaque`, real units, "no online price"), an unanswered price service said, SEO review title vs author, listing pages from the report, on-site redirect targets, and the page-before-service request sequence (Referer, challenge → reload → retry once, unanswered service is None not empty, off-site redirect refused, a search whose redirect target cannot be read shows the search results). Untested, with no capture: a hidden or "Starting at" price, the sponsored label, an Akamai edge refusal by name, a relocated store, an unknown US item or category, a Canadian sale's was-price, and a status-OU product
- `test_shop_bestbuy_ca.py` / `test_shop_staples_ca.py` — The shops in `src/fetchaller/shops/`, on recorded answers in `tests/fixtures/shops/`: the request sent for a search, category and page, rows with price, was-price, seller and stock, stock unknown apart from none, filters and parameters that are not applied named, a Best Buy search sent to a category keeping its sort, the products Best Buy pins above a price sort marked, an unknown category and a page past the end as errors. Untested, with no capture: a Staples search sent to a collection, Staples' sponsored and multi-variant rows
- `test_wellfound.py` — wellfound.com: URL detection (job/company/search, jobs-feed-vs-job), Apollo helpers (deref/entities/connection with arg-qualified keys), format helpers (money/size/date/url-clean, salary with float bounds), search title, job/company/search rendering (Open Jobs total from resolved connection), JobPosting JSON-LD extraction, soft-404 "Page not found" detection and a real 404 reported as not found, wafer errors named
- `test_jobfilter.py` — Shared job matching (`src/fetchaller/jobfilter.py`): tokenisation, title matching (prefix forms so "designer" matches "Design", exact match required below 4 chars so "ux" cannot match loosely), location matching across board-specific formats (`Canada, Toronto` / `Canada - Toronto` / `Toronto, Ontario, CAN`), query broadening (the "product designer" → "product design" case that recovers postings a literal match drops), country alpha-3 resolution, country-token stripping, and `bounded` (in `content/_bounded.py`, re-exported here), the word-boundary cut with a "(cut: N more characters)" marker every board renderer uses for an over-long field or body
- `test_eightfold.py` — Eightfold: URL detection (`*.eightfold.ai` + vanity hosts, `/careers/job/{id}` and `?pid=`, lookalike-host and non-HTTP rejection), employer alias resolution, classic→PCS-X field normalisation (incl. `Vancouver,Canada` spacing repair), the board's own count, render (links, reported title-filter drop counts, a position's description, the public URL preferred, markdown escaping), work type (a remote location overrides a contradicting on-site, an absent field stays absent)
- `test_workday_filters.py` — Workday facet discovery and location resolution against the real facets of four tenants. Pins that nothing is keyed by facet *name*: `locationCountry` (Adobe), `locationHierarchy1` (NVIDIA), a `CF_-_REC_-_LRV_-_…` custom field (Salesforce), and no country facet at all (ServiceTitan) must all resolve "Canada"; a country prefers the single country value over many city values; a tenant without a country facet ORs every matching city
- `test_amazon_jobs.py` — amazon.jobs: URL detection (postings/search, and that the retail `amazon.ca`/`amazon.com` storefront is never captured), category slugification, pay-band extraction (Canadian band, cents dropped only when both ends have none so hourly bands survive, multi-location dedupe, absent band is empty not an error), render (pay bands past the line are counted)
- `test_apple_jobs.py` — Apple: URL detection (details/search, locale extraction), `{slug}-{CODE}` location construction, locale fallback, hydration parsing (the page carries the same postings as the API, escaped quotes inside content, missing marker and malformed payload return None), render, the search API's request contract
- `test_meta_careers.py` — Meta: URL detection (job/index, apex host), `search_input` completeness (Meta needs its full key set), balanced-JSON extraction from `data-sjs` blobs (braces and escaped quotes inside strings), JobPosting JSON-LD and its locations, pay range; rate-limit handling (a healthy or malformed payload is not a rate limit, and Meta's 404 for an unknown `doc_id` rediscovers rather than backing off). Untested, with no capture: a throttled `HTTP 200` backing off
- `test_uber_jobs.py` — Uber: URL detection (global/regional careers paths, `jobs.uber.com`, rejection of consumer uber.com pages and sibling paths), delegation to Uber's Oracle Recruiting tenant with the search and get signatures preserved
- `test_job_board_routing.py` — `fetch()` routing for all six big-tech boards, with negative cases: retail Amazon, consumer Uber, unrelated career pages, Workday's own existing route, and incomplete paths must all fall through untouched; a selected posting wins over the board on the same host
- `test_discovery_payload.py` — SPA discovery payload handling: anti-hijacking guards, NDJSON, length-prefixed chunk streams, JSON nested inside a string; why Amazon's one-key facet dicts are not a record set while Workday's 334 video-player labels are; head-window value sampling
- `test_discovery_ranking.py` — Netflix's opposed case reproduced (branding outscores the listing, the query hint picks the listing; Workday's, where a lookup table outnumbers the postings, was not captured and is untested); hint extraction rejecting analytics blobs; `expect`; refusal to answer; the navigation document penalized but not excluded; a URL echo is not subject matter; a server-rendered listing recognised
- `test_discovery_oracle.py` — The five match rules with their tuned thresholds, including the two added after the minimizer silently broke a plan: the upper record bound (a dropped filter returns *more* records) and the 50% content overlap (Apple returns the same 20 rows with or without a query)
- `test_discovery_minimize.py` — ddmin: single and multiple required fields, minimizing to nothing (Workday's empty body), returning a failing full set whole rather than shipping a shrunken broken request, probe budget, memoized hits not charged
- `test_discovery_plan.py` — Replay traps: transport-owned headers stripped so HTTP/2 sees no duplicate, repeated `facets[]` surviving both directions, percent-encoded `{{mint:}}` markers decoded before substitution *and* before the unresolved check, JSON bodies not carrying a captured content-type, positional array bodies treated as raw, exact JSON round-trip
- `test_discovery_provenance.py` — Anchored mint patterns: refusing under 8 characters of context, refusing a pattern that cannot recover its own value, header sources preferred over body, later exchanges never a source, one step shared by every use of a value
- `test_discovery_observe.py` — Launch hardening (the capture browser must never report `Headless` in its UA, its `userAgentData` brands or a worker's UA; gated live canary via `FETCHALLER_RUN_BROWSER_CANARY=1`); challenged exchanges (a healthy board reports nothing blocked, an ordinary 403 is not a challenge); the nudge gate's three conditions, each forced by a real board: exact host (Apple's `www.apple.com` payload), 2xx with a body (Google's `204` beacons), load phase only; resource-type filtering; `page_status` so a throttled page reads as throttled rather than as an API-less board; the origin root visited once before a deep link; a persistent profile and a redirect hop never taken for the page's outcome
- `test_discovery_store.py` — Plan cache: slug/hash paths that cannot collide, atomic writes, corrupt plans discarded not raised, decay detection (Meta's healthy 588 records vs 1 from a rotated `doc_id`), cached-plan reuse without re-running discovery
- Grocery and food makers (`src/fetchaller/food/`, see `docs/food-sources.md`), all offline on recorded answers in `tests/fixtures/food/`. `tests/food_fakes.py` holds the shared fakes: a recorded answer, a wafer session that replays answers in order, and a runner that puts that session on a site module's transport and calls its handler; `conftest.py` loads every site module first so their limiters are zeroed too.
  - Shared plumbing: `test_food_page.py` (dispatcher and its `fetch` wiring: only the URL host's handlers are asked, unique names, a module that fails to import or a `matches()` that raises leaves `fetch` on the HTML path, and a handler that raises answers an error naming the site and is logged with its traceback), `test_food_base.py` (Referer sent as a browser sends it, closing a Transport, store-local dates, and every site's Transport paths once: a 429 hold, a challenge asked again through the solver or refused with none, a 429 that is a challenge solved rather than held, another status returned, a redirect to another host, `challenge_statuses` and `challenge_check`, and a challenge only the site names never called a failed browser solve), `test_food_shutdown.py` (`food.close_all()` closes every session, called by server cleanup), `test_food_listing.py` (product and listing rendering, names without invisible characters), `test_food_models.py` (one name per nutrient, a French-only label's own words, label completeness), `test_food_upc.py` (GS1 check digits, UPC-A canonicalisation, PLUs and the store's own item codes), `test_food_words.py` (whole-word query marking, with or without accents).
  - Readers (UPC lookup): `test_food_algolia.py`, `test_food_loblaw.py`, `test_food_mercatus.py`, `test_food_kroger.py`, `test_food_ahold.py`, `test_food_kellogg.py`.
  - One per site module: `test_food_site_<site>.py` (URL matching, product, category and search pages, and the error paths in that site's section of `docs/food-sources.md`); ShopRite has its own, `test_food_site_shoprite.py`, beside `test_food_site_mercatus.py`. Untested in `test_food_site_londondrugs.py`, with no capture: any redirect but a product's to its maintenance page (a product or category redirected to another code, a search redirected elsewhere, a robots.txt or script-chunk redirect to maintenance, a redirect answering the POST paging action).
- `test_json_offset.py` — Reading a cut JSON answer in parts: the parts put together equal the document, pointers with escaped keys, a record larger than the budget, a value that never fits, a vanished pointer, a key too long to point at, numbers as the site wrote them, a changed document flagged, the kept documents' lifetime and size limits and another caller's read beside them, and `offset` on an answer that is not JSON
- `test_js_render.py` — The client-rendering detector: an empty mount point, loading container or Framer page flagged; placeholders hidden by attribute or inline style ignored; a real amazon.ca product page, whose spinners are hidden by class or parked in popovers, carries no false warning, while a visible placeholder beside a hidden dialog still counts (the other hiding and overlay rules have no test of their own); shell vs partial verdicts, the scan gate, metadata salvaged from a real shell, connection-failure messages; three real pages that answered 200 without their main content reported, and four complete pages that resemble them not
- `test_sitemap.py` — Gzip sitemaps and indexes through `fetch` (a gzip file labelled `text/plain`, the decompression-bomb guard, truncated or invalid gzip bounded, `raw=true` gives the inflated text, `.tar.gz` not inflated), `#page=N`/`#start=N` paging with the fragment kept out of the request and cache, rows fitted to `maxTokens` with "Next page" at the first row not shown, extension children not rows, other XML unchanged, entities never expanded
- `test_xlsx.py` — Excel workbooks through `fetch`, on real files in `tests/fixtures/xlsx/`: dates, sheet order, row numbers, the number-format, unit, formula and text rules cell by cell, text cells under a wrong `Content-Type`, a CSV file under an Excel type given as text, hidden rows and what is not given named, the longer default timeout, a long workbook read to the end through `next_offset`, `.xls` and password-protected files named, another zip left unsupported, and hand-built attacks (zip bomb, DOCTYPE, far columns)
- `test_ratelimit.py` — Per-domain rate limiter (DomainRateLimiter) unit tests on `virtual_clock`, spacing asserted exactly, including `fail_on_backoff` raising `BackoffActive` at once, for a queued caller too when another caller's 429 starts a hold
- Other `test_*.py` — Unit tests for specific modules (cache, config, oauth, etc.)

## Vacuum Wars live verification

`scripts/verify_vacuumwars.py` is a standalone live gate, deliberately **not**
wired into CI: it asserts against a site whose catalogue grows every week, so a
failure there should stop a release rather than redden an unrelated build. Run
it before shipping a change to `vacuumwars.py`:

```bash
uv run python scripts/verify_vacuumwars.py
```

Twelve gate groups cover the whole module against the live site:

- the dataset parses whole, and the compare page renders it instead of the
  empty state;
- `/page/2/` is a hard 404 rather than a second copy of the payload, and the
  `-vs-` and `/embed/` routes 404 with no dataset in them;
- a structured read of the tool is routed to `compare.vacuumwars.com`, says so
  with a `[Fetched via: ...]` line, keeps the same heading whichever host
  answered, and carries the lean host's listing count;
- the lean host carries everything the Cloudflare-cached WordPress page does,
  with scores agreeing on every shared slug. **Containment, not equality** —
  the lean host is uncached and runs ahead, so an equality assertion passes or
  fails on timing rather than on correctness;
- no merged row hides a spec its members disagree on;
- no two rows share a name the site did not itself duplicate, and a
  configuration parenthetical such as `(No self-empty station)` survives onto
  the row;
- the rank column is used only for rows that have an overall score, and the
  unranked tail is declared;
- `/compare/` itself is left alone as the article it is, and `robotvacs.com`
  lands on the dataset;
- leaderboard cards appear once on the Top 20 page and on a review, and a
  non-robot article keeps every product it cards up, with its score and without
  the per-card chrome.

It also prints the catalogue's current size and a dated **HOST LAG** line every
run. That line is deliberately not a gate: how far the cached WordPress page
runs behind the tool's own host is the site's cache, not a defect here, and it
must never block a release. Keep the lines, though — a single reading cannot
establish the lag's size (the one observed so far was three records and closed
within hours), and they accumulate into the answer. Neither figure may be
copied into the docs as a constant, only as a dated measurement.

## Test URLs for Benchmarking

- Reddit listing/thread: `https://www.reddit.com/r/homelab/`,
  `https://www.reddit.com/r/Python/comments/1v6gbps/`
- Reddit search/feed/wiki: `https://www.reddit.com/r/Python/search/?q=asyncio&sort=new`,
  `https://www.reddit.com/r/Python/new/`, `https://www.reddit.com/r/Python/wiki/index/`,
  `https://www.reddit.com/r/personalfinance/wiki/revisions/index/`
- Reddit cold/warm transport: point `WAFER_CACHE_DIR` at a new temporary
  directory, make one bounded request, recreate the shared Reddit session with
  the same directory, and repeat. Assert no requested/generated URL contains
  `old.reddit.com`; never print cookie values.
- ui.com — each of these exercises a distinct shape, and every one of them has
  already hidden a bug:
  - store product: `https://ca.store.ui.com/ca/en/category/wifi-wall/products/u7-pro-wall`
  - **collection**-routed product (door access / cameras): `https://ca.store.ui.com/ca/en/category/all-door-access/products/ua-g3-pro`
  - zero-decimal currency: `https://jp.store.ui.com/jp/en/category/wifi-wall/products/u7-pro-wall` (whole yen, never divided by 100: ¥36,391 on 2026-11-03, ¥37,167 with the memory surcharge on 2026-12-02)
  - multi-variant price: `https://ca.store.ui.com/ca/en/category/switching-utility/products/usw-flex-mini` (must say "from")
  - unknown category soft 404: `https://ca.store.ui.com/ca/en/category/all-cameras` (200 + home page)
  - techspecs product/listing: `https://techspecs.ui.com/unifi/wifi/u7-pro-wall`, `https://techspecs.ui.com/unifi/wifi`
  - guides, all three generations: `https://ui.com/qig/u7-pro-wall` (modern),
    `https://ui.com/qig/u6-pro` (legacy multi-page, heavy gradients),
    `https://ui.com/qig/udm-pro` (legacy single-page), and
    `https://dl.ui.com/qig/definitely-not-real/` (must report "no guide", not an empty one)
- Costco — each must list priced products and name the default warehouse:
  - a keyword the site redirects (must follow and say so): `https://www.costco.ca/s?keyword=tv`
  - category, sorted and paged: `https://www.costco.ca/televisions.html?currentPage=2&sortBy=item_location_pricing_salePrice+asc`
  - brand refinement: `https://www.costco.ca/televisions.html?refine=||Brand_attr-Samsung`
  - plain keyword on both sites: `https://www.costco.ca/s?keyword=laptop`, `https://www.costco.com/s?keyword=laptop`
  - unknown category (must say so, not render an empty shelf): `https://www.costco.ca/definitely-not-a-category.html`
- The Home Depot — no browser should be involved in any of these:
  - US product (specs, pickup at #121, ship-to-home dates): `https://www.homedepot.com/p/DEWALT-20V-MAX-Cordless-1-2-in-Drill-Driver-2-20V-1-3Ah-Batteries-Charger-and-Bag-DCD771C2/204279858`
  - US search with sale rows: `https://www.homedepot.com/s/drill`
  - US keyword the site redirects (must follow and say so): `https://www.homedepot.com/s/dewalt`
  - US category, paged and sorted: `https://www.homedepot.com/b/Tools-Power-Tools-Drills-Hammer-Drills/N-5yc1vZc8wt?Nao=24&sortby=price&sortorder=asc`
  - US price range (must not appear in the category trail): `https://www.homedepot.com/b/Tools-Power-Tools-Drills/N-5yc1vZc27f?lowerbound=50&upperbound=150`
  - US reviews page 2 (statistics must be the product's own and identical on every page: 4.7 from 17,411 on 2026-11-03, 4.6 from 11,466 on 2026-12-02, the same on pages 1-3; sibling reviews marked): `https://www.homedepot.com/p/reviews/DEWALT-20V-MAX-Cordless-1-2-in-Drill-Driver-2-20V-1-3Ah-Batteries-Charger-and-Bag-DCD771C2/204279858/2`
  - US store, and a relocated one: `https://www.homedepot.com/l/Cumberland/GA/Atlanta/30339/121`, `https://www.homedepot.com/l/Manhattan-59th-Street/NY/New-York/10022/6177`
  - US unknown item / category must be errors: `https://www.homedepot.com/p/999999999`, `https://www.homedepot.com/b/Nope/N-5yc1vZzzzzzz`
  - CA product with specs, options and reviews: `https://www.homedepot.ca/product/milwaukee-tool-m12-12v-lithium-ion-brushless-cordless-3-8-in-drill-driver-w-2-2-0-ah-batteries/1001918582`
  - CA sale (must show the was-price; sales end, so re-pick one from a listing showing "was $" when it stops): `https://www.homedepot.ca/product/dewalt-20v-max-lithium-ion-cordless-brushless-drywall-screwgun-kit-with-2-2ah-batteries-charger-and-bag/1001776958` (2026-10-08: $278, was $389)
  - CA status-OU item (must say "no online price"): `https://www.homedepot.ca/product/milwaukee-tool-1-2-inch-d-handle-drill/1000730797`
  - CA category with refinement, page and sort: `https://www.homedepot.ca/en/home/categories/tools/power-tools/drills/drill-drivers.html/f/milwaukee-tool/boj-9wh?page=2&sort=price-asc`
  - CA search redirected to a category, plain search, French search: `https://www.homedepot.ca/search?q=drill`, `https://www.homedepot.ca/search?q=hammer%20drill%20bit&page=2`, `https://www.homedepot.ca/rechercher?q=perceuse`
  - CA unknown product must be an error: `https://www.homedepot.ca/product/nope/1001398390`
- FCC — fcc.report now 301s to fccid.io behind a Cloudflare challenge and a "Continue" cookie gate (wafer >= 0.6.2 solves both); must render the filing's device details, frequencies and exhibits, never the "Security check" page: `https://fcc.report/FCC-ID/2AC7Z-ESPWROOM32`
- Facebook Marketplace — each has already hidden a bug:
  - search (must list real listings; an empty result with a cursor counting matches is the degraded answer): `https://www.facebook.com/marketplace/toronto/search?query=desk`
  - slug + price filter (must be Vancouver **BC**, every price between $100 and $800): `https://www.facebook.com/marketplace/vancouver/search?query=kayak&minPrice=100&maxPrice=800`
  - city browse page, no search term (must render the feed's first screen, not "No listings found"): `https://www.facebook.com/marketplace/toronto/`
  - listing detail: any `https://www.facebook.com/marketplace/item/{id}/` from the above
- ChatGPT share links — no browser, each in under a second:
  - conversation with code runs and their output: `https://chatgpt.com/share/673d7b92-0b4c-8006-a442-c5e6c2713d9c`
  - spoken conversation (56 messages, both sides), and one with product cards: `https://chatgpt.com/share/6a4eaea4-8fb4-83eb-afac-802bca51d1a9`, `https://chatgpt.com/share/681b7a31-0dbc-8004-9772-424318075d2a`
  - answer with sources and a picture (must not end in "If you want, I can"): `https://chatgpt.com/s/t_6ae62084ab4081918e5fa21a4ec916a2`
  - research report, picture: `https://chatgpt.com/s/dr_68b5cbc6410c8191b858927cf40cd81f`, `https://chatgpt.com/s/m_69e7ffafbb048191b96f2c93758e3e40`
  - chat from Codex with changed files, scheduled task: `https://chatgpt.com/s/cx_6aeab8561cfc8191b26133e89f99ac11`, `https://chatgpt.com/s/task_c2c1b07c8e8c8191bf702a389780d346`
  - canvas (401 without the device header): `https://chatgpt.com/canvas/shared/6895f722f2708191ac4a6d16454312fe`
  - no such conversation (must be an error, not an empty page): `https://chatgpt.com/share/00000000-0000-4000-8000-000000000000`
- Claude links — no browser, each in under two seconds:
  - published page, React component from its first address: `https://claude.ai/public/artifacts/ce3c9eed-7d4a-473b-a994-c9ccc9fbaffa`, `https://claude.site/artifacts/0ed05ca6-0192-4750-88ea-2ab2e55ac572`
  - newer artifact with data files (also with `raw=true`: must start with `<!DOCTYPE html>` and hold no `frame-runtime`): `https://claude.ai/artifact/9e5hp17Dxu6Any8GVEXsWB`
  - conversation with sources, one with an artifact: `https://claude.ai/share/f8e5a434-1146-4f9e-aaab-e59531fae476`, `https://claude.ai/share/0d82324d-d575-40d9-ba85-732ab234197a`
  - document with two tabs, slides, design (made for these tests): `https://claude.ai/artifact/R24nX6gmX92EEyQLV5Uw5F`, `https://claude.ai/artifact/FRytZTsEyoLc7GWM9szpro`, `https://claude.ai/artifact/7bjrLb48Ck6YCp83uQ1rgP`
  - whiteboard and sheet open to anyone with the link (must be errors that name the login): `https://claude.ai/artifact/1SQqyZMjymqp2wXcJWbzNs`, `https://claude.ai/artifact/DsrsHsWhJL4HpTYKJoqHMQ`
  - no such artifact (must be an error, not an empty page): `https://claude.ai/code/artifact/00000000-0000-4000-8000-000000000000`
- Teamtailor — each exercises a distinct shape (counts drift; assert structure):
  - subdomain board, every posting with a salary band: `https://wagepoint.teamtailor.com/jobs`
  - custom-domain board past the HTML's 20 (must list every posting): `https://careers.oatly.com/jobs`
  - bands with an empty currency and a single value: `https://careers.deepki.com/jobs`
  - custom domain only, no bands: `https://careers.steel-eye.com/jobs`
  - over 100 postings (3 JSON pages + one RSS read with `per_page`): `https://uniflex.teamtailor.com/jobs`
  - filtered, paged at 20 with no `next_url` (must reach 70-ish, not 20): `https://sats.teamtailor.com/jobs?department=Gym`
  - empty per-language listing (must say why): `https://wagepoint.teamtailor.com/fr-CA/jobs`
  - posting, `onsite` (badge only, absent from the facts list): `https://careers.oatly.com/jobs/8427035-laboratory-technician-at-oatly`
  - posting, `none` on a "Remote" location (must say not set): `https://careers.oatly.com/jobs/8399088-national-account-manager-albertsons`
- vacuumwars.com — each shape has already hidden a bug:
  - comparison tool (the dataset; must list hundreds of models, never
    "No products found."): `https://vacuumwars.com/compare/robot-vacuums/`
  - the tool's public name, 301s onto the compare path (must still render the
    dataset, and must still be throttled): `https://robotvacs.com/`
  - an ordinary article that merely lives under `/compare/` (must render as
    itself, with no "could not be read" warning): `https://vacuumwars.com/compare/`
  - no page 2 exists; hard 404 with a 306 KB error body:
    `https://vacuumwars.com/compare/robot-vacuums/page/2/`
  - no comparison tool for this category, hard 404:
    `https://vacuumwars.com/compare/cordless-vacuums/`
  - leaderboard cards (each product must appear once, not three to four times):
    `https://vacuumwars.com/vacuum-wars-best-robot-vacuums/`
  - single review, same card widget: `https://vacuumwars.com/dreame-d30-ultra-review/`
  - non-robot article, no dataset, prose plus the same `.vwx-` cards. Went
    from score tables to cards between 2026-08-04 and 2026-09-06, though a
    stale cache still served the table layout on 2026-09-11, so assert the
    cards survive, never a header string:
    `https://vacuumwars.com/vacuum-wars-best-cordless-vacuums/`
  - head-to-head URL: 404 serving the real compare template, no dataset in the
    body, must stay an `HTTP 404` to the caller —
    `https://vacuumwars.com/compare/robot-vacuums/dreame_x60_max_ultra_complete-vs-eufy_omni_s2/`
  - the tool's own front end, same dataset, array ~2 KB in instead of ~285 KB
    in (the cheaper source): `https://compare.vacuumwars.com/`
  - its embed route, same 404-with-the-real-app, also empty:
    `https://compare.vacuumwars.com/embed/?product1=dreame_x60_max_ultra_complete&product2=eufy_omni_s2`
- Scrapers often blocked: `https://news.ycombinator.com/`, `https://www.nytimes.com/`
- Simple: `https://example.com/`, `https://httpbin.org/html`
- Cloudflare protected: `https://apollomapping.com`, `https://www.miata.net/`, `https://beyond.ca/`
- Cloudflare + geo-redirect: `https://www.glassdoor.com/`

## Brave search with local wafer

Fetchaller 3.9.8 pins published wafer 0.8.6; its lockfile pins the PyPI
artifact. Test the released package with normal environment synchronization:

```bash
uv sync --extra dev
uv run python scripts/verify_brave_search.py --include-all --rounds 10 --require-recovery
```

For future wafer development, override it with local source without changing
the published dependency or lockfile:

```bash
uv run --with-editable ../wafer python scripts/verify_brave_search.py --wafer-path ../wafer --include-all
```

The main-guarded probe launches the real local stdio MCP server, verifies the
wafer import path from its process identity, checks Brave pages 1 and 2 and
optional all-provider results, and prints overlap and browser/egress audits. It
stops on the first provider error. There is no synthetic challenge or traffic
burst. A successful browser response with `challenge_absent=False`, followed by
real attributed MCP results, is evidence of recovery. This can use fresh PoW or
retained spare tokens; that flag alone does not distinguish them. Challenge-free
runs leave recovery unverified. Cookie acceptance on later HTTP requests and
after restart requires separate live evidence and must not be inferred from a
clean run. Brave consumes token cookies rather than granting unlimited reuse.

For local server use:

```bash
uv run --with-editable ../wafer python -m fetchaller.main
```

Alternatively install the local checkout into the existing environment with
`uv pip install --python .venv/bin/python -e '../wafer[browser]'`, then run tests
and the server using `uv run --no-sync ...`. An ordinary syncing `uv run` would
restore the published wafer version from the lockfile. The 0.7.9 dependency
floor and lock update are complete; no editable override is needed in normal use.

Brave keeps its provider gate through the entire HTTP/solve exchange. The shared
server solver allows 120s, the total wafer request 150s, and the provider 180s
including queueing, pacing and parsing. The smoke caller allows 360s to cover
the full Google/DDG/Brave fallback chain. The solver is the same audited,
SSRF-guarded instance used by other tools; Google and DDG stay browser-free.

To continue paced queries until a live recovery is observed or a failure is
encountered, use `--rounds 10 --require-recovery`. Each round uses a distinct
query/page pair; no result-cache hit is counted as another HTTP probe. The probe
returns 1 on provider failure, 2 if the batch finishes without observed recovery,
and 0 only on success (requiring recovery when that flag is set). It stops after
the first recovered challenge, completing the round's pages and merged check
when `--include-all` is set, or immediately on an unresolved block. Keep the
provider pacing intact; never manufacture a challenge response or retry through
a cooldown.

Local wafer commit `d01c811` passed independent release validation. Both native
headed and headless runs verified fresh accepted PoW, real search content,
browser-free HTTP token consumption, two correctly classified spare-token
recoveries without new PoW, and browser-free cache restart. A separate process
also loaded an unspent token and returned real content without a browser.
The pacing probe completed awaited fetch/reload operations with send gaps of
6.473 / 6.437 / 6.274 seconds.

Guarded MCP runs on macOS and in the Linux amd64 runtime each returned Brave
20 + 20 with zero overlap, Google 10 / DDG 10 / Brave 20 for `all`, and two
correctly classified recoveries with no denied egress. Fresh MCP solves took
31.50s / 34.02s respectively. Fetchaller's full suite passed with 4,603 tests
and 5 skips; wafer's passed with 2,856 tests and 25 skips (75 Brave cases).
The earlier classification race is resolved. Approval is recorded with the
wafer issue that tracked it; evidence and historical failures are in
`docs/brave-search-investigation.md`. The published 0.7.9 package is now required
and locked; all 49 installed Python/JavaScript files match the approved source.
To run wafer's native probe from its checkout:

```bash
cd ../wafer
uv run --no-sync python tests/live_brave.py --headless --rounds 10 --require-recovery
```
