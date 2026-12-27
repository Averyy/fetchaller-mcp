# fetchaller-mcp

Fetch websites in Claude Code without per-domain permission prompts. Includes
web search, complete logged-out New Reddit support, challenge detection, and
automatic solving for the supported challenge types below.

## Why fetchaller?

Claude Code's built-in `WebFetch` asks permission for every new domain and blocks Reddit entirely. fetchaller fixes both:

- **`fetch`**: Read any URL — solves supported passive challenges and reports unresolved blocks as errors
- **`search`**: Google by default, with automatic fallback; choose `google`, `ddg`, `brave`, or `all`. Every result names its source.
- **`browse_reddit`**: Browse subreddit listings (hot/new/top/rising)
- **`search_reddit`**: Search Reddit posts globally or within a subreddit
- **`search_marketplace`**: Search Kijiji, Craigslist, and Facebook Marketplace simultaneously with human-readable params (city name, category, price range)
- **`search_realtor`**: Search Canadian homes on realtor.ca for sale or rent with full filters (location, price, beds, baths, property/building type, ownership)
- **`search_linkedin_jobs`** / **`get_linkedin_job`**: Search LinkedIn's public logged-out job board (keywords, location, date posted, remote/hybrid/on-site, experience, job type, salary) and read full postings — no account needed
- **`search_gojobs`** / **`get_gojobs_job`**: Search Ontario Public Service jobs and read full posting and competition status details
- **`search_indeed`** / **`get_indeed_job`**: Search Indeed Canada and read full public posting data, including salary bands and whether a posting has expired
- **`search_jobbank`**: Search Canada's federal Job Bank by title, city, and radius with local result rechecking
- **`search_gcjobs`** / **`get_gcjobs_job`**: Search GC Jobs, the federal public service board, and read full postings with the "Who can apply" eligibility line first
- **`search_eightfold_jobs`** / **`search_workday_jobs`** / **`search_oracle_jobs`**: Search any employer's board on Eightfold, Workday or Oracle Recruiting Cloud by title and location
- **`search_amazon_jobs`** / **`search_google_jobs`** / **`search_apple_jobs`** / **`search_meta_jobs`** / **`search_uber_jobs`**: Search those companies' own career sites by title and location
- **`get_unifi_manual`**: Download a Ubiquiti UniFi installation guide as a PDF or per-page PNGs. Ubiquiti publishes no PDF and draws these guides as vector artwork, so they carry no readable text — this rebuilds the pages into a real document
- **`get_aliexpress_product`**: AliExpress product details (price, specs, ratings, reviews)
- **`search_aliexpress`**: Search AliExpress products with price filters and sorting
- **`get_alibaba_product`**: Alibaba.com B2B product details (tiered pricing, MOQ, lead times, supplier info)
- **`search_alibaba`**: Search Alibaba.com B2B products

## Quick Start

### Local Installation (stdio mode)

```bash
# Clone and install
git clone https://github.com/Averyy/fetchaller-mcp.git
cd fetchaller-mcp
uv sync

# Point this at branded Google Chrome. The pinned Linux reference build in
# Dockerfile gives the closest browser/transport identity match.
export BROWSER_EXECUTABLE_PATH=/path/to/Chrome-for-Testing

# Add to Claude Code
claude mcp add fetchaller -- uv --directory "$(pwd)" run fetchaller-mcp
```

Add permissions to `~/.claude/settings.json`:

```json
{
  "permissions": {
    "allow": [
      "mcp__fetchaller__fetch",
      "mcp__fetchaller__search",
      "mcp__fetchaller__browse_reddit",
      "mcp__fetchaller__search_reddit",
      "mcp__fetchaller__search_marketplace",
      "mcp__fetchaller__search_realtor",
      "mcp__fetchaller__search_linkedin_jobs",
      "mcp__fetchaller__get_linkedin_job",
      "mcp__fetchaller__search_gojobs",
      "mcp__fetchaller__get_gojobs_job",
      "mcp__fetchaller__search_indeed",
      "mcp__fetchaller__get_indeed_job",
      "mcp__fetchaller__search_jobbank",
      "mcp__fetchaller__search_gcjobs",
      "mcp__fetchaller__get_gcjobs_job",
      "mcp__fetchaller__search_eightfold_jobs",
      "mcp__fetchaller__search_workday_jobs",
      "mcp__fetchaller__search_oracle_jobs",
      "mcp__fetchaller__search_amazon_jobs",
      "mcp__fetchaller__search_google_jobs",
      "mcp__fetchaller__search_apple_jobs",
      "mcp__fetchaller__search_meta_jobs",
      "mcp__fetchaller__search_uber_jobs",
      "mcp__fetchaller__get_unifi_manual",
      "mcp__fetchaller__get_aliexpress_product",
      "mcp__fetchaller__search_aliexpress",
      "mcp__fetchaller__get_alibaba_product",
      "mcp__fetchaller__search_alibaba"
    ]
  }
}
```

Restart Claude Code.

### Docker (stdio mode)

The same image runs locally over stdio. It is listed in the
[MCP registry](https://registry.modelcontextprotocol.io) as
`io.github.Averyy/fetchaller-mcp`.

```bash
claude mcp add fetchaller -- docker run --rm -i --platform linux/amd64 \
  -v fetchaller-data:/app/data ghcr.io/averyy/fetchaller-mcp:latest \
  python -m fetchaller.main
```

## Recommended CLAUDE.md Addition

Add this to your project's `CLAUDE.md` (or global `~/.claude/CLAUDE.md`) to instruct Claude to prefer fetchaller:

```markdown
## Web Fetching & Search

**ALWAYS use fetchaller tools instead of WebFetch and WebSearch.** fetchaller has no domain restrictions and produces cleaner output.

- `mcp__fetchaller__fetch(url, maxTokens?, timeout?, redditComments?, redditSort?, offset?)` — Fetch any URL → clean markdown
- `mcp__fetchaller__search(query, provider, page?)` — Web search; required provider: `google` (preferred), `ddg`, `brave`, or `all`
- `mcp__fetchaller__browse_reddit(subreddit, sort?, time?, limit?)` — Browse subreddit listings
- `mcp__fetchaller__search_reddit(query, subreddit?, sort?, time?, limit?)` — Search Reddit posts
- `mcp__fetchaller__search_marketplace(query, location, platforms?, category?, sort?, condition?, min_price?, max_price?)` — Search Kijiji + Craigslist + Facebook Marketplace
- `mcp__fetchaller__search_realtor(location, transaction?, property_type?, building_type?, min_price?, max_price?, min_beds?, min_baths?, ownership?, sort?, page?)` — Search realtor.ca homes
- `mcp__fetchaller__search_linkedin_jobs(keywords, location?, geo_id?, strict_location?, date_posted?, workplace?, experience?, job_type?, min_salary?, easy_apply?, under_10_applicants?, sort?, start?, limit?)` — Search LinkedIn public jobs; `strict_location` defaults to `true` and re-checks each posting's own location
- `mcp__fetchaller__get_linkedin_job(job_id)` — Full public detail for one LinkedIn posting
- `mcp__fetchaller__search_gojobs(title?, location?, job_category?, career_level?, min_salary?, strict_title?, limit?)` — Search Ontario Public Service jobs
- `mcp__fetchaller__get_gojobs_job(job_id)` — Full OPS posting and competition status
- `mcp__fetchaller__search_indeed(title?, location?, radius_km?, strict_title?, strict_location?, limit?)` — Search Indeed Canada
- `mcp__fetchaller__get_indeed_job(job_key)` — Full Indeed posting, salary band, and expired status
- `mcp__fetchaller__search_jobbank(title?, location?, radius_km?, strict_title?, strict_location?, limit?)` — Search Canada's federal Job Bank
- `mcp__fetchaller__search_gcjobs(title?, location?, organization?, min_salary?, language?, exclude_various_locations?, strict_title?, limit?)` — Search GC Jobs, the federal public service board
- `mcp__fetchaller__get_gcjobs_job(job_id)` — Full GC Jobs posting: eligibility, closing date, salary, classification
- `mcp__fetchaller__search_eightfold_jobs(employer, title?, location?, strict_title?, include_remote?, sort?, limit?)` — Search any Eightfold board (Microsoft, Netflix, PayPal, or a board URL)
- `mcp__fetchaller__search_workday_jobs(employer, title?, location?, strict_title?, limit?)` — Search any Workday board (Adobe, NVIDIA, Salesforce, or a board URL)
- `mcp__fetchaller__search_oracle_jobs(employer, title?, location?, strict_title?, strict_location?, limit?)` — Search any Oracle Recruiting Cloud board
- `mcp__fetchaller__search_amazon_jobs(title?, location?, country?, job_category?, strict_title?, strict_location?, sort?, limit?)` — Search amazon.jobs
- `mcp__fetchaller__search_google_jobs(title, location?, strict_title?, strict_location?, remote_only?, sort?, limit?)` — Search Google careers
- `mcp__fetchaller__search_apple_jobs(title, location?, locale?, strict_title?, limit?)` — Search jobs.apple.com
- `mcp__fetchaller__search_meta_jobs(title, location?, remote_only?, strict_title?, limit?)` — Search metacareers.com
- `mcp__fetchaller__search_uber_jobs(title, location?, strict_title?, strict_location?, limit?)` — Search Uber careers
- `mcp__fetchaller__get_unifi_manual(url, format?)` — Rebuild a UniFi installation guide as `pdf`/`png`/`svg`. Writes into the server's `DATA_DIR`, so on a containerised deployment the files land inside the container
- `mcp__fetchaller__get_aliexpress_product(product_id, timeout?)` — AliExpress product details
- `mcp__fetchaller__search_aliexpress(query, page?, sort?, min_price?, max_price?, timeout?)` — Search AliExpress
- `mcp__fetchaller__get_alibaba_product(product_id, timeout?)` — Alibaba.com product details
- `mcp__fetchaller__search_alibaba(query, page?, sort?, min_price?, max_price?, timeout?)` — Search Alibaba.com
```

## Usage

The `mcp__fetchaller__fetch` tool is now available:

```
# Fetch a URL
fetch https://example.com

# Fetch with token limit
fetch https://example.com maxTokens=10000

# Fetch slow site with longer timeout
fetch https://slow-site.com maxTokens=25000 timeout=60
```

### Web Search

```
# Search the web
search "python asyncio tutorial"

# Page 2 of results
search "python asyncio tutorial" page=2
```

### Web Research Pattern

1. Use `search` to find URLs
2. Use `fetch` to read them

## Tool Reference

### `fetch(url, maxTokens?, timeout?, raw?, method?, headers?, body?, redditComments?, redditSort?, offset?)`

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| url | string | required | URL to fetch (http/https) |
| maxTokens | number | 25000 | Max tokens to return |
| timeout | number | 10 (30, 45, 90) | Request timeout in seconds. 30 by default for Reddit, 90 for Mouser, whose first page can take about a minute, and 45 for a page that can need a browser solve or a chain of paced calls on a cold read (eBay, DigiKey, homedepot.com, costco.com, staples.ca and the grocery sites listed in the timeout rule of [`docs/food-sources.md`](docs/food-sources.md)): such a read can take up to about 25 s. A timeout you pass always wins. |
| raw | boolean | false | Return raw HTML instead of markdown |
| method | string | `GET` | `GET` or `POST` |
| headers | object | — | Extra request headers (max 32) |
| body | string | — | Request body, `POST` only (max 1MB) |
| redditComments | string | `fast` | Reddit threads only: `fast` is one read (up to 200 comments) with links to the rest; `more` follows those links |
| redditSort | string | `best` | Reddit threads only: `best`, `top`, `new`, `old`, `controversial` or `qa` |
| offset | string | - | JSON only: the `next_offset` of a cut answer, passed back exactly as given with the same URL, method, headers and body, to read on from there |

#### POST

Many search and listing APIs answer only to POST — Getro (which powers a large
share of VC portfolio job boards), Algolia, GraphQL gateways. Their pages look
static and fetch fine, so a GET-only fetcher reports an empty board on a site
that appears to work.

```json
{
  "url": "https://api.getro.com/api/v2/collections/246/search/jobs",
  "method": "POST",
  "headers": { "Accept": "application/json" },
  "body": "{\"hitsPerPage\":100,\"page\":0}"
}
```

`Content-Type` defaults to `application/json` when the body is valid JSON.
A POST skips site-specific handling and the response cache — every site
interceptor answers a URL pattern by issuing its own request, which would
discard the caller's body, and the cache is keyed by URL alone.

Only `GET` and `POST` are accepted. `PUT`/`PATCH`/`DELETE` have no retrieval
use; connection and body-framing headers (`Host`, `Content-Length`,
`Transfer-Encoding`, …) cannot be set. Credentials (`Authorization`, `Cookie`,
…) are dropped if a redirect crosses to another host, and a 301/302/303
downgrades a POST to a bodyless GET as browsers do.

### Returns

Clean markdown with:
- Page title as H1
- Scripts, styles, nav, footer, iframes removed (careers/jobs links in the site
  chrome are preserved — they are almost never in the body copy)
- HTML converted to markdown
- Redirects noted
- Content truncated at token limit
- A `possibly_js_rendered` warning when the page's content is assembled by
  JavaScript, so an un-hydrated shell is not mistaken for an empty site — with
  whatever the shell still declares (description, canonical URL, company
  profiles from JSON-LD) recovered alongside it, since on such a page that is
  the entire available answer. A page that arrives with its menus but an empty
  main area, or only a loading message there, gets the same warning

### Edge Cases

| Scenario | Behavior |
|----------|----------|
| Invalid URL | Error message |
| Non-200 response | Error + partial body |
| JSON content | Returned as-is; cut to whole values when over maxTokens (see below) |
| XML/RSS feeds | Returned as-is |
| CSV files | Returned as-is |
| Excel `.xlsx`/`.xlsm` | Returned as JSON: sheets in order, rows by their own row number, exact numbers, dates in ISO form, durations, percentages and digit masks (ZIP codes) as text, the column or cells each currency sign or unit applies to, which rows and columns are hidden, and how many notes, pictures, charts and link addresses are not given; long workbooks read on with `offset`. `.xls`, `.xlsb`, `.ods` and password-protected files are refused by name; a CSV file sent under an Excel type is returned as text |
| Plain text | Returned as-is |
| PDF files | Text extracted |
| ChatGPT share link | The whole conversation with its sources (a chat from Codex also gives the files it changed), or the shared answer, research report, picture, canvas or scheduled task. A conversation over `maxTokens` ends with a whole message and gives the address of its next page (`#start=N`). The private address of a conversation (`chatgpt.com/c/...`) gives an error that says to use Share |
| Claude artifact or share link | An artifact as text: the page, document, slides, design or code that was shared, with the names of its other files. Speaker notes, sections and footnotes are kept. Whiteboards, dashboards and sheets open only after signing in to Claude, and the error says so. `raw=true` gives its source, which helps when a script draws most of it. A shared conversation comes whole, with its sources and the artifacts made in it, and is paged like ChatGPT's. A private artifact or address gives an error that says how its owner can share it |
| Timeout | Error after timeout (default 10s, 30s for Reddit, 45s for some shops and for `.xlsx`/`.xlsm` addresses, 90s for Mouser) |
| Huge page | Truncated at maxTokens |

### Large JSON Answers

JSON over `maxTokens` stays valid: whole values are left out, never cut in half,
and a marker says what is missing and where to read on.

```json
"_fetchaller_truncated": {
  "path": "jobs", "included": 7, "total": 878, "bytes_total": 14490619,
  "next_offset": "/jobs/6#602eba0f", "last_partial": true
}
```

Pass `next_offset` back as `offset` with the same URL, method, headers and body
for the next part. `last_partial` means the value it points at is here in part
and comes again whole. The parts come from one kept copy of the answer for as
long as you keep reading (five minutes between parts), so the site is asked
once; a POST, or a read with your own headers, is sent again for each part.
`document_changed` in a later part means the site was asked again and answered
differently: records may be missing or repeated. A higher `maxTokens` (up to
250,000) needs fewer parts.

### `search(query, provider, page?)`

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| query | string | required | Search query (up to 512 characters) |
| provider | string | required; prefer `google` | `google`, `ddg`, `brave`, or `all` |
| page | integer | 1 | Result page: 1-100; DDG alone supports 1-10 |

```javascript
search({query: "Python asyncio documentation", provider: "google"})
search({query: "Python asyncio documentation", provider: "all", page: 2})
```

Google is the default choice, but `provider` must be included in every MCP call. A Google failure automatically falls back to DuckDuckGo, then Brave if needed. The output states why Google failed and which provider answered, and every result carries its source. An honest zero-result response does not trigger fallback. Explicit `ddg` and `brave` calls use only that provider. A Brave result may be Brave's own link with "Brave shows: …" (a display, not a URL); `fetch` the link to open it. `all` queries all three concurrently and deduplicates URLs, keeping Google ranking first. Beyond page 10, DDG is explicitly skipped in `all` and Google fallback.

Google returns ten requested results per page through the Google Docs research-search JSON endpoint, using eligible public document IDs as request context; it searches the web, not those documents. No API key, login, browser or Opera Mini profile is used. All verified IDs are indexed in `src/fetchaller/search/google_documents.json`; each uncached Google request starts with a random healthy ID, avoiding consecutive reuse when alternatives exist. Document-specific failures are logged, cooled down for 15 minutes and skipped within a five-attempt total budget; an HTTP 500 rests an ID for 60 seconds and is retried on another. HTTP 429 respects `Retry-After` and Google-wide backoff without rotating IDs. Requests across the entire Google pool are spaced at least six seconds apart. Pagination prefers server cursors and otherwise encodes the requested offset as a protobuf varint.

Override the verified pool with `FETCHALLER_GOOGLE_DOCUMENT_IDS`, a JSON array of eligible IDs. Do not add IDs without validating the search endpoint. See [the handoff](docs/google-search-fetchaller-handoff.md) and [verified pool](docs/google-search-document-pool.json). This legacy endpoint has no established parity with the ordinary Google SERP for ranking, freshness, SafeSearch, geography or time filters.

DuckDuckGo pages by walking its previous Next form, up to page 10; Brave uses a zero-based page offset and returns about twenty results per page. All three engines are paced at least six seconds apart per provider. DuckDuckGo and Brave add jitter, serialize HTTP requests, and also enable wafer’s six-second limiter; hidden transport retries are disabled. Their shared provider cooldowns cover explicit calls, `all`, and fallback: 60 seconds after HTTP 429 and 300 seconds after HTTP 403 (also DDG’s blocking 202), extended by a longer `Retry-After`. Google retains its escalating global backoff. Complete nonempty successes are cached for five minutes per query, page and provider; fallback and partial failures are retried on the next call. A later page drops results an earlier page of the same query and provider showed in the last five minutes (Google's page 2 often repeats one or two), and says how many. Provider errors always remain visible.

Brave delegates its verification challenge to wafer through the server’s existing guarded browser solver. Recovery uses the published wafer 0.7.9 release, required by fetchaller 3.8.6. The solver allows up to 120 seconds, the complete HTTP call 150 seconds, and the Brave provider 180 seconds including pacing and parsing. A challenge that remains unresolved is reported as a provider failure and starts a cooldown, including a challenge returned with HTTP 200. No challenge solving or cookie manipulation lives in fetchaller. Wafer 0.7.9 includes commit `d01c811`, which fixes the earlier reload stall and fast-recovery classification race. Real challenged MCP searches returned 20 Brave results on macOS and Linux, and native headed/headless checks verified fresh PoW, spare-token reuse and browser-free restart. Brave consumes token cookies after HTTP reads; wafer can use session-local spare tokens for later gates, with fresh work potentially needed after restart. See [the verification record](docs/brave-search-investigation.md). Google and DuckDuckGo remain browser-free. Allow up to 360 seconds in MCP clients for the complete Google → DDG → Brave fallback chain. See [local Brave verification](docs/testing.md#brave-search-with-local-wafer).

## Reddit Tools

Two tools for Reddit research:

### `browse_reddit` - Browse Subreddit Listings

```javascript
browse_reddit({
  subreddit: "LocalLLaMA",   // without r/ prefix
  sort: "hot",               // hot, new, top, rising
  time: "day",               // hour, day, week, month, year, all (for "top" only)
  limit: 10                  // 1-25
})
```

Returns post titles, scores, comment counts, and URLs. Use `fetch` to read full posts.
The timeout is 30 seconds by default. `new` and `rising` arrive a few posts per
read; a short page says so, and a longer `timeout` reads more at once.

### `search_reddit` - Search Posts

```javascript
search_reddit({
  query: "best mass spectrometry software",
  subreddit: "labrats",      // optional - limit to subreddit
  sort: "relevance",         // relevance, hot, top, new, comments
  time: "year",              // hour, day, week, month, year, all
  limit: 10                  // 1-25
})
```

Returns matching posts with metadata. Use `fetch` to read full discussions.
Any sort but `relevance` asks for every word of the query, since Reddit
otherwise matches any of them. A query in Reddit's own search syntax (`AND`,
`OR`, `NOT`, `author:name`) is sent as typed.
A search limited to a subreddit is confirmed by Reddit or reported as an
error. Page with the returned `after` cursor (an opaque string such as `OQ==`).

### Compact New Reddit Fetching

Normal Reddit URLs and emitted links are canonicalized to `www.reddit.com`
and rendered as compact Markdown. Reads are anonymous: logged-out JSON where
Reddit serves it, otherwise the Reddit app's GraphQL (threads, comments,
profiles, search, new/rising) or New Reddit's own pages (wiki). No browser,
account or OAuth scope.

Reddit returns at most 200 comments per read: by default
(`redditComments: "fast"`) a thread is one read with "Load more" links carrying
the comment forest's own cursor, and `redditComments: "more"` follows those
links automatically -- top-level comments first, up to five extra reads, until
`maxTokens` is full or the timeout is near (raise both with it). `redditSort`
sets the comment order: `best` (default, Reddit's own ranking), `top`, `new`,
`old`, `controversial` or `qa`; a thread URL's own `?sort=` works too. Several
posts at once (a `/by_id` list, related-post details) are one batch read. A
link post's other discussions (`/duplicates/<id>`) come from Reddit's search
for the same link.

Reads Reddit refuses to logged-out clients (comment streams, a subreddit's
`randomrising`, `r/a+b` listings, wiki discussions, old wiki revisions) and
retired surfaces (post collections, gilded listings, the gold-only directory)
are reported as Reddit's answer, never shown as empty or rebuilt.

Thread output includes the public vote score and upvote ratio returned by
Reddit, comment count and nested comments, outbound/discussion links, and
structured gallery, video, crosspost, poll, NSFW/spoiler/locked/archived, and
deleted-content state. Comment permalink URLs preserve the selected comment and
its parent context.

`old.reddit.com` input URLs are canonicalized to New Reddit; no normal request
depends on Old Reddit. Explicit `.json` URLs still return raw JSON, except
the ones Reddit refuses to every logged-out client (a thread's `.json`), which
report that refusal. `raw=true`
on a normal Reddit URL returns the canonical New Reddit HTML representation.
Embedded author-written Old Reddit links are rewritten to their equivalent
`www.reddit.com` target.

Explicit JSON always remains parseable. When it exceeds `maxTokens`, fetchaller
retains only whole source scalars in a structural prefix and adds the
`_fetchaller_truncated` marker (a top-level key, or an object at the end of a
top-level array; see [Large JSON Answers](#large-json-answers)). It never slices a string, substitutes a value, or reports
invalid JSON as success; a budget too small for both useful content and the
marker returns an explicit error.

fetchaller reads Reddit **anonymously only** and holds no credential: there is
no account, login, OAuth user token, or client ID/secret in fetchaller. Every
read is logged out. Its transport, wafer (>=0.7.0), serves JSON reads through
Reddit's Android app API on an anonymous install token it mints and caches
itself, and HTML through New Reddit's logged-out web path; neither needs a
browser. The wiki page index is served by
the SSR tree or New Reddit's logged-out page-tree route. Routes Reddit serves
only to a logged-in account — exact moderator rosters, and account-private
upvoted/downvoted activity — return an explicit error saying so; no names or
counts are ever guessed or reconstructed.

Vote data is not reconstructed: `score` is Reddit's public, fuzzed vote score,
and `upvote_ratio` is displayed only when Reddit returns it. Separate true
upvote/downvote counts are not available anonymously and are never invented.

#### Bounded Context Use

The compact renderer requests limits and nesting depth from the caller's token
budget, emits complete sections, and names every omitted section. Compactness
is never allowed to remove public content silently. Any future size benchmark
must ship its corpus, raw outputs, command, and timestamp with the result.

#### Reproducible Live Parity Evidence

`baselines/reddit-legacy-contract-v1.json` is an independent, versioned
inventory derived from the last generic Old Reddit implementation. The
offline gate compares that contract with both the production router and
`baselines/reddit-parity-corpus.json`, then exercises route/schema/renderer/MCP
fixtures:

```bash
uv run pytest -q \
  tests/test_reddit_legacy_contract.py \
  tests/test_reddit_parity_corpus.py \
  tests/test_reddit.py
```

The separate live gate runs the corpus through a real stdio MCP server with its
six-second default pacing (five-second minimum):

```bash
SMOKE_STDIO_COMMAND='["docker","run","--rm","-i","fetchaller-mcp:candidate","python","-m","fetchaller.main"]' \
  uv run python scripts/reddit_parity.py \
    --strict \
    --include-unstable \
    --output /tmp/fetchaller-reddit-parity
```

The runner starts with an empty dedicated wafer-cache directory, keeps it for
the warm and recreated-process stages, and records every body (including a
failed/challenge body), hash, command, timestamp, and outcome. For an exact
`docker run` command it mounts beneath entrypoint-owned `/app/data`, aligns the
runtime UID/GID with the host, validates a real owner-only Reddit cookie file
after warm and recreated stages, records non-secret Reddit cache hydration and
pure-HTTP verification counts, and rejects either recreated verification or
guarded-browser egress. A conflicting cache/ownership environment or `--env-file`
fails closed. When real OAuth credentials make the two OAuth corpus entries eligible,
Docker receives only `--env NAME` forwarding (never credential values in the
command or report); anonymous SSR output never counts as OAuth evidence.
Default runs require stable anonymous targets in `--strict` mode. The complete
release gate adds `--include-unstable`: the runner discovers current real
post/comment, wiki-revision, public-multireddit, and live-update IDs through
separately recorded MCP calls, then requires
every public route
cold, warm, and recreated. It never substitutes a fake opaque ID.
Fixture-only targets always remain offline and can never become live evidence;
they are limited to inherently non-public access states such as private,
quarantined, banned, gated, forbidden, and not-found, and to surfaces Reddit
itself retired (gilded listings, post collections, the gold-only directory),
which are reported exactly as Reddit answers them and never rebuilt from an
archive.
Every route in the corpus is an anonymous public read and needs no
configuration. The live Reddit gates are currently **waived on GitHub's hosted
runners only**: Reddit answers the anonymous solve origin with 403 there, to a
real headful Chrome as well as to the HTTP client, which is consistent with
datacenter-IP blocking rather than anything request-side. Those runs carry an
explicit warning annotation so a green build is never mistaken for validated
Reddit, and the offline Reddit contract and fixture gate still runs on every
build. Every offline entry must carry a mandatory reason and complete fixture
evidence.

### Rate Limits

A search or a listing is one read (`new` and `rising` a few), a thread two, and
a profile root up to five. Reddit counts JSON reads (listings) and app reads
(threads, profiles, searches, `new` and `rising`) apart, for ten minutes at a
time, and so does the server's request queue, which `fetch` and both Reddit tools
share: when one allowance is used up, the others go on. A read whose turn falls
after its timeout fails at once and says when the next can go.

## AliExpress & Alibaba Tools

### `get_aliexpress_product(product_id, timeout?)` - Product Details

Accepts a numeric product ID (e.g., `1005006027485365`) or full URL. Returns
price, specifications, ratings, and recent reviews via AliExpress's MTop API.
If MTop is unavailable after a live search, an exact matching validated search
listing can supply a clearly labeled, narrower title/price/rating snapshot.
The optional timeout is an end-to-end budget from 1 to 180 seconds (default 180).
Prices and availability are for `SHOPPING_COUNTRY`/`SHOPPING_CURRENCY` (default
`US`/`USD`; e.g. `GB`/`GBP` gives pound prices with UK VAT). An item AliExpress
does not sell to that country is reported as such.

### `search_aliexpress(query, page?, sort?, min_price?, max_price?, timeout?)` - Search Products

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| query | string | required | Search query |
| page | number | 1 | Page number (1-indexed) |
| sort | string | "default" | default, orders, price_asc, price_desc |
| min_price | number | — | Minimum price filter, in the currency the results are priced in |
| max_price | number | — | Maximum price filter, in the currency the results are priced in |
| timeout | integer | 180 | End-to-end budget in seconds (1–300) |

Results are priced in the `SHOPPING_COUNTRY`/`SHOPPING_CURRENCY` locale
(default `US`/`USD`), never in whatever the site picks for the server's IP. A
first-order "welcome deal" price is labelled `(new-shopper price, £X off)`.
AliExpress sometimes answers a price-sorted search with a price filter with "No
search results" while still counting matches; that is reported as an error
naming the count (sort `default` or `orders` lists them), never as an empty
result.

### `get_alibaba_product(product_id, timeout?)` - B2B Product Details

Accepts a numeric product ID or full URL. Returns tiered pricing, MOQ, lead times, supplier info, and specifications.
The optional timeout is an end-to-end budget from 1 to 300 seconds (default 180).
Prices follow `SHOPPING_COUNTRY`/`SHOPPING_CURRENCY` (default `US`/`USD`).
Search results (`search_alibaba`) do not: Alibaba gives them in USD only.

### `search_alibaba(query, page?, sort?, min_price?, max_price?, timeout?)` - Search B2B Products

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| query | string | required | Search query |
| page | number | 1 | Page number (1-indexed) |
| sort | string | "default" | default (relevance), orders (most sold), price_asc, price_desc. Alibaba has no price sort: the price sorts re-order the returned page by lowest listed price, and the output says so |
| min_price | number | — | Minimum price filter, in the currency results are priced in |
| max_price | number | — | Maximum price filter, in the currency results are priced in |
| timeout | integer | 180 | End-to-end budget in seconds (1–300) |

## Marketplace Search

### `search_marketplace` — Search Kijiji, Craigslist, and Facebook Marketplace

Searches all three platforms concurrently with human-readable parameters and returns grouped results.

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| query | string | required | Search keywords |
| location | string | required | City name (e.g. "toronto", "ottawa, ON", "seattle") |
| platforms | string[] | all | Platforms to search: kijiji, craigslist, facebook |
| category | string | "all" | all, cars, electronics, furniture, clothing, tools, free, bikes, phones, motorcycles, boats, rvs, auto_parts, sporting, toys, baby |
| sort | string | "date" | date, price_asc, price_desc, relevance |
| condition | string | — | new, like_new, good, fair |
| min_price | number | — | Minimum price in dollars |
| max_price | number | — | Maximum price in dollars |

Kijiji is Canada-only and automatically skipped for US locations. Location matching supports exact names, common aliases (e.g. "gatineau" → Ottawa CL area), and fuzzy matching for typos.

## Real Estate Search

### `search_realtor` — Search realtor.ca homes

Searches Canadian homes for sale or rent via realtor.ca's api2, with the full filter set so an assistant can narrow a home search. Returns listings with price, address, beds/baths, size, agent, and a realtor.ca URL.

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| location | string | required | City, neighbourhood, or postal code (e.g. "Ottawa", "Orleans, Ottawa", "M5V") |
| transaction | string | "sale" | sale, rent |
| property_type | string | "any" | any, residential, condo, recreational, vacant-land, multi-family, agriculture, parking |
| building_type | string | — | house, duplex, triplex, townhouse, apartment, other |
| min_price | integer | — | Minimum price (sale) or monthly rent |
| max_price | integer | — | Maximum price (sale) or monthly rent |
| min_beds | integer | — | Minimum bedrooms |
| min_baths | integer | — | Minimum bathrooms |
| ownership | string | — | freehold, condo |
| sort | string | "newest" | newest, oldest, price-asc, price-desc |
| page | integer | 1 | Result page (~20 per page, up to 600 returnable) |

Call `fetch(url)` on any listing URL for the full description, every property detail, and similar nearby homes. `fetch` also handles realtor.ca search/SEO/map pages (`/{prov}/{city}/real-estate`, `/map`) and all wellfound.com pages (startup job search, job detail, company profiles).

## How It Works

1. Validates URL (http/https only)
2. Blocks private/internal IPs (SSRF protection with DNS rebinding prevention)
3. Fetches with browser-like TLS fingerprints via wafer (Rust/BoringSSL) — rotates Chrome versions automatically
4. If bot challenge detected: solves automatically (see Bot Challenge Bypass below)
5. Detects content type
6. For HTML: removes junk elements (nav, footer, ads, cookie banners), applies site-specific cleanup (25+ sites including GitHub, Reddit, HN, Wikipedia, Medium, Stack Overflow, Amazon, eBay, AliExpress, Alibaba, DigiKey, Mouser, realtor.ca, wellfound.com, vacuumwars.com, ChatGPT and Claude share links, The Home Depot (homedepot.com + homedepot.ca), plus Ashby/Greenhouse/Lever/Gem/Dayforce/Cornerstone/Workday/BambooHR/JazzHR/Work-at-a-Startup job boards with embed + white-label detection, and more), converts to markdown
7. For JSON/XML/CSV/text: returns raw, except a sitemap (gzipped or not), which is listed as its URLs, paged with `#page=N` or `#start=N`
8. For PDF: extracts text; for an Excel `.xlsx`/`.xlsm` workbook: converts it to JSON
9. Truncates to token limit

## Bot Challenge Bypass

fetchaller detects bot challenges and attempts the supported solver. A request
is successful only after the resulting content is no longer a challenge or
block page; a Playwright navigation that remains blocked is an error, never a
successful fetch. First requests can be slower, while later requests can reuse
durably cached cookies. The `timeout` parameter is one total wall-clock budget
covering transport retries, queueing, and browser solving.

### Supported Challenges

| Challenge | Method | Speed |
|-----------|--------|-------|
| Alibaba Cloud WAF (ACW) | Inline Python solver | ~1ms |
| Alibaba TMD / Baxia (AliExpress, Alibaba.com) | wafer browser solver | ~5-65s (reCAPTCHA grids add rounds) |
| Cloudflare Managed Challenge | Patchright browser solver | ~3-30s |
| Akamai Bot Manager | Patchright browser solver | ~3-15s |
| Amazon rate-limit/CAPTCHA | Inline form parse + follow (no browser) | ~100ms |
| DataDome, PerimeterX, Imperva | Patchright browser solver | ~3-10s |
| Kasada | Browser CT token + Python SHA-256 PoW | ~3-10s |
| GeeTest v4 slide CAPTCHA | CV notch detection + drag replay | ~5-15s |
| hCaptcha | Checkbox auto-pass; image escalation is detect-only | ~5-30s |
| reCAPTCHA v2 / Enterprise | Checkbox → ONNX image grid | ~5-60s |
| F5 Shape, AWS WAF | Patchright browser solver | ~3-15s |

All challenge solving is handled by wafer's `BrowserSolver` (Patchright-based). Cookies are cached per-domain so subsequent requests skip the challenge.

Arkose/FunCaptcha and hCaptcha image escalation are detect-only and return an
explicit challenge error. Vercel and generic-JS handling supports passive
JavaScript checks only. An interactive CAPTCHA or any page that still contains
the challenge is reported as unresolved.

### Requirements

**Docker**: The browser-complete image is `linux/amd64` because Google does not
publish Chrome for Testing for Linux arm64. The build downloads one immutable
Chrome-for-Testing archive, verifies its SHA-256 digest and exact version, and
sets `BROWSER_EXECUTABLE_PATH` to that binary. BrowserSolver validates that the
configured executable is branded Chrome and warns if its version differs from
wafer/wreq's default emulation; browser-bound HTTP identity is aligned to the
installed browser, while the pinned image also keeps the TLS shape matched. The
local Compose file requests amd64 automatically on Apple Silicon, and the
`cookie-data` volume persists solved cookies across restarts. On Linux the browser
presents itself as Chrome OS, because many sites refuse browsers that say Linux
from server addresses.

**Local (stdio)**: Browser support is included by default, but protected-site
solves require installed branded Google Chrome. Set `BROWSER_EXECUTABLE_PATH`
to that executable. Matching the Chrome version wafer claims is recommended, so
the browser and the plain client name the same Chrome; the current Linux
reference version and archive checksum are the `CHROME_VERSION` and
`CHROME_SHA256` arguments in `Dockerfile`.

## Architecture

### Content Processing

`src/fetchaller/content/` handles HTML→markdown conversion. Each site module exports `is_<site>(url)`, `SELECTORS_LIST`, and optionally `strip_<site>_junk(soup)` / `postprocess_<site>(markdown)`:

- **`html.py`** — Generic pipeline + dispatch. Universal junk selectors, markdownify, whitespace cleanup. Generic JSON-LD Product fallback.
- **`amazon.py`** — All TLDs (.com, .ca, .co.uk, .de, etc.). CSS selectors, soup cleanup, regex post-processors.
- **`github.py`** — CSS selectors, URL transforms, file tree extraction, issue/PR/discussion extraction from embedded JSON.
- **`reddit.py`** — Strict Reddit host recognition, New Reddit canonicalization,
  public URL→structured routing (JSON plus the canonical SSR wiki page tree),
  bounded compact renderers for threads/listings/profiles/rules/wiki, rich
  media, and structured access states.
- **`hackernews.py`** — CSS selectors, table unwrapping, story block reformatter.
- **`medium.py`** — CSS selectors (data-testid), HTML-based detection for unknown custom domains.
- **`huggingface.py`** — data-target attribute selectors, filter tag/button cleanup.
- **`stackoverflow.py`** — All Stack Exchange sites. CSS selectors, soup cleanup, regex post-processors.
- **`redflagdeals.py`** — RFD-specific CSS selectors, soup cleanup, regex post-processors.
- **`forums.py`** — Generic forum support (XenForo, vBulletin, phpBB, Discourse). RSS/Atom feed autodiscovery.
- **`wikipedia.py`** — CSS selectors for edit buttons, navboxes, TOC, reference lists.
- **`chatgpt.py`** — ChatGPT share links (`chatgpt.com/share/...`, `/s/...`, `/canvas/shared/...`): the whole conversation, also one from Codex, a single answer, a research report, a picture, a canvas or a scheduled task, read from the site's own JSON without a login or a browser. Sources are numbered footnotes, code runs come with their output, and what the link does not hold (attached files, canvases made in the chat) is named.
- **`claude.py`** — Claude links (`claude.ai/public/artifacts/...`, `/artifact/...`, `/code/artifact/...`, `/share/...`): an artifact as text or, with `raw=true`, as its source, and a shared conversation with its sources and artifacts, read without a login or a browser. `claude_types.py` writes documents, slides and designs as Markdown.
- **`vacuumwars.py`** — Vacuum Wars (vacuumwars.com, compare.vacuumwars.com, robotvacs.com). Reads the robot-vacuum comparison tool's inline dataset (`window.vwProducts`), which the client-side app otherwise renders as an empty board; routes comparison reads to the tool's own uncached host rather than the cached WordPress copy, disclosing the swap and falling back loudly if it fails; separates lab-tested models from listed-only ones, collapses colour variants only where every printed figure agrees, and de-duplicates the leaderboard card that prints each product twice.
- **`alibaba.py`** — Embedded JSON extraction (`window.detailData`, `window.__page__data_sse10`), soup cleanup.
- **`aliexpress.py`** — CSS selectors, soup cleanup, regex post-processors.
- **`craigslist.py`** — All city subdomains. CSS selectors, regex post-processors. Search URL detection for SAPI intercept.
- **`facebook_marketplace.py`** — URL detection only. GraphQL client in `facebook_marketplace/` package.
- **`digikey.py`** — All TLDs. CSS selectors, soup cleanup. Behind Akamai (wafer handles). HTML fallback without API key.
- **`ebay.py`** — All TLDs. JSON-LD product extraction, the seller's description page, search result card extraction, regex post-processors.
- **`molex.py`** — JSON-LD Product extraction (additionalProperty specs). CSR site — specs only in structured data.
- **`mouser.py`** — All TLDs. CSS selectors, soup cleanup. Behind Akamai. HTML fallback without API key.
- **`soylent.py`** — Shopify store cleanup, inventory extraction from `gsf_conversion_data`.
- **`ti.py`** — Document viewer support for lazy-loaded datasheets.
- **`sitemap.py`** — Sitemaps and sitemap indexes: gzip bodies inflated in a worker (100 MB cap), the document streamed and listed 500 rows a page fitted to `maxTokens`, paged by a `#page=N` or `#start=N` fragment on the URL.
- **`ashby.py`** / **`greenhouse.py`** / **`lever.py`** / **`gem.py`** / **`dayforce.py`** / **`cornerstone.py`** / **`workday.py`** / **`bamboohr.py`** / **`jazzhr.py`** / **`teamtailor.py`** / **`workatastartup.py`** — Job-board platforms. All preserve the source's own field names, enum values, and section titles. Each posting and (where supported) board listing is dispatched to the platform's API/JSON shell before the generic HTML pipeline. Six embed/white-label detectors run during the HTML phase so company career pages like `synaptivemedical.com/job-openings` (white-label Dayforce), `skywatch.com/careers/` (Ashby `<script src="…/embed">`), `avidbots.com/company/careers/` (BambooHR `<div id="BambooHR">`), `earthdaily.com/job-openings` (JazzHR multi-tenant), and `careers.oatly.com/jobs` (Teamtailor on a custom domain) are upgraded to structured ATS output instead of returning empty SPA shells. See `docs/site-apis.md` for endpoints and detection details.

### Search

`src/fetchaller/search/` — Unified Google, DuckDuckGo and Brave search. Google uses the Google Docs JSON endpoint with a randomized healthy document pool, cursor pagination and global throttling backoff. Provider selection, automatic Google fallback, source labels, URL deduplication and a 5-minute cache use separate wafer sessions; Brave alone receives the server’s guarded browser solver for challenge recovery.

### Site-Specific API Intercepts

CSR sites where HTML scraping produces garbage are intercepted in `fetch_url()` and routed to structured APIs:

- **Craigslist** (`src/fetchaller/craigslist/`) — SAPI v8 client (`sapi.craigslist.org`). Up to 120 items/request with total count. Area IDs from page HTML, cached per hostname. Listing pages stay in HTML pipeline.
- **Kijiji** (`src/fetchaller/kijiji/`) — Unauthenticated Apollo GraphQL (`kijiji.ca/anvil/api`). Search + listing detail. Prices in cents.
- **Facebook Marketplace** (`src/fetchaller/facebook_marketplace/`) — GraphQL (`facebook.com/api/graphql/`) sent in the logged-out Comet form (`__a`, `__comet_req`; without them search silently serves nothing). A search or city URL is read from the page's own preloaded query and results, so location and filters match facebook.com; listing detail with photos.
- **AliExpress** (`src/fetchaller/aliexpress/`) — MTop API for products (token bootstrap + MD5 signing). SSR HTML for search. Reviews from `feedback.aliexpress.com`.
- **Alibaba.com** (`src/fetchaller/alibaba/`) — SSR HTML with embedded JSON. No MTop API for international site.
- **eBay** (`src/fetchaller/ebay/`) — With your own [eBay developer key](#ebay-developer-key), listings and searches come from eBay's Browse API. Without one, or for what the API cannot answer, the page is read: SSR search results extracted from the result cards, formatted as numbered list: price or current bid, condition, buying format, delivery, location and seller.
- **Mouser** (`src/fetchaller/mouser/`) — Search API client. Requires `MOUSER_API_KEY`.
- **DigiKey** (`src/fetchaller/digikey/`) — OAuth2 client_credentials API. Requires `DIGIKEY_CLIENT_ID` + `DIGIKEY_CLIENT_SECRET`.
- **Ubiquiti / UniFi** (`src/fetchaller/ubiquiti/`) — `*.store.ui.com`, `techspecs.ui.com`, and `ui.com/qig/<slug>` installation guides. Store pages carry the price in their HTML but none of the technical specifications, which render client-side from `__NEXT_DATA__`; dispatch is by Next.js route, not URL shape. Guides are JS page assets of outlined vector art with no readable text, rebuilt into a PDF/PNG by `get_unifi_manual`.
- **Costco** (`src/fetchaller/costco/`) — costco.com and costco.ca search and category pages from the catalogue search the sites themselves use (Google Retail Search behind `gdx-api.costco.com`), configured from each page's own published service config: prices, sale prices, promotions, delivery and warehouse stock for the site's default warehouse (named), ratings, item numbers, paging, sort, brand refinement, and the site's own keyword redirects ("tv" → TVs) followed and disclosed. costco.com's catalogue is behind Kasada, so its searches go through the browser solver, where the site's own page signs them: 3-9 s on macOS and 15-25 s in the Linux image, so pass `timeout=60` there (and don't set `TZ=UTC`; see `TZ`).
- **The Home Depot** (`src/fetchaller/homedepot/`) — homedepot.com and homedepot.ca. homedepot.com's pages sit behind Akamai's sensor challenge, but their data comes from the site's own federation-gateway GraphQL, with wafer using the guarded browser on the caller’s page to recover an Akamai refusal: products (specs, per-store price and pickup stock, shipping), search and category listings (paging, sort, price range, refinements, keyword redirects followed and disclosed), reviews (pooled across variants, each sibling's review marked) and store pages. homedepot.ca is read from its Angular page state, its search API and its price service (sale was-prices live only there), in English and French.
- **Grocery and food makers** (`src/fetchaller/food/`) — Canadian and US grocery stores and Canadian food makers, one module per site in `food/sites/`, which `fetch` asks before the HTML path. Product, category and search pages are read from each site's own data: UPC, ingredients and Nutrition Facts where the site publishes them, and every price with the store or region it is for. A fixed store is the site's own default or one in the chain's head-office city; a site that picks by the caller's location has its pick named in the output. Every site, its source, its default store and its traps: [`docs/food-sources.md`](docs/food-sources.md).
- **Other shops** (`src/fetchaller/shops/`) — Best Buy Canada searches, categories and products from the site's own feeds (online stock, the seller of each row, sale end) and Staples Canada searches and collections from its search index (stock across the country), both without a browser. One module per shop, registered like the grocery sites.
- **Marketplace Search** (`src/fetchaller/marketplace/`) — Unified orchestrator searching Kijiji, Craigslist, and Facebook Marketplace concurrently. Human-readable params mapped to platform-specific values. Auto-skips Kijiji for non-Canadian locations.
- **Dayforce HCM** (`src/fetchaller/content/dayforce.py`) — Posting detail from SSR'd `__NEXT_DATA__`. Board listing via CSRF-protected POST to `/api/geo/{namespace}/jobposting/search` (NextAuth `/api/auth/csrf` round-trip required). White-label deployments on company domains are detected via `__NEXT_DATA__.runtimeConfig.BASE_URL` and rewritten to the canonical `jobs.dayforcehcm.com` board URL.
- **Cornerstone OnDemand** (`src/fetchaller/content/cornerstone.py`) — SPA shell carries a JWT in `csod.context`. Posting from `services/x/job-requisition/v2/requisitions/{reqid}/jobDetails`; board listing POSTed to `rec-job-search/external/jobs` on the regional cloud host (`us|eu|uk|au.api.csod.com`).
- **Workday** (`src/fetchaller/content/workday.py`) — `{tenant}.wd{1-103}.myworkdayjobs.com` boards and postings. Posting GET `/wday/cxs/{tenant}/{site}/job{externalPath}`; board POST `/wday/cxs/{tenant}/{site}/jobs` paginated in batches of 20 (capped at 200).
- **BambooHR** (`src/fetchaller/content/bamboohr.py`) — `{tenant}.bamboohr.com/careers`. Board GET `/careers/list`; posting GET `/careers/{id}/detail`. Both return clean JSON unauthenticated. Widget embeds (`<div id="BambooHR" data-domain="{tenant}.bamboohr.com">`) on company sites are auto-detected and resolved to the tenant subdomain.
- **Teamtailor** (`src/fetchaller/content/teamtailor.py`) — `{slug}.teamtailor.com/jobs` or the company's own domain (`careers.oatly.com/jobs`, recognised from the page). The HTML list stops at 20 with no salaries, so the board is read from `jobs.json` (salary band, dates) joined to `jobs.rss` (department, location, remote status) on the posting UUID, walking both feeds' paging to the end — which works differently with a filter than without. Postings render from their own page.
- **Company career sites** (`eightfold/`, `workday/`, `oracle_recruiting/`, `amazon_jobs/`, `google_jobs/`, `apple_jobs/`, `meta_careers/`, `uber_jobs/`) and **public boards** (`linkedin/`, `indeed/`, `jobbank/`, `gojobs/`, `gcjobs/`) — One client per board behind the job tools, each re-checking title and location against every posting. See [`docs/site-apis.md`](docs/site-apis.md).
- **JazzHR** (`src/fetchaller/content/jazzhr.py`) — `{tenant}.applytojob.com/apply`. Board SSR'd HTML (`.list-group .list-group-item`); posting reads schema.org `JobPosting` JSON-LD. Company sites that reference one or more JazzHR tenants via JS (e.g. `earthdaily.com/job-openings`) are auto-aggregated into a combined board.

### HTTP Transport (Wafer)

All HTTP is handled by `wafer` (`~/code/wafer`). Fetchaller does NOT contain bot protection, challenge solving, or TLS fingerprinting code. If a site blocks requests, fix it in wafer.

## Remote Deployment (HTTP Mode)

Deploy fetchaller as a remote MCP server for Claude.ai, Claude Desktop, or any MCP client.

### Quick Start

```bash
# Local loopback HTTP with authentication and restart-stable OAuth
export MCP_API_KEY='your-secret-key'
export JWT_SECRET="$(openssl rand -hex 32)"
export MCP_SERVER_URL='http://localhost:6000'
uv run python -m fetchaller.main --http

# Production Compose also requires a public HTTPS origin. It binds the app
# itself to 127.0.0.1:6000 for a host TLS reverse proxy.
export MCP_SERVER_URL='https://mcp.example.com'
# Optional: the country and currency international shops quote (default US/USD)
export SHOPPING_COUNTRY='GB' SHOPPING_CURRENCY='GBP'
docker compose up -d
```

Compose reads these from the shell or from a `.env` file beside
`docker-compose.yml`; on Unraid or another template, add them as container
variables. See [Environment Variables](#environment-variables).

Production traffic must terminate TLS before reaching the loopback-bound app.
Configure the host reverse proxy to forward to `127.0.0.1:6000`. If the proxy
sets `X-Forwarded-For`, set `TRUSTED_PROXY_IPS` to only that proxy's exact
address or CIDR; untrusted forwarded headers are ignored.

### Local Development

```bash
# Build and test locally
docker compose -f docker-compose.local.yml up --build

# Test endpoints
curl http://localhost:6000/health
curl -X POST http://localhost:6000/mcp \
  -H "Authorization: Bearer test-api-key-local" \
  -H "Content-Type: application/json" \
  -H "Accept: application/json" \
  -d '{"jsonrpc":"2.0","method":"tools/list","id":1}'
```

### Claude Code/Desktop Config

```json
{
  "mcpServers": {
    "fetchaller": {
      "type": "streamable-http",
      "url": "https://mcp.fetchaller.com/mcp",
      "headers": {
        "Authorization": "Bearer YOUR_API_KEY"
      }
    }
  }
}
```

### Claude.ai Custom Connector (OAuth)

For Claude.ai web/mobile with cross-platform sync:

1. Go to Settings → Connectors → Add Custom Connector
2. **Name**: `fetchaller`
3. **URL**: `https://mcp.fetchaller.com/mcp`
4. Leave Client ID/Secret **blank**
5. Enter your API key when prompted

### Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `HTTP_PORT` | 6000 | Server port (1-65535) |
| `HTTP_STARTUP_TIMEOUT` | `180` | Container supervisor deadline for HTTP readiness; expiry exits nonzero so Docker restarts the service |
| `APP_SHUTDOWN_TIMEOUT` | `60` | Grace period after supervisor `TERM`; a stuck workload is killed and the container exits nonzero |
| `MCP_API_KEY` | (required) | Bearer token for auth |
| `MCP_SERVER_URL` | loopback default outside production Compose | Public HTTPS origin for OAuth; exact loopback HTTP is allowed for local use |
| `JWT_SECRET` | (required with API keys) | Stable signing secret for OAuth tokens — see below |
| `ALLOW_EPHEMERAL_JWT` | `0` | Set to `1` only for local HTTP development without a stable `JWT_SECRET` |
| `DATA_DIR` | `/app/data` | Persistent OAuth client and refresh-token state |
| `ACCESS_TOKEN_TTL` | `2592000` | OAuth access-token lifetime in seconds (30 days) |
| `RATE_LIMIT_REQUESTS` | 100 | Requests/minute per IP |
| `DNS_DOH_FALLBACK` | `0` | Set to `1` to re-resolve against public DoH resolvers (1.1.1.1, 8.8.8.8) when the system resolver answers `0.0.0.0`/`::`. **Off by default:** that answer is usually a blocklist doing its job, and resolving past it overrides local DNS policy and discloses the hostname to a third party. Either way such hosts are reported as a DNS failure, not as a private-host block, so the resolver can be fixed instead. Fallback addresses still face the same private-range checks. |
| `TRUSTED_PROXY_IPS` | — | Comma-separated addresses/CIDRs of reverse proxies whose rightmost `X-Forwarded-For` value is trusted |
| `TZ` | `UTC` (container default) | Timezone of the challenge-solving browser. Set it to your server's public IP's zone (e.g. `America/Toronto`): some sites compare the browser's clock with the IP's location. With `TZ` unset on a UTC clock, wafer runs the browser on `Europe/London`, since a person's browser seldom reports UTC. A `TZ` naming UTC is kept, with a warning in the log; don't set one: costco.com's Kasada protection refused the site's own signed request from a browser on UTC, on a Canadian IP, and accepted it on `America/Toronto` and on `Europe/London`. |
| `SHOPPING_COUNTRY`, `SHOPPING_CURRENCY` | `US`, `USD` | Ship-to country (ISO 3166-1 alpha-2, e.g. `GB`) and currency (ISO 4217, e.g. `GBP`) for international shops that serve every country from one domain: AliExpress (search and product details) and Alibaba product pages. Set both; one alone, or a malformed value, falls back to `US`/`USD`. They are never taken from the server's IP, so a VPN exit cannot change the currency or VAT. AliExpress also answers whether an item is sold to that country. Shops with a domain per country are read in that domain's own currency whatever these say: Amazon (amazon.co.uk in GBP, amazon.com in USD) and DigiKey (digikey.co.uk in GBP, digikey.com in USD). Alibaba search results are always in USD. |
| `SHOPPING_POSTAL_CODE` | — | Your postal code in `SHOPPING_COUNTRY`, in full. With an [eBay developer key](#ebay-developer-key), eBay delivery costs are for this address. It is sent only to eBay. |
| `MOUSER_API_KEY` | — | Mouser Search API key ([free registration](https://www.mouser.com/MyMouser/MouserSearchApplication.aspx)) |
| `DIGIKEY_CLIENT_ID` | — | DigiKey API client ID ([free registration](https://developer.digikey.com)) |
| `DIGIKEY_CLIENT_SECRET` | — | DigiKey API client secret |
| `EBAY_CLIENT_ID` | — | App ID of your [eBay developer key](#ebay-developer-key) |
| `EBAY_CLIENT_SECRET` | — | Cert ID of your eBay developer key |

### eBay Developer Key

To read eBay, apply for your own eBay developer key. With it, `fetch` answers eBay
searches and listings from eBay's official API, which has no bot check to pass.

1. [Register](https://developer.ebay.com/signin?tab=register) with the eBay Developers
   Program. It is free. eBay asks for a business email address, and approval takes
   about one business day.
2. Open [Application Keys](https://developer.ebay.com/my/keys) and choose **Create a
   keyset** under Production.
3. If eBay says "Your Keyset is currently disabled", follow the link in that message.
   Turn on **Not persisting eBay data** and submit the form, or subscribe to eBay's
   account-deletion notices.
4. Set `EBAY_CLIENT_ID` to the App ID and `EBAY_CLIENT_SECRET` to the Cert ID, then
   restart fetchaller:
   - Local install: in a `.env` file in the repository.
   - Docker Compose: in a `.env` file beside `docker-compose.yml`.
   - `docker run`: pass each with `-e`.
   - Unraid or another template: as container variables.

The key is optional. Without one, `fetch` reads eBay's pages. It does the same when
eBay refuses the key (the first line of the result then says why), when the API does
not answer or finds nothing, and for searches with a filter it does not cover, such as
a brand. Lists of sold items cannot be read either way, because eBay shows them only to
signed-in accounts. The API allows 5,000 calls a day.

Without an address, about three in ten search results have no delivery cost. Set
`SHOPPING_POSTAL_CODE` to get them for yours, with `SHOPPING_COUNTRY` and
`SHOPPING_CURRENCY` if you are not in the US.

eBay's guide says its Buy APIs, which include this one, are for approved partners. A new
key worked without that approval in December 2026. If the first line says that eBay
accepted the key but refused it the Browse API,
[apply for access](https://developer.ebay.com/develop/get-started/get-started-on-a-buying-application).

### JWT_SECRET (required for persistent deployments)

OAuth access tokens are stateless JWTs. When `MCP_API_KEY` is configured, HTTP startup fails
if `JWT_SECRET` is unset. For local HTTP development only, `ALLOW_EPHEMERAL_JWT=1` opts into a
random per-process secret; every previously issued access token then becomes invalid when the
process restarts. Registered clients and hashed refresh tokens persist under `DATA_DIR`, while
short-lived authorization codes remain in memory.

Generate one value and keep it stable for the life of the deployment:

```bash
openssl rand -hex 32
```

Pass it to the container the same way as `MCP_API_KEY` (compose `environment:`, Unraid
template variable, etc.). Verify it landed with `printenv | grep JWT_SECRET` inside the
container — an empty value counts as unset and prevents authenticated HTTP startup.

Two caveats:

- **Changing it invalidates every access token.** Clients can normally recover with their
  persisted rotating refresh tokens, but rotating both the secret and OAuth state un-pairs
  every connector.
- **Do not derive it from `MCP_API_KEY`.** Token payloads carry `api_key_hash` in cleartext,
  so a derived secret is recoverable from any captured token, allowing forged tokens. Use an
  independent random value.

Bearer auth with a raw `MCP_API_KEY` is unaffected by any of this — it is validated against
the environment variable directly and survives restarts.

## Security

- **SSRF Protection**: Blocks localhost, private IPs, CGNAT/shared space, link-local addresses, and DNS rebinding services (nip.io, xip.io, etc.). Resolves hostnames, verifies every resolved address, and pins the connection to those addresses to close the DNS-rebinding window. Chromium challenge solving is covered too: every browser redirect and subresource is forced through a loopback-only SOCKS5 guard that re-applies the address policy and connects to an approved numeric IP. Public nonstandard ports remain supported; Chromium's own unsafe-port policy determines which ports a page may use. Transition addresses (NAT64, 6to4, Teredo, IPv4-mapped) are judged by the IPv4 they actually translate to, so `64:ff9b::` + a public host works on IPv6-only networks while `64:ff9b::7f00:1` (loopback) and `64:ff9b::a9fe:a9fe` (cloud metadata) stay blocked. Unresolvable hosts fail closed but are reported as a DNS failure, not as a private-host block.
- **OAuth 2.1**: PKCE required for authorization-code exchanges. Refresh tokens are hashed at rest and rotate on use.
- **Rate Limiting**: Per-IP rate limiting with configurable limits.

## Files

```
fetchaller-mcp/
├── pyproject.toml           # Python package config
├── src/fetchaller/          # Python source
│   ├── main.py              # Entry point
│   ├── server.py            # MCP server setup
│   ├── config.py            # Configuration
│   ├── http/                # HTTP server (FastAPI)
│   ├── tools/               # MCP tools (fetch, search, reddit, aliexpress, alibaba, marketplace)
│   ├── content/             # Content processing (HTML→markdown, site-specific cleanup)
│   ├── search/              # Web search (Google / DDG / Brave / all)
│   ├── aliexpress/          # AliExpress MTop API client, product, search, reviews
│   ├── alibaba/             # Alibaba.com product and search extraction
│   ├── mouser/              # Mouser Search API client
│   ├── craigslist/          # Craigslist SAPI client + location resolution
│   ├── kijiji/              # Kijiji GraphQL API client + location resolution
│   ├── facebook_marketplace/# Facebook Marketplace GraphQL client
│   ├── marketplace/         # Unified marketplace search orchestrator
│   ├── ubiquiti/            # UniFi store/techspecs specs + installation guides
│   ├── homedepot/           # homedepot.com gateway GraphQL + homedepot.ca page state
│   ├── food/                # Grocery and food-maker sites read by fetch (one module per site in food/sites/)
│   ├── shops/               # Other shops read by fetch, one module each (Best Buy Canada, Staples Canada)
│   ├── digikey/             # DigiKey API client (OAuth2 + product/search)
│   ├── ebay/                # eBay Browse API client (your own key)
│   ├── costco/              # Costco catalogue search
│   ├── realtor/             # realtor.ca home search and listings
│   ├── linkedin/ indeed/ jobbank/ gojobs/ gcjobs/  # Public job boards
│   ├── eightfold/ workday/ oracle_recruiting/      # Career boards hosted for many employers
│   ├── amazon_jobs/ google_jobs/ apple_jobs/ meta_careers/ uber_jobs/  # Company career sites
│   ├── aartech/ wellfound/  # aartech.ca and wellfound.com
│   ├── discovery/           # Finding the API behind a client-rendered page
│   ├── cache/               # Response caching, and cut JSON answers kept for their later parts
│   ├── queue/               # Reddit rate limiting
│   └── security/            # SSRF, crypto, XSS
├── docker-compose.yml       # Production deployment
├── docker-compose.local.yml # Local testing
├── Dockerfile               # Container build
├── docs/                    # Architecture & developer docs
├── CLAUDE.md                # Instructions for Claude
├── README.md                # This file
└── landing/                 # Static site (fetchaller.com)
    ├── index.html           # Landing page
    └── llms.txt             # LLM-readable project summary (llmstxt.org spec)
```

## Dependencies

- `wafer-py[browser]` - HTTP transport with TLS fingerprinting, bot challenge bypass, and browser solver (Rust/BoringSSL + Patchright)
- `mcp` - official MCP Python SDK (2.x, low-level `Server`)
- `jsonschema` - tool argument validation
- `fastapi` + `uvicorn` - HTTP server
- `beautifulsoup4` + `markdownify` - HTML to markdown
- `pymupdf4llm` - PDF to markdown extraction
- `pyjwt` - OAuth tokens

## Testing

```bash
# Run tests
uv sync --extra dev
uv run ruff check src/ tests/
uv run pytest tests/ -x -q

# Test in Docker
docker compose -f docker-compose.local.yml up --build
curl http://localhost:6000/health
```

## License

MIT
