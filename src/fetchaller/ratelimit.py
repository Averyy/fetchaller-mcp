"""Per-domain rate limiting shared across all modules.

Ensures minimum spacing between HTTP requests to a domain, preventing
bot detection from rapid-fire requests across different operations
(e.g., search followed immediately by product fetch).

All modules hitting the same domain share one limiter instance.
Modules pass extra_delay for heavier operations like search pages.
"""

from __future__ import annotations

import asyncio
import random
import time
import weakref


class BackoffActive(RuntimeError):  # noqa: N818
    """Raised by ``DomainRateLimiter.wait(fail_on_backoff=True)`` during a 429 hold."""

    def __init__(self, remaining: float):
        self.remaining = remaining
        super().__init__(f"domain rate limiter backoff active ({remaining:.0f}s remaining)")


# Every DomainRateLimiter, wherever it is built (here, or a site module's own): tests zero them all and read
# their shipped intervals from here. Held weakly, so a limiter that is replaced leaves no trace.
_LIMITERS: weakref.WeakSet[DomainRateLimiter] = weakref.WeakSet()


def all_limiters() -> list[DomainRateLimiter]:
    """Every limiter that exists now, those kept by modules other than this one included."""
    return list(_LIMITERS)


class DomainRateLimiter:
    """Enforces minimum time between requests to a domain.

    Uses asyncio.Lock to serialize concurrent requests, ensuring they
    fire sequentially with proper spacing. Only one request passes
    through wait() at a time.
    """

    def __init__(
        self,
        min_interval: float,
        jitter: tuple[float, float] = (0.3, 1.0),
    ):
        self._lock = asyncio.Lock()
        self._last_time: float = 0.0
        self._min_interval = min_interval
        self._jitter_min, self._jitter_max = jitter
        self._backoff_until: float = 0.0
        self._backoff_waiters: list[asyncio.Event] = []
        _LIMITERS.add(self)

    @property
    def min_interval(self) -> float:
        return self._min_interval

    def seconds_until_slot(self) -> float:
        """A lower bound (jitter and queued callers excluded) on how long ``wait`` will sleep."""
        if self._last_time <= 0:
            return 0.0
        return max(0.0, self._last_time + self._min_interval - time.monotonic())

    @property
    def remaining_backoff(self) -> float:
        return max(0.0, self._backoff_until - time.monotonic())

    def defer(self, seconds: float) -> None:
        """Prevent future callers from passing until a server-requested delay ends."""

        now = time.monotonic()
        self._backoff_until = max(
            self._backoff_until,
            now + max(0.0, seconds),
        )
        if self._backoff_until > now:
            for event in self._backoff_waiters:
                event.set()

    async def wait(self, extra_delay: float = 0.0, *, fail_on_backoff: bool = False) -> None:
        """Wait until it's safe to make a request.

        Args:
            extra_delay: Additional seconds on top of the base interval
                for heavier operations (e.g., search pages).
            fail_on_backoff: When True, raise ``BackoffActive`` immediately if
                a server-requested backoff is active at entry or starts while
                sleeping, instead of sleeping through the hold.
        """
        if fail_on_backoff:
            remaining = self._backoff_until - time.monotonic()
            if remaining > 0:
                raise BackoffActive(remaining)
        async with self._lock:
            spacing_target = 0.0
            if self._last_time > 0:
                spacing_target = (
                    self._last_time
                    + self._min_interval
                    + extra_delay
                    + random.uniform(self._jitter_min, self._jitter_max)
                )
            if not fail_on_backoff:
                while True:
                    now = time.monotonic()
                    target = max(spacing_target, self._backoff_until)
                    if target <= now:
                        break
                    await asyncio.sleep(target - now)
                    # Recheck: another request can receive Retry-After and call
                    # defer() while this caller is already asleep.
            else:
                while True:
                    now = time.monotonic()
                    remaining = self._backoff_until - now
                    if remaining > 0:
                        raise BackoffActive(remaining)
                    if spacing_target <= now:
                        break
                    wake = asyncio.Event()
                    self._backoff_waiters.append(wake)
                    try:
                        try:
                            await asyncio.wait_for(wake.wait(), timeout=spacing_target - now)
                        except TimeoutError:
                            pass
                    finally:
                        self._backoff_waiters.remove(wake)
            self._last_time = time.monotonic()


# Shared instances — one per domain family.
#
# Alibaba: www.alibaba.com (search + product pages, both SSR HTML)
# Base 4s ensures product-after-search waits. Search adds 2s extra (6s total).
alibaba_limiter = DomainRateLimiter(min_interval=4.0, jitter=(0.5, 1.5))

# AliExpress: www/acs.aliexpress.com (search + MTop API)
# Reviews at feedback.aliexpress.com are exempt (separate service, no bot detection).
# Base 3s ensures product-after-search waits. Search adds 2s extra (5s total).
aliexpress_limiter = DomainRateLimiter(min_interval=3.0, jitter=(0.5, 1.5))

# Soylent: soylent.com / soylent.ca (Shopify stores)
# Shopify rate-limits cart/add.js and products.json aggressively (429 after ~15 fast requests).
# 2s base is conservative enough for sequential product page fetches.
soylent_limiter = DomainRateLimiter(min_interval=2.0, jitter=(0.3, 1.0))

# GC Jobs: emploisfp-psjobs.cfp-psc.gc.ca (federal public service board)
# A JSF app that keeps the search in the session: one search is a results GET
# plus one GET per further page of twenty, each ~130KB and all sequential. A
# government site with no observed block; this is politeness, not evasion.
gcjobs_limiter = DomainRateLimiter(min_interval=2.0, jitter=(0.3, 1.0))

# Vacuum Wars: vacuumwars.com, compare.vacuumwars.com, robotvacs.com.
# The comparison tool has no JSON endpoint -- its bundle makes exactly one
# network call and it is the feedback form -- so the whole dataset only ever
# arrives inlined in a 2.6 MB HTML page. Every fetch therefore costs the site a
# full render, which is why this is throttled harder than a page of its size
# would otherwise suggest. robotvacs.com is the tool's vanity domain and is
# covered too, or the same render could be pulled through it unthrottled. No
# block has been observed; this is politeness, not evasion.
vacuumwars_limiter = DomainRateLimiter(min_interval=2.0, jitter=(0.3, 1.0))

# Reddit anonymous JSON. MCP tool calls share RedditRequestQueue; this limiter
# covers direct/library fetch_url calls where the server queue is not injected.
# Six seconds plus small jitter stays below the documented ~10 req/min budget.
reddit_limiter = DomainRateLimiter(min_interval=6.0, jitter=(0.1, 0.4))

# Mouser: api.mouser.com (official API)
# 30 req/min API limit → 2s base interval.
mouser_limiter = DomainRateLimiter(min_interval=2.0, jitter=(0.3, 1.0))

# DigiKey: api.digikey.com (official API)
# 120 req/min burst, 1000/day → 0.5s base interval.
digikey_limiter = DomainRateLimiter(min_interval=0.5, jitter=(0.1, 0.3))

# Kijiji: www.kijiji.ca/anvil/api (unauthenticated GraphQL)
# No known rate limit, but 1s base interval to be polite.
kijiji_limiter = DomainRateLimiter(min_interval=1.0, jitter=(0.2, 0.5))

# Craigslist: sapi.craigslist.org (unauthenticated JSON search API)
# SAPI is the same endpoint the CL frontend uses. Rate limit to be polite.
craigslist_limiter = DomainRateLimiter(min_interval=2.0, jitter=(0.3, 1.0))

# Costco: search.costco.com / search.costco.ca (API key-authed JSON search)
# Conservative rate limit — API key rotation on 401 means we want to be gentle.
costco_limiter = DomainRateLimiter(min_interval=2.0, jitter=(0.3, 1.0))

# The Home Depot. homedepot.com is read through its federation gateway (one
# GraphQL request per page); homedepot.ca through its server-rendered pages and
# the JSON services those pages call. Separate hosts, separate limiters. No
# block has been observed on either read; this is politeness, not evasion.
homedepot_com_limiter = DomainRateLimiter(min_interval=1.0, jitter=(0.2, 0.6))
homedepot_ca_limiter = DomainRateLimiter(min_interval=1.0, jitter=(0.2, 0.6))

# Sobeys and IGA Algolia apps (acsyshf8au-dsn / l0apusih50-dsn.algolia.net):
# barcode lookups and the banner sites' listing reads. One request per call, so
# 2s (the pace of the other site clients) lets a walk through `fetch` proceed
# within fetch's default timeout; live checks are paced by hand at 10s+.
sobeys_algolia_limiter = DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))
iga_algolia_limiter = DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))

# Sobeys-platform banner sites (product pages are one GET each): one limiter per
# host. Their Algolia calls use the limiters above.
sobeys_site_limiter = DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))
safeway_site_limiter = DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))
thrifty_site_limiter = DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))
freshco_site_limiter = DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))
foodland_site_limiter = DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))
iga_site_limiter = DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))

# PC Express product search and details use the same API host across banners.
pcexpress_limiter = DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))

# Mercatus banner sites read through `fetch` (food/sites/mercatus.py): a product
# page is one GET on the www host, a listing page one GET on the banner's
# storefrontgateway host. One limiter per host at 2s so a walk fits fetch's
# default timeout; live checks are paced by hand at 10s+.
saveonfoods_site_limiter = DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))
saveonfoods_gateway_limiter = DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))
urbanfare_site_limiter = DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))
urbanfare_gateway_limiter = DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))
pricesmartfoods_site_limiter = DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))
pricesmartfoods_gateway_limiter = DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))
qualityfoods_site_limiter = DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))
qualityfoods_gateway_limiter = DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))
shoprite_site_limiter = DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))
# One pacer per www host for the UPC reader (food/mercatus.py) and the site client, so neither can
# outrun the other's pacing or ignore its 429 hold.
saveonfoods_limiter = saveonfoods_site_limiter
urbanfare_limiter = urbanfare_site_limiter
pricesmartfoods_limiter = pricesmartfoods_site_limiter
qualityfoods_limiter = qualityfoods_site_limiter
shoprite_limiter = shoprite_site_limiter
shoprite_gateway_limiter = DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))

# BJ's Wholesale Club: www.bjs.com pages and api.bjs.com (behind Akamai, solver-cleared), and
# Constructor (ac.cnstrc.com), the search/browse service the site's own pages call.
bjs_site_limiter = DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))
bjs_constructor_limiter = DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))

# Kellogg's Canada smartLabel (cdn.yextapis.com), Kroger US family, and Ahold
# Delhaize US banners: one limiter per host.
yext_limiter = DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))  # wkkellogg.ca page reads walk several Yext calls
kroger_limiter = DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))  # page reads walk several pages: a fetch must fit its timeout
fredmeyer_limiter = DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))
harristeeter_limiter = DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))
ralphs_limiter = DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))
kingsoopers_limiter = DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))
# The Ahold banners are also read by `fetch` (product, search, category): 2s so a read
# fits the default timeout once the DataDome cookies are warm; live checks use 10s+.
stopandshop_limiter = DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))
giantfood_limiter = DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))
foodlion_limiter = DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))
hannaford_limiter = DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))
giantco_limiter = DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))

# Voila (voila.ca): product, category and search reads are JSON from the site's
# own /api/webproductpagews service, one GET each (3 MB for a 300-row page).
# 2s so a walk through `fetch` fits the default timeout; live checks use 10s+.
voila_limiter = DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))

# Facebook: www.facebook.com/api/graphql/ (unauthenticated GraphQL)
# IP reputation is a concern — conservative rate limiting.
facebook_limiter = DomainRateLimiter(min_interval=3.0, jitter=(0.5, 1.5))

# Google careers: www.google.com/about/careers/applications (BOQ batchexecute)
# An internal RPC on google.com proper, so this stays deliberately gentle even
# though it answers anonymously; a filtered search pages 20 at a time.
google_jobs_limiter = DomainRateLimiter(min_interval=2.0, jitter=(0.3, 0.8))

# Oracle Recruiting Cloud: {tenant}.fa.{region}.oraclecloud.com/hcmRestApi
# Fusion hosts are shared infrastructure serving many tenants, so this stays
# conservative even though the endpoints are public and unauthenticated.
oracle_recruiting_limiter = DomainRateLimiter(min_interval=1.5, jitter=(0.2, 0.6))

# Uber: www.uber.com/api/loadSearchJobsResults (anonymous board JSON)
# The whole global board is a few hundred reqs, so a full pull is 2-7 calls.
uber_jobs_limiter = DomainRateLimiter(min_interval=1.5, jitter=(0.2, 0.6))

# Meta: www.metacareers.com/graphql (anonymous persisted queries)
# Same IP-reputation caution as the facebook.com limiter, and doc_id discovery
# can walk several multi-hundred-KB bundles in a row.
# 3.5s, not 2s: one search costs three requests (root warm-up, board page for
# the lsd, then GraphQL), and doc_id rediscovery walks every JS bundle on top.
# The client also defer()s this limiter for 120s whenever Meta answers with a
# rate-limit error -- including the HTTP 200 kind, which is the one that used to
# trigger a bundle scan instead of a backoff.
meta_careers_limiter = DomainRateLimiter(min_interval=3.5, jitter=(0.4, 1.2))

# Apple: jobs.apple.com/{locale}/search (server-rendered HTML, ~190KB a page)
# Each call is a full page render rather than a JSON row set, so pages are
# spaced further apart than the JSON boards.
apple_jobs_limiter = DomainRateLimiter(min_interval=2.0, jitter=(0.3, 0.8))

# amazon.jobs: www.amazon.jobs/en/search.json (anonymous board JSON)
# Amazon's own site polls this route freely, but a filtered search pages 100 at
# a time; 1.5s keeps a multi-page walk unremarkable.
amazon_jobs_limiter = DomainRateLimiter(min_interval=1.5, jitter=(0.2, 0.6))

# Eightfold: {tenant}/api/pcsx/* (anonymous career-site JSON)
# One limiter covers every tenant. The endpoints are the ones the tenant's own
# SPA calls and answered every probe without a 429, but a job search pages in
# tens of results, so 1s keeps a multi-page walk from looking like a scrape.
eightfold_limiter = DomainRateLimiter(min_interval=1.0, jitter=(0.2, 0.5))

# gojobs: www.gojobs.gov.on.ca/Search.aspx (ASP.NET WebForms postbacks)
# Every page is a full-page POST returning ~670KB, and paging is sequential
# because each request is signed by the previous response's __VIEWSTATE — so a
# walk cannot be parallelised and spacing is the only lever. The board also
# sits behind Radware Bot Manager, which is exactly the sort of thing a tight
# postback loop provokes; 2s keeps a thirteen-page walk unremarkable.
gojobs_limiter = DomainRateLimiter(min_interval=2.0, jitter=(0.3, 0.8))

# Job Bank: www.jobbank.gc.ca/jobsearch/* (federal board, server-rendered)
# A filtered search page is ~280KB and routinely takes 30-60s to come back, so
# the board is already pacing itself; 1.5s keeps a multi-page walk polite
# without adding much to an already slow call.
jobbank_limiter = DomainRateLimiter(min_interval=1.5, jitter=(0.2, 0.6))

# Indeed: ca.indeed.com/jobs and /viewjob (Cloudflare-fronted, server-rendered)
# Answered every probe unchallenged, which is exactly what gojobs did before
# Radware fired. A search page is ~1.4MB and a posting ~500KB, so this is the
# heaviest board indexed here; 4s keeps a sweep unremarkable and leaves headroom
# if Indeed starts scoring request rate.
indeed_limiter = DomainRateLimiter(min_interval=4.0, jitter=(0.5, 1.5))

# LinkedIn: www.linkedin.com/jobs-guest/* (logged-out public job endpoints)
# 3.2s was the measured safe operating point — 46 probes at that spacing drew
# no 403, 429, Retry-After, or challenge. The blocking threshold was
# deliberately never probed, so treat this as a floor, not a target.
linkedin_limiter = DomainRateLimiter(min_interval=3.2, jitter=(0.1, 0.4))

# SPA API discovery probes (src/fetchaller/discovery/).
#
# Unlike every other limiter here, this one is not per-domain — discovery
# targets whatever host it was pointed at. It exists because a discovery pass is
# a *burst*: delta debugging fires up to ~50 replays of the same request at one
# host, back to back, which is exactly the shape a rate limiter is meant to
# prevent. Measured the hard way — an unlimited pass against metacareers.com
# drew a 429 that persisted for the rest of the session, and every subsequent
# capture then read as "this board has no API".
#
# 1.5s is deliberately slower than the per-board clients: those make one request
# per user action, this makes fifty per invocation, and discovery is a rare
# failure-path operation where latency costs nothing.
discovery_limiter = DomainRateLimiter(min_interval=1.5, jitter=(0.3, 0.9))

# Web search: match Reddit's default 10 requests/minute budget with smooth
# six-second spacing plus jitter. Each provider client also holds its HTTP
# exchange lock, so delayed requests cannot bunch up on the wire.
ddg_search_limiter = DomainRateLimiter(min_interval=6.0, jitter=(0.3, 1.0))
brave_search_limiter = DomainRateLimiter(min_interval=6.0, jitter=(0.3, 1.0))
