# Changelog

## 3.8.22 (2026-12-09)

- The Docker image runs Python 3.14.11 (was 3.12.12), the version wafer now
  standardises on. CI and local development use 3.14 through
  `.python-version`; the floor stays `>=3.12`. Never use 3.14.0-3.14.4, which
  shipped the incremental garbage collector that 3.14.5 reverted.

## 3.8.21 (2026-12-08)

Pins wafer 0.7.22 (Patchright 1.64.4).

- Google search retries an HTTP 500 up to five attempts in all, each on
  another document. Google answers 500 to 20-30% of these requests whatever
  the query, document or session, and the same request usually passes on the
  next try; it used to retry once and then fall back to DuckDuckGo. A document
  rests 60 seconds after a 500 (was 5 minutes) and is still used when no other
  is free. No attempt starts that could not finish within 45 seconds of the
  call, so time queued behind other searches no longer gets a late request cut
  off and its error lost.
- The Google document pool grows from 3 to 31 verified documents.
- A later page of a search drops results an earlier page of the same query and
  provider showed in the last five minutes, and says how many: Google's page 2
  often repeats one or two page-1 results.
- A rate limit wafer raises (it now does so at once when Retry-After is longer
  than the time left) is reported as a rate limit with its wait, and backs off,
  in Google, DuckDuckGo, Brave, Reddit, Kijiji, realtor.ca and Wellfound reads,
  instead of surfacing as a generic failure.
- A connection refused because the server's certificate does not cover the
  host says so.
- `get_linkedin_job` logs the title of a page LinkedIn answers without a
  posting, so a sign-in wall can be told from a parsing fault.
- The Reddit parity gate accepts the SearchPosts offset cursors post search
  now pages by.

## 3.8.20 (2026-12-02)

Pins wafer 0.7.20.

- `fetch` of a page that merely quotes an AliExpress `/_____tmd_____/punish`
  URL (a bug report, a scraper's README) returns the page. It was read as a
  TMD gate and failed after about a minute with "protected by tmd bot
  detection". The fix is wafer's: a page counts as a TMD gate only when the
  punish URL is its own redirect or load target (on AliExpress, Alibaba,
  Taobao, Tmall and 1688 the URL alone still decides).
- `get_aliexpress_product` now says when it read the page AliExpress rendered
  in a browser because MTop was unavailable (as it already did for the search
  snapshot), and says "Reviews: unavailable" when the reviews call failed,
  instead of showing no reviews.
- Its prices read `US $` where MTop answered a bare `$`: MTop is asked for USD
  while the search beside it prices in the egress IP's currency (`C$` from
  Canada), so a bare `$` read as the same currency. Any other requested
  currency keeps the sign MTop gave it.
- The smoke gate marks a product read served from a fallback, so a pass no
  longer implies MTop was exercised.

## 3.8.19 (2026-12-01)

- An AliExpress search that answers "no results" now shows AliExpress's own
  explanation (the page's `searchTips` message and type), so a query it
  refuses ("Carlinkit CCPA-C2Air": `forbidden_keywords`) no longer reads as a
  failed fetch. Applies to `search_aliexpress` and `fetch` of a search URL.

## 3.8.18 (2026-11-25)

Pins wafer 0.7.19.

- A generic browser solve that lands on a Cloudflare interstitial (the page
  carries `cf-mitigated: challenge`) now waits for Cloudflare's clearance
  instead of returning as soon as the network goes quiet, which could hand
  back the page's cookies mid-challenge with no clearance.

## 3.8.17 (2026-11-25)

Pins wafer 0.7.18.

- When the site refused wafer's browser at the URL, `fetch` reports it at once
  instead of rendering the URL in the browser, which repeated the same refused
  visit (about 20 s for Akamai). Other outcomes still get the render.
- A page the browser gets through, but whose cookies the site refuses to
  plain requests, is now read in the browser instead of failing.
- A site-wide CSP alone no longer sends a Cloudflare block's `Referer` page to
  the browser; the page itself must run Turnstile.
- A DuckDuckGo block answer (HTTP 202, 403 or 429) logs one diagnostic line
  (status, size, bot-check markers, title and a few headers) with the query
  redacted, so the next one can be told apart from a plain homepage.
- Upgrades the 16 locked dependencies with published vulnerabilities, among
  them starlette 1.3.1, PyJWT 2.15.0, mcp 1.30.0, python-multipart 0.0.32,
  Pillow 13.0.0, cryptography 50.0.0 and soupsieve 4.0.1. The `mcp` and
  `pyjwt` floors rise to match.

## 3.8.16 (2026-11-24)

Pins wafer 0.7.17. The image's browser moves to Chrome for Testing
158.0.8127.88, the version wafer now presents.

- In the image, eBay searches read again: a session with a launched browser
  can fall back to another browser identity before solving.
- A malformed `Referer` or `Origin` header no longer fails the request.
- Akamai's explicit denial page is reported as `akamai_denied`.
- A Cloudflare block page is reported as a block. It is no longer called a
  solvable JS challenge with advice to try again. An origin's plain 403 behind
  Cloudflare is reported as HTTP 403.
- A Cloudflare refusal that the site's own pages clear with Turnstile is
  recovered when the `fetch` passes such a page on the same host as `Referer`.
- A Cloudflare block no longer opens a browser to retry the URL, which only
  reached the same block. Nor does Akamai's denial page, which wafer has
  already tried in the browser. Without a `Referer` or `Origin`, a Cloudflare
  block's error suggests passing the page that calls the URL.
- A redirect whose `Location` cannot be parsed is reported as an invalid
  redirect target, not as a bare `ValueError`.

## 3.8.15 (2026-11-22)

- `search_reddit` accepts its own page cursors (`after="OQ=="`); 3.8.14 rejected
  them at the tool boundary, so page 2 failed.
- A Reddit `fetch` timeout says reads share a 10-a-minute budget instead of
  blaming a slow server.

## 3.8.14 (2026-11-22)

- A Google request that times out is retried on a fresh connection instead of
  the hung one.

## 3.8.13 (2026-11-22)

Reddit refused more logged-out REST reads, and Brave began cloaking its
result links. Pins wafer 0.7.15.

- **Reddit post search** (`search_reddit`, `/search/`, `/r/<sub>/search/`)
  uses the app's `SearchPosts`. A subreddit-limited search must be confirmed
  by Reddit or it errors. Search cursors are now opaque (`OQ==`).
- **Community and user search** use the directory endpoints; a mixed `type=`
  reads each kind separately.
- **`/r/<sub>/new` and `/rising`** use the app's community feed, a few posts
  per read; `browse_reddit` gives them a 30 s default timeout.
- **Wiki pages** come from New Reddit's rendered page, and a page's revisions
  from `WikiPageRevisionsV2`.
- **No logged-out source** (reported as Reddit's refusal): a subreddit's
  `randomrising`, `r/a+b` listings, wiki discussions, old wiki revisions and
  diffs.
- Unfollowable cursors and malformed answers are errors, never page one or an
  empty page.
- **Brave search** returns Brave's link plus its display of the destination;
  `fetch` of the link opens it (one Brave request). Caller headers other than
  `Accept`/`Accept-Language` are not passed to the destination.

## 3.8.12 (2026-11-06)

Pins published wafer 0.7.14 for Akamai API refusal recovery.

- Home Depot gateway reads now receive the server's existing audited,
  egress-guarded browser solver. wafer solves a 206 refusal on the caller's
  product-page Referer and retries the original www gateway POST over HTTP.
  Cookies remain in wafer's memory-only gateway session; Canada retains its
  browser-free session. Unresolved refusals retain the existing cooldown,
  and only the server closes the borrowed solver.
- Added a live stdio MCP recovery probe. On 2026-11-06 the Linux image
  recovered real 206 refusals twice, in 14.79 and 15.44 seconds. Native macOS
  returned the correct product directly; native recovery remains unverified.

## 3.8.11 (2026-11-05)

Requires wafer 0.7.13.

- **wafer 0.7.13** reports the platform version as Chrome does: an empty
  `Sec-CH-UA-Platform-Version` on Linux (it sent the kernel's, `7.0.0` in the
  image, which no Linux Chrome sends) and the Windows API contract version on
  Windows (it sent the OS build).
- **Home Depot's data gateway is asked from the page being read.** Every
  product, listing, review and store read sent homedepot.com's root page as
  its Referer; it now sends the page being read (a followed keyword redirect,
  its target), which is also where wafer clears Akamai's check when it routes
  a refused call through the browser. In the Linux image a product page's
  clearance carried to the gateway and the root's did not (2026-11-05).
- **A refusal wafer raises holds the gateway too.** The gateway is held for
  10 minutes (doubling) after Akamai refuses it, so reads fail at once
  instead of going back into the refusal. That held only for a refusal wafer
  returned; one it raised (a 429 after its retries, an unsolved challenge)
  went through unheld. Both now hold, with the edge's own message.
- **DuckDuckGo's "No results found" is no longer taken at its word twice.**
  3.8.10 asked page 1 once more when DuckDuckGo said it found nothing, and
  let a second empty answer stand. On 2026-11-05 it gave that answer to every
  query for minutes on end, so a search reported "No results found" and
  Google's fallback stopped there. Two such answers are now DuckDuckGo's
  failure: an explicit DuckDuckGo search says so, and the fallback goes on to
  Brave.
- **Search snippets keep their spaces.** DuckDuckGo bolds the query's terms,
  and its snippets lost the spaces around every one ("ExploreRust'sborrowchecker
  and learn"). Brave's had the opposite fault, a space before punctuation after
  a bolded term and inside paths ("syntax .", "Lib/ asyncio /queues.py").
  Both now keep the page's own spacing.

Known issue, open with wafer: from the Linux image, homedepot.com's gateway
has refused product reads since 2026-11-05 (Akamai's 206 "Generic errors" on
the first request) while macOS reads them; the error names the refusal.

## 3.8.10 (2026-11-04)

Requires wafer 0.7.12.

- **Large pages no longer time out in the Linux image.** Every parse runs in a
  disposable worker process, and each worker imported BeautifulSoup,
  markdownify, PyMuPDF and wafer for itself before doing any work: about 1.8 s
  per worker in the image, with three workers per HTML page. An amazon.com
  product page took ~10 s and failed `fetch`'s 10 s default. Workers now fork
  from a server that has those imports already loaded and start in ~0.04 s; the
  same page takes ~4.5 s. Across nine page types (Amazon, news, GitHub, a
  Teamtailor board, Vacuum Wars, a PDF, an RSS feed, JSON, Google and DDG
  search) a fetch in the image is 2-7 s faster.
- **A pinned shop currency now survives the browser fallback.** wafer 0.7.11
  carries the currency cookie into the browser, but a challenged request
  rotates and retires its session before failing, which empties the jar, and
  `fetch` pinned the cookie only once per session. The render that follows a
  challenge, and a same-host redirect after a rotation, went out in the IP's
  currency. The pin now goes on before every request. The AliExpress product
  tool's browser fallback (used when MTop fails) sent no pin at all and now
  renders in `SHOPPING_CURRENCY` like MTop does.
- **costco.com searches work again.** Its catalogue is behind Kasada, and wafer
  now has the site's own page sign a refused call in the browser; fetchaller
  never gave its Costco session the browser, so every costco.com search was
  refused. It now does: 3-9 s per search on macOS, 15-25 s in the Linux image,
  so give it `timeout=60` there. Kasada's verdict on the image's browser can
  move, as eBay's does: on 2026-11-04 it passed every cold search there until
  mid-morning, then refused the signed call twice running (wafer 0.7.12) while
  macOS kept passing; the error names the refusal. Kasada refused even the
  page's own signed call from a browser on UTC; wafer now runs a browser that
  would inherit a UTC clock on Europe/London, which it accepts, so the image
  needs no `TZ`. A `TZ` that names UTC is kept, and the error then says to
  change it. A search
  that runs out of time before the browser has signed it now says to raise the
  timeout, and no refusal claims the call was signed. A Costco read's calls
  now share the caller's one timeout instead of taking the whole of it each,
  which overran `fetch`'s own timeout and cut the browser off mid-solve; the
  fallback to Costco's older search service shares it too, so a late refusal
  keeps its reason instead of ending in a bare "timed out".
- **homedepot.com pages read again in the Linux image.** On wafer 0.7.10 and
  0.7.11 the browser's solve there ran to its ~142 s budget and failed:
  wafer set Chrome's languages in a way no stock Chrome does, which
  homedepot.com's Akamai refuses from Linux. wafer 0.7.12 sets them as Chrome
  does, and a cold `/c/` page read in 18.8 s (2026-11-04). Products, search
  and category listings come from the site's gateway and were never affected.
- **Costco's location lookups no longer fail after a costco.com search.** The
  browser that signs a search brings back the page's consent cookie, and
  Costco's location service refuses any request carrying it. On the shared
  session (and the shared cookie cache, across restarts) that broke every
  costco.ca search straight away and every costco.com search once its six-hour
  location cache ran out. The service calls now carry no cookies, as the
  site's own page sends none.
- **The image's browser is Chrome 157 (was Chrome for Testing 154).** wafer
  now presents Chrome 157, and a session that solves anything in the browser
  takes on the browser's version, so the two must match. In alternating runs
  eBay's Akamai refused Linux clients claiming 154 and served ones claiming
  157: with 154, every cold eBay search from the image failed the 10 s default
  (0 of 6); with 157, 5 of 6 passed in 5-8 s (2026-11-03). eBay's verdict
  has moved since for both wafer versions: on 2026-11-04 a cold eBay search
  from the image passed the default 1 of 4 on wafer 0.7.12 (before release)
  and 1 of 4 on 0.7.11 (which twice returned eBay's challenge page as the
  result), and searches the browser cleared took 15-28 s. At `timeout=60`
  0.7.12 passed 3 of 3 cold searches there (6.5-20 s), where 0.7.11 returned
  the challenge page 2 of 2. Give eBay `timeout=60` there; the error says so
  when the default runs out.
- **DuckDuckGo's false "no results" is asked again.** DuckDuckGo sometimes
  answers an ordinary query ("python asyncio tutorial") with its own "No
  results found" page, and fetchaller reported 0 results: 2 of about 25
  searches on 2026-11-03, with 10 results on the next ask. Page 1 is now asked
  once more, with the usual six-second spacing, before an empty answer stands.
- **A challenge that used up the timeout says to raise it.** "Try again" was
  the whole advice, and trying again with the same 10 s fails the same way when
  a browser solve takes 20-45 s. With a browser available and the budget spent,
  the error now says to retry with a larger timeout.

## Earlier releases

- **3.8.9** (2026-11-03): `get_indeed_job` reads postings from the page's own data; Home Depot reviews; Alibaba `/` and `_` queries; costco.com names its Kasada refusal.
- **3.8.8** (2026-11-02): shop currencies (`SHOPPING_COUNTRY`/`SHOPPING_CURRENCY`), UK AliExpress search, Amazon marketplace currency and decimals, reliable Alibaba search; wafer 0.7.11.
- **3.8.7** (2026-10-31): Reddit threads, comments and profiles over the app's GraphQL; wafer 0.7.10.
- **3.8.6** (2026-10-25): unified `search` tool; wafer 0.7.9.
- **3.8.5** (2026-10-09): wafer 0.7.7.
- **3.8.4** (2026-10-08): wafer 0.7.6; Home Depot pages in the Linux image; Home Depot gateway refusals fixed.
- **3.8.3** (2026-10-07): Home Depot without a browser; Costco catalogue search; wafer 0.7.3.
- **3.8.2** (2026-09-28): wafer 0.7.0 Reddit app route; strict Reddit gate passable again.
- **3.8.1** (2026-09-26): wafer 0.6.2; FCC filings render again.
- **3.8.0** (2026-09-25): Teamtailor boards; Facebook Marketplace search restored; wafer 0.6.1.
- **3.7.0** (2026-09-12): GC Jobs; Ashby hosted-board fallback; Vacuum Wars routing.
- **3.6.4** (2026-09-11): Vacuum Wars verified against the live site.
- **3.6.3** (2026-09-07): RedFlagDeals cleanup fixes.
- **3.6.2** (2026-09-07): RedFlagDeals threads readable again; wafer 0.6.0.
- **3.6.1** (2026-09-07): realtor.ca loads its front page first.
- **3.6.0** (2026-09-07): gojobs, Job Bank and Indeed boards; wafer 0.5.0.
- **3.5.4** (2026-08-08): UniFi specs from the page payload.
- **3.5.3** (2026-08-08): truncated listings count what they dropped; aartech.ca.
- **3.5.2** (2026-08-03): job location subdivision implies its country.
- **3.5.1** (2026-08-03): job tools report the pool examined.
- **3.5.0** (2026-08-02): job tools' `limit` sizes output only; scoping fixes.
- **3.4.1** (2026-08-02): job-board reporting fixes.
- **3.4.0** (2026-08-02): eight tech-careers tools; wafer 0.4.8.
- **3.3.4** (2026-07-31): wafer 0.4.6.
- **3.3.3** (2026-07-31): version bump.
- **3.3.2** (2026-07-31): MCP endpoint URL accepted as OAuth resource indicator.
- **3.3.1** (2026-07-30): Reddit read anonymously only; credential path removed.
- **3.3.0** (2026-07-29): request-handling hardening.
- **3.2.4** (2026-07-26): DNS false blocks, silent search failures, Docker solver fixed.
- **3.2.3** (2026-07-19): wafer 0.3.3 for the Reddit cold-session fix.
- **3.2.2** (2026-07-18): SSRF hardening; cache and queue fixes; faster HTML path.
- **3.2.1** (2026-07-18): wafer 0.3.2 APIs; secondary-fetch SSRF hardening.
- **3.2.0** (2026-05-11): Ashby and Gem board-index APIs; dependency upgrades.
- **3.1.1** (2026-04-05): wafer 0.2.0.
- **3.1.0** (2026-02-26): wafer replaces curl_cffi.
- **3.0.0** (2026-02-10): generic forum support and site-specific cleanup.
- **2.1.0** (2026-02-03): rewritten from Node.js to Python.
