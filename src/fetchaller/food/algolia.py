"""Sobeys and IGA product search: each site's own Algolia app, asked for one barcode.

Each site ships a public, search-only Algolia key to every browser; the keys
below were read from each site's own search request and may rotate. A key is
restricted by Referer: it answers only its own site's Origin and Referer, and
any other gets 403 "Method not allowed with this referer". No other credential
exists for either site.

A barcode matches the ``upc`` field only as the 12-digit zero-padded UPC-A
(11 digits find nothing), and ``upc`` can list several codes. With no filter
the index holds one record per store, so one hit is asked for: price and stock
differ by store, the label does not. A miss is HTTP 200 with no hits.
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass, field

import wafer

from ..ratelimit import BackoffActive, DomainRateLimiter, iga_algolia_limiter, sobeys_algolia_limiter
from ._base import SourceError, close_at_shutdown, log, request_timeout, timed_out, wait_for_slot
from .label import allergen_statement, clean_ingredients, number, serving_grams
from .models import FoodRecord, Nutrient, fmt_number, label_is_complete
from .upc import Barcode

INDEX = "dxp_product_en"
REQUEST_TIMEOUT = 20
_AGENT = "Algolia%20for%20JavaScript%20(4.24.0)%3B%20Search%20(4.24.0)%3B%20instantsearch.js"


@dataclass(frozen=True)
class AlgoliaSource:
    key: str
    label: str
    covers: str
    site: str
    app_id: str
    api_key: str  # public search-only key the site sends to every browser
    limiter: DomainRateLimiter = field(compare=False, repr=False)

    @property
    def url(self) -> str:
        return (
            f"https://{self.app_id.lower()}-dsn.algolia.net/1/indexes/*/queries"
            f"?x-algolia-agent={_AGENT}&x-algolia-api-key={self.api_key}"
            f"&x-algolia-application-id={self.app_id}"
        )

    @property
    def headers(self) -> dict[str, str]:
        return {"Content-Type": "text/plain", "Origin": self.site, "Referer": f"{self.site}/"}


SOBEYS = AlgoliaSource(
    "sobeys", "Sobeys", "Sobeys, Safeway and Thrifty Foods", "https://www.sobeys.com",
    "ACSYSHF8AU", "fe555974f588b3e76ad0f1c548113b22", sobeys_algolia_limiter,
)
IGA = AlgoliaSource(
    "iga", "IGA", "IGA", "https://www.iga.ca",
    "L0APUSIH50", "be95713e7e44e9480d24aaf8a1c4fc20", iga_algolia_limiter,
)


# After a 429 a source is not asked again until its Retry-After (60s by
# default, at most an hour) has passed; reads in that window fail at once.
_held_until: dict[str, float] = {}


def _hold(source: AlgoliaSource, retry_after: float | None) -> float:
    wait = min(retry_after, 3600.0) if retry_after is not None and retry_after > 0 else 60.0
    now = time.monotonic()
    deadline = max(_held_until.get(source.key, 0.0), now + wait)
    _held_until[source.key] = deadline
    source.limiter.defer(wait)
    return deadline - now


def _check_hold(source: AlgoliaSource) -> None:
    held = _held_until.get(source.key, 0.0) - time.monotonic()
    if held > 0:
        raise SourceError(f"{source.label} search answered HTTP 429 recently; not asking again for {held:.0f}s")


_session: wafer.AsyncSession | None = None
_session_lock = asyncio.Lock()


async def _get_session() -> wafer.AsyncSession:
    global _session
    if _session is None:
        async with _session_lock:
            if _session is None:
                # max_rotations=0: a 403 is the key's referer rule and a 429 is
                # Algolia's rate limit. Both are answers to report, not
                # challenges to rotate past, so wafer returns them to us.
                _session = wafer.AsyncSession(
                    max_retries=0,  # Each POST must pass through the source limiter.
                    max_rotations=0,
                    timeout=REQUEST_TIMEOUT,
                    max_response_size=2 * 1024 * 1024,
                    follow_redirects=False,
                )
    return _session


@close_at_shutdown
async def close_session() -> None:
    """Drop the search session (a wafer session has no close())."""
    global _session
    _session = None


def request_body(code: str) -> str:
    return json.dumps(
        {"requests": [{"indexName": INDEX, "query": code, "hitsPerPage": 1}]},
        separators=(",", ":"),
    )


def _algolia_message(text: str) -> str:
    try:
        message = json.loads(text).get("message")
    except (ValueError, AttributeError):
        return ""
    if not isinstance(message, str) or not message.strip():
        return ""
    return f' ("{" ".join(message.split())[:200]}")'


def read_result(source: AlgoliaSource, resp) -> dict:
    """The first result of a search answer (hits, nbHits, page, ...), or SourceError
    naming what came back instead."""
    if getattr(resp, "challenge_type", None):
        raise SourceError(f"{source.label} search was answered with a {resp.challenge_type} challenge")
    status = resp.status_code
    message = _algolia_message(resp.text or "")
    if status == 403:
        raise SourceError(
            f"{source.label} search refused the request (HTTP 403{message}). Its public search key "
            f"only answers requests from {source.site}, so a 403 means the key has rotated or its "
            "referer rule changed; the key in fetchaller's food/algolia.py needs re-reading from "
            "the site's own search request"
        )
    if status == 429:
        wait = _hold(source, resp.retry_after)
        raise SourceError(
            f"{source.label} search is rate limited (HTTP 429{message}); not asking again for {wait:.0f}s"
        )
    if status != 200:
        raise SourceError(f"{source.label} search answered HTTP {status}{message}")
    try:
        data = json.loads(resp.text or "")
    except ValueError:
        raise SourceError(f"{source.label} search answered HTTP 200 with a body that is not JSON") from None
    results = data.get("results") if isinstance(data, dict) else None
    first = results[0] if isinstance(results, list) and results else None
    hits = first.get("hits") if isinstance(first, dict) else None
    if not isinstance(hits, list) or not all(isinstance(hit, dict) for hit in hits):
        raise SourceError(f"{source.label} search answered HTTP 200 without a list of hits")
    return first


def read_hits(source: AlgoliaSource, resp) -> list[dict]:
    """The hits of a search answer, or SourceError naming what came back instead."""
    return read_result(source, resp)["hits"]


def hit_upcs(hit: dict) -> list[str]:
    value = hit.get("upc")
    if not isinstance(value, str):
        return []
    return [code.strip() for code in value.split(",") if code.strip().isdecimal()]


async def _post(source: AlgoliaSource, body: str, deadline: float | None):
    """One paced POST to the source; SourceError for a hold, a timeout or a wafer error."""
    where = f"{source.label} search"
    _check_hold(source)
    request_timeout(REQUEST_TIMEOUT, deadline, where)
    try:
        await wait_for_slot(source.limiter, deadline, where)
    except BackoffActive as exc:
        raise SourceError(f"{where} is on hold after HTTP 429. Retry in {exc.remaining:.0f}s") from None
    timeout = request_timeout(REQUEST_TIMEOUT, deadline, where)
    session = await _get_session()
    try:
        return await session.post(source.url, body=body, headers=source.headers, timeout=timeout)
    except wafer.WaferTimeout as exc:
        raise timed_out(where, exc, timeout, REQUEST_TIMEOUT) from None
    except wafer.RateLimited as exc:
        wait = _hold(source, exc.retry_after)
        raise SourceError(f"{source.label} search is rate limited (HTTP 429); not asking again for {wait:.0f}s") from None
    except wafer.ChallengeDetected as exc:
        raise SourceError(f"{source.label} search was answered with a {exc.challenge_type} challenge") from None
    except wafer.WaferError as exc:
        reason = getattr(exc, "reason", "")
        raise SourceError(f"{source.label} search failed: {type(exc).__name__}{f' ({reason})' if reason else ''}") from None


async def search_page(source: AlgoliaSource, request: dict, *, deadline: float | None = None) -> dict:
    """One Algolia query (``request`` is a single entry of the ``requests`` list) and its
    result object; SourceError when the source did not answer it."""
    body = json.dumps({"requests": [request]}, separators=(",", ":"))
    return read_result(source, await _post(source, body, deadline))


async def find_hit(source: AlgoliaSource, barcode: Barcode, *, deadline: float | None = None) -> dict | None:
    """The source's record for ``barcode``, None on a clean miss, SourceError otherwise."""
    resp = await _post(source, request_body(barcode.code), deadline)
    hits = read_hits(source, resp)
    for hit in hits:
        if any(code.zfill(14) == barcode.gtin14 for code in hit_upcs(hit)):
            return hit
    if hits:
        # The query also matches text and tolerates typos, so a hit can be
        # another product; only an exact UPC is an answer.
        log(f"{source.label}: first hit for {barcode.code} has upc {hits[0].get('upc')!r}; treated as a miss")
    return None


# (row, amount field, %DV field, unit, shown even when the source gives no value)
_LABEL = (
    ("Fat", "fatRoundedOffValue", "fatValuePercentage", "g", True),
    ("Saturated fat", "saturatedFatRoundedOffValue", "saturatedFatValuePercentage", "g", True),
    ("Trans fat", "transFatRoundedOffValue", None, "g", True),
    ("Saturated + trans fat", "saturatedAndTransFatRoundedOffValue", "saturatedAndTransFatValuePercentage", "g", True),
    ("Polyunsaturated fat", "polyunsaturatedPublishNutritional", None, "g", False),
    ("Omega-6", "omega6PublishNutritional", None, "g", False),
    ("Omega-3", "omega3PublishNutritional", None, "g", False),
    ("Cholesterol", "cholesterolRoundedOffValue", "cholesterolValuePercentage", "mg", True),
    ("Sodium", "sodiumRoundedOffValue", "sodiumValuePercentage", "mg", True),
    ("Carbohydrate", "carbohydratesRoundedOffValue", "carbohydratesValuePercentage", "g", True),
    ("Fibre", "fibreRoundedOffValue", "fibreValuePercentage", "g", True),
    ("Sugars", "sugarRoundedOffValue", "sugarValuePercentage", "g", True),
    ("Sugar alcohols", "sugarAlcoholRoundedOffValue", None, "g", False),
    ("Protein", "proteinRoundedOffValue", "proteinValuePercentage", "g", True),
    ("Potassium", "potassiumRoundedOffValue", "potassiumValuePercentage", "mg", True),
    ("Calcium", "calciumRoundedOffValue", "calciumValuePercentage", "mg", True),
    ("Iron", "ironRoundedOffValue", "ironValuePercentage", "mg", True),
)
# Vitamin A and C read 0 on items with no label at all, so a 0 is a default,
# not a measurement: only a positive %DV is reported.
_VITAMINS = (("Vitamin A", "vitaminAValuePercentage"), ("Vitamin C", "vitaminCValuePercentage"))
# Sugar alcohols, omega-6 and omega-3 read 0 on nearly every item, unlabelled ones
# too (polyunsaturated is null there), and the same article's table on Voila leaves
# them blank: a 0 is a default; only a positive value is reported.
_ZERO_IS_DEFAULT = frozenset({"Sugar alcohols", "Omega-6", "Omega-3"})
_UNITS = {"G": "g", "KG": "kg", "ML": "mL", "L": "L", "EA": "each"}


def _text(value) -> str | None:
    return " ".join(value.split()) or None if isinstance(value, str) else None


def record_from_hit(
    hit: dict, source: AlgoliaSource, barcode: Barcode, *, price_note: bool = True
) -> FoodRecord:
    info = hit.get("nutritionalInformation")
    info = info if isinstance(info, dict) else {}
    serving = _text(info.get("servingSize"))
    calories = number(info.get("caloriesRoundedOffValue"))
    nutrients = []
    for name, amount_field, dv_field, unit, always in _LABEL:
        amount = number(info.get(amount_field))
        percent = number(info.get(dv_field)) if dv_field else None
        if name in _ZERO_IS_DEFAULT and not (amount or percent):
            continue
        if always or amount is not None or percent is not None:
            nutrients.append(Nutrient(name, amount, unit, percent))
    for name, dv_field in _VITAMINS:
        percent = number(info.get(dv_field))
        if percent is not None and percent > 0:
            nutrients.append(Nutrient(name, None, "", percent))
    complete = label_is_complete(serving, calories, nutrients)

    ingredients = clean_ingredients(info.get("ingredients"))
    upcs = hit_upcs(hit)
    amount, unit = number(hit.get("itemAmountValue")), _text(hit.get("itemAmountUnit"))
    size = f"{fmt_number(amount)} {_UNITS.get(unit.upper(), unit.lower())}" if amount and unit else None
    ids = {k: str(hit[k]) for k in ("articleNumber", "storeId", "objectID") if hit.get(k) not in (None, "")}

    notes = list(barcode.notes)
    if price_note:
        notes.append("Price and stock are per store and are left out; the label is the same at every store.")
    if len(upcs) > 1:
        notes.append(f"{source.label} files this item under several UPCs: {', '.join(upcs)}.")
    pack = number(hit.get("numberOfItemsInPack"))
    if pack and pack > 1:
        notes.append(f"{source.label} lists {fmt_number(pack)} items in the pack; check whether the size is per item.")

    return FoodRecord(
        upc=barcode.code,
        gtin14=barcode.gtin14,
        name=_text(hit.get("name")) or f"UPC {barcode.code}",
        brand=_text(hit.get("brand")),
        size=size,
        serving_size=serving,
        serving_grams=serving_grams(serving),
        calories=calories,
        nutrients=nutrients,
        ingredients=ingredients,
        allergens_text=allergen_statement(ingredients, _text(info.get("sobeysMayContain"))),
        source=source.key,
        source_ids=ids,
        fetched_via=f"{source.label} product search (Algolia app {source.app_id}, index {INDEX})",
        label_complete=complete,
        notes=notes,
    )
