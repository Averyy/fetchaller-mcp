# Changelog

## 3.9.8 (2026-12-27)

ChatGPT:
- A shared ChatGPT link returns the whole conversation, typed or spoken, with its
  sources as numbered footnotes and code runs with their output. It returned only
  the page's menus. Shared answers, research reports, pictures, canvases and
  scheduled tasks are read too.
- A chat shared from Codex or the desktop app also gives the files it changed.
- A conversation longer than `maxTokens` ends with a whole message and gives the
  address of its next page.
- Attached files are named, since a shared link does not hold them. The
  suggestions ChatGPT adds for whoever opens the link are left out, and the cards
  it draws in an answer read as plain lines.
- The private address of a conversation says to use Share instead.

Claude:
- A Claude artifact shared by link reads as text: the page, document or code
  itself, both for artifacts published from a chat and for the newer ones with
  their own address. It returned an empty page. The names and labels of its
  drawings are kept. `raw=true` gives its source, since a script can draw more than
  the text holds, and other files of an artifact, such as its data, are named and
  can be fetched.
- Documents, slides and designs made in Claude are read too: a document's tabs,
  tables, check lists and footnotes, each slide with its section and speaker
  notes, and each artboard of a design with the notes on its canvas and its
  script. Charts that Claude leaves out of a shared document are named.
  Whiteboards, dashboards and sheets open only after signing in to Claude, even
  when anyone with the link may see them, and the answer says so.
- A shared Claude conversation returns every message with its sources, the
  artifacts and documents made in it and each change to an artifact, says where an
  answer was stopped, and is paged like ChatGPT's.
- A private artifact or conversation says how its owner can share it.

Excel workbooks:
- `fetch` reads `.xlsx` and `.xlsm` files as JSON: each sheet's rows by their own
  row numbers, numbers kept exact, dates in ISO form, and durations, percentages
  and digit masks such as ZIP codes as text. What only a cell's format shows, such
  as a currency sign, a unit or "in thousands", is named with the column or cells
  it applies to. A formula with no stored result gives its text.
- Hidden rows and columns are named, and each sheet says how many notes, pictures,
  charts and link addresses it leaves out.
- A long workbook lists its sheets with their number of rows and is read on with
  `offset`.
- Old `.xls`, `.xlsb`, `.ods` and password-protected workbooks are named as
  unreadable. A CSV file or an error message sent under an Excel type is returned
  as text.
- An `.xlsx` or `.xlsm` address gets a 45-second default timeout.

eBay and Mouser:
- eBay searches show what each card says: an auction's bids and time left, the
  condition on every eBay site, the whole price range, an earlier or coupon
  price, Buy It Now or best offer, delivery, location, sold and watcher counts,
  and the seller with their feedback. eBay's spelling changes and its "Results
  matching fewer words" stand above the results they cover, promotional
  carousels are left out, and the next page is linked. When eBay limits a search
  to one category, the header says so and links to all of them. A search with no
  matches says so instead of returning an empty page, and a page with all its
  results no longer says that part of it was still loading.
- eBay listings carry the seller's description, quoted, and how many are left and
  sold. An auction's top line gives the current bid with its bids and time left
  instead of a price, or the final bid and when it ended.
- With your own eBay developer key (`EBAY_CLIENT_ID`, `EBAY_CLIENT_SECRET`),
  `fetch` reads eBay searches and listings from eBay's official API. The README
  says how to get one. Links shared from eBay's app and mobile addresses work
  too. Without a key, or when eBay refuses it, eBay's pages are read as before.
  `SHOPPING_POSTAL_CODE` gives delivery costs for your address.
- Mouser pages read without a key again (wafer 0.8.6), and several at once share
  one browser check. They leave out the error messages and blank price boxes the
  site keeps hidden, and get a 90-second default timeout.

Shops:
- LCBO categories with a space in their name, such as Red Wine, list their
  products. They answered that there were none.
- Every LCBO page with a product list is read, such as clearance and Vintages
  releases, and the filters in its address are applied. An address that redirects
  inside the site is read as the page it leads to, and the redirect is named.
- Products that a shop puts out of order in a price sort are marked, and a page on
  which nothing has a price says so.
- The next page of a Best Buy Canada search that the site sends to a category
  keeps its sort.
- Staples Canada pages get a 45-second default timeout: a product page has to pass
  a browser check first.

Reddit:
- Searches sorted by anything but relevance ask for every word of the query.
  Reddit otherwise matches any of them, so the newest or top posts were mostly
  unrelated.
- Searches and new or rising listings show the text of gallery and link posts.
- Threads, profiles and searches go on when Reddit's allowance for listings is
  used up, and the other way round.
- When Reddit refuses or rate-limits a read, the ones already waiting are held
  too. The next one still went out.

Fixes:
- A long JSON answer that holds half an emoji, as a site's length limit can leave
  it, is returned. It ended the connection to the server, and every request after
  it failed until the server was started again.
- A page that redirects through another host and back is read. OpenAI's help
  articles, which check for a login on the way, came back as the help centre's
  home page, because cookies set on the way were lost.
- On Linux servers Chewy pages read, Shoppers Drug Mart searches are refused less
  often, and heavy pages no longer use up the browser's time.
- When Chrome crashes or is quit during a read, the read goes on in a new one.
- Workday boards with more than 2,000 openings show their real number. Workday's
  own count stops at 2,000.
- A LinkedIn posting read with a small `maxTokens` is no longer cut short for the
  next caller.
- A `|` inside a cell of a table with headings, as in `string | null`, no longer
  starts another column.
- A page with a very long run of spaces is read. It used up the time a page has,
  and nothing of it was returned.
- A forum whose feed is slow is read from its page instead of timing out.
- A page that could not be checked for missing content in time says so.
- A Google search says when the computer was too busy to read the answer, instead
  of calling Google's answer unexpected.
- The space between bold or link text and what follows it is kept when the page
  writes it as a non-breaking one: `**Price:**100` now reads `**Price:** 100`.
- A shop, job board or Reddit page opened from a Brave result link gives its own
  reason when it fails, instead of only that the time ran out.
- A later DuckDuckGo page that comes back as "No results found" is asked for once
  more, like the first.

## 3.9.7 (2026-12-24)

New sites, all read without a browser:
- Best Buy Canada searches, categories and products: online stock, the seller of
  each row, sale prices and their end date.
- Staples Canada searches and collections, with stock across the country.
- LCBO and The Beer Store products, categories and searches. Every price names
  its store.

Large JSON answers:
- `fetch` takes an `offset`. A cut JSON answer names where to read on from
  (`next_offset`), and its parts come from one copy of the answer, kept for five
  minutes after each part. If the site had to be asked again and answered
  differently, the part says so.
- Numbers in a shortened answer keep the site's own digits. `1.10` came back as
  `1.1`, and long decimals lost their last digits.

Fixes:
- A page that arrives without its main content says so. An empty results area
  or a lone "Loading" message used to read as an answer.
- On Linux servers the browser presents itself as Chrome OS. DigiKey, Indeed,
  eBay and costco.com pages that failed there now read, and London Drugs is asked
  that way from the first request.
- Shoppers Drug Mart products are read without a browser, and work from Linux
  servers.
- `get_indeed_job` reads postings again. Indeed now answers a posting's page with
  a sign-in, so the data its own results page opens is read. `fetch` reads Indeed
  posting links the same way.
- When the DigiKey or Mouser API is rate limited or down, `fetch` tries the
  product page before it returns the API's error. Both now wait up to 45 seconds
  by default: a DigiKey page takes up to 20, and the old 10 cut it short.
- French searches on shop sites no longer mark a row as lacking a word it spells
  with accents ("televiseur" and "Téléviseur") or after an article ("eau" and
  "Bouteille d'eau").
- Facebook Marketplace searches say that Facebook also lists items from beyond the
  radius.
- Amazon pages no longer print the deal countdown's template text, Workday
  postings name places instead of printing their JSON, and GitHub repositories
  show "About" once.
- Two realtor.ca map searches that differ only after the `#` no longer share one
  cached answer.
- In-store codes starting with 4 are no longer shown as UPCs.
- A Reddit read that failed because Reddit gave no access token, or could not be
  reached, says so instead of reporting that Reddit refused it.
- Reddit's "other discussions" pages (`/duplicates/<id>`), which Reddit now
  refuses to logged-out readers, list the posts its search finds with the same
  link, and count the results left out for having another one. A text post has no
  link, so there only Reddit's count of its crossposts is given.
- The server starts and keeps reading pages when the folder it was started in is
  deleted. Every page, PDF and JSON answer failed, and so did a restart there.
- Moves to wafer 0.8.5: LinkedIn's guest rate limit is answered without a
  browser, and macOS no longer keeps a 1.5 GB copy of Chrome.

## 3.9.6 (2026-12-24)

- Brave searches, opened Brave links and Reddit wiki pages send Chrome's own
  `Accept` header. They sent a shortened one, which no Chrome page load does.

## 3.9.5 (2026-12-24)

- Listed in the official MCP registry as `io.github.Averyy/fetchaller-mcp`,
  which runs the Docker image over stdio.
- Moves to MCP Python SDK 2.4.1, which rejects overly nested JSON on the
  2026-07-28 protocol.
- A HEAD request to `/mcp` advertises the SDK's latest protocol version, not
  2025-06-18.
- A version tag now publishes its GitHub release from this file.
- DuckDuckGo searches submit the site's search form, as a browser does, instead
  of opening the search URL, which DuckDuckGo had begun to answer with its bot
  check on some networks. They also send Chrome's own `Accept` header. A block's
  log line now names DuckDuckGo's reason code.
- A page, PDF or search answer is no longer dropped when its parser process exits
  right after sending it, which failed the read now and then on a busy machine.

## 3.9.4 (2026-12-21)

- Moves to version 2 of the official MCP Python SDK (`mcp` 2.4.0). Clients on
  the 2026-07-28 protocol are served as well as every earlier one; the tools and
  their schemas are unchanged.
- SDK 2.x no longer checks tool arguments against their schemas, so fetchaller
  does it (`jsonschema`). A malformed argument is still a tool error.
- Pins wafer 0.8.3: the page a browser prime opened is the Referer of the next
  request to its host (AliExpress), and the image's browser reports the
  `Desktop` form factor in its workers.

Reddit reads:
- `/r/<sub>/new` and `/rising` return posts again. Reddit renamed the feed's
  elements, which read as an empty listing; elements of an unknown kind are now
  an error.
- Reads are held on Reddit's own budgets, which every fetchaller process on the
  same cache directory shares. Reddit now charges three units of its 100 for a
  JSON read, so 100 reads were counted where about 33 fit; threads, profiles and
  post searches have a separate, larger budget.
- A read refused because that window was spent is reported as a rate limit, not
  as one Reddit never serves.

## 3.9.3 (2026-12-19)

Reddit reads:
- A burst no longer times out. The queue allowed 10 reads a minute, so after
  two searches and three threads every further read waited about 14 s, past
  `fetch`'s 10 s timeout. It now counts as Reddit does, 100 reads in ten
  minutes with bursts allowed, and spaces reads six seconds apart from 80.
- A read that cannot go before its timeout fails at once and says when the next
  one can, instead of using up the timeout.
- `fetch` (Reddit URLs), `browse_reddit` and `search_reddit` default to a 30 s
  timeout.
- A subreddit-limited search works again when Reddit names the restriction only
  in `appliedState`; a post from outside the community is now an error.

## 3.9.2 (2026-12-13)

Pins wafer 0.8.2, which reads eBay from a Linux deploy:
- an identity Akamai turns away rotates to Safari;
- eBay's splash puzzle is answered without a browser (cryptography >= 44);
- with `cache_dir`, the next session comes back as the identity that earned
  the cookies.

In the image, eBay searches passed on a first visit and on each return visit
to one data volume. From 0.8.1: Akamai's "Access Denied" 403 on a session that
already holds Akamai's cookies is an `akamai` challenge, and an API call
refused that way is cleared on its same-site calling page.

- The image's browser is Chrome for Testing 159.0.8154.59, the major version
  wafer presents (wafer reports 159.0.8154.58; a test holds the majors equal). 3.9.0 and 3.9.1 kept Chrome 158, and the preflighted solver
  makes every session claim the installed browser, so the deploy presented a
  Chrome one release behind stable. eBay searches failed there (eBay's error
  page after the solve) while macOS, on Chrome 159, read them; whether this was
  the whole cause is unconfirmed.
- On macOS, parser workers fork from the preloaded forkserver, as on Linux,
  instead of each spawning a fresh interpreter: about 0.2 s per search parse
  instead of 1 s, so a busy Mac no longer runs Google and DDG parses past their
  10 s limit. A failed Google parse logs whether it ran out of time.
- realtor.ca: a 403 that wafer returns from `api2.realtor.ca`, rather than
  raises as a challenge, now re-clears the front page once and replays, like
  the challenge does. The returned 403 logs the start of the page that came
  back (addresses masked, digits removed); the raised challenge logs its type.
  One such 403 failed the v3.9.0 and v3.9.1 tag builds' smoke gate.
- `fetch`'s start log shows the timeout it runs with; with none given it
  showed 10 s even where the URL raised it to 45 s.
- `fetch` with no timeout no longer fails before it starts on a grocery URL
  whose page number `int()` cannot read (`page=²`); site matchers accept only
  digits `int()` reads, and a matcher that fails leaves the configured timeout.
- Rexall: a page still drawn for another postal code is reported without that
  code, which the site picks from the server's IP.
- Walmart.ca, Voila, Kroger and Bulk Barn pages are no longer served from the
  response cache: the store or region they name is picked at read time.
- Costco.ca and London Drugs: page data whose references expand past 200,000
  values (a string counts once per 64 characters) is an error, not a stalled
  server; a row met again inside its own expansion is dropped.
- AliExpress: a product MTop says is not sold to the ship-to country is
  reported as that, not "MTop API may be blocked", on every fallback, even when
  the reviews request or the browser read fails; a product read whose reviews
  did not come back is returned but not cached, so a retry can get them.
- Grocery readers: a 429 wafer names a challenge is reported as the challenge,
  not held as a rate limit, and a returned 429 is held for its Retry-After.
- Sitemaps: every member of a multi-member gzip is read (zero padding between
  members allowed, at most 1,000 members); rows are fitted with the configured
  characters per token; a `maxTokens` too small for one whole row is an error
  instead of a skipped row. The note naming a Brave link's destination, or the
  Vacuum Wars cached-copy fallback, stands outside `maxTokens`, so it never cuts
  the end of a page or a JSON document fitted to it.
- Voila drops expired page cursors (and the search words with them) and keeps
  at most 64; Ahold's next-page link keeps the suggestion it read for an empty
  search; Job Bank calls a keyword ignored only when the postings one page
  lacks are newer arrivals on the page whose count rose, as many as it rose; Costco.ca checks every variant's code before calling it
  a UPC.
- Logs: Shoppers Drug Mart and Loblaw errors are logged without the search
  words, realtor.ca's refusal excerpt with IP addresses masked and no digits, and a refused
  redirect's error names only its host.

## 3.9.1 (2026-12-11)

- `fetch` waits 45 s by default, not 10, for a page that can need a browser
  solve on a cold read: eBay, homedepot.com, costco.com and the grocery sites
  that do (each sets `cold_solve`). eBay's search now always draws its splash,
  whose cold solve took 12 s, so every read without a timeout failed. A
  timeout the caller passes still wins; a warm read returns in about a second.

## 3.9.0 (2026-12-11)

Pins wafer 0.8.0 (wreq 0.13.1, Patchright 1.64.4): it flags Fastly, Discourse
and eBay challenges, BJ's `cpr_chlge` 429 and PerimeterX's `/blocked` redirect;
it reports `browser_outcome` on a challenge it returns; eBay's splash is cleared
for the URL asked for. fetchaller's own BJ's check and its elapsed-time guess
at a solve's outcome are gone. faster-whisper and its three dependencies leave
the lock.

- `fetch` reads grocery and food-manufacturer sites from each site's own data
  (32 modules in `food/sites/`): product pages with UPC, ingredients and
  Nutrition Facts where the site publishes them, and category and search
  listings with paging. Stores: Sobeys, Safeway, Thrifty Foods, FreshCo,
  Foodland and IGA; the 13 Loblaw banners; Voila; Metro, Food Basics and
  Super C; Walmart.ca; Costco.ca product pages; Shoppers Drug Mart; London
  Drugs; Dollarama; Giant Tiger; T&T; Pusateri's; Well.ca; Bulk Barn; Farm Boy;
  Calgary Co-op and Rexall; Save-On-Foods, Urban Fare, PriceSmart Foods,
  Quality Foods and ShopRite; BJ's; 19 Kroger banners (Kroger, Fred Meyer,
  Harris Teeter and King Soopers read live, the other 15 unverified); Stop &
  Shop, Giant Food, Food Lion, Hannaford and The GIANT Company. Manufacturers
  (no price): Kraft Heinz, Nestle, Kellogg's, Campbell's, Maple Leaf, McCain,
  Dempster's, Dairyland, Activia, Oikos, Danone yogurts and Tasty Rewards, all
  Canada. Per site detail is in `docs/food-sources.md`.
- Every price names the store or region it is for, and a missing price is
  "none", never zero. A label value the site does not give is `-`. A barcode
  is shown as a UPC only when it passes the GS1 check digit; a dropped check
  digit is restored and marked. A label published only as a photo is said to
  be one, never read. Search rows with none of the query words are marked. An
  unknown category, a page past the end, or an unknown product the site
  answers 200 for is an error, never an empty shelf.
- A code that passes the check digit but is the store's own is no UPC either.
  Save-On-Foods and its sister banners show a Bake Shop item's in-store
  bakery code, laid out 000IIIII00000C (0002IIII00000C when the item starts
  with 2), with no UPC and a note naming the layout, and the Mercatus UPC
  lookup returns a looked-up store code (bakery code, padded PLU,
  store-assigned `2...` code) with no UPC or GTIN and a note. A code of a
  length no barcode has (under 8 or over 14 digits) is said to be that
  length, not a failed check digit. Giant Tiger notes a barcode that fails
  the check digit, and its listings count the rows that have a UPC.
- A grocery read answered with a 429 that wafer or the site names a
  challenge (BJ's `cpr_chlge`, metro.ca's Cloudflare 429) is sent to the
  browser solver; only a plain 429 holds the host.
- A grocery read refused in a way only the site names as a challenge (a bare
  403, or Walmart.ca's PerimeterX redirect to `/blocked`) now says wafer does
  not flag it and reports no browser solve for it. It said the browser solver
  had failed to clear it.
- Every fixed store is the site's own configured default (from its config,
  or what it answers with no location) or a store in the chain's head-office
  city, never one a site picked from where fetchaller was tested:
  Kroger Oakley Marketplace, Cincinnati; Harris Teeter Plantation Market,
  Matthews NC; King Soopers Virginia Village, Denver; Metro and Super C,
  Montréal; Food Basics, Etobicoke; Atlantic Superstore Joseph Howe Dr,
  Halifax. Real Canadian Superstore (store 1033, Gerry Fitzgerald Dr, Toronto)
  and Independent City Market (store 7522) read their sites' own defaults.
  Rexall's guest is first placed at a Mississauga postal code (Rexall's
  head-office city), and Dollarama's examples use a Montréal store.
  Walmart.ca and the other Kroger banners price for the store the site picks
  from the caller's IP, and Voila for the delivery region its server gives the
  session, read from the site's own page data; each is named in the output,
  and a Voila region that cannot be read is said to be unknown.
- Metro, Food Basics and Super C quote one unit's price ("$6.99 ea."); a
  multi-buy ("2 / $9.00", $4.50 each) and the site's unit price at that rate
  are a note.
- A Costco.ca product URL may end in one of the product's item numbers: the
  product is read with that item's UPC, label and price. A page for another
  product or item, or a redirect to another id, is an error naming both, and
  a price is shown only beside the item it is for.
- London Drugs reads an ingredient specification the site writes as HTML
  (line breaks, `&nbsp;`, `&amp;`; Materna Prenatal) as text, its line breaks
  kept.
- London Drugs: a page the site sends to its scheduled-maintenance page is
  reported as maintenance, naming the redirect target, and says to try again
  later; it was reported as a missing product. Any other redirect away from
  the page being read is an error naming its target; the site's own
  slug-correcting redirect is still followed, also when it writes the
  product code in other letter case.
- Kellogg's Canada labels show a value smartLabel writes as a bound
  (`<lt/>1 g`) as written, "Protein (<1 g)", never as the number, and such a
  value does not fail the label. Vitamin E and soluble and insoluble fibre are
  shown where the label gives them. A Canadian record that holds a US-format
  label (some Kashi GO and Bear Naked items) shows its carbohydrate, added
  sugars and protein % Daily Values and says it is US-format, with no note
  that its saturated fat %DV covers trans fat. A label with no product name is
  named for the product's own brand ("Kashi product").
- A French-only label keeps its own words, "Trans" included.
  faitavecnestle.ca's % Daily Value written sign first ("% 15") is read as a
  percent, and a Nestle product whose breadcrumb names no brand takes it from
  the site's brand menu. Kellogg's French brand pages are titled with the
  brand alone, though the site spaces their titles with non-breaking spaces.
- Listings: a Dempster's search page past the end is an error saying the page
  draws no results or count. The Mercatus banners show the size in a
  product's name where the site's size is that figure rounded to a whole
  number (14.1 oz sent as 14), and give the note that a search returns about
  250 results for any query (every banner but ShopRite, whose count is exact)
  only for an unfiltered search. T&T's last page says when Magento counts
  products none of its pages lists. Kroger says how many a multi-buy price
  ("4 For $5.00") takes, regular or on sale. An unknown Calgary Co-op
  collection (a 200 placeholder) is an error, and an unknown BJ's collection
  says the listing service answered HTTP 404.
- Shoppers Drug Mart, the Ahold banners (DataDome), BJ's product pages and
  Kroger search and category pages are read through the server's browser
  solver. A cold read there, and on Calgary Co-op and Rexall (paced API
  calls; a cold Rexall read places its guest first, about 14-15 s), can take
  up to about 25 s, past `fetch`'s default 10 s timeout: pass 60. So can
  Metro, Food Basics and Super C right after another read (paced 24 s apart,
  because Cloudflare refuses them faster), a Voila page past the first that is
  not yet cached (walked from page 1), and Walmart.ca, London Drugs and
  Costco.ca product pages when a refusal goes to the solver. An error says to
  retry with a longer timeout only when the timeout, not the site, cut the
  read short; a site module's own failure is an error naming the site.
- Docker checks on an Apple Silicon Mac (2026-12-08 to 2026-12-10). The Ahold
  banners' DataDome refusals came from amd64 emulation, which on 2026-12-10
  was refused every load, stock Chrome with no wafer included; a native Linux
  arm64 container was served. Such a read fails saying the solve did not clear.
  Shoppers Drug Mart's page was refused only under emulation, but in the native
  arm64 container its product API then answered the solved session HTTP 403
  (Akamai's "Access Denied", 1 of 1), so the read failed there while macOS
  reads it (tracked as a wafer issue). homedepot.com was refused in every
  local Docker container, stock Chrome included. The deploy host has not been
  measured for any of them.
- `fetch` inflates gzipped sitemaps (`sitemap-1.xml.gz`), up to 100 MB,
  whether sent as `application/x-gzip` or as `text/plain` at a `.gz` URL (as
  Open Library sends them), with no Content-Encoding. It renders a sitemap or
  sitemap index as its URLs with `lastmod`, headed with its count ("1 URL",
  "1 child sitemap"): up to 500 rows a page, fitted to `maxTokens`, with
  `#page=N` or `#start=N` on the URL picking the slice and a "Next page" link
  to the rest. A slice past the end is an error, malformed XML is returned as
  it is, and `.tar.gz` archives are not inflated.
- `DomainRateLimiter.wait(fail_on_backoff=True)` raises `BackoffActive` at
  once while a 429 hold is on, or when one starts during the wait, instead of
  sleeping through it, so a grocery read of a held host fails saying when to
  retry; a pacing wait the timeout cannot cover fails at once too.
  `ratelimit.all_limiters()` lists every limiter wherever it is built, so
  tests reset them all.
- Server shutdown closes every grocery session.
- Until the next wafer release, a Walmart.ca PerimeterX redirect to `/blocked`
  is reported as a block and not solved (wafer's fix is committed there, not
  released).
- Reddit threads: a comment its author deleted no longer claims "score
  hidden". Reddit returns no score for it, so its heading shows none
  (`u/[deleted] · <date> · collapsed`). The Reddit parity gate counts these
  cards.
- Reddit request queue: when a Reddit backoff (after a 403 or 429) is longer
  than the queue's maximum wait, a request with a caller timeout fails with
  the queue's own reason, which names the backoff, instead of a timeout that
  had not happened. `fetch` and `browse_reddit` still show their own timeout
  text in its place, so users see no change until they pass it through.
- A DuckDuckGo search blocked by its bot check (its image-CAPTCHA "anomaly"
  page) fails saying "DuckDuckGo served its bot check instead of results"; it
  said DuckDuckGo had served its homepage. The 300-second hold is unchanged.
- A fetch that timed out while an HTML or PDF parser process was still
  starting could leave one parser running beyond the limit, and a parser
  start cancelled before it got a thread could use up an isolated-parser slot
  for good, slowing every later HTML read until restart. The slot is now held
  until the child is gone, and a start whose caller has left launches nothing.
- Pages that keep their spinners hidden by a CSS class or HTML's own hidden
  content (`<template>`, a closed `<details>` or `<dialog>`, `popover`), or
  inside links, buttons, labels, modals, popovers and page preloaders, no
  longer get a false "loading placeholder" `possibly_js_rendered` warning:
  Discourse forums, Lever application forms, GitHub, Mouser and amazon.ca
  product pages. A region the page really fills after load, such as Brave's
  AI answer, is still flagged.
- Amazon product pages drop Amabot merchandising slots (ads and promos such
  as amazon.com's Alexa+ banner), so an empty skeleton in one no longer gives
  amazon.com pages a "loading placeholder" warning.
- Job boards: Ashby postings no longer show an empty `applicationForm`
  section (Ashby stopped including the form in the page data). BambooHR
  postings no longer print an all-null location record. Dayforce board
  snippets stay on one line when a description mixes plain-text line breaks
  into its HTML. JazzHR boards without department headings (earthdailyagro)
  report each posting's department, and keep it out of the location.
  wellfound.com job URLs without their slug, which now answer HTTP 404, again
  say to use the full `/jobs/{id}-{slug}` form instead of a bare "HTTP 404".
- `search_oracle_jobs` (Oracle, Uber) with a location no longer drops
  postings that match through a secondary location: a Canada search finds a
  posting listed in Nashville and Kitchener. Netflix (Eightfold classic)
  searches report the board's own total ("This board has 37 in Canada")
  instead of saying the board reports none.
- Apple job pages include the posting's description and its team; both were
  missing. Meta job pages show compensation as a pay range ("$215,084/year to
  $250,250/year + bonus + equity") instead of a raw data dump. amazon.jobs pay
  lines no longer repeat a city Amazon lists twice in different
  capitalization.
- gojobs: when a search's results fit on one page, the last posting's closing
  date no longer runs on into the page footer ("… Home Accessibility Privacy
  … Top"). City names written with an apostrophe, such as L'Orignal, resolve
  to the board's city filter again: the board sends them HTML-escaped. A
  posting's competition status is shown whole instead of being cut
  mid-sentence, and so is every other posting field (they were cut silently
  at 400 characters). A field or posting body too long for the output is cut
  at a word and says how many characters were left out.
- amazon.jobs, Apple, Indeed, Eightfold, Job Bank, GC Jobs, LinkedIn, Google,
  Meta, Oracle and Workday cut an over-long field or posting body at a word
  and say how many characters were left out, as gojobs does, instead of
  silently mid-word; so do LinkedIn's output budget, a realtor.ca brokerage
  name and an AliExpress review (a review over 1,000 characters lost its text
  entirely). Lists cut to fit say how many were left out ("+6 more"):
  amazon.jobs pay bands, LinkedIn job criteria and badges, and the location
  names Workday and Meta suggest.
- The same holds beyond job boards. Reddit listing previews, wiki revision
  reasons and related-post errors, forum feed descriptions, Cornerstone and
  Dayforce board snippets and FCC application details are cut at a word and
  say how much was left out. A feed over 250 items ends with "+N more items
  not shown". Capped lists say "+N more": the Eightfold location hint, Home
  Depot product images, AliExpress reviews, SKU prices, variants and
  specifications, Alibaba price tiers, lead times, variants and
  specifications, and a page's JSON-LD offers and specifications.
- AliExpress: a product page that gives its brand and a full 40
  specifications no longer loses its last specification without notice.
- `fetch` refuses a host holding ß, ς or a zero-width joiner, whether asked
  for or reached by a redirect: the two IDN standards spell it as different
  domains, and `faß.de` was fetched as `fass.de`. A refused redirect now
  gives its reason (an unresolvable host no longer reads as a private one).
- AliExpress: with `SHOPPING_COUNTRY` set, `get_aliexpress_product` asks for
  that country in the language field too (`en_CA`, not `en_US`). MTop takes the
  location from it, so an item not sold to the US came back with no price,
  SKUs or specifications for every country. An item not sold to the ship-to
  country now says so and names `SHOPPING_COUNTRY`. After that answer, or a
  rate limit, no other product API is asked, and fallback calls are paced.
  Free shipping given in MTop's delivery layout (as for Canada) is shown.
  The compose files pass `SHOPPING_COUNTRY`/`SHOPPING_CURRENCY` through
  (empty, so unset, by default).
- `SHOPPING_COUNTRY`/`SHOPPING_CURRENCY` default to US/USD: AliExpress search
  and Alibaba product pages no longer price by the server's IP when they are
  unset. DigiKey prices in the currency of the DigiKey site the URL names
  (digikey.com in USD, digikey.co.uk in GBP), not always in CAD, and its
  product links point back to that site.
- eBay: a page eBay sends to its sign-in page (sold and completed listings,
  read logged out) says so, instead of following it into eBay's captcha and
  reporting the page as bot-protected.
- GC Jobs: `get_gcjobs_job` flags a citizens-only posting ("Who can apply:
  Canadian Citizens") with ⚠, like other restricted eligibility.
- Job Bank: a keyword the board silently ignores is caught on the national
  listing too (`search_jobbank` with only a title), where postings arriving
  between the two reads kept the counts from matching ("assistant": 61,969
  vs 61,971, the same listing). A keyword the board did honour is not
  reported as ignored.
- Indeed: a search that matches nothing says "No matching postings" instead
  of reporting an unrecognised page. `get_indeed_job` on a key Indeed does not
  have (404) says the posting may have been removed, instead of claiming
  Indeed declined the request. Hourly pay keeps its cents ("$37.40 - $38.64
  hourly", not "$37 - $39").
- eBay search pages list their results again: eBay's current result cards
  put an untitled image link first, and every card was dropped. Delivery is
  read as its own value, not the whole attribute row or a title containing
  "Free", and the result list keeps its layout. Listings keep the item's
  condition beside the price, and the "Payments:" label above the payment
  methods instead of folding them into the returns policy.
- Craigslist searches work from the URL Craigslist now redirects to
  (`www.craigslist.org/search/area/<area>?cat=...&query=...`). They searched
  category "area", and every area's www search shared one area ID.
- Facebook Marketplace shows a reduced price's old price on listing pages
  (`CA$225 ~~CA$275~~`) and in browse-feed listings ("CAD 50 (was CAD 60)").
- Kijiji listings by private sellers say "Seller: Owner", not "Seller: Fsbo".
- AliExpress product reads show shipping again: MTop's fee is read from its
  formatted amount and names where it ships to ("Shipping to United States:
  US $1.99 (est. 14 days)"); MTop's "charge" marker had kept shipping from
  appearing. They show the sold count from MTop's rating module ("4,000+
  sold"), and a read served from a search snapshot keeps the snapshot's
  abbreviated count ("4K+ sold").
- Alibaba search shows a supplier's shipping-time review score as "shipping
  time ★4.7" beside "service ★", not "Ships: 4.7"; shows no "★0.0 (0
  reviews)" or "service ★0.0" for offers nobody has reviewed; and no longer
  splits a bolded word ("Type- C") in titles taken from the marked-up title
  field.
- Amazon pages drop the "Verified Purchase" label now that reviews make it a
  link, and the "Report an issue with this product or seller" line.
- Costco: product pages list each gallery image from gdx-assets.costco.com
  once, without its preview label. A search row's promotion terms read as
  text ("... Limit 2 per member. Terms & Conditions") instead of raw HTML with
  a link relative to the site. The older search service finds its API key in
  the page's escaped React Server Component settings again.
- A homedepot.ca search whose redirect target cannot be read shows the
  search's own results, with a note saying so.
- realtor.ca: rental search results show the rent ("$3,500/Monthly"); they
  showed no price. French listing pages (`/immobilier/`) read the price with
  its thousands (924 900 $), so "Similar Listings Nearby" searches the right
  price band, and show the MLS number.
- Mouser API: a rejected API key is reported as "Invalid Mouser API key"
  instead of "No results found for part", with no second request.
- Molex: RoHS, REACH and other compliance rows no longer appear among a
  part's specifications, and the part's price range from its listing data is
  shown.
- TI part pages keep their data sheet links and their quality,
  export-classification and packaging sections, which were being deleted, and
  drop the static "Out of stock" placeholder.
- DigiKey product pages drop the site's category menu and footer (about
  70 KB of navigation).
- aartech.ca: a page that does not exist is reported from one request
  instead of being fetched twice.
- Hugging Face model and organization cards no longer lose text after a
  number followed by "model": "Phi-2 model is best suited..." deleted the
  card's prompt formats and sample code up to the next ")".
- Soylent collection pages no longer show their first product's inventory as
  `**Stock: N units**`.
- Wikipedia: reference and note lists are removed again on the Parsoid read
  view (`div.mw-references-wrap`), so citations no longer run on after the
  article.
- BimmerPost forum listing URLs are read as pages. BimmerPost left vBulletin,
  and the `external.php` RSS they were rewritten to answers 404, so the read
  returned "HTTP 404".
- GitHub: the `{{ message }}` flash placeholder is gone from every page; an
  issue's or pull request's sticky-header copy of its title, state and branch
  line is no longer repeated; the search result count header ("384k results
  (168 ms)") is removed. Issues and directory listings are read from the page
  data GitHub now ships under the page's route, each comment once.
- RedFlagDeals: a poster's join date reads "Joined Mar 25, 2021", not
  "20212021"; a listing's filter panel (sort, date range, store) no longer
  renders above the threads; a thread lists the deal's retailer and category
  once instead of twice.
- Stack Overflow question lists no longer show a stray
  `0](/questions/tagged/...?tab=Bounties)` fragment under the question count.
- The `search_marketplace`, `search_indeed`, `search_jobbank` and
  `search_gcjobs` tool descriptions, and the gojobs and GC Jobs errors that
  ask for a city, use Ottawa as their example city, and the GC Jobs and Job
  Bank docs show Ottawa's codes (GC Jobs location `W268`, Job Bank city id
  22409).
- The test suites replay real recorded responses, never invented site data,
  and run pacing and deadlines on a virtual clock instead of sleeping.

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
