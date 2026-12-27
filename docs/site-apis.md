# Site-Specific API & Extraction Clients

Reference for sites that use dedicated API clients or non-trivial extraction (not just CSS selectors + postprocessors).

## Alibaba/AliExpress

### Alibaba.com

SSR HTML only — no MTop API exists for the international site (`h5api.m.alibaba.com` serves 1688.com domestic China only). Extract embedded JSON from `window.detailData` (product) and `window.__page__data_sse10._offer_list` (search).

Alibaba's "did not match any products" page carries its data under `_zero` instead of `_offer_list`, or sends an `_offer_list` with `offers: []` and `totalCount: 0`. That is Alibaba's answer, and the search reports it as one (an error naming the query) rather than as a page it could not read. It is not rendered as an empty result, because the answer is not reliable: on 2026-10-08 the same `SearchText=led%20strip` URL drew it on about half of the requests and 100,000+ results on the rest, a minute apart and on one session, with no challenge in front of it, while "garden hose" and "usb c cable" returned results 8/8 on that session. The site's own `keywords=` URL behaves the same way. Raw search fetches are not cached, so a retry is a fresh request.

**Currency.** `SHOPPING_COUNTRY`/`SHOPPING_CURRENCY` send Alibaba's display-preference cookie, `sc_g_cfg_f=sc_b_site=GB&sc_b_locale=en_US&sc_b_currency=GBP` (a Frankfurt exit stored `sc_b_site=DE&...&sc_b_currency=EUR` on its own). It moves **product pages** only: from a Canadian IP on 2026-11-02 a product read £1.29 pinned (2 of 2) and $2.40 unpinned, while `search_alibaba` stayed `$2.40-3.39` in all 3 pinned searches that returned results. Search offers carry only `price`/`priceV2`, in USD, with no localized field (checked on a pinned listing page), so search results cannot be shown in the pinned currency without inventing a conversion. Do not document search as pinned.

**Search reads the keyword listing page, not `/trade/search` (2026-11-02).** `/trade/search?...` 302s to `...&has4Tab=true&tab=all`, which then redirects about half of its requests, **at random and per request** (one session: results, shell, shell, results), to `/search/page?SearchScene=proSearch&pro=true&testOption=proDegrade:true&from=tradeSearch`: a 10.5 KB React shell (`icbu-search-assets/pro-search/<ver>/index.js`) with no `_offer_list`. The 302 sets no cookie, and `pro=false`, `SearchScene=search` and the legacy `fsb=y&IndexArea=product_en` form all redirected the same way. `search_alibaba` failed with "Could not extract product data" in 7 of 12 runs because of it. `/products/<query_with_underscores>.html` serves the same `_offer_list` (same first offers, `requestData.servletPath` `/trade/search`) in **one request** with no redirect chain, and never answered with the shell in 20+ reads, so it is the primary read (`_products_url`). Its slug cannot carry every query: a `/` cut "50/50 mix" to the keyword `50` even percent-encoded, and `_` reads as a space. So those queries, a listing page whose own `keyword` differs from the query, and a listing-page 404 fall back to the site's own `/trade/search?fsb=y&IndexArea=product_en&keywords=...&originKeywords=...` form, with up to 3 tries past the shell (`is_pro_search_shell`). If every try gets it, the listing page is read once more with `/` and `_` as spaces ("50 50 mix"), kept only if the page says it searched exactly that, and the output says so; otherwise the error names the shell. Live after the change: 8 of 8 searches returned results (a `/` query in the Linux image drew the shell 3 of 3, which is what the last resort is for).

**Parameters the page honours.** The price band is `pricef`/`pricet` (the page's own filter form): 48 of 48 offers inside a 1-2 band. `minPrice`/`maxPrice`, which the tool sent until 3.8.8, were ignored without a word (9 of 48 in band, the same as no filter). The sort links are relevance (`sortType=`) and most sold (`sortType=prodSold180`, the tool's `orders`). There is **no price sort**: `sortType=PRICE_ASC` and `PRICE_DESC`, which the tool sent until 3.8.8, answered the same unsorted list. So `price_asc`/`price_desc` read the relevance page and order that page by its lowest listed price here, and the output says so. `page=N` works on the listing page. `totalCount` is noisy (21,273 unfiltered and 33,922 for a 1-2 band on one session), so it is quoted as Alibaba's figure and nothing is derived from it.

### AliExpress

MTop API at `acs.aliexpress.com` for product details (token bootstrap + MD5
signing). SSR HTML fallback for search. Wafer handles TMD transparently. When a
live search is immediately followed by detail for one of its exact canonical
product IDs, fetchaller retains a bounded 15-minute copy of that validated
listing. If MTop is unavailable, it returns that narrower title/price/rating
snapshot with an explicit source label before attempting the canonical
browser-rendered product document. That render carries the
`SHOPPING_COUNTRY`/`SHOPPING_CURRENCY` pin MTop is asked for (wafer >= 0.7.11
seeds it into the browser): pinned GBP it read "GBP 0.99", unpinned "CAD 1.56"
(2026-11-03); before 3.8.10 it sent no pin and always priced by the IP.
Separate reviews API at
`feedback.aliexpress.com/pc/searchEvaluation.do`.

**MTop client**: `src/fetchaller/aliexpress/mtop.py` — token lifecycle, request signing, auto-refresh.

Key gotchas:
- Product pages are CSR (`isCSR: true`). `window.runParams` is declared empty — full modules come from MTop `mtop.aliexpress.pdp.pc.query`, not raw HTTP HTML. A wafer browser render may expose JSON-LD/DOM detail and is the final fallback after MTop and an exact recent search snapshot.
- MTop response may be JSONP (`mtopjsonp1({...})`). Always strip wrapper before JSON.parse.
- MTop needs locale params: `_lang`, `_currency`, `country`, `clientType` required in data dict.
  **`_lang` carries the ship-to region** (`en_CA`, as the page builds it) and MTop takes the location from
  it: `country: CA` with `_lang: en_US` is answered for the US. An item not sold there answers `SUCCESS`
  with only `GLOBAL_DATA` (`bigBossBan`, `SITEM_BAN_NO_AVAIL_SKU`, "unavailable in your location"): the
  answer for that country, reported, never a block (2026-12-11).
- `SITEM_NOT_EXIST`: Delisted products return `ret: ["SUCCESS"]` but `errorCode == "SITEM_NOT_EXIST"`.
- TMD = session-based block (not rate limit). Wafer solves this transparently.
- **MTop answers a distrusted session with a Google reCAPTCHA, even on the token bootstrap** (observed 2026-10-05): `FAIL_SYS_USER_VALIDATE` plus an issued `/h5/<api>/<ver>/_____tmd_____/punish?x5secdata=..&x5step=2&action=captcharecaptcha` URL, so no `_m_h5_tk` is minted until it is solved. `mtop.py` hands that URL to wafer's `browser_solve_challenge(.., "tmd")`; wafer **0.7.1** is the first version that recognises the solve (0.7.0 solved the checkbox, then reported a failure after 150 s). The first product read after a restart therefore needs the browser solver, about 7-9 s cold; the earned x5sec makes the next reads plain (~0.3 s). With no browser solver, AliExpress product reads fail. In the Linux image every fresh session drew the reCAPTCHA on 2026-10-08 (wafer 0.7.6): 1 to 12 image rounds, ~29-130 s.
- **Sign only with a token the jar still carries.** On wafer 0.7.6 a TMD solve left the session without the `_m_h5_tk` it held before (x5sec present, same session), and the retry, signed with the remembered token, answered `FAIL_SYS_TOKEN_EMPTY`; the next APIs then hit `FAIL_SYS_TRAFFIC_LIMIT`. `mtop.py` now checks the jar after a solve and bootstraps when the token is gone. A failed MTop call logs its `ret` code, which is how this was found. wafer 0.7.7 keeps the session's cookies across a solve (8 primed runs in the image, the check never fired); the check stays as the guard.
- **Priming the origin first did not avoid the captcha.** wafer 0.7.6 suggests `browser_prime("https://www.aliexpress.com/")` before the first MTop call, to import `_baxia_sec_cookie_`. In the Linux image that imported both `_baxia_sec_cookie_` and `_m_h5_tk` (~19 s) in 4 of 4 runs, and the first MTop call was punished in 4 of 4 anyway. wafer 0.7.7 then reported that the browser's clock decides it (a UTC container punished, the same container on the IP's zone passed). In fetchaller's image (amd64 under emulation on Apple Silicon, 2026-10-08) `TZ=America/Toronto` reached the browser (no UTC warning) and the primed call was still punished in 2 of 2, as on UTC (2 of 2). A cold product read on macOS drew no captcha then (~0.5 s) but does now: on 2026-12-01 four plain cold MTop calls there were all punished with the issued reCAPTCHA URL, and the smoke's cold product read took 63 s (one browser solve). So the prime is still not done up front; it remains only the recovery for a block with no issued challenge URL. Setting `TZ` to the egress IP's zone is still recommended for Docker deployments (README).
- An item with no reviews reports `totalNum: 0` and `evarageStar: 0.0`; it renders as "no reviews yet", never as a zero-star rating.
- **Currency and ship-to country follow the egress IP unless pinned, so they are always pinned** (`SHOPPING_*`, default US/USD). One Proton VPN exit in Frankfurt drew GBP (20% VAT) from search in the morning and EUR (`"€ 9,89"`, 19% VAT) that night; a Canadian IP draws `C$`. The site's own display-preference cookie decides it: `aep_usuc_f=site=glo&c_tp=GBP&region=GB&b_locale=en_US` (verified from Canada 2026-11-02: every item `currencyCode: "GBP"`, and the response echoes the pin). `shopping_locale.py` always sends it: `SHOPPING_COUNTRY`/`SHOPPING_CURRENCY`, or US/USD. Up to wafer 0.7.10 a browser render or solve started without it and the browser's cookie then replaced it (pinned `get()` GBP, `render()` CAD, the next `get()` CAD). wafer 0.7.11 seeds the browser with the session's `add_cookie()` cookies (GBP, GBP, GBP, through fetchaller's audited solver too). The search still re-adds it before every request on the shared session, because a fingerprint rotation or session retirement starts an empty jar. A price band (`minPrice`/`maxPrice`) is in the currency the page is priced in. MTop takes the same locale as `_currency`/`country` (verified: `GBP`/`GB` answers "£3.79 (was £4.74)" with every SKU in `￡`; before `_price.py` knew `￡`, that read rendered no sale price and labelled the raw amount "USD 4.74"). Pages read through the browser are pinned too since wafer 0.7.11: the fetch path's render fallback on an Alibaba product page read £ pinned and CA$ unpinned (2026-11-02), where the PR author had seen € on the read that solved TMD.
- **`zero_result` is not always "nothing matches".** The page carries `pageInfo.searchResultType: "zero_result"`, "No search results" in `searchTips`, and no `itemList` mod at all. A nonsense query answers it with `totalResults: 0`, and that alone renders as "0 results / No products found". But "AS7343 spectral sensor module" with a 3-15 band answered it **sorted by price** (`price_asc` and `price_desc`) while counting 30-49 matches, 4 of 4 times on 2026-11-02, where the same band in the default or orders sort was `few_result` with 16-19 listings (the PR that first handled this read that count as the unfiltered total; it is not, since unfiltered was 100). "usb c cable" with the same band and sort was normal. So a `zero_result` that counts matches, or whose count is unreadable, is an error naming the count and, for a price-sorted banded search, the sorts that list them. It is never an empty shelf. An empty answer prints the page's own `mods.searchTips.content` (`tipsMessage`, `tipsType`, e.g. `forbidden_keywords`) under "No products found.", so a refused query is not mistaken for a failed fetch (`zero_result_answer`).
- **A search page is priced in the egress IP's currency, and GBP uses the fullwidth pound sign.** A UK session's `_init_data_` prices every item `formattedPrice: "￡0.99"` (U+FFE1, `currencySymbol: "￡"`), not `£`. `has_positive_price` knew only the standard signs, so every item failed validation and the search answered "Could not extract product data" on a page holding 60 good products (2026-10-31). `_price.py` maps the fullwidth `＄￡￥￦` to `$£¥₩` before validating and for display. Cards with `prices: null` (e.g. `itemCardType: app_us_local_card`) are still dropped, correctly.
- **Two sessions can be served two versions of the same card.** On the same day, a cookieless session got `"4,000+ sold"`, an `originalPrice` and the item's normal price, while the server's cookie-carrying session got `"4K+ sold"`, `originalPrice: null` and a first-order **welcome deal** price (£0.99 for a £2.23 item). Nothing in `prices` marks the deal. Only `sellingPoints` does, with tag IDs containing `welcomedeal` (`welcomedeal_test` "New shoppers - ￡1.24", `welcomedeal_save_atm`, `card_new_user_welcomedeal_atm`). So abbreviated counts are accepted, and a tagged price renders as "(new-shopper price, £5.01 off)", including in the search snapshot, so it is never compared as the item's ordinary price. The saving comes from `welcomedeal_save_atm` ("<strong>￡5.01</strong> saved"); the sale price already has it taken off, and it can be as little as ￡0.01, which is why the amount is shown. A missing original price is omitted, never invented.
- **The product read names its source and its dollar.** A recent search snapshot or the browser-rendered page stand in when MTop is unavailable and say so on a `Source:` line; a failed reviews call prints `Reviews: unavailable` instead of showing none. MTop is asked for USD (unless `SHOPPING_*` says otherwise) while the search prices in the egress IP's currency (`C$` from Canada), so a bare `$` is printed `US $`.
- API URL uses dots: `/h5/mtop.aliexpress.pdp.pc.query/1.0/` — dots preserved in path.
- `sellerPositiveRate` (not `positiveRate`) for store info. `salePriceLocal` alongside `salePriceString`.

## Amazon (marketplace currency, price markup)

Amazon pages take the generic HTML path (`content/amazon.py`); there is no API
client. Two things decide whether a price on them is right.

**Each marketplace is read in its own currency.** Shown to a foreign IP,
Amazon converts prices with its currency converter: amazon.com answered a
Canadian IP `CAD115.32` for a $82.49 item (2026-11-02), and amazon.co.uk
answered a Frankfurt exit `EUR91.30` for £75.71 (reported with PR #2,
2026-10-31). From Canada, amazon.co.uk search read in £ through the fetch path
with the pin, its AWS WAF challenge solved in ~7 s (2026-11-02). The fetch session always sends `i18n-prefs` with
the marketplace's currency (`MARKETPLACE_CURRENCIES` in `content/amazon.py`,
which the host pattern is built from), whatever `SHOPPING_*` says, so a price
is the listing's own and does not move with the server. "Deliver to" still
names the IP's country. amazon.de quoted € to Canada either way.

**`a-price` carries its amount twice, and sometimes without its decimal.**
Screen-reader text (`a-offscreen`) plus an `aria-hidden` copy split into
symbol, whole, decimal and fraction. Both survived markdownify
(`$14.99$14.99`), and `postprocess_amazon` only collapsed dollar pairs. On
amazon.com's "N offers from" carousel cards (2026-11-02) both copies came
without the decimal point: `a-offscreen` `$8249` and an empty
`a-price-decimal` for $82.49, rendered "$8249$8249", 100 times too high, with
or without the currency pin (`CAD11532`). `normalize_prices` runs before
anything reads prices: it rebuilds the screen-reader text from the split
parts when it does not end in a separator plus the fraction, and drops the
hidden copy. A comma decimal (`6,71 €`) and a fractionless yen price are left
as written.

## Mouser/DigiKey APIs

When API keys are configured, `fetch_url()` intercepts their URLs and routes to dedicated API modules. Without keys, or when the API itself could not answer (`"unavailable"`: rate limit, HTTP error, timeout), the page is read through the HTML pipeline, and if that fails too the error names both. A DigiKey page needs a browser solve (11 to 19 s cold). So does a Mouser page: 4 to 8 s on macOS and in the Linux image (2026-12-25), 13 to 22 s from GitHub's machines (2026-12-26, 6 of 6), up to about a minute when Akamai refuses the first browser. Pages read at the same moment share one browser visit, and the ones after it need none, also in another server on the same cache folder, until Akamai asks for its check again (about an hour). Before wafer 0.8.6 Akamai's denial page (`akamai_denied`) refused them all. A refused key stays an error: it needs its owner.

- **`src/fetchaller/mouser/api.py`** — Mouser Search API client. Simple API key auth (`?apiKey=KEY`). Keyword search + part number lookup. Extracts MPN from URL path. Rate limited (30 req/min).
- **`src/fetchaller/digikey/api.py`** — DigiKey API client with OAuth2 `client_credentials` token manager. Keyword search + product details lookup. Extracts part info from URL path. Rate limited (120 req/min burst).

Env vars: `MOUSER_API_KEY`, `DIGIKEY_CLIENT_ID`, `DIGIKEY_CLIENT_SECRET`.

## Kijiji GraphQL

`src/fetchaller/kijiji/` — Unauthenticated Apollo GraphQL client for search (`/b-*`) and listing (`/v-*`) pages. CSR site — HTML pipeline is fallback only. See `api.py` docstrings for query details.

Key gotchas:
- Price type names: API returns `GIVE_AWAY` (not `FREE`), `CONTACT` (not `PLEASE_CONTACT`). `FIXED` and `SWAP_TRADE` are correct.
- Price union types: `StandardAmountPrice`, `AutosDealerAmountPrice` (both `... on AmountPrice`), `NonAmountPrice` (CONTACT, GIVE_AWAY, SWAP_TRADE).
- Free stuff category: Items have `price: null`. `GIVE_AWAY` only for explicitly marked items.
- Bathroom tenths encoding: `numberbathrooms` = value * 10 (10=1, 15=1.5).
- Condition values: `new`, `usedlikenew`, `usedgood`, `usedfair`, `usedpoor`.
- Listing ID regex: Must accept trailing `/`, `?`, `#` after digits.
- Seller types: `OWNER`, `COMMERCIAL`. Formatted via `.replace("_", " ").title()`.

## Craigslist SAPI

Craigslist search pages are client-side rendered — the HTML pipeline produces garbage. `fetch_url()` intercepts CL search URLs (`/search/*`) and routes to SAPI (`sapi.craigslist.org`) for structured JSON.

- **`src/fetchaller/craigslist/sapi.py`** — SAPI v8 client using wafer. Returns proper JSON objects (not compact-encoded). Up to 120 items per request with `totalResultCount`. Items have `title`, `priceString`, `postingId`, `seo`, `categoryAbbr`, `postedDate` (Unix timestamp), and `location` (hostname, subareaAbbr, description). Area IDs discovered from page HTML (`"areaId":NNN`) and cached in memory per hostname. Response also provides `location.city` for proper area names (e.g., "new york city", "SF bay area"). Relative time formatting for posted dates.
- **`src/fetchaller/craigslist/search.py`** — Search entry point. Flow: extract params from URL → resolve area ID (cached after first fetch) → call SAPI → parse items → format numbered markdown with "showing X of Y" when paginated. Forwards CL search params to SAPI (query, sort, min/max price, hasPic, vehicle filters, etc.). Rate limited (2s base).
- **`src/fetchaller/content/craigslist.py`** — URL detection + HTML cleanup (for individual listing pages which are SSR).
- **Individual listing pages**: SSR HTML, handled by existing `content/craigslist.py` pipeline (no SAPI intercept).

## Facebook Marketplace GraphQL

Facebook Marketplace's visible markup is CSR with obfuscated CSS and is never scraped. `fetch_url()` intercepts Marketplace URLs and reads structured data instead.

- **Every GraphQL call carries `__a=1` and `__comet_req=15`**, the logged-out Comet page's own form fields. Without them the search query still answers 200, with no errors and a cursor counting its matches, but serves none of them (2026-09-25: 12 matched, 0 edges); geocode and listing detail answer either way, which is why only search went quiet. No page token (`lsd`, `jazoest`) is needed. An empty answer whose cursor counts matches (`end_cursor` → `c2c.it`/`b2c.it`) is reported as an error, never as "No listings found".
- **A search URL is read from its own page**: the page's `expectedPreloaders` carry `CometMarketplaceSearchContentContainerQuery` with the slug already resolved to coordinates and every URL filter applied, and `RelayPrefetchedStreamCache` streams its first page of results — one request, identical to facebook.com. Rebuilding the search instead geocoded `/marketplace/vancouver/` into Vancouver, Washington and sent the URL's `minPrice`/`maxPrice` as cents, though they are whole units (the page turns `minPrice=100` into a 10000 bound). A city browse page (`/marketplace/toronto/`) streams a feed instead — a top-picks unit of 20 plus single listings, 26 in all — and that first screen is the whole logged-out feed (the same query over GraphQL with `count=24` answers 1 + 6 edges), so it is rendered from the page; an empty-query search returns nothing. Single feed listings carry only `amount_with_offset`; it is scaled by 100 for the currencies checked live and printed unscaled, and labelled, for any other.
- **`src/fetchaller/facebook_marketplace/`** — GraphQL client, page reader (`page.py`), search, and listing detail. See package `README.md` for doc_ids and architecture details.
- **`src/fetchaller/content/facebook_marketplace.py`** — URL detection only. Only matches `/marketplace/*` paths.
- **IP reputation concern**: Datacenter IPs may get blocked (error 1675004). Rate limited (3s base).

## Marketplace Search Orchestrator

`src/fetchaller/marketplace/` — Unified search across Kijiji, Craigslist, and Facebook Marketplace. Runs platform searches concurrently via `asyncio.gather` with 45s timeout.

- **`search.py`** — Main `search_marketplace()` orchestrator. Resolves locations, maps aliases, launches concurrent searches, collects results into grouped markdown.
- **`aliases.py`** — Cross-platform alias dicts: `SORT_MAP`, `CATEGORY_MAP`, `CONDITION_MAP`. Maps human-readable values ("cars", "price_asc", "like_new") to platform-specific codes.

Key behaviors:
- **Kijiji auto-skip**: Detects Canadian vs US location via `is_canadian_location()`. Kijiji is Canada-only and auto-removed for US cities.
- **FB geocode disambiguation**: Appends ", Canada" to bare Canadian city names before FB geocoding (e.g. "vancouver" → "vancouver, Canada") to avoid US bias (Vancouver, WA).
- **Location resolution**: CL and Kijiji use static maps with fuzzy matching (`difflib.get_close_matches`, cutoff=0.7). FB uses its native geocode API.
- **Graceful degradation**: If one platform errors or times out, others still return. All-fail returns an error with per-platform details.

## eBay pages

**Searches** (`/sch/`) are server-rendered. `clean_html()` lists the result cards before CSS selectors fire, in a marker div the postprocessor puts in place of the page: price, condition, every other line the card shows (bids and time left, buying format, delivery, location, counts), then the seller. eBay serves two card designs at once, `li.s-card` and `li.su-item-card`. Both hold those lines in `.su-card-container__attributes__*`, read by structure because the wording follows the site's language. A card in any other design is read by heuristics (price, condition, delivery).

- `srp-river-answer--REWRITE_START` entries are eBay's notices ("Including results for ...", "Results matching fewer words"), printed as headings where they stand. The count in the header does not cover what follows "fewer words".
- For many keywords the page shows only one category that eBay chose. Its "All" link, with `_oac=1`, gives that away, so the header says so and has that link.
- No other `srp-river-answer` entry is a result (carousels, an FAQ, popular filters, a "save this search" card), so all are dropped.
- The output does not say which results are ads. Every card carries "Sponsored" written backwards, and eBay draws the label as a picture on ads and other cards alike, hiding it on some in a way that changes from page to page.
- A search with no matches answers "0 results". When a card design is unknown, title, price, condition, delivery and link are found by their form.
- `.srp-bos-items`, below the results, is sent empty with a spinner and filled after load. The still-loading check skips it.

**Listings** (`/itm/`) take their facts from JSON-LD. On an auction its price is the current bid, so it is labelled as one, with the bids and time left. Without a bid it is the starting bid. JSON-LD names the site's currency, and the page shows that amount as approximate when the auction is in another. An auction that is over is out of stock there and still says "Ends in", without a time, so its price is labelled the final bid, with the end from `.x-timer-module`. The seller's description is a page of its own on `itm.ebaydesc.com`, embedded as `iframe#desc_ifr`: `fetch` reads it with a second guarded request in the time left, when it is this listing's own page. When it cannot, it names the address and does not cache the listing. All of it is the seller's text, so none of its blocks are dropped as page clutter, and it is quoted, so that its headings cannot pass as eBay's sections.

### Browse API (`src/fetchaller/ebay/api.py`)

With `EBAY_CLIENT_ID` and `EBAY_CLIENT_SECRET` set (the App ID and Cert ID of a production keyset; steps in the README), `fetch` answers listings (`/itm/<id>`, with `var=`) and `/sch/` searches from eBay's Browse API, on the marketplace of the URL's domain. 5,000 calls a day. A new keyset worked without further approval (2026-12-26).

- A search maps `_nkw` (with `"phrases"` and `-words`), `_sacat` (or the category in the path), `_udlo`/`_udhi`, `LH_BIN`, `LH_Auction`, `LH_BO`, `LH_All`, `LH_ItemCondition` (3 new, 4 used, or ids from 1000), `LH_FS`, `LH_RPA` (returns accepted), `LH_TitleDesc` (descriptions too), `LH_PrefLoc` (1 the site's own country, 2 anywhere), `_ssn`, `_sop` (12, 1, 10, 15, 16), `_ipg` and `_pgn`. `_blrs=spell_auto_correct`, on eBay's "Search instead for" link, turns spelling correction off. `_from`, `_trksid`, `_trkparms`, `_odkw`, `_osacat`, `_dmd`, `rt` and the tracking of partner and shared links (`mkcid`, `campid`, `ssspo` and the like) are ignored.
- **Categories.** For many keywords eBay's page shows only one category, with the rest behind a link carrying `_oac=1`. The API searches all of them, so a search for "thinkpad t480" sorted by price starts with a fan, single keys and batteries. It names a likely category (`dominantCategoryId`, asked for with `ASPECT_REFINEMENTS`): the page's own choice on 7 of the 8 pages checked that showed only one (2026-12-26), but also when the page shows all, and never on ebay.at, .be, .ch, .ie, .nl, .pl and .com.sg. So the output says that it covers all categories, and page 1 links to the likely one. With `_oac=1` or a category in the URL there is no such link.
- `_ipg=240`, eBay's largest page, takes two calls of 120, because the API gives at most 200 results a call. A result that moved into the second call is listed once.
- Links shared from eBay's app (`ebay.us/m/...`, `ebay.io/m/...`) redirect to a listing, a seller or a store. `fetch` asks the API about every redirect target too, so a shared listing needs no eBay page. The result names the address the link led to. When the API cannot answer, the page at that address is read. `m.` addresses go to the API as they are. `cafr.`, `befr.` and `benl.` addresses are read from the page, in their language.
- Calls are not spaced. Spaced by half a second, the last of ten listings opened together ran out of time and were read from the page.
- A listing with several versions is refused as a listing (error 11006) and then read as an item group.
- The page is read instead for any other parameter or value, a repeated parameter, more than one buying format, a seller without a keyword or category, a keyword with `*`, a leading `+`, bytes that are not UTF-8 or over 100 characters, another `/sch/` path shape, a result window past 10,000, and `ebay.ph` and `ebay.com.my`.
- Searches for sold or completed listings are not in the API. A listing itself still answers for a time after it ends, sold or not.
- The page is also read when the API gives no result (rate limit, server error, unreadable answer, listing not found, or a third of the time gone, 6 seconds at most), when it warns about a search, and when it finds no listings, because the page adds those matching fewer words.
- A refused key also reads the page, under a first line that says why. A rejected token request points at the two settings and is not repeated for ten minutes; a 403, or a 401 on a new token, says that eBay may have to approve the key for its Buy APIs.
- Output and logs give eBay's error code, never its message, which could repeat a credential.
- **Delivery.** Without an address the API gives no cost for calculated shipping (15 of 50 results on ebay.com) and can name an item that ships as pickup only, so the output never calls pickup the only way. With `SHOPPING_POSTAL_CODE` and `SHOPPING_COUNTRY`, sent as `X-EBAY-C-ENDUSERCTX`, nearly every result that ships there has one. eBay repeats the address in its answers (`shipToLocationUsedForEstimate`): the output leaves it out, and test recordings are made without the setting. eBay ignores an incomplete or wrong code without saying so. The country counts here without `SHOPPING_CURRENCY`. As on eBay's page, a country the seller excludes reads "does not ship to", and one missing from the countries they name "may not ship to".
- **Values that mislead.** A seller without recent feedback is given as 0% positive, where eBay's page showed 100%, so 0% is left out. An auction that ended without a bid still answers "in stock". A unit price can repeat the price. An original price marked `LIST_PRICE` is the list price, not an earlier one. A search says that a listing has a coupon, but only eBay's page has the code. `total` is an estimate.

## aartech.ca (category, manufacturer, search, product)

`src/fetchaller/aartech/` — a Canadian smart-home/security retailer whose pages ship **no prices at all** in their HTML. Two different mechanisms hide them, and both are handled from one page fetch.

- **Listings** (category `/network-cable`, manufacturer `/genesis`, search `/search?q=`) mount a React app on an empty `<div id="search">`. The SSR HTML has the category blurb and footer, nothing else. The app calls `{base_index_url}api/search/{searchId}[/{systemSearchFilterId}]` with a static `api-key: zs-search` header (a literal in the site's own http-client chunk — not a credential, not session-bound).
  - Both ids come from globals the SSR page *does* emit: `var searchId = '3'; var systemSearchFilterId = '198';`. `searchId` selects the configuration — **2** = keyword search, **3** = category, **4** = manufacturer — and the filter id scopes it to that category/brand.
  - The app round-trips its parameters through the address bar (`history.pushState`), so **the page URL's query string is already the API's query string** and is mostly passed through verbatim. Two keys are not:
    - `limit` — absent, the API returns the entire catalogue, so `DEFAULT_LIMIT`(24)/`MAX_LIMIT`(100) bound it. `resolve_window()` is the single source of truth for `(page, limit)`, shared by the request builder and the renderer so the "further products not shown" count is measured against the window actually fetched.
    - **the search term** — this one is a trap. `?q=` is *not* the term and the API does not error on it; it ignores every plain spelling (`q`, `query`, `keyword`, `searchText`, ...) and returns the whole 3,432-product catalogue, which renders as a completely plausible "Search Results" page for a term nobody searched. The real form comes from the site's own autocomplete: `search?controls[${searchControlId}]=${term}`, where `searchControlId` is another SSR global. `controls[1]=cat6` → 126 hits, `controls[1]=zzzznope` → 0. `_normalize_query()` rewrites a caller-supplied plain term into that shape and **raises** if no control id was found, because an unfiltered catalogue under a search heading is worse than no answer.
  - Item fields: `price.amountText`/`listPriceText` (sale when list > amount), `quantityBreaks` (volume tiers per UOM), `stock.display.message` ("In Stock" / "Out of Stock" / "Normally ships in 5-7 days" / "On order with vendor"), `partNumber`, `manufacturer.title`, `totalHits`.
- **Product pages** hide prices differently: the markup ships empty `<template>` elements (`product-pricing-template` and friends) that a script fills from one embedded blob, `new window.catalog.ProductPreview({...})`, extracted with the shared `extract_json_object` brace scanner. Price lives in `uoms[]` (`text`, `listPrice`, `packSize`) with `price`/`list_price` as fallback, plus `quantity_breaks`, `stock.display.message`, `custom_fields` (specs), `HTML_description`.
- **URL shape cannot tell them apart** — `/network-cable` is a category and `/intermatic-dt200lt` is a product, both a bare single segment; products also appear as `/gen-50881102/slug.html`. So `is_aartech_catalogue_url()` only excludes what is certainly neither (`/`, `page`, `cart`, `checkout`, ...) and `fetch_catalogue_page()` fetches once and dispatches on content: `searchId` → listing, else `ProductPreview` → product, else **None** so the URL falls through to the ordinary HTML path rather than erroring. Exclusions match **whole path segments**, never bare prefixes — `/cart` must not swallow a `/cartridge-heaters` category, whose only symptom would be a silently price-free HTML fallback. The trade-off of the permissive filter is that a page which is neither gets fetched twice (once here, once by the HTML path); that is accepted for correctness on a rare path.
- Transport failures are converted to `{"error": ...}` in `search_aartech()`. Letting a `wafer.WaferError` escape would crash the whole tool call instead of reporting the URL.
- `HTML_description` is full of `&nbsp;`; `_plain_text()` folds U+00A0 at the seam so the rendered text stays `\s`-matchable.

## Costco (costco.com, costco.ca)

`src/fetchaller/costco/` — `grs.py` (catalogue search), `search.py` (URL parsing, rendering, entry point), `api.py` (the older Fusion service, now a fallback). Product pages are SSR with JSON-LD and stay on the HTML path (`content/costco.py`).

- **The site's search service is Google Retail Search** (observed 2026-10-05 in both sites' own traffic; page config `isGRSFeatureFlagEnabled: true`, `searchResultProvider: GRS`): `POST https://gdx-api.costco.com/catalog/search/api/v1/search` with headers `client-identifier`, `client_id` (`CABC`/`USBC`), `locale`, `searchResultProvider: GRS`. Body: `visitorId`, `query` (empty for a category), `pageSize` 24, `offset`, `orderBy`, `searchMode: "page"`, `personalizationEnabled`, `warehouseId`, `shipToPostal`, `shipToState`, `deliveryLocations`, `filterBy` (`attributes.category_uri: ANY("televisions")`, `attributes.brand: ANY("Samsung")`, `HIDE_OUT_OF_STOCK`), `pageCategories`. Required: `warehouseId`, `visitorId`, `personalizationEnabled` (400/500 without them). costco.ca's answers plain wafer; costco.com's needs Kasada's per-request signature (below).
- **Config comes from the page.** Every search/category page carries the service entry (`required_request_headers`, `required_request_parameters`), `warehouseLocatorSalesLocationApi` (endpoint + its own `client-identifier`), `locationCatalogAPIService` (delivery centres) and the anonymous defaults (`"defaultLocation":{"latitude":..,"longitude":..}`, `"defaultLocation":"M4V 2H7","defaultState":"ON"`), inside escaped RSC strings. Read once per six hours per domain; the 2026-10-05 values are the fallback.
- **Location.** `salesLocations.json?latitude&longitude&limit=50` (needs the locator `client-identifier`; 401 "Missing credentials" without it) → nearest `subType.code == "Warehouse"` (business centres skipped) → `warehouseId` `<id>-wh`. `distributioncenters?destinationPostalCode&stateCode` (anonymous) → grocery, distribution and pickup centres for `deliveryLocations`. costco.ca resolves to #1316 Thorncliffe Park; costco.com to #1 Seattle.
- **Response.** `searchResult.results[].product` (title, uri, brands, rating, attributes such as `model`, `promotional_statement`, `disp_price_in_cart_only`, `member_only`), `variantRollupValues.variantId` (the Costco item number), `inventoryResponse[]` keyed by `productId` (delivery/warehouse/original price, availability, promotion short texts), `facets`, `totalSize`, `redirectUri`, `correctedQuery`, `breadcrumb`. A keyword the site sends to a category returns `redirectUri: "/televisions.html"` and no results; it is followed.
- **URL vocabulary** is still the site's Fusion-era one: `currentPage` → offset; `sortBy=item_location_pricing_salePrice+asc|desc` → `price`/`price desc`, `item_review_ratings+desc` → `rating desc`, `item_startDate+desc` → `attributes.start_date_epoch desc`, `Brand_attr+asc` → `attributes.brand` (the `+` is decoded to a space by query parsing and restored); `refine=||Brand_attr-<X>` → `attributes.brand: ANY("<X>")`, other refine fields reported as not applied.
- An unknown category answers 200 with no results and no breadcrumb; the output says so rather than rendering an empty shelf. Once in testing a brand-filtered category returned 110 rows without inventory rows; it did not reproduce, and such rows render "price not returned", never a guessed price.

**costco.com is behind Kasada (2026-11-03).** Every costco.com catalogue POST (`client_id: USBC`) answered an empty `text/plain` **429** carrying `x-kpsdk-ct`, `x-kpsdk-r` and `KP_UIDz` cookies (4 of 4 over ten minutes, including one alone after a pause), while costco.ca's identical request answered 200, and the Fusion fallback answered 403. The site's own page, captured in the hardened discovery browser, sends the same body plus per-request Kasada headers (`x-kpsdk-ct`, `-cd`, `-h`, `-v`) and gets 200. The search page's HTML carries no results to fall back on. Cookies alone do not pass. wafer 0.7.12 classifies the refusal as `kasada` and, with a browser solver, opens the request's `Referer` page (`https://www.costco.com/`) and makes the call there, so the site's own script signs it; the search session therefore carries the server's solver. Measured 2026-11-03 through fetchaller: 3-9 s per search on macOS (a redirected keyword makes two calls), 19.6-25.6 s cold in the Linux image.

- **The browser's clock decides it in a container.** In the image, with the browser on UTC, Kasada refused even the page's own signed call (0 of 4, and 2 of 2 again with `TZ=UTC`); with `TZ=America/Toronto` (the IP's zone) it passed every time. wafer 0.7.12 runs a browser that would inherit a UTC system clock on Europe/London, and with no `TZ` set the same image and IP passed 6 of 6 reads (15.7-21.5 s at `timeout=90`). wafer keeps a `TZ` that names UTC, and only then does the refusal message name `TZ`.
- **The clock is not the whole verdict, and it moves.** On 2026-11-04, with the browser on Europe/London, the image passed 7 of 7 cold searches through 09:43 (19-23 s), then Kasada refused the page-signed call 2 of 2 at 11:24 and 11:30 on the same wafer code (the image's installed 0.7.12 matched the tree those runs mounted, file for file), while a macOS search at 11:28 passed in 8.5 s. The guarded proxy denied only trackers during the refused solve (Criteo, Dynatrace, Adobe, LogRocket, `smetrics.costco.com`). It is open with wafer (tracked as a wafer issue); eBay's verdict on the image moved the same way. Do not loop costco.com to measure it.
- **A refusal does not say whether anything was signed.** wafer hands back the unsigned 429 whenever the browser does not get the call through: a signed call refused, a solve that ran out of time, or a browser that failed before signing anything. The last happened right after a solve cut off in the Kasada SDK wait: the next call failed in 0.1-0.4 s with `TargetClosedError`, whatever its timeout (tracked as a wafer issue). So a refused POST with less than 5 s of its timeout left says the browser did not finish within the timeout and to retry with a larger one, and any other refusal with a browser says the browser did not get it through, never that a signed call was refused. In the image (amd64 under emulation), where a signed search takes 15-25 s, a costco.com read at `fetch`'s 10 s default failed 6 of 6 (2026-11-03/04); macOS signs one in 3-9 s.
- **One deadline for the whole read.** `search_costco` hands the page config, location, search and redirect-follow calls what is left of the caller's timeout, not the whole of it each (`grs.search` counts the limiter's wait against it too). Each call used to get the full timeout, so together they overran `fetch`'s own deadline, which cancelled wafer in the middle of a browser solve. The keyword fallback to Fusion runs inside the same deadline, ends 0.5 s short of it, and is skipped when under 4 s are left (its request first waits out Costco's 2-3 s spacing): on 2026-11-04 the catalogue gave up at 9.4 s of a 10 s read, the fallback ran on, and `fetch`'s bare "Request timed out" replaced the catalogue's reason and its advice to raise the timeout.
- **No cookies on the service calls, as on the site's.** The page calls gdx-api and ecom-api cross-origin with `fetch()`'s default credentials: a capture of a real page load shows `cookie_names=[]` on every such request, each carrying `x-kpsdk-ct/h/v` (and `-cd` on the POST). The browser that signs a search brings back the page's cookies, among them the consent record `tcm` (`Domain=.costco.com`, a raw JSON value, expiring 2027-12-09), and wafer saves them to `cache_dir`. ecom-api answers a request carrying `tcm` with a bare 403 (134 B), every time; `BCO` and `dtCookie` alone are accepted. On one shared session that broke every later location read: costco.ca's at once, costco.com's when its six-hour location cache lapsed, and any session on the same `cache_dir`, across restarts. So `api.py` keeps three sessions: pages and Fusion (shared cache), ecom-api (no browser, no cache, nothing ever written to its jar but ecom-api's own) and gdx-api (browser solver, no cache). wafer 0.7.12 no longer hands the page's cookies back from a signed call: on macOS, after a signed search, `tcm`, `BCO` and `dtCookie` were in neither the jar nor `cache_dir`, and the same session's next location read answered 200 (2026-11-03). The sessions stay apart anyway, because the site's own calls carry no cookies.
- A refusal that survives all of that is an error naming Kasada (and whether a browser was available), never an empty shelf.

## The Home Depot (homedepot.com, homedepot.ca)

`src/fetchaller/homedepot/` — `urls.py` (classification), `com.py` (US gateway), `ca.py` (Canadian page state + services), `render.py`, `page.py` (entry point, returns content / error / None).

### homedepot.com — federation gateway

Every www.homedepot.com page except `/` answers a session that has not run Akamai's sensor script with a 2.5 KB behavioural-challenge interstitial (`sec-if-cpt-container`, `/OoRxdoGWb/...` script): 403 on a cold session, 200 on a warmed one. wafer's `Profile.SAFARI` gets exactly one page through before the same wall, which is Akamai's first-view grace and not a fix. Passing it needs the browser solver — wafer's concern. From wafer 0.7.3 it clears it on macOS (~6 s cold) and returns the server's own document. From wafer 0.7.6 it clears it in the Linux image too (~11 s cold, plain reads after; 2026-10-08, 5/5 pages through the image's stdio server). On 0.7.10 and 0.7.11 the image's solve ran to its ~142 s budget and failed (2026-11-03): wafer's user-agent override placed Accept-Language right after User-Agent, an order no stock Chrome sends, and Akamai refused it from Linux and Windows but not macOS. wafer 0.7.12 sets the languages with Chrome's `--accept-lang` flag; through fetchaller in the image a cold `/c/` page then took 17.4 s. The browser's version mattered too: those runs were on Chrome for Testing 154, and after the image moved to 157 (2026-11-04) 0.7.11 passed 3 of 4 there, a pre-release 0.7.12 4 of 4 (12.6-15.5 s) and the released 0.7.12 1 of 1 (18.8 s). Through 0.7.5 Akamai refused every solve there: with no GPU, Chrome rendered WebGL on Mesa's llvmpipe, which Akamai rejects, and 0.7.6 renders on SwiftShader instead. (0.7.2 reported those failures as solved and returned the browser's script-mutated DOM, which leaked an inline script into `/c/` articles.) A solved document can carry one inline `<script>Object.defineProperty(document, "referrer", ...)</script>` that a plain read of the same page lacks. wafer logs it `source=network`, so the server sent it, and extraction drops it with every other script. The data, however, never came from the HTML: the React experiences `POST /federation-gateway/graphql?opname=<op>` (same origin; `apionline.homedepot.com` answers the same), and that endpoint usually answers a plain cold request, but can return an Akamai 206 refusal. Headers: `x-experience-name` (`general-merchandise`, `search-desktop`, `browse-desktop`), `x-hd-dc: origin`, `x-debug: false`, `Origin`, `Referer`.

- **No query strings to copy.** The site generates queries at runtime from component data models (`Qe("ProductSort").shape(...)` in the bundles), so the queries in `com.py` were assembled from those declarations and the SSR `__APOLLO_STATE__`, then validated: the gateway reports *every* unknown field by name (`FieldUndefined: Field 'x' in type 'Y'`). Introspection is 401.
- **`product(itemId)`** — identifiers (Internet #, model, store SKU, UPC), `details` (description, `descriptiveAttributes` bullets — some are `<a>` links and are rendered as links), `specificationGroup`, `pricing(storeId)`, `fulfillment(storeId)` (bopis/boss/sth/express with dates, charges, anchor-store inventory, excluded states), `taxonomy`, `info`, media. An unknown id answers HTTP 200 with `ItemId: N not found` and `product: null`. No documents/manuals or variant list exist on `Product` (`infoAndGuides`, `superSku`, `variants`, `documents` are all undefined).
- **`searchModel(keyword?, navParam?, storeId, ...)` + `products(startIndex, pageSize, orderBy, filter)`** — search (`/s/<kw>`) and browse (`/b/.../N-<nav>[/Ntk-x/Ntt-<kw>]`). URL → variables exactly as the site's router: `Nao` → `startIndex` (24 per page), `sortby`/`sortorder` → `ProductSortField` (`BEST_MATCH`, `TOP_SELLERS`, `TOP_RATED`, `PRICE`, `MOST_POPULAR`, `NEW_ITEMS`, `PRODUCT_NAME`, `BRAND_NAME`; defaults `BEST_MATCH` with a keyword, `TOP_SELLERS` without), `lowerbound`/`upperbound` → `filter: {rangefilter: "price", lowerBound, upperBound}`. `searchReport` and `appliedDimensions` echo what was applied and are what the output reports. Three 200s that carry no listing: an unknown `N-` value (null report, no products → error), a keyword the site redirects (`dewalt` → `metadata.searchRedirect: /b/DEWALT/N-5yc1vZ4j2`, null report → followed with the caller's paging/sort, disclosed), and a page past the end. Applied refinements also appear in `taxonomy.breadCrumbs` (`dimensionName: "Price"`) and are kept out of the category trail.
- **`reviews(itemId, startIndex, pagesize, recfirstpage)`** — asked under `x-experience-name: paginated-product-reviews`, the experience the site's own reviews page names. Under `general-merchandise` the gateway stopped exposing it by 2026-11-03 ("Field 'reviews' in type 'Query' is undefined"); the same query under the reviews experience answered every page. BazaarVoice-shaped (`Results`, `TotalResults`, `Includes.Products`), `startIndex` 1-based. **Pooled across the variant family**: a page for 204279858 returns reviews of 203164241, 203164237 and 308959619 too, each with its own `ProductId`, and `Includes.Products.store` is whichever member leads that page (page 2 reported 4.7 from 7,519 for a product rated 4.6 from 11,399). `Includes.Products.items` carries every member's statistics including `RatingDistribution`; the renderer uses the entry whose `Id` is the URL's and marks each review of another variant. Fetched in one request with `product(itemId) { identifiers }` for the title.
- **`storeSearch(storeSearchInput, pagesize, radius)`** — full store records (hours, phones, services, pickup flags, coordinates). `storeDetails(storeId)` exists but has none of that. Store URLs carry the ZIP (`/l/<name>/<ST>/<city>/<zip>/<id>`), so the ZIP is searched and the id picked out; ids are zero-padded (`0121`). A relocated store's old id is absent and its replacement is named "Midtown Manhattan (Relo 6177)" — that label is followed and disclosed.
- **The gateway session never shares wafer's cookie cache.** On 2026-10-07, after about forty gateway reads and eight cold browser solves of homedepot.com pages in half an hour, every gateway read answered **206** with `{"data":{"GenericError":null},"error":[{"message":"Generic errors"}]}` from `Server: AkamaiGHost` while the home page still loaded, and it lifted within ~20 minutes. It read as the edge refusing everyone; the cause was ours. The gateway session was built with `cache_dir=get_wafer_cache_dir()`, the cache the fetch tool's browser solver writes, so after a failed solve of a homedepot.com page every gateway POST carried that solve's flagged Akamai cookies (`www.homedepot.com.json`) until they expired. On 2026-10-08, in one Linux container: a gateway read passed before the failed solve, passed after it on an empty cache, was refused (206) on the shared cache, and passed again on an empty one. The gateway now borrows the server's audited, guarded solver, with cookies kept by wafer only in its own memory-only session; Canada's browser-free session remains separate. `com.py` still reports an unresolved 206 as the edge refusing (not a partial result) and holds the gateway: reads in the next 10 minutes fail at once, saying so; the first read after the hold is the probe, which doubles the hold (cap 30 minutes) if refused and releases it if answered. A 403/429, or a 206 from the edge, trips it; any other non-200 is an ordinary gateway error. Reads already in flight when the refusal starts join that hold rather than each doubling it, and only a read sent after a hold began can release it. A failed solve (browser attached, render fallback also failed) holds homedepot.com *pages* for 10 minutes too: where the solve fails it fails every time, ~60 s each, so the next page read fails at once with that reason instead of sending Akamai another failing solve.
- **Store**: pricing, pickup inventory and badges are per store. With none selected the site's SSR assigns #121 Cumberland, GA; the same id is sent and the output names it.
- **Referer is the page being read.** Every gateway call sends the caller's page (`/p/...`, `/s/...`, `/b/...`, `/l/...`, the reviews page), on `https://www.homedepot.com` without its fragment; a followed keyword redirect sends its target's page. It sent the root (`/`) until 2026-11-05. The page is the one the call is made for, and it is where wafer clears Akamai when it routes a refused call through the browser: in the image on 2026-11-05 a product page's clearance (refused, script, reload, passed) carried to a gateway POST over wreq (200), and the root's did not (the root is never refused, so its script never runs; the retried call drew 206 again, with `_abck` validated). Neither the home page nor a product page sets a `Referrer-Policy` (header or meta; the product page's 403 refusal documents carry none either), so Chrome's default applies and a same-origin call sends the full page URL; the home page's own gateway calls carry `https://www.homedepot.com/` (wafer, 2026-11-05). On 2026-11-06 wafer captured the browser using apionline.homedepot.com, but also recovered the original www gateway; no endpoint change is required.
- **A raised refusal holds too.** A refusal wafer raises rather than returns (`ChallengeDetected` with the answer on `.response`, `RateLimited` after its retries) holds the gateway exactly like a returned 206/403/429, and reports the edge's own message. wafer classifies the edge's 206 as an Akamai API refusal, solves on the Referer and retries the original HTTP POST; without a solver, or after a failed recovery, it raises.
- **Real gateway recovery verified in the Linux image (2026-11-06).** An unsolved product GET issued cookies; the next www gateway POST returned 206; the existing guarded browser navigated the product Referer (403 → 301 → 200), wafer imported 17 cookies and retried over HTTP, returning product 204279858 / DCD771C2 with 200 from envoy. Fetchaller's actual stdio MCP path completed recovery in 14.79 and 15.44 seconds at 09:29 and 09:32 EST. Native macOS reads returned the correct product directly and did not exercise recovery. See `scripts/verify_homedepot_recovery.py` and `docs/testing.md`.

### homedepot.com — pages on the HTML path (`content/homedepot.py`)

Articles, guides and landing pages (`/c/...`) are not gateway reads; they take the HTML path (and need the browser solver for the Akamai challenge). Two things go wrong there, and both read as a finished page:

- **Chrome and controls render as text.** The header app (`.hfapp`: a ~1,400-character category mega-menu, store picker, cart), the footer app (`#footer-static.hfapp`: legal links, a 1.5 KB survey URL) and the `emt-links` SEO block are removed. Inside an article the table of contents printed each step twice ("1. 1" — the step number is a `<button>`), slideshows printed their unhydrated `0 / 0` counter (a sibling of `.swiper-wrapper` inside `.swiper`), and "See More"/"Show More" were paragraphs. Only number-only and See/Show/View/Load More/Less buttons go; a button whose label is content stays. The breadcrumb (which lists the current page twice) becomes one linked line, and the topic chips one deduplicated `Tags:` line.
- **Landing pages are read from their layout data, never their HTML.** A `#root.landing-page` is a Contentful `UniversalLayout` in `__APOLLO_STATE__`: `sideNavigation`, `heroCarousel`, then `flexibleCluster1..N` sections of components. The server's HTML draws only some of them — `/c/customer_service` shipped its breadcrumb and heading and none of its help topics, cards or contact numbers (252 characters of output; 6.4K from the layout). Rendered: `Section` (title), `VisualNavigation`/`PromoVisualNavigation` (linked items), `SideNavigation`, `ImageHotspot`/`HeroFlattenImage` (hotspot actions), and card-like components (`ContentAccordion`, `CapabilityCard`, `Spotlight`, `Hero`: heading, subtitle/description, Contentful rich text, CTA link). Sponsored banners, `MedioInline` app banners, `SeoLinks` and related searches are skipped. Links are kept only for `http(s)`, `tel:`, `sms:` and `mailto:`. With no readable layout the HTML path runs as before.

### homedepot.ca — page state and services

Not blocked: every page answers plain wafer. But it is an Angular app whose data is transfer state in `<script id="hdca-state" type="application/json">`, keyed by entry name, and the markup alone loses it.

- **Product** (`/product/<slug>/<code>`, `/produit/...`): `product-<code>` holds name, description, bullet `productFeatures`, `classifications` (spec groups, all named "Categories", flattened; units appended only where the name does not already state one), `variantOptionsSorted`, `documents`, warranty, origin, and `bvReviews` (first page of BazaarVoice SEO HTML: the review title is the review's **direct-child** `itemprop="name"`; a descendant search returns the author's). The state's `price` is the plain sell price — a sale's was-price and saving are only in `GET /api/productsvc/v1/products-localized-basic?products=<codes>&store=7274&lang=<en|fr>` (`optimizedPrice.displayPrice/wasprice/savingsAmount/percentSaving`, online `stock`), and promotions in `/api/promosvc/v1/promotions`. An item with `productStatus: "OU"` has no `displayPrice` there or in listings and the page shows no price; its catalogue `price` is reported as that, not as the price. An unknown code renders "Product Not Found" with HTTP 200 and an all-null `product-<code>` skeleton.
- **Category** (`/en/home/categories/....html`, `/fr/accueil/categories/...`): `aemContent-<slug>.plpData` — 40 products, facets, sorts, `searchReport` (`startIndex` is the **page number**). SSR honours `?page=`, `?sort=` (`relevance`, `price-asc`, `price-desc`, `reviewAvgRating`) and `/f/<label>/<key>` refinements, whose keys are cumulative (`boj-9wh-oj2` includes the active filter). Department landing pages (`tools.html`) have no `plpData` and take the HTML path.
- **Search** (`/search?q=`, `/rechercher?q=`): the page carries no results; `GET /api/search/v1/search?q=&pageSize=40&lang=&page=&sort=&filter=` does. `lang=fr` matters (without it "perceuse" matches a "Perseus" sink). `searchReport.keywordRedirectUrl` is the site's own redirect ("drill" → Drills category) and is followed with the caller's page and sort, unless a `filter` is set.
- **Sequence**: the JSON services answer only after a page. Measured 2026-10-04: `products-localized-basic` cold → Akamai 403; same request after its product page in the same session → 200. So `ca._service()` loads the page first (once per 30 min per process), sends it as `Referer`, and on a challenge reloads it and retries once. A search loads its own search page first for this reason.
- **Store**: no store selected means store 7274, which `/api/storesvc/v1/stores/7274` names "Online" / "CANADA ECOMMERCE". `storeStock` there is always out of stock and is not reported.
- Redirects are followed by hand and only while they stay on `homedepot.ca`; the shared session runs with `follow_redirects=False`.

## Best Buy Canada (bestbuy.ca)

`src/fetchaller/shops/bestbuy_ca.py`: search, category and product pages in English and French, from the site's own JSON feeds. No browser: on 2026-12-24 the feeds answered plain wafer while the search page drew an Akamai challenge.

- **Addresses**: `/en-ca/search?search=`, `/en-ca/category/<slug>/<id>`, `/en-ca/product/[<slug>/]<sku>` and their `/fr-ca/` forms. `page` (24 rows, as on the site), `path` (the site's facet filter) and `sort` (`bestMatch`, `priceLowToHigh`, `priceHighToLow`, `highestRated`) are applied, anything else is named as not applied.
- **Feeds**: `/api/v2/json/search`; one `/ecomm-api/availability/products?skus=a|b` per page for online stock and the `sellerId` that search rows lack; `/api/v2/json/product/<sku>` plus a search for the SKU, because the product feed's rating is null. If stock or the rating cannot be read, the output says so and is not cached.
- **Region**: Ontario, the site's own default. Prices matched in British Columbia on two products; the environmental handling fee did not.
- **Redirects**: a redirected keyword answers `redirectUrl` and no products. A search, category or product target is read and disclosed, with the caller's page and sort ("ps5" goes to a category); anything else is an error naming it ("flyer"). A search with a filter was answered, not redirected (2026-12-25).
- **Traps**: an unknown category id is ignored and the whole catalogue answers, so every row must carry the id. A sold-out item keeps its sale price and `isPurchasable: true`; `availability.onlineAvailability` decides. Matching is loose ("64gb" returns 24 GB models first). A price sort can have products pinned above its first page, unflagged (six for "tv", 2026-12-25): they are marked. The ranking and total move between requests, so pages can repeat rows. The product feed's `SaleEndDate` is a UTC-7 clock. The "Weight" spec can be the shipping weight.
- **Not read**: store pickup stock, review text.

## Staples Canada (staples.ca)

`src/fetchaller/shops/staples_ca.py`: `/search` and `/collections/<handle>` in English. The pages sit behind a Cloudflare challenge and draw their products in the browser from Algolia, which answers plain wafer with the public key every page carries, so no browser is used. Product pages take the HTML path through that challenge, so `fetch` defaults to 45 s for the site; `/fr/` listings are an error naming the English address.

- **Asked as the site asks**: Best Match through its Algolia composition (the plain index, said, if that is refused), the other sorts through their replica indexes, with the filters of a signed-out visitor. 32 rows a page. Searches page and sort with `indices[shopify_products][page]` and `[sortBy]`, collections with `page` and `sortBy`; both forms are read.
- **Search**: an all-digit search is matched as item numbers first. A search the site redirects to a collection is followed and disclosed (untested: no capture).
- **Stock**: warehouses, supplier and number of stores holding the item, for all of Canada. It agreed with two product pages (2026-12-24). A record without stock lists prints `-`, never "none".
- **Traps**: `inventory_available` is true on every record and `inventory_quantity` goes negative on stocked items; neither is read. An unknown collection and an empty one both count 0, so both are an error. The total moves by a few between pages.
- **Not read**: delivery and pickup for a postal code; the data names no seller.
- A rotated key, app or composition id is read again from a loaded page's `window.ENV.algolia_API`.

## ui.com (UniFi store, tech specs, installation guides)

`src/fetchaller/ubiquiti/` — three Ubiquiti properties, all Next.js, plus a new `get_unifi_manual` tool. The store is the dangerous one: its HTML carries the marketing copy **and the price**, so the generic path returns a product page that looks complete while every technical specification is missing. There is no visible symptom.

- **Dispatch is by Next.js route, not URL shape.** `__NEXT_DATA__["page"]` gives the route template, and the store serves the same product under `/us/en/category/...` *and* `/us/en/pro/category/...` while rewriting both onto one route. Handled routes: `…/category/[category]/products/[product]`, `…/category/[category]/collections/[collection]/products/[product]`, `…/category/[category]/collections/[collection]`, `…/category/[category]`, `/[productLine]/[category]/[product]`, `/[productLine]/[category]`.
  - The two **collection** routes matter: door access and cameras file their products under a collection, and a bare collection URL resolves to that collection's current product (`currentProductId` says which). Both carry a product payload and are read as product pages — without them a door-access product silently loses all five of its spec sections while still rendering a plausible page.
  - An **unknown category is a soft 404**: the store answers HTTP 200 and rewrites onto its home route (`/[store]/[language]`), whose payload is the storefront's own (`recommendedProducts`, `whatsNewCards`) with nothing about the category asked for. A URL that names a category but lands on that route is reported as "no such category" rather than falling through, which would render the home page under a heading the caller supplied.
  - Anything else returns **None** so ui.com's blog, help centre and downloads portal fall through to the ordinary HTML path. Hosts: `store.ui.com` and `<cc>.store.ui.com` (ca/eu/uk/…, each its own currency), `techspecs.ui.com`, and `ui.com`/`dl.ui.com` for `/qig/<slug>`.
- **Specs** live in `technicalSpecification.sections[]`, and each section's `features[]` is a **flat** list mixing three `__typename`s: `…FeatureGroup` (a heading such as "MIMO"), `…FeatureEntryText` (`value` + optional `note`), and `…FeatureEntryFlag` (`"True"`/`"Empty"`). Group children are *not* nested — they are later entries whose `feature.parentId` points back at the group, so `render.spec_sections()` rebuilds the nesting from that id.
  - Absent flags render as `—` rather than being dropped: "this model has no 6 GHz radio" and "nobody said" are different answers, and silence reads as the second.
  - Multi-line values are meaningful — `Operating Frequency` carries a whole regional band plan in one string — so newlines become indented continuation lines instead of one run-on.
  - Sections with `section.type == "Overview"` are the compare-grid badges. On a product page they duplicate the visible Overview section and are skipped; on a **category** page they are the only specs present and are exactly the card badges ("WiFi 7", "6 GHz Radio"), so there they are rendered by `spec_badges()`.
- **Price**: amounts are integer minor units, and **the divisor is the currency's ISO 4217 exponent, not a flat 1/100**. `jp.store.ui.com` prices the U7 Pro Wall at `{"amount": 36391, "currency": "JPY"}` and displays ¥36,391; dividing by 100 there reports ¥363.91 — a silent 100× error on every product in that store, with no symptom anywhere. `_CURRENCY_EXPONENTS` lists only the exceptions (0 for JPY/KRW/VND/…, 3 for KWD/BHD/…).
  - `minDisplayPriceWithSurcharges` is what the store charges and displays ("$290.00, Surcharge incl."); `minDisplayPrice` is the base. The charged figure always leads and the base is named only when they differ, with the surcharge type (`productSurchargeTypes`, e.g. `Memory`) spelled out — rendering the base as *the* price would undercount most of the catalogue.
  - Both `minDisplay*` fields are the **minimum across variants**. On a product sold in several configurations (USW Flex Mini: 39/119/189) a bare figure reads as *the* price, so it is rendered `from 39.00 CAD` whenever the variants disagree.
  - Availability comes from `variants[].status` plus `soldOutAt`/`restockEtaAt`.
- **Category pages** carry the *whole* sibling set — every sub-category of the parent, because the filter chips switch between them without navigating. `render_category()` expands the group `queryParams.category` names and lists the siblings by name and count rather than dumping all of them; an unrecognised category (e.g. `all-wifi`) lists everything.
- **Installation guides** (`ui.com/qig/<slug>` → `dl.ui.com/qig/<slug>/`) are SPAs whose HTML is a 7KB shell — read it and the only visible text is the copyright line. Pages are separate JS assets registering a serialized DOM tree: `[tag, attrs, children]` with text nodes `[0, "text"]`. It is **not JSON** (bare identifier keys: `viewBox:` but `"xmlns:xlink":`), so `guide._LiteralParser` parses it properly rather than eval'ing or regexing.
  - **The guides have no text layer.** Every word is outlined vector art — not one `<text>`/`<tspan>` across the guides sampled — so nothing can be extracted by trying harder, and `render_guide()` says so plainly instead of returning page furniture that implies the guide was read. It returns the page inventory and the real outbound links (support, help centre, app stores) instead. The parse still runs whenever a page *does* declare a text element.
  - **A 200 proves nothing here**: `dl.ui.com` answers with a ~440KB app shell (redirecting to techspecs.ui.com) for any slug with no guide. A guide is recognised by its bootstrap markers, and their absence is reported as "no guide published at <the URL you asked for>" — deliberately not the redirect target.
  - Two runtime generations: the current one declares `QIG_CONTEXT.PAGE_TUPLES`; older guides (`u6-pro`) predate it, so the page list is recovered from the show/hide CSS (`[data-current-page=A]`) paired with the build hash on `runtime-<hash>.js`. The legacy payload also registers the `<svg>` at top level instead of inside a `<div data-page>`.
  - Some guides ship links with Illustrator's export id glued on (`…watch?v=Oja-PE0fFew_00000111178…1150_`, a different suffix per page for the same video). The suffix is stripped — it does not resolve with it attached.
- **`get_unifi_manual(url, format)`** — Ubiquiti publishes **no PDF** for current products (every `dl.ui.com/**/*.pdf` path returns the app shell), so the web guide *is* the manual. Each page is reconstructed into a standalone SVG and PyMuPDF — already a dependency for PDF reading, **no new dependency** — turns those into one combined vector PDF, one PNG per page, or the raw SVGs. Two MuPDF limitations have to be worked around in `page_svg()`, and both otherwise produce a page of black silhouettes rather than an obvious error:
  - **No CSS selector support.** A document styled entirely through `.stNN` classes renders as solid black, so each class's declarations are folded into the element's own `style` (class first, inline style last so it still wins).
  - **No gradient support at all** — `fill:url(#gradient)` paints identically to an unresolvable reference. Gradients are flattened to the average of their stop colours (following Illustrator's `xlink:href` re-pointing, which leaves the referring gradient stopless), which turned the U6-Pro's hero illustration from a black blob into the white AP it is. Separately, these guides reference paint ids that exist **nowhere in the document** — 164 on one `u6-pro` page — and SVG 1.1 mandates `none` for an invalid paint reference with no fallback, so those are painted `none` rather than black. A reference that *is* defined but unsupported (a `<pattern>`) is left alone rather than silently erased, and `clip-path`/`mask` references are never rewritten since they are structural, not paint. Files are written under `DATA_DIR/manuals/<slug>/`, never a caller-supplied path. Guide pages are one tall scroll (320 × 4684 units), so PNG scaling is bounded by **total pixels**, not DPI.

## vacuumwars.com (comparison tool dataset, leaderboard cards)

`src/fetchaller/content/vacuumwars.py`. Independent lab testing of robot, cordless, upright and carpet-cleaning vacuums. Anonymous throughout; there is **no credentialed path** to any part of the site.

**`/compare/robot-vacuums/` is the whole value and the plain HTML path returned none of it.** The tool is an Alpine.js app whose empty state — "No products found.", "No brand found.", "Accordion Title" — renders as a comparison board with nothing on it rather than as a failed read. The dataset is in fact inline in the page as `window.vwProducts`: 91 fields per listing, carrying Vacuum Wars' **own lab measurements** (suction kPa, airflow cfm, carpet deep clean, crevice pickup, flattened pet-hair pickup, seven-inch hair tangle, mopping water, ft² per charge) and the five star scores those roll up into. Nothing else on the site publishes this in machine-readable form. It is parsed here and the shell is discarded — content analysis, not a blocking problem, so none of it is wafer's.

Four things about that dataset decide whether the output is honest:

- **One request gets everything, and there is no second request to make.** The tool paginates client-side over the array (`vwProducts.length / this.itemsPerPage`), and WordPress has no route behind it: `/compare/robot-vacuums/page/2/` is a hard 404 with a 306 KB error body, carrying no `vwProducts` at all. Paging for more returns nothing, not a duplicate.
- **Tested and merely listed are different populations, and the tested one is small.** On 2026-09-11 the array held 894 listings, of which 222 carried any lab result and 205 a star score; after variant collapsing that is 752 rows, 187 of them tested. So roughly three quarters of the catalogue is a spec sheet for a robot the lab never touched. They are counted separately, ranked separately, and an absent measurement renders `-`, because "we never tested this" and "it scored nothing" must not look alike.
- **Colour variants are the same robot, and only the specs can prove it.** About a sixth of the listings are a second shell of a model already present, and they collapse only when brand, base name, every measurement **and every spec the table prints** match. Matching on measurements alone is the trap: three quarters of the catalogue has a null for every measurement, so the signature goes degenerate there and the rule decays to brand-plus-name. That merged an "OKP L1" rated 1400 Pa with obstacle avoidance into an "OKP L1 (White)" rated 4000 Pa without it, and an "Airrobo T30+ (White)" into the "(60-Day Dock)" SKU costing three times as much — one member's specs printed beside the other member's price, the exact substitution "from" exists to prevent. Because the site types the same field as `4000` on one listing and `"4000"` on the next for about 40% of the numeric specs, the comparison is on the rendered value, not the raw one. A trailing parenthetical is dropped **only where dropping it is what merged the rows** — more than one listing, under more than one name. A row that stands alone keeps the name the site gave it: "(No self-empty station)", "(No AutoEmpty Dock)", "(Amazon Exclusive)", "(Hub 2 required for Matter)" and bare model numbers like "(7550)" are not colours, and "Eufy L60 (No self-empty station)" sits in the catalogue right beside "Eufy L60 with Self Empty Station". Stripping by default renamed 158 rows, 16 of them load-bearing. Where the merged variants' prices disagree the row says **"from"** and quotes the cheaper, the same rule ui.com's `minDisplay*` fields get — and it says "from" when a member carries no cached price at all, since a bare figure on a two-listing row claims both cost it. Two rows still share a name where the site itself lists one twice (`3i G10+`, `Lefant M210 Pro Omni`); their specs differ visibly and there is no disambiguator in the data.
- **Prices are the tool's last cached Amazon figure** and drift from the live figure the article pages show. They move independently of the scores and are labelled as cached — and that caveat is printed **before** the tables, not after, because at the catalogue's real size the full render is ~30k tokens and the fetch tool's 25k default cut the closing paragraph off. For the same reason the spec table runs tested models first, so a budget-truncated read keeps the lab results and loses only manufacturer specs; it carries no score column, since the ranked table above already has one for every row that has a score; and the header prints a per-brand index of the untested tail. That tail is sorted by brand, so a cut takes whole brands off the end of the alphabet — without the index a truncated row reads as a model the site does not list.

**Rank means rank.** Sixteen models carry individual test results but no overall score. They belong in the tested table, but numbering them would make a dataset position read as a placing, so their rank cell is `-` and the table states how many trailing rows are unordered. A genuine score of `0` is a score and still ranks.

**There is no JSON endpoint, and looking for one is settled.** The comparison app's bundle is byte-identical on both hosts and makes exactly one network call — `fetch("/wp-admin/admin-ajax.php")` with `action: vacuumwars_send_message`, the feedback form. `vacuumwars_send_message` is the only action string in the bundle. The dataset is only ever inlined into the HTML, so the 2.6 MB page fetch *is* the cheapest available read; there is nothing lighter to find. `robots.txt` disallows `/compare/` but then explicitly re-allows `/compare/robot-vacuums` and `/compare/robot-vacuums/`, so the one path this module reads is the one the site deliberately opened, and GPTBot/CCBot/Google-Extended are all allowed too. Because every fetch costs the site a full render of that page, `vacuumwars_limiter` throttles the domain at 2s despite no block ever having been observed — politeness, not evasion.

**Never hardcode a total.** Vacuum Wars adds listings continuously, so every figure above is a dated measurement, not a constant; `scripts/verify_vacuumwars.py` prints the current one. The earlier claim that the array could not be captured whole from a client was wrong — a plain wafer fetch returns all 2.6 MB and parses the array entire — so the counts are measurements, not floors.

**Three hosts, one dataset, and every structured read is routed to one of them.** `compare.vacuumwars.com` is the tool's own front end: uncached nginx, the array ~2 KB into the document instead of ~285 KB, 370 KB smaller overall. The WordPress page is a WP Engine page cache behind Cloudflare serving a copy of the same dataset on `max-age=600, must-revalidate`. Scores agree for every slug present on both, but the two are not identical and must never be assumed equal — the invariant is **containment**, everything on the WordPress page is on the lean host, with the lean host possibly ahead.

`route_compare_url()` maps the exact tool URLs (`vacuumwars.com/compare/robot-vacuums[/]`, `robotvacs.com/`) onto the lean host for any structured GET. It is a strict set membership test, never a prefix match, so `/page/2/`, the `-vs-` URLs, `/compare/` and `/embed/` keep their settled behaviour and a query string suppresses routing entirely; `raw=true` always fetches what was named. The routed read is disclosed with a `[Fetched via: ...]` line, including on a cache hit, and `_category_label()` pins the heading to "robot vacuums" for the lean hosts so it does not drift with the host that answered.

On the **size** of the lag, be careful not to over-read it. It was observed once at three records and had closed within hours, which a plain 600s edge cache explains; the weeks-stale observation below is the cordless page, a sibling on the same origin, not this one. Routing does not depend on the lag being large — it wins on bytes at zero lag — so do not claim "weeks" for the compare page. The live script prints a dated lag line on every run and those accumulate into the real figure. Every route on that host is the tool, so `is_compare_url()` decides on host there and on path only for the main site; that host serves **no `robots.txt`** (the path answers 404 with the app shell), and every route on it other than `/` 404s. `robotvacs.com` is the tool's public name — the site's own article calls it that and links there, so it is the URL a caller is most likely to arrive with. It 301s onto `/compare/robot-vacuums/`, and extraction keys off the URL wafer ended on, so the dataset is read either way; the host is named in `is_vacuumwars()` so the rate limiter, which keys off the URL as asked for, still fires on it.

**Failure is disclosed, never silent.** If the lean host errors, or answers 200 without the array, `fetch_url` re-reads the URL the caller named and leads the output with a line saying the lean host did not answer and that the copy it fell back to can lag. A silent fallback would hand back a cached copy as though it were current, which is exactly the substitution this module exists to prevent. If that second read fails too, the error reports against the URL the caller asked for.

**Settled: the reverse-soft-404 routes carry nothing.** A head-to-head URL such as `/compare/robot-vacuums/<slug>-vs-<slug>/` and `compare.vacuumwars.com/embed/?product1=&product2=` both answer **HTTP 404 while serving the real compare template**. Neither body contains `vwProducts`. `fetch_url` errors on any status ≥ 400, so a caller sees `HTTP 404` rather than a board rendered from an error page, which is the correct outcome. Do not re-open this.

The comparison tool is **robot vacuums only** — `/compare/cordless-vacuums/` is a hard 404, and no other category page carries `vwProducts`. Cordless, upright and carpet-cleaner data lives in the article prose and in the same `.vwx-` leaderboard cards, which render fine. Do not assume tables: the cordless page went from score tables to cards between 2026-08-04 and 2026-09-06 and now has zero `<table>` elements, which broke a live gate asserting the literal header "Vacuum Wars Overall". The instructive part is *when* it broke. A fetch on the morning of 2026-09-11 still returned the old 705 KB table layout, byte-for-byte the shape the Internet Archive holds for 2026-08-04, and the current 527 KB card layout appeared only after the cache regenerated that afternoon. **A page on this host can be served weeks stale despite a 600s `Cache-Control`, and it flips without warning**, so a capture is evidence of what the cache held, not of what the site serves. Re-fetch and check the Internet Archive before concluding the site just changed. `compare.vacuumwars.com` is uncached and is the only reliably current source. Those pages must be gated on every carded product surviving into the markdown with its score, never on a string the site owns and can rename. Extraction is gated on the `/compare/` path *and* the global being present: a review page carrying the same global must never be thrown away and re-rendered as a spec table. When a `/compare/` path has no readable dataset the output says so — but **only if the page is actually the app**, detected by its own two root Alpine components (`fetchData`, `infiniteScroll`) with the empty state as backstop. Matching on Alpine merely being present is too broad: 12 of the 17 bindings on that page are generic disclosure widgets, so a theme that adopted Alpine for a menu would put the warning on every article under `/compare/`. `vacuumwars.com/compare/` itself is not the tool; it is an ordinary WordPress article announcing RobotVacs.com, and warning that the dataset "could not be read" on a page that rendered perfectly invents a failure, which is this module's own bug pointed the other way.

**Leaderboard cards** (`.vwx-pc`, on the Top 20 page and on every single-product review) render each product **twice**: a collapsed table row and the expanded panel behind it, both of which survive markdownify, so a model's name, image, score, price and buy link each appeared three to four times. The collapsed `.vwx-row` carries nothing the expanded panel lacks and is dropped. `.vwx-chip-more` ("+2 more") is dropped too, but only because the chips it reveals are already in the DOM behind `nth-of-type` CSS — nothing is hidden by removing it. Feature chips are adjacent inline spans, so they need an explicit separator or they run together into one garbled feature ("...extending side brushPad mop, washing and lifting...").

## RedFlagDeals (forums.redflagdeals.com)

`src/fetchaller/content/redflagdeals.py` (cleanup) + the phpBB branch of `src/fetchaller/content/forums.py` (URL shapes). Since 2026-09 every page on `redflagdeals.com` is fronted by a home-grown SHA-256 proof-of-work served as **HTTP 202** — no vendor, `Server: Varnish`, a script that hashes `nonce + issued_at + counter` until the digest carries `difficulty` leading `difficulty_char`s and sets a `pow_bypass` cookie on `.redflagdeals.com`. wafer >= 0.6.0 detects it as `ChallengeType.POW` and solves it inline (no browser). The feed routes (`/feed/forum/{id}`, `/feed/topic/{id}`) and `robots.txt` are exempt, which is why the listing path never broke while every thread came back as an empty document. Full measurements: `docs/wafer-request-rfd-pow-gate.md`.

Three URL shapes matter, because the wrong one fails by rendering something plausible:

- **Listing** — `/{slug}-f{id}/` or stock `/viewforum.php?f={id}` → read as the Atom feed `/feed/forum/{id}` (15 newest threads with excerpts and `viewtopic.php?t=` links).
- **Thread** — `/{slug}-{id}/`, `/{slug}-t{id}.html`, **or stock `/viewtopic.php?t={id}`**. The stock form is what the feeds and post permalinks carry. Before 3.6.2 it was not recognised, so the page was treated as a listing and feed autodiscovery swapped it for the board's *site-wide* feed: right status, real content, wrong page. A thread renders as HTML: title heading, author profile links (`memberlist.php?mode=viewprofile`), `Posted: Sep 7th, 2026 8:21 pm` stamps.
- **Everything else** (`search.php`, `memberlist.php`, `ucp.php`) — rendered as its own page with autodiscovery off (`ForumTransformResult.autodiscover=False`), because each advertises the site-wide feed and following it would answer a keyword search with "latest posts anywhere". `search.php?keywords=` is a real server-side search ("Search found N matches") and renders fine.

The container smoke test fetches the Hot Deals listing, takes a topic id from it, and fetches that thread; the thread gate is the one that proves the proof-of-work was solved and the page was not swapped for a feed.

## realtor.ca (home search + listings)

`src/fetchaller/realtor/` — Canadian real-estate search via the `api2.realtor.ca` XHR API plus SSR listing-detail pages. The public map page is a CSR shell, so all search data comes from the API. **Since 2026-09 the `realtor.ca` zone is behind Cloudflare** (it was Imperva), and the two hosts answer a cold client differently: `www.realtor.ca` serves a managed challenge, which wafer's `browser_solver` clears; `api2.realtor.ca` serves a Cloudflare WAF **block** page — 403, "Sorry, you have been blocked", classified by wafer as `generic_js` — that nothing solves in place, because there is nothing to solve. A browser never sees it: it only reaches api2 after loading the site, carrying the `Domain=.realtor.ca` clearance the front page minted. So the client reproduces that order — `api._api()` loads the front page on the shared session before the first api2 call and, on a block mid-session (the clearance is time-bound), re-clears once and replays. A 403 wafer returns as a plain response rather than raising gets the same re-clear and replay and logs the start of the refusal page (addresses masked, digits removed); a raised challenge logs its type. Measured 2026-09-07: api2 cold → 403 block on wafer 0.4.9 and 0.5.0 alike; front page then api2 on one jar → 200. This was found by the container smoke gate, which had passed on 2026-08-09. wafer owns the solve; fetchaller owns the request order. Without a `browser_solver` the front page's own `cloudflare` challenge is the reported error, which is the accurate one. The shared session sets `rate_limit=1.5` (per host) and passes the shared `browser_solver`.

- **`api.py`** — transport, URL detection, geocode, search, listing fetch/parse.
  - Geocode: `GET Location.svc/SubAreaSearch?Area={place}` → `SubArea[0].Viewport` (NE/SW bbox) + `GEOId` (city `g30_*`, neighbourhood `g20_*`; postal codes may yield an empty GEOId but a valid viewport).
  - Search: `POST Listing.svc/PropertySearch_Post` (form-encoded). Returns `Paging` (`TotalRecords`; only 600 = `MAX_API_RECORDS` are returnable across 50 pages), `Results` (list view) and `Pins` (map clusters: count/lat/long/propertyId). Either a bbox or `GeoIds` scopes the search — GeoId-only works.
  - Filters (all verified live): `TransactionTypeId` 2=sale / 3=rent; `PropertySearchTypeId` (PROPERTY_TYPE: any/residential/condo/recreational/vacant-land/multi-family/agriculture/parking); `BuildingTypeId` (BUILDING_TYPE: house=1/duplex=2/triplex=3/townhouse=16/apartment=17/other=19); `PriceMin/Max` for sale, **`RentMin/Max` for rent** (PriceMin is ignored on rentals); `BedRange`/`BathRange` in `min-max` form, 0=unbounded (`3-0` = 3+); `OwnershipTypeGroupId` freehold=1/condo=2; `Sort` newest=6-D/oldest=6-A/price-asc=1-A/price-desc=1-D.
  - Listing detail (`/real-estate/{id}/{slug}`, `/immobilier/...`): SSR HTML. Parses `#listingPriceValue`, `#listingAddress`, `#galleryBeds/Baths`, `#propertyDescriptionCon`, the `.propertyDetailsSectionContentLabel/Value` pairs (deduped), the room-by-room breakdown (`.listingDetailsRoomDetailsCon` → label + metric dimensions; condos often omit it, houses include it), the listing agent (`.realtorCardName`) + brokerage (`[id^=OfficeCard]`), the location/cross-streets block (`#LocationDescription`), MLS from the `id*=MLS` element, and coordinates from the embedded directions link.
  - Similar listings are lazy-loaded on the site (only a spinner in the SSR), so we reconstruct them: a geo-bounded `PropertySearch` around the listing's coords, price-banded 0.6–1.5×, excluding the listing itself.
  - Search-URL handling: SEO pages (`/{prov}/{city}[/{hood}]/real-estate`) are fetched to read the embedded GeoId (most-frequent `g\d0_*` token) + H1 place name, then searched by GeoId; `/map` URLs carry all filters in the query/hash fragment (`_map_kwargs`).
- **`render.py`** — search-results and listing-detail markdown.
- **`search.py`** — `search_realtor()` (the `search_realtor` MCP tool: geocode → search → render) and `get_realtor()` (the `fetch_url` dispatch for listing + search URLs; `raw=True` on a listing falls through for the SSR HTML).

## ChatGPT share links (chatgpt.com, chat.openai.com)

`src/fetchaller/content/chatgpt.py`, with one answer's text and markers in `chatgpt_answer.py`, its layouts in `chatgpt_layout.py`, and the numbered messages, sources and pages in `shared_chat.py`. The pages are drawn in the browser, so their HTML reads as about 1,000 characters of menus. The site's own JSON answers plain, without a login or a browser, in under a second. `fetch` asks it for a link itself and for the target of a redirect (shorteners); `raw=true` gives the page.

| Link | JSON (`https://chatgpt.com/backend-anon`) | Result |
|------|------|--------|
| `/share/<id>` | `/share/<id>` | The whole conversation: `**[n] User**` and `**[n] ChatGPT**`, with the model where several answered and the date where it changes |
| `/s/t_<id>`, `/s/dr_<id>`, `/s/m_<id>` | `/share/post/<id>` | One answer, a research report or a picture. The question is not in it |
| `/s/cx_<id>` | `https://chatgpt.com/backend-api/wham/shared_threads/<id>` | A chat shared from Codex or the desktop app: its messages, and the changed files as diffs |
| `/s/task_<id>`, `/s/shareauto_<id>` | `/share/post/<id>/automation` | A scheduled task: its instructions, and its schedule as iCalendar lines |
| `/canvas/shared/<id>` | `/public/textdoc/shared/<id>` | A canvas: its code in a code block, or its text |
| `/share/e/<id>` | `/share/<id>` | Workspace members only: the refusal is given with that reason |
| `/c/<id>` | none | A private address: the error says to use Share |

- **Canvases answer 401 without an `OAI-Device-Id` header.** Any UUID does; a page visit sets the same thing as a cookie. Every call sends a new one.
- **Chats from Codex or the desktop app** (`chatgpt_codex.py`) have a format of their own: `turns` made of `userMessage`, `agentMessage` (`phase: commentary` for progress notes), `reasoning`, `fileChange`, `imageView` and `imageGeneration`, and nothing else (the page refuses unknown fields). They hold no dates and no model. The answer comes first, then the changed files and links to the pictures ChatGPT looked at, since one answer can bring 200 KB of diffs. A progress note is kept when no answer follows it or it draws something. A message that another chat sent (`<codex_delegation>`) says so, as on the page. Asked for at `/share/post/<id>`, such a link answers 200 with no messages, so go by the prefix. Pictures, those the user attached too, are at `<address>/assets/<name>`; an interactive view there is a program file, so it is only named.
- **A scheduled task's** `schedule_time_of_day` and `schedule_components` are in the visitor's time zone when a device number is sent (19:00 in Bangkok came back as "morning"), so only the `schedule` lines are used; they keep the task's own zone.
- **Codex cloud tasks** (`/s/cd_<id>`) answer 403 or 404 without a login, and the error says that.
- **What counts as shown.** The JSON also holds system messages, hidden prompts (a scheduled task's), thinking and progress notes (`channel: commentary`). They are left out like on the page, except that progress notes stand in for an answer that never came. So are survey questions (`post_response_feedback`) and what a scheduled task answers when it has nothing to report (`skip_notification`, `::SKIP_COMPLETION::`). A hidden prompt still ends the answer before it. Python runs are given with their output, the code taken from the output's `aggregate_result` (the call can be missing or apart from it), and a failed run with its error; a run goes when either half of it is hidden; other tool output is replaced by "The output of this plugin was redacted." at the source and left out.
- **Spoken messages** are `audio_transcription` parts of a `multimodal_text` message, on both sides. The parts of a message are joined without anything between them, as on the page: positions in the metadata count that way.
- **Not in the link at all:** files and pictures the user attached (their names are given; `/share/<id>/file/<file id>` answers 404 for them), files that ChatGPT's code made (`sandbox:` links) and canvases made in the conversation (a note says that there was one). A picture ChatGPT made is linked at `/share/<id>/file/<file id>`, which answers with a download address that works for some minutes.
- **Suggestions for the visitor.** ChatGPT ends an answer for whoever opens the link with "If you want, I can: ..." (`content_references` of type `followup_a`). The author never saw it, so it is cut, together with its lead-in (`receiver_followup_section_prefix`).
- **Markers.** Answers hold private-use characters (U+E200 to U+E201) or tags such as `<cite/>` where the page draws a source, link, picture or name. `content_references` and `genui_components` give each one's place and target. Sources become `[^n]`, numbered through the whole conversation and listed under the message that first names them; `utm_source=chatgpt.com` is removed from links, not from what the answer says. A position can be off, so the nearest place with the same text is taken. Product cards and videos give their `alt` text (name, tag, price, link); what has none, such as a map, gets a note that it is drawn only on the page. A tag of unknown meaning stays as written.
- **Layouts.** Newer answers (`metadata.model_dil_v2`) hold cards, rows and loops. One that only arranges text becomes a line per row. Icons give their name in brackets, since some carry the meaning (`[check]`, `[x]`). One that computes or takes input (a calculator, a checklist), holds a code block, or has an attribute besides styling stays as ChatGPT wrote it, so no value is lost. ChatGPT's own plain copy (`fallbackMarkdown`) loses such values and is used only when an answer has no text. Reading stops at a million characters per conversation, so a loop cannot multiply the work.
- **Long conversations** (`Shared.page`) are cut between messages when they do not fit `maxTokens`: "Messages 1 to 56 of 124 are here. Next page: <link>#start=57", above the messages. The whole text is cached up to 1 MB, so the next page needs no request. Sources that a page cites and an earlier one lists are repeated at its end. Only a message that is too long by itself is cut inside, and the line says so.
- A deleted conversation, one whose sharing was turned off and a wrong ID all answer 404; the error names all three.

## Claude links (claude.ai, claude.site)

`src/fetchaller/content/claude.py`; `claude_types.py` writes documents, slides and designs as Markdown; the numbered messages, sources and pages of a conversation are `shared_chat.py`, which ChatGPT's reader uses too. The pages are drawn in the browser, so their HTML reads as an empty shell. All of this answers plain, without a login or a browser, in about half a second.

| Link | Asked for | Result |
|------|------|--------|
| `/public/artifacts/<uuid>` (also `/embed`; `claude.site/artifacts/<uuid>` redirects to it) | `https://claude.ai/api/published_artifacts/<uuid>` | An artifact published from a chat: a page as text, Markdown as it is, code, a React component, SVG or Mermaid in a code block |
| `/artifact/<id>`, `/artifact/<name>-<id>`, `/code/artifact/<uuid>`, `/docs/`, `/slides/`, `/motion/`, `/sheets/`, `https://<uuid>.frame.claudeusercontent.com/_f/current/` | the page, `/api/frame/<uuid>?signed_out_doc=1`, `https://<host>/_f/<ver>/` | A newer artifact: its page as text, and the names, sizes and address of its other files |
| `/share/<uuid>` | `/api/chat_snapshots/<uuid>?rendering_mode=messages&render_all_tools=true` | The whole conversation, with the source of every artifact made in it and each change as `-` and `+` lines |
| `/chat/<uuid>` | none | A private address: the error says to use Share |

- **A newer artifact is a small site on a host of its own**, `<uuid>.frame.claudeusercontent.com`, named in the page's `<html data-frame-uuid data-frame-uchost>`. The short ID is the UUID in base58, but the host can differ, so both are taken from the page. The listing answers 404 without the header `X-Frame-CP: go`. The host answers the file only to what an iframe sends (`Sec-Fetch-Dest: iframe`, `Sec-Fetch-Mode: navigate`, `Sec-Fetch-Site: cross-site`), and any other visit with Claude's viewer and status 200. `fetch` sends those three for every address under `/_f/` and `/_blob/` (uploads), along with a caller's own headers, so a data file opens too. `/_f/current/` is the newest version: it answers those headers with 403 and a plain visit with a redirect to `claude.ai/code/frame/<uuid>`, so it is read as that page. If the viewer still comes back in place of an artifact, that is an error.
- **The listing names an artifact's files only up to about 100 of them** (90 were named, 109 not). Beyond that it has no `files`, and `_files.json` beside the page, which every artifact has, lists them all.
- **Some newer artifacts are made from a type of Claude's.** Their page is then Claude's own app (files under `artifact-type/`) and holds nothing of the author's, who only filled it in. What a visitor without a login gets depends on the type (checked 2026-12-26 on one of each):

  | Type | Read from |
  |------|-----------|
  | Document (`signedOutDoc` in the listing) | `https://claude.ai/api/frame/public/docs/<uuid>`: every tab as XML. Charts are left out and counted (`charts_left_out`) |
  | Slides | `project/deck.json` (order, sections), `project/slides/<id>.html` |
  | Design | `project/canvas.json` (names, pages, notes), `project/<name>.dc.html` |
  | Whiteboard, dashboard | Nothing: only the app's files are listed, so the error says that it opens after signing in |
  | Sheet | Nothing: the listing answers 401, even when the sheet is open to anyone with the link |
  | Any other, such as a 3D build | The names of the author's files |

- **A design's script is not run.** A `{{placeholder}}` with a default in the script's `data-props` shows that default, the others stay, and loops and conditions say what they repeat or depend on. The script may show something else than the default, which only fills Claude's editor, so it stands at the end wherever there was a placeholder. A slide's notes are its `<aside>`, and `<section hidden>` is skipped when presenting.
- **A document's elements** were checked on the public copy of one with two tabs, a table, a check list, code, a footnote, a date and charts. Ordered and nested lists, quotes, dropdowns, links to tabs, pictures, unfinished blocks and tabs inside tabs were checked on the stored form of a second document, which has the same elements under longer names; its public copy has not been seen yet.
- More than 500 slides or artboards, 40 MB of them or an index over 2 MB are not read: the server holds them all at once. The error gives the address of the first part.
- **Claude's viewer adds 45 KB of its own code** to the page, between `<!-- frame-runtime -->` and `<!-- /frame-runtime -->`. It is cut.
- **All of an artifact is its author's work**, so its menus, footers and dialogs are kept (site key `claude` in `html.py`). On other pages they are removed. An inline drawing leaves its words: `[Drawing: <name and description>. Its labels: ...]`.
- **`raw=true` gives an artifact's source**, not the page around it. A page drawn by its script can hold little text, so the text says that there is a script and how large the source is. That note and the names of other files stand above the text, where `maxTokens` cannot cut them off. `<meta name="claude:search">`, where the page has it, says what the page does.
- **401 on the listing** is a private artifact or none at all: Claude does not say which. Most links posted in public repositories are private. The viewer page itself answers 200 for both.
- `dataSignInRequired` means that what the artifact saves opens only after signing in; the text says so.
- **Not in a shared conversation:** attached files (only their number), what Claude's tools read and printed, and interactive views. Of the files Claude wrote (`create_file`) the JSON holds the text of some, which is given, and of the others only the name (`present_files`). A newer artifact made there is linked, and `fetch` reads it from its own address. The JSON names the person who shared it; the text does not.
- A citation's `end_index` is where its source number goes. `stop_reason` marks an answer that the user stopped (`user_canceled`), that reached its length limit (`max_tokens`) or that Claude declined to finish (`refusal`). Each gets a note, also when nothing was written.
- Claude's Explore page is a list in the page's own script and is not read. No public SVG or Mermaid artifact was found to check.

## wellfound.com (startup jobs)

`src/fetchaller/wellfound/` — startup job search, job-detail, and company pages. Every page is server-rendered; wellfound is behind DataDome (+ an XHR-only Cloudflare Turnstile that does **not** gate navigation), and wafer 0.2.4 returns the real SSR document via its browser passthrough — fetchaller does no challenge handling. The shared session passes the shared `browser_solver`, sets `rate_limit=2.5`, and relies on `cache_dir` (the earned DataDome cookie persists there so re-solves are rare — reliability depends on it; `create_server()` sets it). Job pages **require the slug**: `/jobs/{id}-{slug}` returns the `JobPosting` JSON-LD, but a bare `/jobs/{id}` resolves to wellfound's 200 "Page not found" shell (detected via `is_not_found_page`, surfaced as an actionable error). fetchaller's own search renderers always emit the id-slug form.

| Page | URL | Data source |
|------|-----|-------------|
| Job detail | `/jobs/{id}-{slug}` | `schema.org/JobPosting` JSON-LD (no Apollo) |
| Role search | `/role/r/{role}` (remote), `/role/l/{role}/{loc}` | `__NEXT_DATA__` Apollo: `JobListingSearchResult` + `StartupResult` |
| Location search | `/location/{loc}` | same as role search |
| Jobs feed | `/jobs` | `__NEXT_DATA__` Apollo: `JobListing` (+ `Startup` refs) |
| Company | `/company/{slug}` | `__NEXT_DATA__` Apollo: a full `Startup` object |

- **`api.py`** — URL detection, session, `__NEXT_DATA__`/JSON-LD extraction, and Apollo-cache navigation. The Apollo state is a normalized cache keyed `Type:id` with `{"__ref": ...}` links; `deref`, `entities`, `connection` (handles `field({"first":N})` arg-suffixed keys), and `connection_nodes` resolve it.
- **`render.py`** — three renderers. Search is company-grouped when `StartupResult` entries carry `highlightedJobListings` (role/location pages), else a flat `JobListing` list (the `/jobs` feed, whose `StartupResult`s are empty stubs). Helpers: `_money` (totalRaised → $4.6M), `_company_size` (`SIZE_51_200` → "51-200 employees"), `_clean_url` (wellfound stores junk like `twitter.com/https://x.com/foo`).
- **`page.py`** — `get_wellfound()` dispatch (job/company/search) for `fetch_url`; `raw=True` falls through for the SSR HTML. No MCP search tool — searches run via `fetch()` on the `/role/*`, `/location/*`, `/jobs` URLs.

## Job Boards (Ashby, Gem, Lever, Greenhouse, Dayforce, Cornerstone, Workday, BambooHR, JazzHR, Teamtailor, HubSpot)

Every supported job board platform exposes both an individual-posting API and a board-listing API. `fetch_url()` intercepts both URL shapes per platform and skips the SPA body entirely.

| Platform | Posting URL | Board URL | API base |
|----------|-------------|-----------|----------|
| Ashby    | `jobs.ashbyhq.com/{org}/{uuid}` | `jobs.ashbyhq.com/{org}` | `api.ashbyhq.com/posting-api/job-board/{org}` (REST, first); on anything but a parseable 200, POST `jobs.ashbyhq.com/api/non-user-graphql?op=ApiJobBoardWithTeams` (`jobBoardWithTeams`) |
| Gem      | `jobs.gem.com/{board}/{extId}`  | `jobs.gem.com/{board}`   | `api.gem.com/job_board/v0/{board}/job_posts/` (REST, Greenhouse-shaped) + `jobs.gem.com/api/public/graphql` (per posting) |
| Lever    | `jobs.lever.co/{company}/{id}`  | `jobs.lever.co/{company}` (SSR — no intercept) | `api.lever.co/v0/postings/{company}/{id}` |
| Greenhouse | `boards.greenhouse.io/{token}/jobs/{id}` (and `?gh_jid=&gh_src=` variants) | `boards.greenhouse.io/{token}` (SSR — no intercept) | `boards-api.greenhouse.io/v1/boards/{token}/jobs/{id}` |
| Dayforce | `jobs.dayforcehcm.com/{lang}/{namespace}/{board}/jobs/{id}` | `jobs.dayforcehcm.com/{lang}/{namespace}/{board}` | Posting: `__NEXT_DATA__` in SSR'd HTML (no API). Board: POST `jobs.dayforcehcm.com/api/geo/{namespace}/jobposting/search` (CSRF-protected) |
| Cornerstone (CSOD) | `{tenant}.csod.com/ux/ats/careersite/{cid}/home/requisition/{reqid}` | `{tenant}.csod.com/ux/ats/careersite/{cid}/home` | Posting: `{tenant}.csod.com/services/x/job-requisition/v2/requisitions/{reqid}/jobDetails?cultureId={n}`. Board: POST `{us\|eu\|uk\|au}.api.csod.com/rec-job-search/external/jobs` (regional cloud host from `csod.context.endpoints.cloud`) |
| Workday  | `{tenant}.wd{1-103}.myworkdayjobs.com/[{lang}/]{site}/job/{externalPath}` | `{tenant}.wd{1-103}.myworkdayjobs.com/[{lang}/]{site}` | Posting: GET `{tenant}.wd{N}.myworkdayjobs.com/wday/cxs/{tenant}/{site}/job{externalPath}`. Board: POST `{tenant}.wd{N}.myworkdayjobs.com/wday/cxs/{tenant}/{site}/jobs` |
| BambooHR | `{tenant}.bamboohr.com/careers/{id}` | `{tenant}.bamboohr.com/careers` | Posting: GET `{tenant}.bamboohr.com/careers/{id}/detail`. Board: GET `{tenant}.bamboohr.com/careers/list` |
| JazzHR   | `{tenant}.applytojob.com/apply/{id}[/{slug}]` | `{tenant}.applytojob.com/apply` | Posting: schema.org JSON-LD in the SSR'd HTML. Board: SSR'd HTML (`.list-group .list-group-item` items, optional preceding `.department-heading h3`) |
| Teamtailor | `{host}/[{locale}/]jobs/{id}[-{slug}]` | `{host}/[{locale}/]jobs` | `{host}` is `{slug}[.{region}].teamtailor.com` or the company's own domain. Posting: the page itself (JSON-LD + header + labelled facts). Board: GET `{host}/jobs.json` (JSON Feed 1.1) + GET `{host}/jobs.rss`, joined on the posting UUID |
| HubSpot  | `www.hubspot.com/careers/jobs/{id}` (often with vestigial `?gh_jid={same id}`) | (no public board endpoint) | POST `wtcfns.hubspot.com/careers/graphql` with `Job(id: ID!)` operation |

- **`src/fetchaller/content/ashby.py`** — Postings extracted from `window.__appData.posting` in the SSR'd HTML (no API needed per-posting). Board index uses the public posting-api REST endpoint first. An org can switch that API off while keeping its hosted board (EvenUp, 2026-09-11: REST `Not Found` for every casing of the slug, 40 live reqs), and the 404 is then indistinguishable from a slug that was never an Ashby org — so on any non-200 the hosted board's own unauthenticated GraphQL (`jobBoardWithTeams`, operation `ApiJobBoardWithTeams`) is asked; it answers `{"data": {"jobBoard": null}}` for an unknown org and the posting briefs otherwise, and only that null falls through to the HTML fetch. Introspection is disabled; the brief type accepts `id title teamId locationId locationName locationAddress employmentType workplaceType compensationTierSummary secondaryLocations{locationId locationName}` and nothing else observed (no descriptions, publish dates, apply URLs or `isListed`). The GraphQL payload is normalised into the REST `jobs` shape before rendering: `department` is the root of the `teams`/`parentTeamId` chain, `team` the leaf, `jobUrl` is rebuilt as `jobs.ashbyhq.com/{org}/{id}`, and `compensationTierSummary` nests under `compensation` as REST does. The render prints `**source**:` for both paths and a `**note**:` on the GraphQL one, so a description-less board is never mistaken for the REST read. Board response is grouped by `department` for readability; `isListed=False` jobs are filtered out; a `compensation.compensationTierSummary` renders inline on the posting line.
- **`src/fetchaller/content/gem.py`** — Postings via Apollo GraphQL (`ExternalJobPostingQuery`). Board listings via the public REST endpoint, which is Greenhouse-shaped (flat list of jobs with `departments[]`, `location.name`, `location_type`, `employment_type`, `absolute_url`).
- **`src/fetchaller/content/lever.py`** + **`src/fetchaller/content/greenhouse.py`** — Posting API paths only. Their board index pages are SSR'd and render correctly through the generic HTML pipeline.
- **`src/fetchaller/content/dayforce.py`** — Postings extracted from `__NEXT_DATA__.props.pageProps.jobData` in the SSR'd HTML; `site-info` (clientNamespace/jobBoardCode/cultureCode) also pulled from `dehydratedState.queries`. Board listing needs three round-trips: (1) GET the board page for session cookies + `site-info`, (2) GET `/api/auth/csrf` for the NextAuth token, (3) POST `/api/geo/{namespace}/jobposting/search` with `X-CSRF-TOKEN`, `Content-Type: application/json`, and body `{clientNamespace, jobBoardCode, cultureCode, pageNumber, pageSize}`. The validator is strict — `jobBoardId` instead of `jobBoardCode` returns 400 "Culture not found".
- **`src/fetchaller/content/cornerstone.py`** — Both posting and board fetchers start by parsing the inline `csod.context = {...}` blob from the SPA shell for the per-page JWT, `cultureID`, `cultureName`, `corp` tenant slug, and `endpoints.cloud` regional host (one of `us.api.csod.com`, `eu.api.csod.com`, `uk.api.csod.com`, `au.api.csod.com` — the tenant's data residency dictates which). All API calls send `Authorization: Bearer <jwt>` + `CSOD-Accept-Language: {cultureName}`. The JWT carries an explicit `rurls` allowlist of permitted endpoint paths and short expiry, so callers must extract it fresh per request rather than cache it.
- **`src/fetchaller/content/workday.py`** — Workday tenants live on cloud-specific subdomains (`wd1` through `wd103`); the API base `/wday/cxs/{tenant}/{site}` is the same regardless of cloud. Board fetcher pages through `POST /jobs` in batches of 20 (capped at 200 jobs across 10 pages). `total` stops at 2,000; past that the count is the sum of the `timeType` or `workerSubType` facet, which put each posting under one value (equal to `total` on four of five saved boards under the limit; 2,657 on NVIDIA's). The request body is `{"appliedFacets": {}, "limit": 20, "offset": N, "searchText": ""}`; no CSRF or referer required. Posting fetcher just `GET`s `/job{externalPath}` (the `externalPath` carried in each board entry, always starts with `/job/`). URL detection rejects `site` values that look like language codes (e.g. `en-US`) when no language segment is present, to avoid mis-parsing stripped-lang URLs.
- **`src/fetchaller/content/bamboohr.py`** — Both endpoints return clean JSON unauthenticated, no widget script needed. Inactive/unknown tenants are detected naturally: BambooHR redirects unknown `{tenant}.bamboohr.com/careers*` to the marketing site at `www.bamboohr.com/` with `Content-Type: text/html`, which fails JSON parse and falls through. Board renderer groups by `departmentLabel`. Posting renderer flattens the `location` / `atsLocation` dicts into single-line addresses.
- **`src/fetchaller/content/jazzhr.py`** — JazzHR career pages are fully SSR'd. The board page (`/apply`) carries each posting as `<li class="list-group-item">` (optional preceding `.department-heading h3` for grouping); we parse the title link + location text and trim the trailing department name (JazzHR templates append it to the location string). Posting pages embed a `<script type="application/ld+json">` with the full `schema.org/JobPosting` payload (description HTML, datePosted, validThrough, employmentType, jobLocation, hiringOrganization) — we render that directly. Inactive tenants surface as `<title>JazzHR - Inactive Career Page</title>` and parse to zero items.
- **`src/fetchaller/content/teamtailor.py`** — No single public source carries every field, so the board joins two feeds on the posting UUID (JSON `id` == RSS `guid`, 100% matched on every tenant measured): `jobs.json` has the numeric id, `date_published`, `validThrough` and `_jobposting.baseSalary` (bounds are **strings**, sometimes a single `value`, sometimes an empty currency — rendered as "currency not stated", never guessed; absent means not published); `jobs.rss` has `tt:department`, `tt:role`, `tt:locations/tt:location/tt:name` and `remoteStatus`. Both carry every description (Wagepoint: 11 postings = 496 KB of JSON). The HTML list shows 20 and pulls the rest in through a Turbo Stream, so a generic read of it looked complete and was not (Oatly: 20 of 23). **Paging differs by mode** (measured 2026-09-25): unfiltered, JSON pages at 100 (`per_page` is capped there) and emits `next_url`, while RSS returns the first 100, ignores `page`, and honours `per_page` above 100 — Uniflex's 254 postings came back as 3 JSON pages + one RSS read asked for `per_page=254`. With **any** board filter (`query`, `department`, `location`, `country`, `remote_status_id`, `employment_type`, `language`) both feeds page at 20, ignore `per_page`, emit no `next_url`, and honour `page=N` — trusting `next_url` there stops at 20 without a sign (SATS `department=Gym`: 20+20+20+10). Filters are forwarded exactly as the HTML list would apply them (each was checked against it); empty values are dropped because the list form submits "All" that way and an empty map-bounds parameter makes the feeds answer 422. A locale prefix (`/fr-CA/jobs`) is a separate per-language listing and can be empty while the default one is not; the render says so. **Two traps in the data:** the JSON-LD `jobLocation` address is the location record's address on file, usually an office (Wagepoint's fully remote "Canada - REMOTE" carries a Calgary street address), so it is never rendered — location is the location name. And `remoteStatus` `none` is Teamtailor's default: the board's filter labels it "No Remote Work", but posting pages show no remote status for it (they do show "Onsite" for `onsite`) and Oatly leaves it on postings located "United States - Remote", so it renders as `none (not set)` and the header explains. A JSON posting missing from RSS renders its location as unknown, and an RSS posting missing from JSON renders salary as unknown — never as "not published". `*.teamtailor.com` boards are intercepted before any fetch (the feeds answer there even when the HTML 301s to a custom domain; that redirect is not followed, since the domain is customer-controlled); custom domains are caught after the HTML fetch by the page's markers. Postings are rendered from their own page in the preflight worker — the page's JSON-LD strings are HTML-escaped once more than the feed's — with the header badge supplying the remote status the facts list omits for `onsite`. A removed posting answers 404. Not usable: `/jobs/{id}.json` 301s, `/jobs/{id}-{slug}.json` 406s, and `api.teamtailor.com/v1` is the keyed customer API.
- **`src/fetchaller/content/hubspot_careers.py`** — HubSpot's careers SPA at `www.hubspot.com/careers/jobs/{id}`. Pure CSR — the served HTML is ~200 KB of chrome with zero job content; the page POSTs a single `Job(id: ID!)` operation to the unauthenticated GraphQL endpoint at `wtcfns.hubspot.com/careers/graphql` to render. The URL's `?gh_jid={id}` query parameter is vestigial: it's HubSpot's own job id, not a Greenhouse one (the `hubspot` Greenhouse board exists but is empty). The `content` field is double-encoded HTML (entity refs inside an HTML string), `description` on questions is single-encoded — `unescape` is idempotent so the renderer always runs it. Dispatch must intercept BEFORE `extract_greenhouse_params_guess`, otherwise that returns `('hubspot', '{id}')` and we burn a 404 round-trip before falling through to the empty-SPA HTML path.

### Embed / white-label detection (post-fetch HTML phase)

When a URL doesn't match a known ATS host, `fetch_url()` still falls through to the generic HTML pipeline, which runs six embed detectors against the page markup before junk-stripping:

| Embed | Detector | Action |
|-------|----------|--------|
| Greenhouse `<div id="grnhse_app">` / `boards.greenhouse.io/embed/job_app` iframe / `?gh_jid=&gh_src=` query params | `is_greenhouse_html` + `extract_greenhouse_params_from_html` | Fetch posting via `boards-api.greenhouse.io/v1/boards/{token}/jobs/{id}` |
| Dayforce white-label SSR (`__NEXT_DATA__.runtimeConfig.BASE_URL == "https://jobs.dayforcehcm.com/"`) | `extract_dayforce_canonical_board_url` | Rewrite to canonical `jobs.dayforcehcm.com/{lang}/{namespace}/{board}` and run the standard Dayforce board flow |
| Ashby `<script src="https://jobs.ashbyhq.com/{org}/embed">` | `extract_ashby_embed_slug_from_html` | Fetch the canonical board via Ashby's posting-api REST endpoint, falling back to the hosted board's GraphQL when the org has the public API off |
| BambooHR `<div id="BambooHR" data-domain="{tenant}.bamboohr.com">` | `extract_bamboohr_embed_tenant` | Fetch `/careers/list` on the tenant subdomain |
| JazzHR `*.applytojob.com/apply` references (any tag/attribute) | `extract_jazzhr_embed_tenants` | Fetch each tenant's board and aggregate via `render_jazzhr_boards()` |
| Teamtailor career site on a custom domain (`teamtailor-cdn.com` assets plus the `app.teamtailor.com/companies/` employee login or the "Applicant tracking system by Teamtailor" footer) | `is_teamtailor_html` | On `/[{locale}/]jobs`: read that host's `jobs.json` + `jobs.rss`. On `/jobs/{id}-{slug}`: render the posting from the page already fetched. If the feed cannot be read, the page is returned as served under a note that it lists at most 20 |

Each detector runs in order; the first match returns and short-circuits the rest. Output is prefixed with a small `[ATS-hosted board: …]` breadcrumb so callers see which subsystem produced the markdown.

Key behaviors:
- **API 404 fall-through**: When an org/board isn't hosted on that platform (e.g. `jobs.ashbyhq.com/anthropic` — Anthropic doesn't use Ashby), the API returns 404 and the dispatch falls through to the normal HTML fetch. No error surfaced to the caller. A first-party ATS 404 is ambiguous, though — no such org, or the org turned the public API off — and falling through to an SPA shell turns that ambiguity into a confident empty board. Ashby now settles it with a second, first-party read (see above) before falling through; the other board interceptors still return `None` on a bare non-200 and have not been audited for an equivalent "API off, board on" mode.
- **Order in dispatch matters**: Posting URLs are checked before board URLs (`/{org}/{uuid}` is more specific than `/{org}`). Posting regex requires two path segments; board regex requires exactly one. For Dayforce, CSOD, BambooHR, JazzHR, and Workday the URL shapes already disambiguate (`.../jobs/{id}` vs `.../home/requisition/{reqid}` vs `.../careers/{id}` vs `.../apply/{id}` vs `.../job/{externalPath}` for postings; bare board paths otherwise).
- **Renderers preserve raw field names**: Each platform's renderer dumps the API's own keys/enums (`FullTime`, `REMOTE`, `full_time`, `hybrid`, `postingType`, `availableCultures`, `locationType: 2`) without translation — companies expose different metadata, and translation loses signal.
- **Pagination quirks**: Workday's salesforce.wd12 tenant returns `total=N` only on page 1 and zeros it on subsequent pages — the Workday board fetcher locks `total` to the first page's value to avoid an early break. Other Workday tenants (CAE, NVIDIA, Mastercard, Adobe) all behave normally.


## LinkedIn public guest jobs

Logged-out `/jobs-guest/` endpoints only. No credentials, no injected cookies,
no apply flow — the detail fragment shows whether an apply button exists but
never exposes an unauthenticated apply URL, and that is where this stops.

| Endpoint | Returns |
|---|---|
| `/jobs-guest/jobs/api/seeMoreJobPostings/search` | HTML `<li>` cards, max 10 per response |
| `/jobs-guest/api/typeaheadHits?typeaheadType=GEO&query=` | JSON array (served as `text/plain`) resolving a location to a `geoId` |
| `/jobs-guest/jobs/api/jobPosting/{id}` | HTML fragment for one posting |

Note the typeahead path: the `/jobs-guest/jobs/api/typeaheadHits` variant is a 404.

**Filters** (all live-confirmed against the logged-out filter form):
`f_TPR` = `r86400`/`r604800`/`r2592000`; `f_WT` = 1 on-site, 2 remote, 3 hybrid;
`f_E` = 1..6 internship→executive; `f_JT` = F/P/C/T/I;
`f_SB2` = 21..25 for $40k..$120k; `f_AL=true` Easy Apply; `f_EA=true` "Under 10
applicants".

`f_AL`/`f_EA` labels come from LinkedIn's own logged-out filter bar, and both
were verified against each returned posting's detail fragment (2026-07-29):
`f_AL` returned 5/5 postings with an Easy Apply button and no off-site link
against a baseline of 0/5; `f_EA` returned 5/5 reading "Be among the first 25
applicants" against a baseline of "Over 200 applicants". The public detail
bands applicant counts at 25, so the exact "under 10" threshold is not
independently observable — what is proven is that it selects low-applicant
postings.

**Card badges.** `.job-posting-benefits__text` carries "Be an early applicant"
and "Actively Hiring" — present on 46 of 60 cards for one live query. It is the
only applicant-volume signal on a logged-out card (no count, no salary), so it
is extracted and rendered.

**Pagination.** `start` is an absolute row offset, not a page number. Rows
0–999 answer; 1000+ returns HTTP 400 with an empty body, which the client
treats as end-of-results rather than an error.

**Two-surface strategy.** The public JSERP page (`/jobs/search`) carries its own
list of **60** cards — six times the fragment endpoint's 10 — in one request. It
ignores `start` (every offset returns the same first card), so it is a one-shot
first-page surface, not a pagination route. `start=0` therefore uses the page
(one request covers any allowed limit); `start>0` uses the fragment endpoint.
Both parse with the same card selectors.

**Deliberately not exposed:**

- `sortBy` — LinkedIn's logged-out surface does not honour it. Measured
  2026-07-29 against `keywords=engineer&location=Toronto`:
  `sortBy=R`, `sortBy=DD`, `sortBy=RD` and `f_SORT=DD` all returned identical
  results from the fragment endpoint across 3 pages; the JSERP page returned an
  identical job-ID sequence for `R` and `DD`; and posting dates were never in
  descending order under any of them. `f_TPR` DID change the result set in the
  same session, so filters reach the backend and sort specifically does not.
  The page merely echoes a supplied `sortBy` back into its own filter links.
  `sort=recent` is applied client-side over the fetched window instead.
- Job types `V`/`O`. Accepted syntactically, but sampled postings reported
  Full-time, so their meaning was never established.
- Salary on cards. No salary markup appeared in any sampled fragment, including
  salary-filtered searches. The output says salary is not published rather than
  implying these postings have none.

**Rate limit.** 3.2s minimum interval (`linkedin_limiter`), never probed
faster, so treat it as a floor.

**Guest 429.** LinkedIn answers about one guest read in five with a 429 that is
a JavaScript challenge, not a rate limit: 41 of 218 job reads in CI look like it
(timing), and 6 of 27 paced local reads on 2026-12-19 were it. Loading the page
first or sending the endpoints as background (`fetch()`) calls did not stop it.
wafer clears it in the server's browser, adding about 3 s; with no browser, or
when the clear fails, the tools say LinkedIn declined the request. Up to wafer
0.7.22 a clear could return LinkedIn's home page as the posting ("no readable
detail"); 0.8.0 refuses that page.

Modules: `src/fetchaller/linkedin/{api,parse,render,search,url}.py`.
Full endpoint evidence: `.codex-dobby/linkedin_guest_api_spec.md`.

## Big-tech career boards (Eightfold, Workday search, amazon.jobs, Apple, Meta, Uber)

These are the SPA boards behind the large employers. Each is reachable
anonymously, but none of them filters honestly on its own — every one ranks
rather than filters, so a title query returns adjacent roles and a location
query returns a radius. The shared rule for all six clients: **the board's
filter is an optimisation, the client's filter is the guarantee.**
`src/fetchaller/jobfilter.py` holds the matching used by all of them.

**`limit` sizes the output, never the work.** Each client has an
`_EXAMINE_CEILING` — the number of postings one search pulls before the
filters run — and it is a constant, independent of `limit`. Deriving it from
`limit` (as `min(limit * 4, 100)`) made the answer depend on how many rows the
caller asked to see: Apple's "designer in Cupertino" examined 4 postings at
`limit=1` and returned **none**, then examined 100 at `limit=25` and returned
13. Asking for fewer results returned fewer *matches*, and raising `limit`
surfaced different jobs rather than more of the same ranked list. Two
disclosures follow from the ceiling and both are mandatory: matches that did
not fit `limit` are counted in the summary line, and a board reporting more
than the window examined gets an explicit "the remaining N were not examined".
Apple ranks 1510 for that query against a 100-posting window — a bare "13 jobs
shown" reads as the answer when it is 6% of one page of it.

**A board's count describes the query it answered, not the pool examined.**
Every client merges a narrow title query with a broadened retry, and no single
board count describes the union. Microsoft's `designer` returned 7 and `design`
returned 31 sharing 6 of them, so the pool was 32 while `max()` reported 31 —
rendering as "31 matches / dropped 32" and reading as an off-by-one. GAF is the
same defect inverted: its first query matched nothing, the retries found 41,
and `total` stayed 0, which suppressed the summary line entirely. What was
examined is always known exactly, so `counts_line` takes `max(board_total,
examined)` as the reported figure and says "All N postings the board ranked …
were re-checked" whenever the examined pool covers the board's own count.
Workday additionally widens `total` across its retry queries, which is where
GAF's 0 came from.

**A country is one constraint however a board spells it.** `location_matches`
expands a country name to every alias in `COUNTRY_ALPHA3`, so `"United
States"` matches Google's `"New York, NY, USA"`. Without it the behaviour was
asymmetric — `"Canada"` matched `"Waterloo, ON, Canada"` while `"United
States"` dropped all 60 US postings.

**A subdivision implies its country, and the miss it fixes was biased.** A
posting pinned to a bare province was invisible to a country query, and not at
random: offices carry the country (`AMER - Canada - Ontario - Toronto`) while
remote and offsite postings frequently do not. Measured across Workday
tenants — Autodesk 11 province-only values, Motorola 9, Salesforce 3 — *every*
one of Salesforce's ends `- Remote` and *every* one of Motorola's ends `Remote
Work`. The values a country query silently dropped were disproportionately the
remote ones. `_implied_countries` covers Canadian provinces and US states by
full name and by the `City, ST` abbreviation, and `tokens()` now folds
diacritics so `Québec` and `Quebec` are one place. Validated against the live
facet vocabularies of four tenants: 76/76 Canadian values match.

The abbreviations are the delicate part. `CA` is California *and* Canada's
alpha-2, so each code resolves to the set of countries it could denote and the
sets are intersected: `Vancouver, BC, CA` gives `{CAN} ∩ {USA,CAN} = {CAN}`,
`San Jose, CA, US` gives `{USA}`. Anything other than a single survivor falls
back to the subdivision reading — without that, `Los Angeles, CA` and `San
Diego, CA` turned up in a Canada search, which unit tests passed and only an
end-to-end run caught. Matching requires uppercase after a comma, so Motorola's
`Vancouver on site (BRC06)` does not read `on` as Ontario, and the `ON`/`OR`/
`IN` stopword collision never arises.

| Board | Search endpoint | Detail | Location filter |
|---|---|---|---|
| Eightfold PCS-X | GET `{host}/api/pcsx/search?domain={groupId}` | GET `/api/pcsx/position_details` | `location=` free text |
| Eightfold classic | GET `{host}/api/apply/v2/jobs?domain={groupId}` | GET `/api/apply/v2/jobs/{id}` | `location=` free text |
| Workday | POST `/wday/cxs/{tenant}/{site}/jobs` | GET `/job{externalPath}` | `appliedFacets` (facet name is per-tenant) |
| amazon.jobs | GET `/en/search.json` | via `search.json?base_query={id}` | `normalized_location[]` (exact) |
| Apple | GET `/{locale}/search` (SSR hydration) | `/{locale}/details/{id}/{slug}` | `location={slug}-{CODE}` |
| Meta | POST `/graphql` (persisted query) | SSR blob on `/jobs/{id}/` | `search_input.offices[]` (display name) |
| Uber | POST `/api/loadSearchJobsResults` | none (metadata only) | `params.location[].{country,city}` |

### Eightfold (`src/fetchaller/eightfold/`)

Two generations are live and tenants are split across them, so the client
probes and caches per tenant:

- **PCS-X** (Microsoft, PayPal) — `/api/pcsx/search`. `count` is the real total.
- **classic** (Netflix) — `/api/apply/v2/jobs`. `num` is capped at 10 and
  `count` is only `start + len(positions)`, so the grand total is never known.

A PCS-X-disabled tenant answers `/api/pcsx/search` with `403 {"message": "PCSX
is not enabled for this user."}`; that exact 403 selects the classic path,
while any *other* 403 is a real refusal and is raised. Classic records are
renamed to the PCS-X field names before leaving the module so callers see one
shape.

**`workLocationOption` is not data on the classic generation.** Every Netflix
posting carries the constant `"onsite"`, including reqs whose own `location`
reads `"Canada - Remote"` and `"USA - Remote"`; `locationFlexibility` is
`null` throughout. Work mode is a hard screen, so a field contradicting the
location is worse than an absent one — the location is per-posting and the
board populates it. `render._work_type` prefers the location wherever the two
disagree and says why in the rendered value. PCS-X tenants populate the field
properly (`remote_local` and similar) and are passed through untouched.

The `domain` parameter is the Eightfold **group id**, published by every tenant
page as `window._EF_GROUP_ID` (`microsoft.com`, `netflix.com`, `paypal.com`).
It is read live rather than tabled, so a vanity host this repo has never seen
works from its board URL alone. Page size is fixed at 10 on both generations —
`num` and `pageSize` are ignored.

### Workday search (`src/fetchaller/workday/`)

`content/workday.py` owns transport and URL grammar; this package adds
filtering. Two tenant-specific traps:

- **`searchText` cannot be trusted.** On Adobe the Canada slice is 6 postings;
  `searchText="engineer"` cuts it to 4, `searchText="ux"` to 0, and
  `searchText="designer"` changes nothing at all — the same tenant filters,
  over-filters, and ignores depending on the token. So when a location facet
  pins the set down, the whole located set is pulled with **no** `searchText`
  and the title is applied client-side, which is exact by construction. The
  board's own search is only used when the located set exceeds one pull or no
  location was given.
- **The list response hides multi-location postings.** `locationsText` is a
  display summary, not data: Autodesk sends `"11 Locations"` and Motorola
  `"Maryland, US Offsite, More..."`. Geo eligibility is the screen that decides
  whether a posting is worth opening, so a summary makes the listing useless
  for the one question it most needs to answer. The real list is
  `additionalLocations` on the **detail** endpoint — nothing in the list
  response carries it. Summarised postings are therefore expanded with a
  bounded concurrent detail fetch (`_EXPAND_CAP`, `_EXPAND_CONCURRENCY`), once
  before the client-side location filter so a posting is never dropped on a
  summary it could have matched, and once over the postings actually shown.
  Places matching the requested location are listed first: Motorola's
  `R66106` ("US REMOTE" in its title) is genuinely open to four Canadian
  provinces, and in board order they sit past the display cap. A failed detail
  fetch keeps the summary — it may degrade the display, never the result.

  Province-only values are recognised — see the subdivision note below.
- **`bulletFields` is not an id field.** It is a tenant-configured list of
  list-view columns. Motorola puts the location code first and the requisition
  second, so joining them rendered `Req ID: British Columbia Remote Work,
  R65471`. The requisition is the entry matching the final `_`-segment of
  `externalPath` (`..._R65471`, `..._26WD97217-2`, where a trailing `-1`/`-2`
  marks a repost). Matching anywhere in the path is too loose — a one-word
  location like `Remote` appears in `/job/Remote/Engineer_R123` as readily as
  the id does.
- **Facet names and values are per-tenant.** The country facet is
  `locationCountry` (Adobe, Autodesk, CrowdStrike, Motorola),
  `locationHierarchy1` (NVIDIA), a 90-character `CF_-_REC_-_LRV_-_…` custom
  field (Salesforce), or absent entirely (ServiceTitan). Values disagree too
  for the same city: `Canada, Toronto` (NVIDIA), `Canada - Toronto`
  (Salesforce), `Canada Ontario Remote` (ServiceTitan), `Toronto` (Adobe).

Nothing is therefore keyed by facet name. Location facets are found
structurally — the children of `locationMainGroup`, plus any top-level facet
whose human descriptor reads like a place — and values are matched by token
containment. When several facets match, the one with the **fewest** matching
values wins, so "Canada" applies the single country value rather than the
twelve city values that also contain the word.

### amazon.jobs (`src/fetchaller/amazon_jobs/`)

- `loc_query` **does not filter**. "Toronto" alone returns the whole global
  board (6,641 reqs). The only real location filter is `normalized_location[]`,
  which demands Amazon's exact spelling — `Toronto, Ontario, CAN` works;
  `Toronto` and `Toronto, ON, CAN` both return zero. So the client samples the
  vocabulary first (probing with the *place name* as the query, since Amazon's
  free-text search matches location words) and then applies the exact values.
  Repeated values are OR'd.
- `category[]` takes a slugified `job_category` (`design`,
  `software-development`). `job_category[]` and bare `category` are silently
  ignored. This is the reliable way to find roles whose titles vary — Amazon's
  only Design req in Canada is titled "Art Director", which no title search for
  "product designer" will ever surface.
- `facets` is always empty on this route, so category values are derived by
  slugifying the `job_category` strings the postings carry.
- **Pay bands.** Canadian and other disclosure-law reqs carry an inline band at
  the tail of `preferred_qualifications`:
  `CAN, ON, Toronto - 185,400.00 - 309,600.00 CAD annually`. These are lifted
  into a `Pay` field. Cents are dropped only when both ends have none, so an
  hourly `18.50 - 24.00` is not mangled into `18.50-24`.
- The posting page is server-rendered HTML with no JSON-LD, and the `.json`
  twin answers 406. A posting is therefore looked up through
  `search.json?base_query={requisition id}`, which matches exactly and returns
  the richer record anyway.

### Apple (`src/fetchaller/apple_jobs/`)

`POST /api/v1/search` **is** anonymous — no CSRF token, cookie, Referer, or
Origin. What makes it look gated is that it answers `200` with
`totalRecords: 0` when the request body omits **`format`**, which reads as "no
jobs" rather than "malformed request". `format` only carries date-presentation
strings, but it is part of the request contract; `format: {}` is enough. (The
`/api/v1/refData/*` reference routes really do answer `401`, which is what
sent the first investigation down the wrong path.) A test pins `format` into
every request body so it cannot be tidied away.

**The locale is cosmetic.** `en-us` and `en-ca` return byte-identical results
— same 4878 total, same requisition ids in the same order — differing only in
the `/en-us/` or `/en-ca/` segment of each output link. It selects a
storefront for URLs, not a country scope. The tool description used to claim
otherwise ("en-ca shows Canadian postings, en-us American ones"), which would
have a caller believe they had scoped a search they had not. Country scope
comes from `location` alone.

The API is primary. The SSR page remains the fallback and embeds the same
result set in `window.__staticRouterHydrationData` — a JS string literal handed
to `JSON.parse`, so it decodes twice (once as the JS literal, once as JSON),
and the scan for the closing `")` must skip escaped quotes. An empty API
result is cross-checked against the page once, because that is the single case
where the silent-empty failure mode is indistinguishable from a genuinely
empty search.

The two surfaces disagree on how a location is named: the URL wants
`toronto-TOR` and the API wants `postLocation-TOR`, so the forms are
converted rather than discovered twice.

Filters are all query-string: `?search=`, `?location={slug}-{CODE}`, `?page=`
(1-indexed, 20 per page). Location codes come from the postings themselves —
each carries `locations[].postLocationId` (`postLocation-TOR`) alongside the
display name, so `toronto-TOR` is reconstructed rather than tabled. The locale
sets the country scope: `en-ca` is Canadian postings, `en-us` American.

### Meta (`src/fetchaller/meta_careers/`)

`POST /graphql` with three things and no account: an `lsd` CSRF token
(published in the page as `["LSD",[],{"token":"…"}]`), a `doc_id`, and
`variables`.

`doc_id` values rotate with Meta's deploys, so they are **not** constants. Each
is published in a JS bundle as
`__d("{Operation}_candidate_portalRelayOperation", … a.exports="{id}")`, and a
known id that stops working triggers rediscovery from the bundles. Operations
used: `CareersJobSearchResultsV2DataQuery` (search),
`CareersJobSearchLocationFilterV3Query` (offices),
`CareersJobSearchFiltersV3Query` (other facets).

Job detail no longer depends on that internal object alone: posting pages at
`/profile/job_details/{id}/` carry a schema.org `JobPosting` JSON-LD block,
which is SEO-facing and therefore far less build-coupled. The client merges
both from one request — JSON-LD for the standard fields, the internal
`xcp_requisition_job_description` object for teams, sub-teams, and
compensation, which JSON-LD omits.

Search has no doc_id-free surface. Raw (non-persisted) GraphQL is disabled —
posting a `query` document without a `doc_id` returns HTTP 500. The
robots-advertised `/jobsearch/sitemap.xml` IS a complete, token-free inventory
(its 789 ids matched the persisted query's inventory exactly), but it carries
only URLs and a shared `lastmod`, so filtering by title or location through it
would cost one page fetch per posting. That is fine as a correctness check and
unusable for interactive search, so search keeps the persisted query with
bundle rediscovery.

**Rate limiting is a correctness concern here, not just politeness.** Meta
throttles per path and answers a throttled search with `HTTP 200` carrying
`{"errors":[{"message":"Rate limit exceeded","code":1675004}]}` — which is
indistinguishable from a rotated `doc_id` unless the error is read. It used to
be read as one, and rediscovery fetches the board page *and walks every JS
bundle*, so being throttled triggered a bundle scan and made the throttle
worse. Three rules now hold that off:

- `_rate_limited()` reads the error and backs off instead of rediscovering.
- `_check()` `defer()`s the shared limiter on a 429, honouring `Retry-After`.
- `meta_careers_limiter` is 3.5s, not 2s: one search costs three requests (root
  warm-up, board page for the `lsd`, then GraphQL).

`_warm_origin()` fetches `/` once per session before `/jobs`. Measured
directly: `/` answered 200 while `/jobs?q=…` raised `RateLimited` on the same
session. A cold session landing straight on a deep path is the pattern Meta
throttles. See `docs/spa-discovery.md`.

Two silent-failure traps: `search_input` must carry Meta's full key set, and
`offices[]` matches the **`location_display_name`** ("Vancouver, Canada"), not
the `id` ("vancouver") and not "Vancouver, BC" — an unrecognised office returns
the *unfiltered* board rather than an error. Responses are newline-delimited
JSON; the first line is the complete payload. Search returns the whole matching
set at once rather than paginating. Job detail is read from the
`xcp_requisition_job_description` object in the page's `data-sjs` blobs, which
avoids needing a second persisted-query id.

### Uber (`src/fetchaller/uber_jobs/`)

Uber migrated off its own ATS to **Oracle Recruiting Cloud**, so `uber_jobs/`
is a thin adapter over `oracle_recruiting/` rather than a client in its own
right. The SmartRecruiters `uber` tenant is an unrelated one-req stub. The
legacy `POST /api/loadSearchJobsResults` endpoint is gone from this repo: it
returned empty `description` fields and unreliable locations, while ORC answers
anonymously with the full posting text.

`uber.com/{region}/{lang}/careers/list/` redirects to
`jobs.uber.com/{lang}/jobs/`; both forms route here.

**The board itself is server-rendered and has no client-side data endpoint** —
established three ways rather than assumed:

- Driving it in a browser: pagination is plain
  `<a href="/en/jobs?query=…&page=2&pagesize=10">` links, no XHR. `pagesize` is
  capped at 10 server-side, so it is not tunable.
- Its React Flight (`text/x-component`) prefetches decode cleanly but carry
  navigation and i18n labels — the largest record set is a 16-entry menu,
  byte-identical between the detail and list pages.
- The real search runs server-side against Oracle Fusion.

Discovery therefore reports "this board server-renders its results" rather than
returning a plan; see `docs/spa-discovery.md`. Note the board's RSC prefetches
are challenged by Cloudflare when requested by an *unhardened* browser, which
is a property of the client, not of Uber — plain wafer gets 200.

### Oracle Recruiting Cloud (`src/fetchaller/oracle_recruiting/`)

ORC is Oracle Fusion's candidate-experience recruiting module. Uber migrated
onto it (``uber.com/…/careers/list/{id}`` now redirects to ``jobs.uber.com``),
and Oracle itself runs on it, so one client serves both. Two REST resources,
both unauthenticated:

- ``GET /hcmRestApi/resources/latest/recruitingCEJobRequisitions``
  ``?onlyData=true&expand=requisitionList&finder=findReqs;siteNumber={site},limit=N``
- ``GET /hcmRestApi/resources/latest/recruitingCEJobRequisitionDetails``
  ``?expand=all&onlyData=true&finder=ById;Id="{id}",siteNumber={site}``

Three traps, all of which fail silently rather than erroring:

- **``expand=requisitionList`` is mandatory.** Without it the response is still
  HTTP 200 with a correct ``TotalJobsCount``, but the postings array is absent
  entirely.
- **``location`` filters on countries and ignores cities.**
  ``location="Canada"`` narrows Uber's board from 640 to 13;
  ``location="Toronto"`` returns all 640 while looking like a filter. Only the
  country is sent; the city is matched against each posting afterwards, and
  the fetch window widens when no country can be derived.
- **``siteNumber`` is not constant.** Nearly every deployment uses ``CX_1``,
  but Oracle's own site is ``CX_45001``, and the value appears nowhere in page
  markup — so it is per-employer configuration with ``CX_1`` as the default.

The Fusion hostname (``iaziqy.fa.ocs`` for Uber, ``eeho.fa.us2`` for Oracle) is
deployment-controlled, so it is discovered from the employer's own careers page
with the last-known host kept only as a fallback.

The search response carries ``ShortDescriptionStr`` on every row and the detail
resource carries ``ExternalDescriptionStr`` / ``ExternalResponsibilitiesStr`` /
``ExternalQualificationsStr``. Uber's older in-house endpoint
(``POST /api/loadSearchJobsResults``) still answers but returns an empty string
for every ``description`` and all-null locations for many postings, so it was
dropped rather than kept as a fallback.


### Employers with no honest alias

Some employers cannot be represented as an alias without implying a filter the
board does not have.

**Clearpath Robotics / OTTO Motors** are part of Rockwell Automation, and both
brands' careers pages link to
`rockwellautomation.wd1.myworkdayjobs.com/External_Rockwell_Automation`. That
board's only facets are `jobFamilyGroup`, `timeType`, and location — there is
no company, brand, subsidiary, or business-unit facet, and no separate
Clearpath/OTTO site slug exists on any Workday cloud. `searchText` is not a
brand filter either: "OTTO" returns three reqs, one of which is an unrelated
Machine Operator. So a `clearpath` alias would return Rockwell-wide results
under a name promising Clearpath ones, and is deliberately absent.

Reach those roles by location instead: Cambridge, Kitchener, and Waterloo hold
10 of the board's 15 Canadian reqs, and a Waterloo search surfaces the robotics
postings directly.

**Buildertrend** (6 reqs) and **GAF** (95 reqs) have no Canadian jobs at all —
verified by paging every posting and dumping both boards' full location facets,
not merely by the absence of a "Canada" descriptor. Their boards are US-only,
so a Canada search there correctly reports the location filter was not applied.

### Google (`src/fetchaller/google_jobs/`)

`google.com/about/careers/applications` is server-rendered, so a plain fetch
returns readable text. It is nonetheless worth a client, for one reason:
**Google's own count cannot be used as the answer.** Its free-text matching is
extremely loose — on a "product designer" search in Canada, Google reports 38
matches, of which two have a title containing both words and *none* contain the
literal word "designer". A nonsense query returns 0, so the query does filter;
it just filters very generously.

Underneath the page is Google's internal BOQ RPC:

```
POST /about/careers/applications/_/HiringCportalFrontendUi/data/batchexecute
Content-Type: application/x-www-form-urlencoded;charset=UTF-8
f.req=[[["<rpc>","<json-encoded args>",null,"generic"]]]
```

`r06xKb` searches, `sf9Qmf` returns one posting. Neither needs a cookie, token,
or referer. The response is XSSI-guarded (`)]}'`) and doubly encoded: the
payload is a JSON *string* at `outer[0][2]` of a `[["wrb.fr", ...]]` envelope.

Everything is positional, so `api.py` pins every slot by index:

- Search args (one array, wrapped in one more array): 0 query, 1 company,
  2 degree, 3 employment type, 4 locale, 6 locations, 7 page (1-based),
  8 skills, 9 remote flag, 10 sort, 16 target level.
- Job record (21 elements): 0 id, 1 title, 2 apply URL, 3 responsibilities,
  4 qualifications, 7 company, 9 locations, 10 description, 12/13 timestamps,
  19 minimum qualifications.
- A location entry is `[display, [display], city, null, region, country_code]`.

Traps worth knowing:

- **Multi-value filters must repeat**, as arrays. Comma-joining them
  (`location=Canada, United States`) makes Google treat the whole string as one
  fuzzy location and return unrelated radius results.
- **Page size is fixed at 20**; `page_size`, `size`, and `limit` are ignored.
  Past the last page the RPC returns a *null* job list rather than an empty
  one — the same shape as a malformed request.
- **City filters are radius-based.** A Toronto search returned 61 results of
  which only 25 actually list Toronto, so the location is re-checked locally.
  A bare city name is also geocoded loosely: "Waterloo" resolves to Waterloo,
  Belgium. Pass a fully qualified city.
- **Slots 12–14 are protobuf-style `[seconds, nanos]` pairs.** Slot 12 is
  always ≤ 13/14, and all three are equal on postings that were never revised,
  so 12 is rendered as posted and 13 as updated. That is inferred from
  ordering, not documented, and is never presented as a deadline or a
  freshness guarantee.
- The posting page carries **no** JSON-LD; `sf9Qmf` is the structured detail
  surface. The public permalink needs no slug — the id alone resolves.

## gojobs.gov.on.ca — Ontario Public Service (`src/fetchaller/gojobs/`)

An ASP.NET WebForms board, which is the whole story. Three consequences, each
of which fails by returning something plausible rather than an error.

**The listing does not exist in any GET.** `Search.aspx` answers a GET with the
search *form* — 65KB of HTML containing zero job links. Results come only from
POSTing that form back with `__VIEWSTATE`, `__VIEWSTATEGENERATOR` and
`__EVENTVALIDATION` echoed from the page that issued them. Fetching the URL and
reading the HTML shows an empty board, not a failure, so the generic fetch path
renders 1.8KB of form chrome and looks like it worked.

**Paging is a postback, not a URL.** Page N is `__EVENTTARGET` set to
`ctl00$MainContent$lnkButton_Page{N}`, signed by the *previous* response's
`__VIEWSTATE`. Pages therefore cannot be fetched in parallel or out of order,
and ten rows per page is fixed — there is no page-size control. A full listing
is a dozen sequential POSTs, which is why the tool requires at least one filter
and why the limiter is spaced at 2s.

**Facet values are JSON arrays, not scalars.** `ucRegion$hiddenSelected` set to
`REGION-TRNT` is accepted and silently ignored; it has to be `["REGION-TRNT"]`.
Measured: the bare string returned all 127 postings, the JSON array returned 35.
The vocabularies (5 regions, 29 categories, 5 career levels, 984 cities) ship
inline in the page's own bootstrap JS as `var options_ucRegion = [...]`, so no
extra request is needed to learn what a facet accepts.

**There is no keyword or title search.** The only text input is an exact Job ID
lookup. So `title` is matched entirely client-side via `jobfilter`, over a
window of the board rather than by narrowing it server-side — the board-filter
-as-optimisation doctrine taken to its limit, because here the optimisation does
not exist. The board's own location filter *is* real and is still not trusted:
a Toronto search returned 35, of which one did not list Toronto.

**"Ontario" and "Canada" are the whole board, not a filter.** Every posting is
an Ontario government job and no row names the province — rows read
"Mississauga, Central Region" — so filtering on it matched nothing and emptied
the result set for the most natural query a caller could type. Those names are
recognised and reported as a no-op instead.

Parsing notes, each a real defect the live board produced:

- **Rows are bounded by the English title anchor** (`_lnkJobTitleEN`), not by
  the repeater id. A bilingual posting carries a second `_lnkJobTitleFR` anchor
  whose id contains the same repeater marker, which cut that row in half and
  left every one of its fields empty while its neighbours parsed perfectly.
- **The last row needs an explicit end.** With no following anchor it ran to the
  end of the document and absorbed the pagination strip, the footer and ~130KB
  of inline script into its closing date. The paging control is the marker that
  matters — it sits between the last row and the footer.
- **Row numbers precede the next title**, so the last field of every row picked
  up the following row's counter ("…11:59 pm EDT 17.").
- **The facts block ends at the first `<hr>` after the Job ID.** Splitting there
  stops Salary — the last labelled fact, with nothing after it — from running on
  into 600 characters of job description, and locates the body without guessing
  which tag the copy starts with. Measured: one posting opens on `<b>`, another
  on a bare text node.
- **`Competition Status` is reported separately and first.** A filled
  competition still reports `Posting status: Open`; posting 232882 reads "Open"
  while its competition block says "Position Filled" and 2064 people applied.
- `Preview.aspx` answers **200 and renders its shell** for an unknown Job ID, so
  "not found" is a parse outcome, never a status code.

**A search is a conversation, and two cannot share a session at once.** The
server keys the GET→POST→page-POST exchange to `PHPSESSID`, and the session is
cached process-wide, so overlapping searches interleave and the server answers
each with the other's state. Measured, Toronto and Thunder Bay under
`asyncio.gather` returned **35** and **127**; the same two run sequentially
return **32** and **17**. Both wrong answers were well-formed, and nothing in
either response said a filter had been dropped — the Thunder Bay result simply
reported the whole board and let the client-side filter do all the work.
Sequentially the shared session is stable (verified: repeated and interleaved
city/region searches on one session all match their isolated baselines), so the
fix is an `_exchange_lock` around the exchange, not a session per call.

**`Search.aspx` serves two different pages, and the difference is the city
list.** The first GET on a session returns ~499KB carrying
`var options_ucCity` with all 984 cities; every GET after that returns ~65KB
with no city declaration at all. Regions, categories and career levels are
present on both, so the light page looks complete and only the largest
vocabulary is missing.

That was the real cause of the wrong counts above. Re-fetching the form on each
search got the light page, no place name could resolve to a city code, and
`_resolve_location` fell through to its region match: "Toronto" quietly became
REGION-TRNT and the board reported **35** where the city filter gives **32**,
while "Thunder Bay" matched no region and the board returned the unfiltered
**127**. The postings shown stayed correct — the client-side filter is the
guarantee — but the board's own figure was reported for a scope nobody asked
for. So the vocabulary is read once from the cold page, and an empty city list
is deliberately **not** cached.

Radware Bot Manager fronts the domain; wafer >= 0.4.9 detects and clears it
inline. The session is cached at module level, which is also required for
correctness here — `PHPSESSID` has to survive from the form GET to the POST.

`robots.txt` disallows `/alljobs.aspx` and `/ReadPDF.aspx`. Neither is used.

## jobbank.gc.ca — federal Job Bank (`src/fetchaller/jobbank/`)

The highest-volume Canadian board (64,017 postings nationally at time of
writing) with salary published on most listings. Two of its parameters are
**accepted, ignored, and never complained about**, and both fail by rendering a
normal successful search.

**A location only filters when it carries the city's numeric id.** The obvious
`?locationstring=<city>%2C+ON` returns the entire national result set.
Measured: a mid-size Ontario city's URL, `locationstring=Toronto%2C+ON`,
`locationstring=nonsensexyz` and omitting the parameter altogether all returned
**64,017**. The filter is `locationparam` (the site's own pagination spells the
same value `mid`), carrying the numeric `city_id` from the Solr autocomplete the
search box uses:

```
GET /core/ta-cityprovsuggest_en/select?q=Ottawa&fq=NOT postalcode_cnt:0&wt=json&rows=25
    -> {"name":"Ottawa","city_id":"22409","province_cd":"ON"}, then Ottawa Brook (NS),
       Ottawa West and Ottawa East (ON)                           (2026-12-10)
GET /jobsearch/jobsearch?locationparam=22409&d=25
```

The autocomplete matches across provinces ("Ottawa" also answers Ottawa Brook, NS), so the
client keeps the caller's province, prefers the exact name, and resolves a
province that matches none to nothing. An unresolvable place name sends **no**
location filter at all and says so: falling back to the bare string would look
like a filter and be none.

**`searchstring` is dropped for some terms.** Within 25 km of that mid-size
city (424 postings with no keyword), "driver" gives 11, "nurse" 6, "welder" 3,
"clerk" 40 — but **"assistant" returned 424, byte-identical to the unfiltered
page down to the first five titles** ("material handler", "groom - horse race
track", …). Same failure
shape as the location: no error, no marker, just the whole slice under a query
heading. A search for "assistant" reported 1 match where the unfiltered pool
holds 15 assistant-titled jobs.

The client-side title filter is the guarantee either way, so the *postings* were
never wrong — but the board's count would be reported for a query it never ran.
When a title is supplied, one extra request fetches the same location's
keyword-less total; if the two match, the board's figure is suppressed and the
caller is told the keyword was ignored.

**Radius is real and is part of the answer.** `d` defaults to 50 km, and the
board searches *near* a city by design, so a city search legitimately returns
postings from the towns around it. Measured from that mid-size city: 10 km →
152, 25 km → 424, 50 km → 1,036, 100 km → 10,327. The radius used is always
stated, because otherwise nearby towns read as a broken location filter.
`strict_location` defaults to False for the same reason.

Parsing notes:

- **The result total is `<span class="found" id="results-count">`, nothing
  else.** Every distance facet renders
  `<span class="badge">152 <span class="wb-inv">jobs found in</span></span> 10km`,
  so a "N jobs found" text match silently returns whichever facet came first —
  152 for the 10 km option on a search whose real total was 1,036. That misread
  produced three wrong measurements before it was caught.
- **`wb-inv` spans are screen-reader labels sharing markup with their values**
  ("Location", "Salary", "Job number:") and must be stripped before the text is
  flattened, or every field arrives with its own label glued on.
- **Posting hrefs carry `;jsessionid=` and `?source=`.** Both are session
  scratch; a shared link is rebuilt from the numeric id.
- The board is slow: a filtered search page is ~280KB and routinely takes
  30–60s, with real 180s timeouts during development. The tool's default
  timeout is 300s.


## emploisfp-psjobs.cfp-psc.gc.ca — GC Jobs, federal public service (`src/fetchaller/gcjobs/`)

The only route to Government of Canada postings, and one a plain fetch cannot
read: `page2440` answers 149KB of shell whose body says "The page is being
updated. Please wait... JavaScript must be enabled", with no `<form>` and no
postings. It is a Java/JSF app that delivers the page in two halves, and the
listing is the second one. Reverse-engineered with wafer on 2026-09-11; every
figure below is a dated measurement.

**The results are a second request, and one flag alone is an error.** The
page's own `jobSearch.js` re-fetches `window.location.href` with
`isSecondPartOfPage=1` appended and drops the answer into `#bodyPart`. Sent by
itself that flag returns a 2,355-byte "Lost Connection / Connexion
interrompue" page; with `isInitialNetworkCheck=1` alongside it, 134KB and
twenty postings. No landing GET is needed — the first request of a fresh
session can be the search.

**The init flag *is* the search.** Criteria travel in the query string exactly
as the page's GET form sends them — the input names, not the `critMap`
button indexes an earlier probe sent (`wLocation=268` is accepted and ignored;
`addedLocation=W268` filters, and a mid-size Ontario city's code narrowed the
board from 414 to 84). Ottawa is `W268` (2026-12-10):

```
GET page2440?toggleLanguage=en&tab=1&title=anal&addedLocation=W268
    &department=75&jobSalaryRange=7&jobSalaryRange=8&officialLanguage=1
    &variousLocation=variousLocation&search=Search+jobs
    &isSecondPartOfPage=1&isInitialNetworkCheck=1
GET page2440?ajaxFilter=Ottawa
    -> [{"LOCATION_CD":"W","LOCATION_DESC":"Ottawa (Ontario)","LOCATION_ID":268}]
```

`LOCATION_CD` is `P` for a province, `W` for a place; the value sent is the
two concatenated. The autocomplete is a substring search ("Toronto" also
returns the airport; "x" returns Ajax and Comox), so the client sends exact
name matches only, and none at all for a place it cannot resolve.

The search is stored in the JSF session **only when the init flag is
present**, and a search without it is an HTTP 500 carrying the Lost
Connection page. Paging therefore omits the flag: page N is
`requestedPage=N&fromPage=N-1&tab=1&log=false&isSecondPartOfPage=1`, which
walks the stored search. A page request *with* the init flag resets the
stored search to the whole board and pages that — measured, page 2 of a
13-page Ontario search came back as page 2 of the 21-page national listing,
with nothing in the response to say so. That makes a search a conversation
keyed to `JSESSIONID`, and two cannot share the process-wide session at once;
`_exchange_lock` serialises them. The first response of a fresh session
rewrites every href with `;jsessionid=…`, which the row regex tolerates —
anchoring on `page1800?` parsed the first search a process ran to zero rows.

**The page echoes the criteria it applied**, one `addTopSearchCritButton(...)`
call each — a province as `"addedLocation"+"P"+ 4`, a city as
`"addedLocation"+"W" + "268"`, a band as `"jobSalaryRange7"`. That echo is the
only proof a filter was honoured (an ignored parameter yields a normal page of
the whole board), so `applied_criteria` reads it and a filter the board did not
echo is reported as unscoped and re-applied locally.

**Board semantics, each measured:**

- **Title is a case-insensitive substring in the given word order.** "policy
  analyst" returned 3, "analyst policy" 0, "nalyst" 32. So the board is sent
  the first four characters of the longest query word — the longest substring
  every title the client filter would accept is certain to contain — and the
  client filter is the guarantee.
- **Salary bands file a posting by the bottom of its range.** Band 8
  ($100,000+) alone returned floors from $100,265 up; band 5 ($70–79,999)
  floors from $70,338 to $78,909. A minimum salary selects every band whose
  top reaches it and the floor is re-checked here, since a band starts below
  the figure asked for. Hourly postings are left as the board classed them.
- **A city filter is loose.** A mid-size Ontario city returned 84, of which 73
  were "Various Locations" and 6 named places in Nova Scotia and Quebec; 4
  named the city. The local re-check drops the 6, keeps "Various Locations" (a
  posting open in many places may include the city; the posting lists them)
  and says how many there were. `exclude_various_locations` sends the board's
  own "Exclude various locations" checkbox, which took that city from 84 to 4.
- **"English" as a language facet includes "English or French" and "Various
  language requirements" rows** (302 of 414); it is a board facet, trusted as
  scoped and labelled as such.
- The count is "Jobs open to the public (N)" and the strip says "of M" pages,
  twenty rows each. A genuine empty search says "No jobs found" with a count
  of 0; a page past the end renders the strip with no rows. The count can
  exceed the distinct rows the pages serve (84 counted, 83 served) — the
  `exhausted` flag on `counts_line` exists so that gap is not reported as an
  unexamined remainder.
- The organization vocabulary (188 entries: id, name, abbreviation) ships
  inline on every *result* page as `departmentsIdNameAbbreviation[i][0..2]`
  and nowhere on the shell, so learning it costs one unfiltered search, once
  per process. Exact name or abbreviation only; "CRA" and "Canada Revenue
  Agency" both resolve, "Revenue" is matched on the row text instead.

**Detail pages need none of this** — `page1800?poster=<id>` is a plain GET —
but come in three shapes:

- **External.** "You will leave the GC Jobs Web site": the organization hosts
  the posting itself (CMHC, CSIS, Bank of Canada…), and GC Jobs serves only a
  departure notice with an outbound link — no title beyond the link text, no
  closing date, location, salary or eligibility. Eleven of twenty postings
  enumerated on 2026-09-11 were this, and every "Various Locations" CMHC row
  checked was. Parsed as a posting it yields a record with every field
  empty; it is rendered as external with the URL instead.
- **Posting.** `<h1>` title, `<h2 class="pst-h2">` organization, `<h3
  class="pst-h3">` closing date in Pacific time, a facts box of
  `<b>Label</b><br>value` pairs (reference and selection process numbers,
  location, salary with `- Classification: FC-05` appended, **Who can
  apply**), and the body sections in `.right-box`. "Who can apply" is
  rendered first: three of nine readable postings were restricted — to
  Nunavut Inuit residing in Arviat, to a 125 km radius of the National
  Capital Region, to Canadian citizens — in ways nothing on the listing
  reveals.
- **Legacy.** `poster=1` is a Fisheries and Oceans ad with a `Deadline:` of
  October 12, 2001, served as a normal live page. The closing date is parsed
  from either template and a past one is rendered as "Closed" before anything
  else, so anything guessing low ids cannot surface it as current.

An unknown poster id (0, 999999999) is a plain 404, unlike gojobs, whose
`Preview.aspx` answers 200 with its shell. A posting alone must not be trusted
to prove the page is a posting: the Lost Connection page has two `<h1>`s, and
the parser requires the closing-date heading or the facts box.


## ca.indeed.com (`src/fetchaller/indeed/`)

No API key. Search embeds its results as JSON in the served HTML,
`window.mosaic.providerData["mosaic-provider-jobcards"]`, with the salary band
as numbers (`extractedSalary: {min, max, type}`).

**A posting is read as JSON (2026-12-24).** `GET /viewjob?viewtype=embedded&jk=<key>&spa=1`,
what the results page opens a posting with, answers
`{"status": "success", "body": {...}}` to plain wafer: no browser, cookie,
Referer or earlier search. The posting page `/viewjob?jk=<key>` answered the
same day HTTP 401, an "Authenticating..." page that sends the visitor to a
login. It is kept as the fallback; when both fail, the error says what each
answered. `fetch` sends a posting link (`/viewjob?jk=<key>`) to this reader from
any country's site: a key names the same posting on all of them (checked on
`www.` and `uk.`).

| key | JSON address |
|---|---|
| live | 200, posting |
| expired | 200, posting with `isJobExpired` and `showExpiredHeader` true |
| unknown | 404, the "Not found" HTML page |

`body` is the page's `window._rootProps.preloadedVJData` shape, and one reader
serves both: `jobInfoWrapperModel.jobInfoModel` has `jobInfoHeaderModel`
(`jobTitle`, `companyName`, `formattedLocation`, header `salary*`),
`jobMetadataHeaderModel.jobType`, `sanitizedJobDescription` and the expired
signals (`jobDetailsSection.isJobExpired`, `showExpiredHeader`,
`expiredJobMetadataModel`); the band is `salaryInfoModel`
(`salaryMin`/`salaryMax`/`salaryCurrency`, `salaryType` `YEARLY`/`HOURLY`/...)
and the age `hiringInsightsModel.age` ("2 days ago"). There is **no posting date
and no expiry** (`datePublished` was null on all four postings seen), so the age
is reported as the posted value. Not rendered:
`structuredDataJobSummaryModel.benefits` (a list, often null) and the apply
button's `href`, which is Indeed's `/applystart` redirect, not the employer's
address. A page that still carries `schema.org/JobPosting` JSON-LD (none since
2026-11-02) is read from that first, the one source of `validThrough`. Never
parse the visible markup.

**A search costs one request, after the two-request version stopped working.**
A probe run found the default page was 100% sponsored while `start=1` returned a
disjoint all-organic 15 — thirty postings for two requests. On re-test hours
later `start=1` and `start=2` both returned the login wall, 131,902 bytes and
zero cards, repeatably. The offset is not a stable surface, so the client fetches
the page that reliably answers and says it stopped there. Anyone re-testing an
offset should verify it in the same session as the default page; the difference
between those two runs was not the URL.

| probe | new postings | verdict |
|---|---|---|
| default (no `start`) | 15 | take |
| `start=1` | 0 on re-test (was +15) | login wall now — do not rely on it |
| `start=2` | 0 on re-test (was +1) | login wall now |
| `start` >= 3 | 0 | login wall, consistently |
| `page` / `p` / `offset` / `pagenum` | 0 | silently ignored, byte-identical to default |
| `sort=date` / `sort=relevance` / `explvl` / `/m/jobs` | 0 | identical all-sponsored page |
| `fromage=1/3/7`, `jt=parttime`, `radius=0` | +1 to +6 each | work only by thinning the ad mix |
| `filter=0`, `limit=50` | — | fingerprinted; deterministic Cloudflare 403 |

Facet partitioning was measured at ~60 of a claimed 91 in ~15 requests, but that
run depended on the same offsets that later walled, so treat the figure as
unverified. It is not automatic regardless: narrowing the query is the cheaper
lever than fifteen requests.

`&limit=` and `filter=0` are scraping tripwires, not features — on a *fresh*
session `&limit=50` was challenged while the byte-identical URL without it
returned 200 eight seconds later on the same session. It is the parameter, not
reputation or rate.

Indeed's robots.txt disallows `/viewjob?`, `/*&start=` and `/*radius=`; per the
project position on robots (see CLAUDE.md) this is a user-directed fetcher and
those paths are used. Note also that Indeed publishes an *inverted* group for
AI crawlers (`Allow: /viewjob?`, `Disallow: /jobs`) — do not switch user-agent
to select a different rule set; the fingerprint choice belongs to wafer.
