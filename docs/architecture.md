# Architecture

## fetchaller vs wafer

**fetchaller-mcp** and **wafer** (`~/code/wafer`) have a strict separation of concerns:

- **wafer** owns ALL HTTP transport and anti-detection: TLS fingerprinting, bot challenge detection, challenge solving (inline + browser), cookie caching, fingerprint rotation, retry/backoff, rate limiting. Fetchaller calls `session.get(url)` and gets back a response — it never knows or cares how wafer bypassed protections.

- **fetchaller-mcp** owns ALL content processing and MCP tooling: takes raw HTML/JSON/PDF from wafer and turns it into clean markdown for LLMs. Site-specific CSS selectors, BeautifulSoup cleanup, regex post-processors, HTML→markdown conversion, PDF extraction, JSON-LD extraction, search result parsing, response caching, MCP tool definitions.

Content-type dispatch in `src/fetchaller/tools/fetch.py` handles: `application/json` (as-is), `text/plain`/`text/csv` (as-is), XML/RSS/Atom (feed-parse then markdown, or raw XML fallback), `application/pdf` (text extraction via pymupdf), HTML (site dispatch → markdown, or raw with `raw=true`), `image/svg+xml` (returned as raw XML text), other `image/*` (metadata summary — type, filename, size, dimensions for PNG/GIF/JPEG/WebP, Last-Modified, ETag), and any other `text/*`/`application/javascript` (raw text). Everything else returns an "Unsupported content type" error. The header is sniffed against the body before any of that dispatches (`sniff_content_type`), because S3/CDN-hosted files carry whatever type the uploader's tooling sent — reolink serves its spec-sheet PDFs as `multipart/form-data`. A file signature (`%PDF-`, PNG/JPEG/GIF/WebP/BMP headers) overrides the declared type outright; a leading `<!doctype html`/`<html`/`<?xml`/`<rss`/`<feed` is weaker evidence and only fills in for a declared type nothing above can dispatch on, so an honest header is never second-guessed. Normal Reddit URLs are a deliberate pre-dispatch exception: they are mapped to bounded structured requests and compact-rendered; caller-selected `.json` remains JSON. Over-budget JSON keeps a whole-scalar structural prefix and an explicit `_fetchaller_truncated` marker, rather than returning a syntactically broken slice or silently changing an upstream value; `offset` reads on from there (see below).

**Excel workbooks** (`content/xlsx.py`): `.xlsx`/`.xlsm`, by type or by a zip naming `xl/workbook.xml` whatever the type says, are converted in a worker to `{"sheet_rows"?: {"<sheet>": <rows>}, "sheets": [{"name", "hidden"?, "not_given"?, "hidden_rows"?, "hidden_columns"?, "units"?: {"<column or cells>": "<unit>"}, "rows": {"<row number>": [cells]}}]}` and then handled as a JSON answer (budget, `offset`, kept parts). `sheet_rows` lists the sheets of a workbook that has several, so a cut answer shows what is still to come. A cell states what Excel shows and a number stays exact: the format section Excel would pick turns dates into ISO text (to the millisecond), elapsed times into `H:MM:SS`, percentages into text with all their digits (`"6.28%"`) and digit masks into `"012-34-5678"`; anything else is the number. What only the format shows is named in `units`: a currency sign or unit (`"$"`), thousands shown without a word for them (`"1000 shown as $1"`), a number above 0 shown like a negative one (`"1 shown as (1)"`) and words in a number's place (`"0 shown as n/a"`). It is named by column when every number in the column has it (a 0 shown without one aside), else by the cells that have it (`"A34:A46": "$"`), because one stray unit would relabel its neighbours; after 50 changes in a column the unit goes into the cell (`"51 CAD"`). A number scaled with a word (`0.0,,"M"`) is given as stored, without the word. A formula with no stored result gives its text, and so does a 0 beside a formula in a workbook that asks to be recalculated on load; a cell that shares a formula names the cell that has it. Hidden rows and columns are given and named. `not_given` counts what a sheet holds besides its rows (notes, pictures, charts, text boxes, link addresses, embedded files) and marks a chart sheet; merged ranges are not mentioned. A part that starts inside a sheet does not repeat its name or units, and one that starts inside a row (a pointer such as `/sheets/0/rows/8/3`) starts at that column. The bytes are untrusted: 256MB decompressed and 50MB of JSON at most, DOCTYPE refused, no tree built. Old `.xls`, `.xlsb`, `.ods` and password-protected files are refused by name; text under an Excel type (a CSV export, an error message) is returned as text, read as UTF-16 by its mark, UTF-8, the charset the server names or Windows-1252; `raw=true` leaves a workbook an unsupported type.

**The rule**: fetchaller never implements bot solving, impersonation,
challenge detection, or cookie management.

A blocked *page* is not always a blocked *read*. homedepot.com answers every
page but its home page with an Akamai challenge unless a browser has run the
sensor script, and passing that is wafer's. But the page's data comes from the
site's own federation-gateway GraphQL, which usually answers plainly, so
`src/fetchaller/homedepot/` reads that instead — finding a request is content
work. Pages with no such source (`/c/` articles) still go through the HTML path
and wafer's browser solver, which clears the challenge on macOS (wafer >= 0.7.3), returning the server's own document. The Linux image cleared it from wafer 0.7.6 (WebGL on SwiftShader where there is no GPU; Akamai refused Mesa's llvmpipe), but on 2026-12-10 homedepot.com refused every local Docker container on the Mac, native arm64 and stock Chrome included, on its first document, and on 2026-12-24 GitHub's Linux runners read an article 1 of 10 times; the deploy host has not been measured. The gateway session has no `cache_dir`: wafer's cookie cache holds solver cookies, and a failed solve's flagged Akamai cookies, carried into gateway POSTs, got the gateway refused (HTTP 206) for ~20 minutes at a time.

Home Depot gateway operations receive the server's audited, egress-guarded
solver too. wafer recognizes the 206 API refusal, solves on the caller's
product-page Referer and retries the original HTTP POST with its cookies.
The gateway session has no disk cache, remains separate from Canada's
browser-free session, and borrows the solver without closing it. Failed
recovery retains the existing gateway cooldown.

fetchaller injects wafer's shared `BrowserSolver` into sessions and, when
configured, launches it once during startup readiness preflight. All challenge
behavior remains inside wafer.

### Challenge fallback: `get()` then `render()`

wafer solves WAF interstitials two ways and they do **not** have the same
reach. `get()` runs the inline/native/solver path; `render()` navigates in the
browser, solves in place with the same per-WAF handlers, then re-captures the
page. So `tools/fetch.py` retries a `ChallengeDetected` GET through
`session.render()` before reporting failure (`_render_after_challenge`).

Measured on `support.lutron.com` (Imperva): `get()` raised even with a real
system-Chrome solver attached, while `render()` returned 200 and the article.
The underlying cause was a wafer bug — `imperva_embedder` sent the reese84
solve to a *sibling* host (`www.lutron.com`, a different Imperva site that
never challenges), so the solve earned useless cookies and failed while
reporting success. Fixed in wafer 0.4.8, which solves in place when the
challenged host serves the sensor itself.

The fallback is kept regardless, because the asymmetry is general and not
Imperva-specific. Constraints, each load-bearing:

- **GET only.** A render is a navigation and cannot carry the caller's method,
  body or headers, so replaying a POST would send something never asked for.
- **Requires a browser solver**, and respects the remaining deadline.
- **The final-host check still runs on the rendered response.** A solve can
  surface a host that was never validated, so render's result is not trusted
  any more than a normal one.
- **Falls through to the original challenge error** when render does not help,
  so a genuinely unsolvable site still reports the challenge rather than a
  second, less useful error.
- **Skipped where wafer's browser has already answered** (`_render_cannot_help`):
  a block (`RequestBlocked`), and any challenge whose `browser_outcome` (wafer
  >= 0.7.18) is `"refused"`, meaning wafer's browser loaded the URL and the
  site refused it, so a render would repeat that visit. `"cleared"`,
  `"other_page"` and `"failed"` still render. With no outcome reported, the
  challenge type decides: `cloudflare_block`, `akamai` and `akamai_denied`
  skip, except an Akamai API refusal (HTTP 206), which wafer may have solved on
  the caller's page. `_AuditedBrowserSolver` names wafer's `report` keyword, or
  wafer would report no outcome through it.
- **The rendered document carries the session's `add_cookie()` cookies**
  (wafer >= 0.7.11), so a display preference the session sends
  (`shopping_locale.py`: a shop's currency) holds in the rendered page. Up to
  0.7.10 the browser started without them, the page came back priced by the
  IP, and the browser's cookie replaced the session's. WAF clearance cookies
  are never carried in. A fingerprint rotation or session retirement still
  starts an empty jar, so the preference is re-added before every request
  (`_pin_shop_locale`), this render included: the `get()` that raised the
  challenge had already rotated twice and retired the session, so the jar
  render starts from is empty. Pinned once per session, the fallback went out
  in the IP's currency (verified 2026-11-03 on an emptied jar: 213 £ prices
  re-pinned, 230 CA$ without).

**The converse rule**: escalate to wafer only when something is actively
*blocked*. Working out an endpoint's shape — reading bundles, guessing a
required field, telling one JSON blob from another — is content analysis, and
belongs here. `src/fetchaller/discovery/` does it by observing a page in a
browser and replaying what it saw. That package was first built inside wafer and
discarded: 39% of it was content analysis, it added zero bypass code, and none of
the seven boards it was validated against needed a challenge solved. See
`docs/spa-discovery.md`, and `wafer-feedback.md` for the record.

### Reddit read path

Mapped normal-URL `fetch` calls, `browse_reddit`, and `search_reddit` share the
server's `RedditRequestQueue`. It sends one read at a time and keeps a line per
allowance (JSON reads, GraphQL reads, web pages), so a read waiting for one
never holds up the others. A 429 holds its own allowance; a 403 holds all three.
The next read goes only when the last one's caller has its answer, so a refusal
also holds the reads already waiting; a caller that has to await anything before
it can set the hold does that inside the queued read. Paths on `api.reddit.com`
and `oauth.reddit.com` count as JSON reads with or without `.json`.
Reddit's `x-ratelimit-*` headers name the real allowances, which belong to the
app token every server on one `WAFER_CACHE_DIR` shares, per fixed ten-minute
window; on 2026-12-21 a JSON read cost three units of 100 (about 33 reads) and a
GraphQL read one of 550. Until a response has named one, the queue counts its own
reads: 100 in any ten minutes, bursts included
(`REDDIT_MAX_REQUESTS_PER_MINUTE`, default 10, is the ten-minute average; a lower
one also caps all reads together). From 80 (`REDDIT_PROACTIVE_THRESHOLD`, default
8) reads go out six seconds apart. A read whose turn falls after its timeout
fails at once, saying when the next can go; the three tools default to 30 s for
Reddit, which fits a thread's two reads at that spacing. When the
window is spent, the token endpoint fails or Reddit does not answer, wafer
(>=0.8.5) raises, and the read ends as a rate limit with the seconds left, a
missing app token or a failed connection. Only a token Reddit itself refuses
still sends JSON reads by the web route, which refuses most of them; that 403 is
reported as the missing token, not as Reddit's answer about the read. Every read
is logged out, on one long-lived `wafer.AsyncSession`. wafer >=0.7.0 serves the JSON reads through
Reddit's Android app API on an anonymous install token it mints and caches
itself, honouring the API's `x-ratelimit-*` headers, and serves HTML (and any
read the app route cannot take) through the web route's browser-free anonymous
cookie bootstrap. fetchaller holds no Reddit credential: no account, no user
token, no client ID; the session carries no `Cookie` or `Authorization`
header, which would make wafer treat reads as account requests and skip the
app route. fetchaller never parses a verification challenge. Direct/library
`fetch_url` calls without the injected queue use the process-wide Reddit domain
limiter. Caller-selected `.json`, `raw=true`, and unmapped HTML fallbacks still
use the generic fetch path and its Reddit domain limiter. On that path a page
Reddit answers with its own "Server error" template and a 2xx status (seen once
on `/premium/`, 2026-09-28) is returned as an error, never rendered as content
or cached.

Every mapped route is an anonymous read; fetchaller has no Reddit credential
path of any kind. Routes Reddit serves only to a logged-in account -- exact
moderator rosters and account-private upvoted/downvoted activity -- return an
explicit account-gated error. No roster, vote count, or wiki page is ever
inferred or reconstructed. Anonymous roster pages are merged until Reddit
removes its cursor; invalid/repeated cursors or the bounded page cap are
explicit errors, never silent truncation.

JSON reads use the exact HTTPS `api.reddit.com` transport origin; canonical
route identity and emitted links remain on `www.reddit.com`. Anonymous safe-equivalent redirects from
either public Reddit origin are normalized back to the API origin, charge every
hop to the shared queue, and share the original deadline. Authenticated reads
reject every redirect. Missing locations, unrelated origins, loops, and excess
hops fail closed.
Reddit's exact nonexistent-subreddit redirect to its JSON community search is
mapped directly to a not-found content state instead of returning search noise.

Reddit removed Post Collections in 2024; their metadata endpoint now answers
HTTP 500, and fetchaller reports that answer. The same goes for the other
retired surfaces: gilded listings (400, a structured 403, 404, or a redirect to
the profile) and the gold-only communities directory (a redirect to the premium
one). All three were rebuilt from Wayback snapshots until 3.8.3; that was
removed, because a retired Reddit feature is answered the way Reddit answers
it, never reconstructed from an archive.

For normal public URLs, fetchaller validates the path shape, builds a bounded
`www.reddit.com/*.json` request (or the GraphQL/page read below where JSON is
refused), and renders only fields visible/useful to a public reader. Profile roots use five independent public sources under one
deadline: profile, overview, trophies, public multireddits, and moderated
communities.

#### Reads Reddit serves logged-out clients only over GraphQL

Since about 2026-10-20 Reddit answers a thread and its comments
(`/comments/<id>`, `/r/<sub>/comments/<id>/...`), every comment stream
(`/r/<sub>/comments`, and the sitewide one), `/api/info`, `/api/morechildren`
and `/user/<name>/about` with its network-security 403 for every logged-out
client -- the app's anonymous token, an established web session and a fresh
Chrome alike. wafer 0.7.10 raises `wafer.RequestBlocked` for them at
once. It subclasses `ChallengeDetected`, so `fetch_reddit_json` catches it
first: a refusal is Reddit's answer about that read, never the transient
session gate, and it is not retried and backs off nothing else. The Reddit
app reads the same data as persisted GraphQL operations POSTed to
`gql-fed.reddit.com`, which wafer carries on its app route and returns as is
(`fetch_reddit_graphql`). Choosing the operation and translating its answer
is content analysis, so it lives in `content/reddit_graphql.py`; every
converter emits the REST shape the renderers already read, from fields
GraphQL actually returned (`_fetchaller_reddit_provenance: "graphql"`).

| Read | Source now |
|---|---|
| Thread post | `/by_id/t3_<id>` (REST, still served) |
| Thread comments | `PostComments` forest, at most 200 comments per read whatever `count` asks; a permalink is `focusedCommentContext` with `context` as `numParents` |
| "Load more" | the forest's opaque cursor as `after` on the thread URL; that page heads itself from the forest's title instead of re-reading the post |
| Comment order (`fetch` `redditSort`, or `?sort=` on the URL) | `sortType`: `best` (default) is the API's `CONFIDENCE`; `top`, `new`, `old`, `controversial`, `qa` map one to one, and a URL may also say `random` or `live`; all were checked live and Reddit echoes the sort it applied |
| More than one read's worth (`fetch` `redditComments: "more"`) | the same cursors followed automatically: the top-level page first (up to 200 a read), then nested reply stubs in reading order (about 25 a read), up to 5 extra reads, stopping when `maxTokens` is full or the caller's timeout is near |
| Pinned post (`about/sticky`) | its REST redirect, then the thread it names |
| `/by_id` with comments, `/api/morechildren` | `LiveCommentsByIds` (one batch), merged with the posts in the asked order; missing IDs are named |
| `/by_id` with one post | `/by_id` (REST, every field) |
| Several posts at once: `/by_id` lists, related-post details, collections | `PostsByIds` (one batch): `/by_id` refuses a list of posts, and `/api/info` refuses even one |
| Profile details (`about`, profile root, user directory) | `UserProfile`; an account with no profile is dated by `GetMatrixChatUsersByIds`' `cakeDayOn` |
| Comment streams | none: reported as Reddit's refusal, never as an empty stream |
| Post search (`search_reddit`, `/search/`, `/r/<sub>/search/`) | `SearchPosts`: sort plus `time_range`; `search_reddit` joins the words with `AND` for any sort but relevance (`every_word_query`), since Reddit otherwise matches any of them, and sends a query already in Reddit's own syntax, like a search URL's, as typed; `subreddit_names` (`a,b` for `r/a+b`) and `nsfw` filters; `AdPost` nodes dropped; a restricted search errors unless `feedMetadata.appliedFilters` or `appliedState.filters` names the restriction (since 2026-12-19 the first omits it from some answers) and every post is from that community; opaque base64 cursor |
| A post's other discussions (`/duplicates/<id>`, refused; seen 2026-12-24) | `/by_id` for the post, then `SearchPosts` for `url:"<its link>"`, keeping only results with that link (`post_link_key`: share codes dropped, what names the page kept) and leaving out the post itself. The search matches words, so a repository's link also finds its issue pages: the output counts what was left out and links the search. A crosspost carries the original's link, so it is found too, and `crosspostRoot` marks it (`crossposts_only`). The quotes matter: a link with parentheses finds nothing without them. A text post, or a crosspost of one, has no link: `/by_id` gives Reddit's count of its crossposts, and unless that is 0 the list is reported as refused |
| Community / account search (`type=sr`, `type=user`) | `/subreddits/search.json`, `/users/search.json`; a mixed `type=` is one read per kind, with no shared cursor |
| `/r/<sub>/new`, `/rising` | `SubredditFeedSdui` post ids (`PostPreviewComponent.id` since December 2026, `CellGroup.groupId` before; ads and carousels dropped; a page of only unknown elements is an error) hydrated by `PostsByIds`; ~7 per read, pages followed while the deadline allows; `endCursor` is base64 of the last fullname, so `after=t3_` carries over |
| Wiki page | New Reddit's rendered page (`main div.md.wiki`, "Last revised by"), converted to Markdown |
| Wiki revisions of a page | New Reddit's `WikiPageRevisionsV2` (CSRF cookie from the page), paged by `after` |
| A subreddit's `randomrising`, `r/a+b`, wiki discussions, old wiki revisions and diffs, all-pages revisions | none: reported as Reddit's refusal, naming what is still readable |

Thread limits are derived from `maxTokens` (`count` 5–500, `maxDepth` 1–10),
then the final character budget is enforced at whole-section boundaries.
Reddit returns at most 200 comments per `PostComments` read (measured at
`count` 500, 1,000 and 2,000; `truncate` changes nothing) and fills them
breadth-first, so a wide thread reaches fewer levels than its `maxDepth`; the
cursors carry the rest, and `redditComments: "more"` follows them. A
`DeletedComment` node carries no id (the app's fragment selects none), so the
forest is placed by depth and a deleted comment's id is recovered from a
reply's `parentId`; one with no replies renders without a permalink rather
than with an invented one. What GraphQL
does not expose is left out, never defaulted: a comment's
`controversiality`, and an account's email-verified, Premium and suspended
flags (`UnavailableProfileReason` has no suspension value). REST's thread
display toggles (`threaded`, `showmore`, `showedits`, ...) have no
`PostComments` variable and are not sent. An explicit `.json` thread URL is
reported as refused and never reaches the browser. The persisted hashes are
the 2026.44.0 app's (`SearchPosts` and `SubredditFeedSdui`: 2026.47.0's); a retired one answers `PersistedQueryNotFound`, which
surfaces as an error naming the operation.

**When an operation stops working** (`PersistedQueryNotFound`, or a new field
is needed), take the current hash and query document from the app itself.
The 2026.44.0 app ships 382 query operations, 2026.47.0 385.

1. Download the current `com.reddit.frontpage` bundle from APKMirror with
   wafer (it handles APKMirror's Cloudflare), into its own empty directory.
2. `unzip` it, then `jadx --no-res -d out base.apk`.
3. Find each operation class with `grep -rl 'return "query '`. In that class,
   `name()` returns the operation name, a 64-hex string is the persisted-query
   hash, and the `query ...` string shows its variables and response shape.
   Enums the answers use (`CommentSort`, `CommentCollapsedReason`,
   `RemovedByCategory`, `DistinguishedAs`, `UnavailableProfileReason`) are in
   `com/reddit/type/`.

Send only the persisted operation (`extensions.persistedQuery`), never query
text: the app never sends it. Older hashes have kept working for other
clients, but re-check one as soon as it answers `PersistedQueryNotFound`.

The wiki page index is the one structured HTML-first route:
`/r/{subreddit}/wiki/pages.json` is no longer readable anonymously, while canonical
New Reddit server-renders the public tree under
`/r/{subreddit}/wiki/pages/`. Fetchaller reads that exact same-origin document
through the durable Reddit session and queue, accepts only the named
`#wikis-right-rail-container .page-tree` inside a matching
`community_wiki`/`subreddit_wiki` page, and rejects challenge shells, error
shells, foreign links, malformed paths, and empty trees instead of reporting
zero pages.

Communities without that New SSR tree, or whose exact anonymous HTML route
returns an unstructured 403, fall through without transport backoff to New
Reddit's own logged-out page tree: a `WikiPageRevisionsV2` POST on the fixed
`https://www.reddit.com/svc/shreddit/graphql` route, authorized only by the
`csrf_token` cookie the same anonymous session already holds. This is the route
the wiki UI itself uses, so the page index needs no OAuth scope and no browser.
The reply is accepted only when it stays on that exact route, returns
`application/json`, carries no GraphQL `errors`, and describes the requested
community (`__typename`, `name`, and `prefixedName` must all agree). Every node
must agree with its own path: `name` is the last path component, `parent` is the
remaining prefix, `depth` is the component count minus one, components are safe,
and paths are unique. Namespace parents (`isPagePresent` false) are excluded
exactly as Reddit's own index excludes them; a valid tree with no present pages
renders zero pages, while any structural disagreement is an explicit error.

There is no credentialed fallback for the wiki index: the SSR tree and the
anonymous `WikiPageRevisionsV2` route are the entire contract, and an
unavailable tree is an explicit error.

The renderer reports Reddit's returned `score` as the public fuzzed score and
`upvote_ratio` only when present. It never derives separate upvote/downvote
counts. It preserves post/comment Markdown, outbound and discussion links,
gallery order, native video URLs, oEmbed provider/title, crosspost source, poll
vote data, NSFW/spoiler/locked/archived/deleted states, and useful URLs embedded
in rich comments. Private, quarantined, banned, and not-found responses are
mapped from Reddit's structured reason without treating those content states as
transport failures or queue-wide backoff events.

Compactness is a bounded-output property, not a parity tradeoff: the renderer
keeps complete sections and explicit omission/continuation markers. Published
size claims require a checked-in reproducible corpus and raw outputs.

## Content Processing Architecture

`src/fetchaller/content/` handles HTML→markdown conversion:

- **`html.py`** — Generic pipeline + dispatch. Universal junk selectors (nav, footer, ads, cookie banners, modals), markdownify conversion, whitespace cleanup. Dispatches to site modules based on URL. Includes generic JSON-LD Product fallback for sites without dedicated modules. Replaces two of markdownify's patterns (`re_newline_whitespace`, `re_pre_rstrip`) with ones that match the same text: the library's start again at every space of a run, so a page with 200,000 spaces in a row ran out of time and was lost.
- **`amazon.py`** — Amazon (all TLDs): CSS selectors, soup cleanup, regex post-processors. Covers .com, .ca, .co.uk, .de, .fr, .it, .es, .co.jp, .com.au, .in, etc.
- **`github.py`** — GitHub: CSS selectors, soup cleanup, regex post-processors, URL transforms, file tree extraction, issue/PR/discussion extraction from embedded JSON.
- **`reddit.py`** — Reddit: strict hostname recognition; canonical
  `www.reddit.com` URLs; public thread/listing/search/profile/about/rules/wiki
  structured mapping (JSON plus the canonical SSR wiki page tree);
  comment-boundary token budgeting; compact post, nested-comment, rich-media,
  poll, and access-state renderers. Explicit `.json` stays raw and `raw=true`
  uses canonical New Reddit HTML.
- **`hackernews.py`** — Hacker News: CSS selectors, table unwrapping, story block reformatter.
- **`medium.py`** — Medium: CSS selectors (data-testid), source param stripping, post-article block removal. HTML-based detection for unknown custom domains.
- **`huggingface.py`** — Hugging Face: data-target CSS selectors, filter tag/button soup cleanup, regex post-processors.
- **`stackoverflow.py`** — Stack Overflow / Stack Exchange: CSS selectors, soup cleanup, regex post-processors. Covers all SE network sites.
- **`redflagdeals.py`** — RedFlagDeals forums: RFD-specific CSS selectors, soup cleanup, regex post-processors.
- **`forums.py`** — Generic forum support (XenForo, vBulletin, phpBB, Discourse). Listings on listed XenForo/phpBB/Discourse hosts read as their RSS/Atom feeds (vBulletin has no rewrite), autodiscovery that never replaces a thread, feed parser, HTML fallback with generic CSS selectors.
- **`wikipedia.py`** — Wikipedia: CSS selectors for edit buttons, navboxes, TOC, reference lists.
- **`chatgpt.py`** / **`chatgpt_answer.py`** / **`chatgpt_layout.py`** / **`chatgpt_codex.py`** — ChatGPT share links: a conversation, a chat from Codex, a single answer, a research report, a picture, a canvas or a scheduled task from the site's own JSON, since the pages are drawn in the browser. Markers become numbered sources, links and pictures; the cards and rows of newer answers become lines. See `docs/site-apis.md`.
- **`claude.py`** — Claude links: an artifact as text (`raw=true`: its source) or a shared conversation with the artifacts made in it, from the site's own JSON and, for newer artifacts, the host that serves them. **`claude_types.py`** writes the ones made from Claude's own types (documents, slides, designs) as Markdown, in a worker process. See `docs/site-apis.md`.
- **`shared_chat.py`** — What the readers of ChatGPT's and Claude's links share: `Shared`, which holds a conversation's messages and sources apart and cuts a long one between messages (`page`), and how messages, sources, code blocks and links are written. Words of a message that look like another message's label are marked.
- **`alibaba.py`** — Alibaba.com: CSS selectors, embedded JSON extraction (`window.detailData`, `window.__page__data_sse10`), soup cleanup.
- **`aliexpress.py`** — AliExpress: CSS selectors, soup cleanup, regex post-processors.
- **`craigslist.py`** — Craigslist (all city subdomains): CSS selectors, regex post-processors for nav/safety/loading noise. Search URL detection for SAPI intercept.
- **`facebook_marketplace.py`** — Facebook Marketplace URL detection only (`/marketplace/*` paths). GraphQL client lives in `facebook_marketplace/` package.
- **`digikey.py`** — DigiKey (all TLDs): CSS selectors, soup cleanup, regex post-processors. Behind Akamai (wafer handles). HTML fallback when no API key configured.
- **`ebay.py`** — eBay (all TLDs): CSS selectors, JSON-LD product data, the address of the seller's description (`fetch` reads it), search result cards with eBay's notices and next page, soup cleanup, regex post-processors.
- **`molex.py`** — Molex (molex.com): JSON-LD Product extraction (additionalProperty specs), AEM header/nav/account CSS selectors, regex post-processors for nav/About Us boilerplate. CSR site — product specs only available via JSON-LD.
- **`mouser.py`** — Mouser (all TLDs): CSS selectors, soup cleanup, regex post-processors. Behind Akamai (wafer handles). HTML fallback when no API key configured. Its pages ship error messages, dialogs and blank price boxes that stay hidden until a script needs them, so the selectors name each one. The class `hidden` alone is no rule: `hidden lg:block` shows on wide screens.
- **`fcc.py`** — FCC filings (fcc.report, fcc.gov EAS): fix broken nav nesting (lxml absorbs body content into unclosed navbar-collapse div), structured data extraction from frequency authorization / exhibit / application detail tables, CSS selectors for FCC navigation chrome, regex post-processors for boilerplate. Behind Cloudflare (wafer handles via BrowserSolver). fcc.report now 301s to fccid.io (2026-09-25), whose "Security check" page is a click-through that only sets an `fcc_continue` cookie and reloads; wafer >= 0.6.2 solves that gate inline and follows the redirect with one browser solve per host, so the filing renders cleanly through the generic path (verified 2026-09-26); `is_fccid_continue_gate()` remains as a backstop that turns a gate that still gets through into an error rather than the filing.
- **`soylent.py`** — Soylent (soylent.com, soylent.ca): Shopify store cleanup, inventory extraction from `gsf_conversion_data` (product pages only: a collection's lists every product it shows).
- **`vacuumwars.py`** — Vacuum Wars (vacuumwars.com, compare.vacuumwars.com, robotvacs.com): comparison-tool dataset extraction from `window.vwProducts` (the Alpine.js app renders an empty board without it), host routing onto the tool's own uncached front end with a disclosed fallback, tested-vs-listed-only split, colour-variant collapsing keyed on every printed figure, unranked rows kept out of the rank column, leaderboard card de-duplication.
- **`costco/`** (package) — Costco search and category pages, read from the catalogue search the sites themselves call (Google Retail Search behind `gdx-api.costco.com`), with the endpoint, headers, request template and default location taken from each page's own config so a moved service does not silently empty the shelf. Keyword redirects are followed from the catalogue's `redirectUri`; prices and stock are the default warehouse's, named. The older Fusion service is a disclosed keyword-only fallback. The catalogue and location services are called with no cookies, as the site calls them: the location reads on a session with no browser and no cache, the search on one with the browser solver (costco.com's Kasada) and no cache. See `docs/site-apis.md`.
- **`homedepot/`** (package) — The Home Depot. homedepot.com through its federation-gateway GraphQL (products, search and category listings, reviews pooled across variants, stores), because its HTML is behind Akamai's sensor challenge; homedepot.ca through its Angular `hdca-state` transfer state, its search API (following the site's keyword redirects) and its localized price service, which answers only after a page in the same session. See `docs/site-apis.md`.
- **`sitemap.py`** — Sitemaps: gzip bodies (`sitemap-1.xml.gz`: gzip magic bytes at a `.gz` path or under a gzip Content-Type; `.tar.gz` archives are left alone) are decompressed in a worker with a 100 MB cap; the document is streamed and shown 500 rows a page (fitted to the output budget), paged with `#page=N` or `#start=N` fragments on the URL.
- **`food/`** (package, `src/fetchaller/food/`) — Grocery and manufacturer sites. `food/page.py` is the dispatcher: it imports every module in `food/sites/`, and in `shops/` for shops that are not grocers (each registers a `SiteHandler` with a unique name and the hostnames it serves), and `fetch` asks the handlers for the URL's host before the generic path; product, category and search URLs are read from each site's own data with the price's store or region named (a fixed store is the site's own configured default or one in the chain's head-office city, never one a site picked from where fetchaller was tested; where a site picks by the caller's location, the output names its pick). Shared plumbing: `_base` (`SourceError`, deadline-aware pacing, `log`, the session registry), `models` (`FoodRecord`, one name per nutrient; a French-only label keeps its words), `label` (label values), `sites/_http.Transport` (paced, challenge-aware wafer reads), `product`/`listing` (rendering). Pacing waits with `DomainRateLimiter.wait(fail_on_backoff=True)`, so a host on a 429 hold fails the read at once (`BackoffActive`) and a wait the timeout cannot cover fails before it starts. Every `Transport` and reader session registers itself, and the server's shutdown cleanup calls `food.close_all()` once. Readers (`algolia`, `loblaw`, `mercatus`, `kroger`, `ahold`, `kellogg`) hold UPC lookup for the product database (no tool calls it yet) and share limiters with the site modules. A cold read that needs a browser solve or a chain of paced calls outlasts 10 s (up to about 25 s measured), so such a site sets `cold_solve` and `fetch` gives it a 45 s default; the sites are in the timeout rule of `docs/food-sources.md`, with every site, its limits and the checklist for adding one.
- **`ti.py`** — Texas Instruments (ti.com): CSS selectors, document viewer support for lazy-loaded datasheets, inventory placeholder extraction.
Job-board modules (Ashby, Greenhouse, Lever, Gem, Dayforce, Cornerstone, Workday, BambooHR, JazzHR, Teamtailor, HubSpot) follow a shared philosophy: **preserve the source's own structure and vocabulary**. Each company posts differently, so the renderer dumps raw field names, raw enum values, and the platform's own section titles instead of translating them into a uniform "Employment Type:", "Voluntary Demographic Questions:", etc. New fields the platform adds flow through automatically via iterate-and-dump over the raw response. The only opinionated pieces are (1) the `# Title @ Company` header, (2) the `**sourceUrl**:` footer, (3) the `## questions` / `## applicationForm` section dividers, and (4) small per-platform skip-lists for fields that duplicate content we already render (e.g. `descriptionPlainText` when `descriptionHtml` is rendered).

- **`ashby.py`** — Ashby job boards (jobs.ashbyhq.com): CSR SPA. Extracts `window.__appData.posting` + `organization`, dumps every non-empty scalar as `- **fieldName**: value` using Ashby's own keys (`departmentExternalName`, `workplaceType: Hybrid`, `employmentType: FullTime`, `compensationTierSummary`, …). Description HTML rendered as-is (no heading demotion). Application form preserves Ashby's own section titles and renders each field with its raw platform type (`String`, `File`, `LongText`, `Boolean`, `ValueSelect`). Survey forms (EEO/diversity) preserved with their own section titles + descriptions. Falls back to schema.org JobPosting JSON-LD when `__appData` isn't present. Also handles two embed shapes on company career sites: (1) `?ashby_jid=<uuid>` deep-link URLs — org slug extracted from the page's careers-*.js chunk, cached per hostname; (2) `<script src="https://jobs.ashbyhq.com/{org}/embed">` script-tag embeds — slug parsed from the src and the canonical `jobs.ashbyhq.com/{org}` board fetched. Board index reads the public posting-api REST endpoint and, when that answers anything but 200, the hosted board's own GraphQL (`jobBoardWithTeams`) — an org can disable the public API while keeping its board, and the REST 404 alone used to render the SPA title as an empty board. Only a null GraphQL board falls through to HTML; the render says which path it came from.
- **`greenhouse.py`** — Greenhouse job boards (boards.greenhouse.io, job-boards.greenhouse.io) + embeds on company career sites (iframe `boards.greenhouse.io/embed/job_app`, `div#grnhse_app`, `?gh_jid=&gh_src=` query params). Fetches `boards-api.greenhouse.io/v1/boards/{token}/jobs/{id}?questions=true` and dumps the JSON verbatim — each known top-level key (`first_published`, `updated_at`, `requisition_id`, `location`, `offices`, `education`, `employment`) and each `metadata` entry as `- **metadata.{CompanyFieldName}**: value`. Questions rendered in source order with raw field types (`input_text`, `input_file`, `multi_value_single_select`). Demographic block uses Greenhouse's own `header` + `description` HTML. Three entry points in `fetch.py`: direct URL detection (pre-fetch), embed HTML detection (post-fetch), and hostname-derived guess for company sites carrying `?gh_src=` without the board token in markup (e.g. `dropbox.jobs/en/jobs/{id}?gh_src=X` → probes `boards-api.greenhouse.io/v1/boards/dropbox/...`).
- **`lever.py`** — Lever job boards (jobs.lever.co/{company}/{id}): fetches `api.lever.co/v0/postings/{company}/{id}?mode=json` + parses the `/apply` HTML page. Dumps every raw posting field (`categories`, `workplaceType: remote`, `country`, `createdAt`, …) and preserves Lever's own `lists` array titles verbatim (Responsibilities, Required Qualifications, Physical/Cognitive Requirements, …). Application form sections pulled from the `/apply` markup preserve whatever section titles the company set ("Work Authorization Questions", "SMS/Text Messaging Consent", "eeo", …) instead of bucketing into our own categories. Each field rendered with its full HTML-level type hints (`resume`, `input[file]`, `multiple-choice`, `input[radio]`).
- **`gem.py`** — Gem job boards (jobs.gem.com/{board-slug}/{extId}): pure SPA with 4 KB of bootstrap HTML. Hits the unauthenticated Apollo GraphQL endpoint at `jobs.gem.com/api/public/graphql` with the `ExternalJobPostingQuery` operation lifted from the job-board JS bundle (the public schema forbids introspection so fragment field lists are hard-coded). Dumps every non-empty posting field using Gem's own key names (`firstPublishedTsSec`, `locationType: REMOTE`, `employmentType: FULL_TIME`). Nested objects (`job`, `locations`) serialized as inline JSON. Questions rendered with Gem's raw `answerType/displayType` combos (`SINGLE_SELECT/RADIO_BUTTON`, `LONG_TEXT`, `SHORT_TEXT`). Demographic section uses Gem's own `surveyType` as the heading.
- **`dayforce.py`** — Dayforce HCM job boards (jobs.dayforcehcm.com/{lang}/{namespace}/{board}/jobs/{id}): Next.js SPA, but the posting detail page SSRs the full `jobData` into `__NEXT_DATA__` — parses that and dumps every non-empty scalar (`jobPostingId`, `jobReqId`, `createdTimestampUTC`, `hasVirtualLocation`, `postingType`, …) plus `postingLocations[].formattedAddress` and `jobPostingAttributes[]` (e.g. `PayType: Salary`). Description body is split into Dayforce's own `## jobDescriptionHeader` / `## jobDescription` / `## jobDescriptionFooter` sections. Board-listing page only ships `site-info` in `__NEXT_DATA__`; the postings come from a CSRF-protected POST to `/api/geo/{namespace}/jobposting/search`, so the board fetcher GETs the page (for cookies + site-info), GETs `/api/auth/csrf` for the NextAuth token, then POSTs the search. Also handles white-label deployments where companies host the Dayforce Next.js portal on their own domain (e.g. `www.synaptivemedical.com/job-openings`) — `extract_dayforce_canonical_board_url()` reads `runtimeConfig.BASE_URL` + `query.clientNamespace` + `query.careerSiteXRefCode` from the SSR'd `__NEXT_DATA__` and rewrites to the canonical `jobs.dayforcehcm.com/{lang}/{namespace}/{board}` form so the same fetcher works.
- **`cornerstone.py`** — Cornerstone OnDemand job boards (`{tenant}.csod.com/ux/ats/careersite/{cid}/home/requisition/{reqid}` and `.../home`): ~5 KB SPA shell carrying a per-page JWT in an inline `csod.context = {...}` blob along with the regional cloud API base (`us.api.csod.com`, `eu.api.csod.com`, `uk.api.csod.com`, `au.api.csod.com`), `cultureID`, and `corp` tenant slug. Posting fetcher reads the JWT then GETs `services/x/job-requisition/v2/requisitions/{reqid}/jobDetails?cultureId={n}` on the tenant host. Board fetcher POSTs `rec-job-search/external/jobs` on the regional cloud host. Both use `Authorization: Bearer <jwt>` + `CSOD-Accept-Language` headers. Renders every non-empty `jobDetails` field plus the HTML `externalDescription` as markdown.
- **`workday.py`** — Workday "myworkdayjobs" boards (`{tenant}.wd{1-103}.myworkdayjobs.com/[{lang}/]{site}` + `.../job/{externalPath}`): the public pages are SPA shells; the data lives at `/wday/cxs/{tenant}/{site}/jobs` (POST, paginated) and `/wday/cxs/{tenant}/{site}/job{externalPath}` (GET). Board fetcher pages in batches of 20 (capped at 200 jobs) with body `{appliedFacets, limit, offset, searchText}`. Some tenants (e.g. salesforce.wd12) only return `total` on page 1 and zero it on subsequent pages — `total` is locked to the first page's value. Posting fetcher dumps every `jobPostingInfo` field plus the `jobDescription` HTML; layout-only `<span class="WKQ0">` blocks (Workday wraps spacing in 40-char space spans) are stripped before markdownify.
- **`bamboohr.py`** — BambooHR career boards (`{tenant}.bamboohr.com/careers` + `/careers/{id}`): both endpoints return clean JSON unauthenticated — `GET /careers/list` for the board (`{meta:{totalCount}, result:[{id, jobOpeningName, departmentLabel, employmentStatusLabel, location, atsLocation, locationType}]}`) and `GET /careers/{id}/detail` for the posting (`{result:{jobOpening:{...description HTML, additionalInformation, …}}}`). Board renderer groups by `departmentLabel`. Bogus/inactive tenants are detected naturally — BambooHR redirects unknown subdomains to `www.bamboohr.com/` with `Content-Type: text/html`, which fails JSON parse and falls through. Also handles widget embeds via `extract_bamboohr_embed_tenant()`: any HTML page containing `<div id="BambooHR" data-domain="{tenant}.bamboohr.com">` triggers a `/careers/list` fetch on that subdomain.
- **`jazzhr.py`** — JazzHR career pages (`{tenant}.applytojob.com/apply` + `/apply/{id}/{slug}`): the board page is SSR'd (parsed via `.list-group .list-group-item` selectors with optional `.department-heading h3` preceding each group); the posting page carries a full `schema.org/JobPosting` JSON-LD block we render directly. Multi-tenant aggregation: white-label company career pages (e.g. `earthdaily.com/job-openings`) often pull listings from more than one JazzHR tenant via JS — `extract_jazzhr_embed_tenants()` regex-scrapes all `*.applytojob.com/apply` references out of the markup (deduped/ordered) and `render_jazzhr_boards()` produces a single combined document with each tenant as a `##` section. Inactive tenants render as `# {tenant} — Job Board (0 open positions)` (their `/apply` page returns `<title>JazzHR - Inactive Career Page</title>`).
- **`homedepot.py`** — homedepot.com pages on the HTML path (articles, guides, landing pages): strips the header/footer apps and the SEO link block, removes labelled controls (table-of-contents step numbers, See/Show More) and slideshow counters, compacts the breadcrumb and tags, and renders a landing page (`#root.landing-page`) from its `__APOLLO_STATE__` `UniversalLayout`, since its HTML draws only some of its sections. Gateway-read pages never get here; see `homedepot/`.
- **`workatastartup.py`** — Work at a Startup (YC). Every page is an Inertia SPA whose data is the `data-page` JSON, rendered with its raw field names. Dispatch is on the Inertia `component`, never the URL: a posting (`props.job`), the public job list (`JobsV2Page`: title, `totalJobsCount`, the 30 jobs the page carries, role links), a company page (`CompanyV2Page`: the company record, founders, its jobs) and the home page (`HomeV2Page`: jobs and hiring companies, marketing modules skipped). Only postings were read at first, so the other three rendered their `<title>` alone; an unknown component still falls through to HTML.
- **`teamtailor.py`** — Teamtailor career sites, on `{slug}[.{region}].teamtailor.com` or a company's own domain (detected from the page: `teamtailor-cdn.com` assets plus the employee-login link or the footer credit). The board (`/[{locale}/]jobs`) is read from `jobs.json` (id, dates, salary band) joined to `jobs.rss` (department, role, location names, `remoteStatus`) on the posting UUID, because the HTML list stops at 20 without salaries. The two feeds page differently unfiltered (JSON 100 + `next_url`; RSS 100 by default, `page` ignored, `per_page` honoured) than filtered (both 20 a page, no `next_url`, `page=N`), and both modes are walked to the end. Remote status keeps Teamtailor's enum, glossing only `none` (the default, not "on-site"); the JSON-LD street address is never rendered as the job's location. Postings render from their own page with no second request. See `docs/site-apis.md`.
- **`hubspot_careers.py`** — HubSpot's careers SPA at `www.hubspot.com/careers/jobs/{id}` (often with a vestigial `?gh_jid={same id}` query). Pure CSR — the served HTML is ~200 KB of chrome with zero job content; the page POSTs a single `Job(id: ID!)` operation to the unauthenticated GraphQL endpoint at `wtcfns.hubspot.com/careers/graphql` to populate. The `?gh_jid=` parameter is HubSpot's own job id, not a Greenhouse one — the `hubspot` Greenhouse board exists but is empty. Dispatch must intercept BEFORE `extract_greenhouse_params_guess()` for that reason: the guess returns `('hubspot', '{id}')` and the resulting 404 falls through to the empty-SPA HTML path, producing the no-content output that prompted this module. The `content` field is double-encoded HTML (entity refs inside an HTML string); question `description` fields are single-encoded — the renderer always runs `unescape` (idempotent) before markdownify.

Each site module exports the same interface: `is_<site>(url)`, `SELECTORS_LIST`, and optionally `strip_<site>_junk(soup)` / `postprocess_<site>(markdown)`. To add cleanup for a new site, create a new module following this pattern.

### Parser workers

Untrusted bodies on the generic path are parsed in disposable worker processes with a hard timeout and, on Linux, address-space and CPU limits (`html.py`'s `html_to_markdown`, `_isolated.run_isolated`, `pdf.py`). Site clients (grocery, Amazon, AliExpress, Home Depot, Ubiquiti and the rest) parse their own size-capped answers in the server process, so a slow parse there holds the event loop and `fetch`'s timeout cannot cut it short; anything whose work can grow faster than its input is capped where it is parsed (`food/sites/_rsc.py`, `MAX_NODES`). A server runs two conversions, two other parsers, one PDF and one workbook at once; a workbook can take two minutes, so it never waits for a page or holds one up. An ordinary HTML page uses three workers: the preflight inspection, the conversion and, when the page may be a JavaScript shell, the DOM scan. On Linux and macOS workers fork from a forkserver that preloads `fetchaller.tools.fetch` (`_FORKSERVER_PRELOAD`), which imports every function a worker is handed and not the MCP server. Without that preload each worker imported BeautifulSoup, markdownify, PyMuPDF and wafer for itself: ~1.8 s per worker in the Linux image, which put a 1.8 MB amazon.com product page at ~10 s against `fetch`'s 10 s default. With it a worker starts in ~0.04 s, and that page takes ~4.5 s (2026-11-03, amd64 image emulated on Apple Silicon). macOS spawned until 3.9.2: ~1 s per DDG parse on a loaded Mac, against ~0.2 s from the forkserver, and search parses ran out their 10 s (2026-12-12). `tests/test_isolated.py` fails if a new `run_isolated` target is added without checking that the preload covers it. What is left of a large page's time is the conversion itself, mostly `clean_html`'s single `soup.select()` of the site's junk selectors against every element (145 selectors for Amazon).

### Reading a cut JSON answer in parts

The `_fetchaller_truncated` marker names the container that lost the most (`path`), how many of its children are here (`included` of `total`) and `next_offset`: a JSON Pointer to the first value not delivered whole, then `#` and the CRC-32 of the source document. `fetch(offset=...)` returns everything from there, inside the same enclosing containers. `last_partial` says the value `next_offset` points at is here in part and comes again whole. Without it nothing repeats: the next part goes on where this one stopped, inside a cut record if that is where it was. One value larger than the budget is an error naming it and the pointer after it. A pointer longer than an `offset` may be (8,192 characters, so one very long key) is left out of both. Numbers keep the text the site wrote: Python would turn `1.10` into `1.1` and drop digits past the seventeenth.

`cache/part_store.py` keeps the document of a cut answer for its later parts (a plain GET without custom headers or `raw`): 50 MB each (the most an answer may have), 64 MB in all, five minutes from the last part read. It is not a cache of the address: a read without `offset` always asks the site and keeps its own copy beside the others, so only `Cache-Control: no-store` prevents keeping. A copy is found by the address and the check in the `offset`, so another caller's read never changes the document someone is reading through; an `offset` without a check reads the newest copy. `CACHE_DEFAULT_TTL=0` turns it off.

Without a kept document every part is a new request. `document_changed: true` says this part comes from another document than the pointer did, so records may be missing or repeated; an answer that carries its own timestamp always counts as changed. An `offset` without the `#` part is not compared.

### JavaScript-shell detector

`content/js_render.py` decides whether an HTML answer carries a `possibly_js_rendered` note. Besides empty mount points and loading placeholders, it reports a page whose main content is missing: its main region (`<main>` or `role="main"`) holds no text or media, or a loading phrase or loader picture stands where the content belongs. Only what is visible outside navigation, page header and footer, short breadcrumb trails and scripts counts. A main region is not empty if it holds a drawing or text that is only out of view (a fade-in, a closed `<details>`), and one with nothing at all inside is a link target. A loading word in a table cell or beside a number is a value, not a message. The note needs under 200 visible characters (`MISSING_CONTENT_CHARS`) and under 1,000 extracted ones without link addresses (`MISSING_CONTENT_EXTRACTED_CHARS`), because a page that streams its content in a hidden block has an empty main region and all of its words. Form fields, players, maps and pictures are content, and so is a header or footer inside an article, section or main region: one real product page holds its whole product in an unclosed `<header>`. Loading phrases are matched in English only. When the time left does not fit the scan, the answer says that it was not checked and is not cached.

## Search Architecture

`src/fetchaller/search/` handles one MCP tool, `search(query, provider, page=1)`. `provider` is required at the MCP boundary and has `google` as its advertised default choice; supported values are `google`, `ddg`, `brave`, and `all`.

- **`__init__.py`** — Provider selection, bounded execution and cancellation, source-labelled rendering, normalized URL deduplication, and a five-minute query/page/provider cache. `google` asks Google first and falls back to DDG then Brave only on failure; an honest zero ends the search. Explicit DDG/Brave calls stay on that provider. `all` queries all three concurrently, preserving Google then DDG then Brave ranking while deduplicating. DDG is disclosed as skipped past page 10. Complete nonempty successes are cached; fallback/partial failures are not, so recovery is attempted on the next call. The cache preserves provider labels.
- **`google.py`** — Google Docs research-search JSON API: form-encoded POST to `https://docs.google.com/document/d/{id}/explore/search`, with the JSON request array in a single `request` field. No HTML SERP, Opera Mini, login, account cookies, browser, redirect following or token-link resolver. Strip an optional XSSI prefix, validate `documentsuggest.search.search_response`, map organic URL/title/snippet records, and skip knowledge cards. Missing/null records in a valid message are an honest zero. HTML, malformed JSON and unknown schemas are errors. Untrusted title/snippet markup is converted to bounded plain text; parsing runs in the existing isolated worker with response-size and time limits.
- **Google document pool** — All verified IDs are packaged in `google_documents.json`; metadata and provenance live in `docs/google-search-document-pool.json`. `FETCHALLER_GOOGLE_DOCUMENT_IDS` accepts a JSON array override (1-100 valid IDs). Randomize healthy candidates for every uncached search, avoiding the previous first choice when alternatives exist. Health state is separate: 401/403/404 and redirects cool an ID down for 15 minutes, log a warning, and try another candidate with the identical query/cursor. Redirect diagnostics include only destination host/path. Never follow authentication or `/sorry` redirects. Five total HTTP attempts bound both document failover and transient retries; a timeout or connection failure gets at most one retry on the same document (on a fresh session after a timeout); a 5xx rests that document for 60 seconds and is retried within the budget on another healthy document. Google answers `["er",...,500,...,13]` to 20-30% of requests whatever the query, session or headers, and failures sometimes cluster on one document (2026-12-08), so never remove a document for a 5xx; a rested document is still used when no other is free. No attempt, the first included, starts that could not finish within 45 seconds of the search being called, since the provider's 50-second budget includes time queued for the lock. All IDs share a lock and six-second pacing. Google's page 2 often repeats one or two page-1 results whatever the document (2026-12-08); `search()` drops results an earlier page of the same query and provider showed within five minutes and says how many, and a page asked cold is left as sent. HTTP 429 honors `Retry-After` plus escalating global backoff (120/300/900 seconds), without cycling IDs.
- **Google pagination** — Ten requested results per page. Prefer a cached server cursor keyed by query, language (`en`), count and page, with a five-minute TTL and 1,000-entry bound. Otherwise encode `(page - 1) * 10` as protobuf field 1 unsigned varint, then base64 (`CAA=` initially). Missing/null/empty cursor ends pagination. Results keep the returned destination URLs. The endpoint is general web search with public documents as context, not document search; ordinary SERP ranking, freshness and filter parity are unverified. See [handoff](google-search-fetchaller-handoff.md).
- **`ddg.py`** — DuckDuckGo HTML endpoint. Page 1 POSTs the site's own search form and later pages the previous Next form, with `kp=-2` and the site root as Referer; never GET the search URL, which DDG answers with its bot check on some networks where it answers the form (2026-12-24). Every request, including cold page walks, passes the shared DDG limiter (six seconds plus 0.3–1.0 seconds of jitter) while holding the HTTP exchange lock. HTTP 429 imposes a provider-wide 60-second cooldown; 403 and the blocking 202 impose 300 seconds. A longer Retry-After extends the cooldown. Queued calls fail fast during cooldown without touching the network. Forward forms must advance `s`; never follow Previous. Forms and earlier URLs are cached for five minutes per query; repeated earlier URLs are omitted. Pages stop at `MAX_DDG_PAGE` (10). A blocking 202 or unrecognized 200 is an error, not empty results; a block carrying DDG's bot-check markers (its image-CAPTCHA "anomaly" page, which the one 202 captured on 2026-12-10 was) is named as its bot check, any other 202 as its homepage. A page that DDG answers with its own "No results found for" block is asked for once more, through the same lock and limiter, because DDG sometimes sends it for an ordinary query ("python asyncio tutorial", 2 of ~25 searches on 2026-11-03, 10 results on the next ask); a second "No results found" is reported as DDG's failure, never as an empty result (on 2026-11-05 DDG gave it to every query for at least five minutes, 04:26-04:31 EST, from macOS and the Linux image, to the GET and to its own form's POST alike; the day before it returned ten results for "zxqvjw plorkfinnet qqzrtx"), so an explicit DDG search says it failed and Google's fallback goes on to Brave. The provider budget carries one walk step for that ask. Titles and snippets keep the page's own spacing, collapsed: DDG bolds the query's terms, and stripping each text node ran them together ("ExploreRust'sborrowchecker"); Brave's parser had put a space before punctuation after each bolded term.
- **`brave.py`** — Brave Search HTML through the default wafer profile, six-second pacing plus 0.3–1.0 seconds of jitter, no API key. Its HTTP exchange lock covers explicit calls, all-provider calls and Google fallback. HTTP 429 imposes a provider-wide 60-second cooldown, HTTP 403 imposes 300 seconds, and a longer Retry-After extends either. Queued calls during cooldown fail fast without network traffic. Ordinary retrieval uses one GET per page; a detected gate may add wafer’s bounded browser exchanges. `offset` is the zero-based page index, about twenty organic results each. Parse `div.snippet[data-type="web"]`, `.title`, and `.generic-snippet`/`.content`, avoiding hashed class names. A 200 with neither organic results nor `#bad-results-info-banner` is an error; the banner without results is an honest empty page. Brave cloaks result links as `/go/v1/<token>` (only the searching session can resolve one): a result keeps Brave's link and its display (`SearchResult.display`), and `fetch` of the link makes one `?r=1` GET in the Brave session (`follow_redirects=False`) and reads the destination through fetch's guarded path, keeping only `Accept`/`Accept-Language` headers. In `all`, a Brave result whose display matches another engine's URL is dropped.

Each provider has its own lazy `wafer.AsyncSession`; Brave alone receives the server’s existing guarded, audited BrowserSolver, with no separate browser or egress path. Brave sessions are replaced when the injected solver changes, so a browser-free library call or another server cannot leave the session bound to the wrong guard. The server owns the shared solver and its cleanup; search cleanup only releases session references. Google and DDG never receive a solver; Google's disables redirects, and no session uses a personal account. Google has no disk cookie cache; DDG/Brave retain their wafer cookie cache, but disable hidden retries (`max_retries=0`) and set wafer’s own limiter to six seconds. The application also enforces a six-second floor with jitter and serializes complete HTTP exchanges, matching Reddit’s default ten-requests-per-minute budget per provider. This prevents both sub-interval transient retries and concurrent requests bunching after a transport wait. Google keeps its explicit five-attempt budget with six-second pacing. A timed-out Google request is retried on a fresh session (fresh connection). These budgets and cooldowns are shared within one server process; separate server processes do not coordinate their traffic. Application pacing covers all requests, including document retries and DDG page walks. If an in-flight Brave request is cancelled, it retains the provider lock until the bounded wafer call finishes, including recording any returned cooldown; the MCP caller still cancels immediately. This prevents a still-running browser worker from overlapping a new search. Providers have hard deadlines: Google 50s, DDG 15s plus 10s per preceding page, Brave 180s. Brave’s HTTP call has a 150s total deadline including wafer’s challenge handling, and the server-created shared solver has a 120s solve cap (other callers retain their own request deadlines). The Brave outer budget includes queueing, pacing and parsing. Unresolved wafer-identified challenges, including HTTP 200 gates, return errors and trigger cooldowns rather than parsing as empty results. Only wafer handles detection, proof of work, blind tokens, cookie replay and session-local spare-token storage (published wafer 0.7.9, required by fetchaller 3.8.6). The existing guarded solver keeps browser DNS pinning, SSRF checks and audit counts on this path. The full sequential Google/DDG/Brave fallback can take 335s on page 10; smoke clients allow 360s. Cancellation detaches noncooperative tasks without holding the MCP caller open. Errors are bounded and redacted, and logs record query length rather than search terms.

Provider transport/protocol failures always name their source. Automatic fallback is explicit in the header and each result retains its actual source. A total failure is an error; a valid empty answer remains content, with partial coverage stated when other providers failed. The smoke suite invokes `search` with each provider and `all`; a Google fallback cannot satisfy the Google-specific gate. Wafer 0.7.9 includes approved commit `d01c811` with independent paced-route draining and retains structural evidence from earlier exact-target network documents, fixing both the accepted-reload stall and fast spare-token classification race. Native headed/headless checks passed on macOS; guarded MCP checks passed on macOS and Linux. Brave consumes token cookies; spare blind tokens remain session-local, and only unspent cookies can survive restart. A recovered result marked `challenge_absent=False` can follow fresh PoW or spare-token reuse; that flag alone does not prove new work or cookie persistence. See [the verification record](brave-search-investigation.md).

## Marketplace Search Architecture

`src/fetchaller/marketplace/` orchestrates concurrent searches across Kijiji, Craigslist, and Facebook Marketplace:

- **`search.py`** — Main `search_marketplace()` orchestrator. Launches platform searches via `asyncio.gather` with 45s timeout. Auto-skips Kijiji for non-Canadian locations. Appends ", Canada" to Facebook geocode queries for Canadian cities to avoid disambiguation issues (e.g. Vancouver, BC vs WA).
- **`aliases.py`** — Cross-platform alias mappings: `SORT_MAP`, `CATEGORY_MAP`, `CONDITION_MAP`. Maps human-readable values (e.g. "cars", "price_asc", "like_new") to platform-specific values.

Platform-specific clients used by the orchestrator:

- **Craigslist** (`src/fetchaller/craigslist/`) — SAPI v8 client + static location map (~50 CA + ~100 US cities with fuzzy matching).
- **Kijiji** (`src/fetchaller/kijiji/`) — Unauthenticated Apollo GraphQL + static location tree (from kijiji-scraper). Canada-only.
- **Facebook Marketplace** (`src/fetchaller/facebook_marketplace/`) — GraphQL search/listing/geocode via public `api/graphql/` endpoint, in the logged-out Comet form (`__a=1`, `__comet_req=15`; search serves no listings without them). Search and city URLs fetched by `fetch` are read from the page's own preloaded query and streamed results (`page.py`). Session cookies seeded from a marketplace page visit. Rate-limited via `facebook_limiter`.

## HTTP Transport (Wafer)

All HTTP fetching is handled by `wafer` (`~/code/wafer`). Fetchaller does NOT contain any bot protection, challenge solving, or TLS fingerprinting code.

- **`wafer.AsyncSession`** — per-request sessions with challenge detection and supported solving, cookie caching, fingerprint rotation, retry/backoff
- **Redirects** are followed by `fetch` itself, one checked and pinned host at a time, each new host in a session of its own. The cookies that earlier redirects set are added to it, since `cache_dir` keeps only those a solved challenge earned. Reddit's session never gets any
- **`wafer.browser.BrowserSolver`** — Patchright-based browser solver for Cloudflare, Akamai, etc. One shared instance created at server startup, passed to sessions via `browser_solver=`. Sessions on one `cache_dir` share the pass it earns at an Akamai site (wafer >= 0.8.6): pages read at the same moment make one browser visit
  - On a Linux host it is built with `platform="chromeos"`, so its browser and
    every session using it say Chrome OS: sites refuse browsers that say Linux
    from server addresses. On GitHub's runners (2026-12-24, wafer 0.8.4) DigiKey,
    Indeed and eBay read 6 of 6 times as Chrome OS and 0 of 6 as Linux, and
    realtor.ca and Staples read two to five times faster. DataDome is not
    settled: two London Drugs challenges were not cleared as Chrome OS, and none
    was drawn as Linux. wafer takes the option on Linux only, and since 0.8.6
    names Chrome 158 there, the newest version Chrome OS has: Mouser refused 159
    every time and Shoppers Drug Mart about half the time.
  - Every Chromium connection is forced through fetchaller's loopback-only
    SOCKS5 egress guard. The guard applies the same private/internal address
    policy to redirects and browser subresources, then dials only the approved
    numeric IP. This is separate from wafer's `resolve=` pins because Chromium
    has its own DNS/network stack. Public nonstandard ports remain available
    subject to Chromium's own unsafe-port policy; QUIC and non-proxied WebRTC
    UDP are disabled by the solver.
- **Challenge types wafer detects (18)**: ACW, TMD, Amazon, Reddit, Cloudflare, Akamai, DataDome, PerimeterX, Imperva, Kasada, F5 Shape, AWS WAF, Vercel, Arkose, GeeTest, hCaptcha, reCAPTCHA (v2), generic JS. Detection is not the same as solving:
  - **Inline (pure Python, no browser)**: ACW (shuffle+XOR), TMD (homepage session-warming), Amazon ("Continue shopping" form parse + follow), Reddit (bounded logged-out New Reddit verification form parse + same-session submission). Reddit cookies are persisted without consuming the large solved homepage body.
  - **Browser solver (`BrowserSolver`)**: Cloudflare, Akamai, DataDome (WASM PoW; bails on interactive captcha), PerimeterX (press-and-hold), Imperva (native-TLS free-pass first, browser-solve on the origin page under escalation), Kasada, F5 Shape, AWS WAF, GeeTest v4 (slide), hCaptcha, reCAPTCHA **v2** (checkbox + ONNX grid).
  - **Detect-only — NOT solved**: Arkose / FunCaptcha (no solver → raises `ChallengeDetected`). Vercel and `generic_js` have no dedicated solver either, but a generic browser JS-wait passes their *passive* JS checks.
  - **reCAPTCHA v3**: not a detected challenge — minted browser-free via `session.mint_recaptcha_v3(sitekey, action)` (score token). fetchaller does not currently use this.

Any browser navigation that remains challenged or blocked is a failed solve,
not usable content. The caller's request timeout is the total budget, including
browser work. If a site blocks requests, **fix it in wafer, not fetchaller**.

## Persistent State

The container is restarted routinely — image updates, host maintenance, scheduled jobs — so
anything that must outlive a restart has to be on disk. `/app/data` is the only durable
location; it is a mounted volume and `entrypoint.sh` chowns it to `appuser`.

| State | Location | Survives restart? |
|---|---|---|
| OAuth clients + refresh token hashes | `/app/data/oauth_clients.json` | Yes |
| wafer cookie cache | `${WAFER_CACHE_DIR:-/app/data/wafer}` | Yes |
| Downloaded UniFi manuals (`get_unifi_manual`) | `${DATA_DIR}/manuals/<slug>/` | Yes — but see below |
| Exact Chrome for Testing used by BrowserSolver | `${BROWSER_EXECUTABLE_PATH:-/opt/google/chrome/chrome}` (baked into amd64 image) | Yes |
| Pinned reCAPTCHA ONNX models | `/app/model-cache` (baked into image, read-only) | Yes |
| OAuth access tokens | none — stateless JWTs signed with `JWT_SECRET` | Yes, **if `JWT_SECRET` is set** |
| Authorization codes | memory | No — 10 min TTL, cheap to retry |
| CSRF tokens | memory | No — 10 min TTL |
| Response cache | memory | No — 5 min TTL by design |
| Reddit queue counters | memory | No — rate-limit windows, by design |

Three rules follow from this, each learned from a production bug:

1. **`JWT_SECRET` must be set and stable.** Unset, the server generates a random signing secret
   per process, silently invalidating every OAuth token on restart and forcing every user to
   re-pair by hand. HTTP mode now refuses to start without it (`ALLOW_EPHEMERAL_JWT=1` opts out
   for local dev), and `/health` exposes `jwt_secret_ephemeral`.
2. **Never default durable state to `$HOME`.** `appuser` has no home directory in the image, so
   `Path.home()` resolves to an uncreatable path. This silently disabled the wafer cookie cache.
   Durable mutable state now defaults into `/app/data`; browser and model artifacts are immutable
   image assets outside that volume.
3. **Import success is not availability.** `BrowserSolver` importing proves only that the Python
   package exists. Startup loads both pinned models and launches the exact configured Chrome
   executable before authenticated HTTP readiness can pass.

`get_unifi_manual` is the one tool whose output is a *file* rather than text, which puts it on
the wrong side of this boundary in HTTP mode: it returns paths under `DATA_DIR`, and those are
paths inside the container, reachable by the server but not by the client that asked. In stdio
mode — the server running on the caller's own machine — they are ordinary local paths and work
as expected. The destination is never caller-supplied; only the guide slug varies, and it is
sanitized, so no request can steer a write outside that tree.
