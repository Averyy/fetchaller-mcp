"""eBay Browse API client, used when the user has set their own developer key.

``api_request`` maps an eBay URL to what the API is asked, or to None when the API cannot express it, so that the
page is read. ``read`` answers in the DigiKey client's shape: ``{"content"}``, or ``{"error"}`` with
``"unavailable": True``, on which ``fetch`` reads the page.

eBay allows 5,000 calls a day and answers many at once, so calls are not spaced: when they were, the last of ten
listings opened together ran out of time and were read from the page.
"""

from __future__ import annotations

import asyncio
import html
import re
import sys
import time
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from urllib.parse import parse_qs, parse_qsl, quote, urlparse

import httpx

from ..content.ebay import is_ebay, is_ebay_search_url, quoted_description, result_block
from ..content.html import HtmlProcessingError, html_to_markdown
from ..shopping_locale import delivery_address
from ..urlparams import with_param

_TOKEN_URL = "https://api.ebay.com/identity/v1/oauth2/token"
_SCOPE = "https://api.ebay.com/oauth/api_scope"
_BROWSE = "https://api.ebay.com/buy/browse/v1"
_DESCRIPTION_PAGE = "https://itm.ebaydesc.com/itmdesc/"
_API_SECONDS = 6.0
_DESCRIPTION_SECONDS = 15.0
_TOKEN_REFRESH_MARGIN = 60

_MARKETPLACES = {
    "ebay.com": ("EBAY_US", "USD"), "ebay.ca": ("EBAY_CA", "CAD"), "ebay.co.uk": ("EBAY_GB", "GBP"),
    "ebay.de": ("EBAY_DE", "EUR"), "ebay.fr": ("EBAY_FR", "EUR"), "ebay.it": ("EBAY_IT", "EUR"),
    "ebay.es": ("EBAY_ES", "EUR"), "ebay.com.au": ("EBAY_AU", "AUD"), "ebay.at": ("EBAY_AT", "EUR"),
    "ebay.ch": ("EBAY_CH", "CHF"), "ebay.ie": ("EBAY_IE", "EUR"), "ebay.nl": ("EBAY_NL", "EUR"),
    "ebay.be": ("EBAY_BE", "EUR"), "ebay.pl": ("EBAY_PL", "PLN"), "ebay.com.sg": ("EBAY_SG", "SGD"),
}
_AUTO_CORRECT = frozenset(
    f"EBAY_{country}" for country in ("US", "AT", "AU", "CA", "CH", "DE", "ES", "FR", "GB", "IE", "IT")
)

_LISTING_PATH_RE = re.compile(r"/itm/(?:[^/]+/)?(\d+)/?")
_SEARCH_PATH_RE = re.compile(r"/sch/(?:(?:[^/]+/)?(\d+)/)?i\.html")
_DECIMAL_RE = re.compile(r"\d+(?:\.\d+)?", re.ASCII)
_DIGITS_RE = re.compile(r"\d{1,12}", re.ASCII)
_SELLER_RE = re.compile(r"[^\s|{},:;]+")
_ERROR_CODE_RE = re.compile(r"\d{1,6}|[a-z_]{1,40}", re.ASCII)
_MARKUP_RE = re.compile(r"[<&]")

_IGNORED_PARAMS = frozenset(
    {"_from", "_trksid", "_trkparms", "_odkw", "_osacat", "_oac", "_dmd", "rt"}
    | {"mkcid", "mkevt", "mkrid", "campid", "toolid", "customid", "siteid"}
    | {"ssspo", "sssrc", "ssuid", "stype", "widget_ver", "media"}
)
_BUYING_OPTIONS = {"LH_BIN": "FIXED_PRICE", "LH_Auction": "AUCTION", "LH_BO": "BEST_OFFER"}
_ALL_BUYING_OPTIONS = (*_BUYING_OPTIONS.values(), "CLASSIFIED_AD")
_FORMATS = frozenset({*_BUYING_OPTIONS, "LH_All"})
_FLAG_FILTERS = {
    "LH_FS": "maxDeliveryCost:0", "LH_RPA": "returnsAccepted:true", "LH_TitleDesc": "searchInDescription:true",
}
_FLAGS = _FORMATS | _FLAG_FILTERS.keys()
_SEARCH_PARAMS = _FLAGS | {
    "_nkw", "_sacat", "_udlo", "_udhi", "LH_ItemCondition", "LH_PrefLoc", "_ssn", "_sop", "_ipg", "_pgn", "_blrs",
}
_SAME_COUNTRY, _WORLDWIDE = "1", "2"
_CONDITION_GROUPS = {"3": "conditions:{NEW}", "4": "conditions:{USED}"}
_SORTS = {"12": "", "1": "endingSoonest", "10": "newlyListed", "15": "price", "16": "-price"}
_MAX_QUERY_CHARS = 100
_DEFAULT_PAGE_SIZE = 60
_LARGEST_PAGE_SIZE = 240
_MAX_CALL_SIZE = 200
_MAX_RESULTS = 10_000

_BUYING_LABELS = {
    "FIXED_PRICE": "Buy It Now", "AUCTION": "Auction", "BEST_OFFER": "Best Offer", "CLASSIFIED_AD": "Classified ad",
}
_SHIPPING_NOT_CALCULATED = 11510
_LOCAL_PICKUP = "SELLER_ARRANGED_LOCAL_PICKUP"
_MAX_PLACES_NAMED = 5
_WORLDWIDE_ID = "WORLDWIDE"
_REFUSAL_SECONDS = 600


def _log(msg: str) -> None:
    print(f"[{datetime.now(UTC).isoformat()}] ebay api: {msg}", file=sys.stderr)


@dataclass(frozen=True)
class Request:
    """What the API is asked for one eBay URL: a listing (``item_id``), or a search (``params``) in ``calls`` calls of
    ``limit`` results each. Delivery is to ``postal_code`` in ``country``, or to no known address."""

    host: str
    marketplace: str
    item_id: str = ""
    variation_id: str = ""
    params: tuple[tuple[str, str], ...] = ()
    calls: int = 1
    heading: str = ""
    keyword: str = ""
    page: int = 1
    country: str = ""
    postal_code: str = ""

    @property
    def buyer_country(self) -> str:
        return self.country or self.marketplace.removeprefix("EBAY_")


def api_request(url: str) -> Request | None:
    """What to ask the API for ``url``, or None when the API cannot express it and the page is to be read."""
    if not is_ebay(url):
        return None
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower().removeprefix("www.").removeprefix("m.")
    if host not in _MARKETPLACES:
        return None
    if listing := _LISTING_PATH_RE.fullmatch(parsed.path):
        variations = parse_qs(parsed.query).get("var", [])
        if len(variations) > 1 or (variations and not _DIGITS_RE.fullmatch(variations[0])):
            return None
        variation = variations[0] if variations and variations[0].strip("0") else ""
        return Request(host, _MARKETPLACES[host][0], item_id=listing.group(1), variation_id=variation)
    if is_ebay_search_url(url):
        return _search_request(host, parsed.path, parsed.query)
    return None


def _search_request(host: str, path: str, query: str) -> Request | None:
    """The search ``path`` and ``query`` name; None if any part of them cannot be asked of the API."""
    path_match = _SEARCH_PATH_RE.fullmatch(path)
    if not path_match:
        return None
    values: dict[str, str] = {}
    for name, value in parse_qsl(query, keep_blank_values=True):
        if not value.strip():
            continue
        if name in values or name not in _SEARCH_PARAMS | _IGNORED_PARAMS:
            return None
        values[name] = value.strip()
    if any(values.get(flag, "0") not in ("0", "1") for flag in _FLAGS):
        return None
    on = {flag for flag in _FLAGS if values.get(flag) == "1"}
    marketplace, currency = _MARKETPLACES[host]

    keyword = values.get("_nkw", "")
    if len(keyword) > _MAX_QUERY_CHARS or "*" in keyword or "\ufffd" in keyword:
        return None
    if any(word.startswith("+") for word in keyword.split()):
        return None
    in_path = path_match.group(1) or ""
    categories = {c for c in (in_path if in_path.strip("0") else "", values.get("_sacat")) if c}
    if len(categories) > 1 or not all(_DIGITS_RE.fullmatch(c) for c in categories):
        return None
    category = next((c for c in categories if c.strip("0")), "")
    seller = values.get("_ssn", "")
    if seller and not _SELLER_RE.fullmatch(seller):
        return None
    if not (keyword or category):
        return None
    as_typed = values.get("_blrs")
    if as_typed not in (None, "spell_auto_correct"):
        return None

    filters: list[str] = []
    low, high = values.get("_udlo", ""), values.get("_udhi", "")
    if any(bound and not _DECIMAL_RE.fullmatch(bound) for bound in (low, high)):
        return None
    if low or high:
        price = f"{low}..{high}" if low and high else low or f"..{high}"
        filters += [f"price:[{price}]", f"priceCurrency:{currency}"]
    if len(on & _FORMATS) > 1:
        return None
    options = [option for flag, option in _BUYING_OPTIONS.items() if flag in on] or _ALL_BUYING_OPTIONS
    filters.append("buyingOptions:{" + "|".join(options) + "}")
    conditions = values.get("LH_ItemCondition", "")
    if conditions in _CONDITION_GROUPS:
        filters.append(_CONDITION_GROUPS[conditions])
    elif conditions:
        ids = conditions.split("|")
        if not all(_DIGITS_RE.fullmatch(i) and int(i) >= 1000 for i in ids):
            return None
        filters.append("conditionIds:{" + "|".join(ids) + "}")
    filters += [asked for flag, asked in _FLAG_FILTERS.items() if flag in on]
    located = values.get("LH_PrefLoc", _WORLDWIDE)
    if located == _SAME_COUNTRY:
        filters.append(f"itemLocationCountry:{marketplace.removeprefix('EBAY_')}")
    elif located != _WORLDWIDE:
        return None
    if seller:
        filters.append("sellers:{" + seller + "}")

    sort = values.get("_sop", "12")
    size, page = values.get("_ipg", str(_DEFAULT_PAGE_SIZE)), values.get("_pgn", "1")
    if sort not in _SORTS or not (_DIGITS_RE.fullmatch(size) and _DIGITS_RE.fullmatch(page)):
        return None
    limit, number, calls = int(size), int(page), 1
    if limit == _LARGEST_PAGE_SIZE:
        limit, calls = _LARGEST_PAGE_SIZE // 2, 2
    if not 1 <= limit <= _MAX_CALL_SIZE or number < 1 or number * limit * calls > _MAX_RESULTS:
        return None

    params = [
        ("q", keyword),
        ("category_ids", category),
        ("filter", ",".join(filters)),
        ("sort", _SORTS[sort]),
        ("limit", str(limit)),
        ("offset", str((number - 1) * limit * calls)),
    ]
    if marketplace in _AUTO_CORRECT and not as_typed:
        params.append(("auto_correct", "KEYWORD"))
    if not category and number == 1 and values.get("_oac") != "1":
        params.append(("fieldgroups", "MATCHING_ITEMS,ASPECT_REFINEMENTS"))
    return Request(
        host,
        marketplace,
        params=tuple((name, value) for name, value in params if value),
        calls=calls,
        heading=keyword or f"Category {category}",
        keyword=keyword,
        page=number,
    )


class _Refused(Exception):  # noqa: N818
    """eBay did not accept the key, or not for this API."""


class _Unavailable(Exception):  # noqa: N818
    """The API gave no result for this read; the page may."""


def _status(resp: httpx.Response) -> str:
    """The HTTP status with eBay's error code. eBay's message is left out: it could repeat what it was sent."""
    try:
        answer = resp.json()
        code = str(answer["error"] if "error" in answer else answer["errors"][0]["errorId"])
    except (ValueError, KeyError, IndexError, TypeError):
        code = ""
    return f"HTTP {resp.status_code}, {code}" if _ERROR_CODE_RE.fullmatch(code) else f"HTTP {resp.status_code}"


class TokenManager:
    """The application token for one pair of credentials. eBay's refusal of them is kept for ten minutes, so that reads
    do not ask again one after the other."""

    def __init__(self, client_id: str, client_secret: str):
        self._client_id = client_id
        self._client_secret = client_secret
        self._lock = asyncio.Lock()
        self._token = ""
        self._token_expires = 0.0
        self._refusal = ""
        self._refused_until = 0.0

    async def ensure_token(self, client: httpx.AsyncClient, refused: str = "") -> str:
        """A valid token, asking for a new one if there is none, it expired, or it is the one eBay ``refused``."""
        async with self._lock:
            if self._token and self._token != refused and time.time() < self._token_expires:
                return self._token
            if time.time() < self._refused_until:
                raise _Refused(self._refusal)
            resp = await client.post(
                _TOKEN_URL,
                auth=(self._client_id, self._client_secret),
                data={"grant_type": "client_credentials", "scope": _SCOPE},
            )
            if resp.status_code in (400, 401, 403):
                self._refusal = (
                    f"eBay API refused the key ({_status(resp)}). Check EBAY_CLIENT_ID and EBAY_CLIENT_SECRET."
                )
                self._refused_until = time.time() + _REFUSAL_SECONDS
                raise _Refused(self._refusal)
            if resp.status_code != 200:
                raise _Unavailable(_status(resp))
            data = resp.json()
            self._token = data["access_token"]
            self._token_expires = time.time() + float(data["expires_in"]) - _TOKEN_REFRESH_MARGIN
            return self._token


_token_managers: dict[tuple[str, str], TokenManager] = {}


def _get_token_manager(client_id: str, client_secret: str) -> TokenManager:
    key = (client_id, client_secret)
    if key not in _token_managers:
        _token_managers[key] = TokenManager(client_id, client_secret)
    return _token_managers[key]


async def _call(
    client: httpx.AsyncClient, tokens: TokenManager, request: Request, path: str, params: dict[str, str]
) -> httpx.Response:
    """One Browse API GET, repeated once with a new token when eBay refuses the one it was sent."""
    headers = {"X-EBAY-C-MARKETPLACE-ID": request.marketplace}
    if request.postal_code:
        place = quote(f"country={request.country},zip={request.postal_code}", safe="")
        headers["X-EBAY-C-ENDUSERCTX"] = f"contextualLocation={place}"
    token = await tokens.ensure_token(client)
    for retried in (False, True):
        resp = await client.get(
            f"{_BROWSE}{path}", params=params, headers={**headers, "Authorization": f"Bearer {token}"}
        )
        if resp.status_code == 403 or (resp.status_code == 401 and retried):
            raise _Refused(
                f"eBay accepted the key but refused it the Browse API ({_status(resp)}). "
                "It may need eBay's approval for the Buy APIs."
            )
        if resp.status_code != 401:
            break
        token = await tokens.ensure_token(client, refused=token)
    return resp


def _has_error(resp: httpx.Response, error_id: int) -> bool:
    try:
        return any(error.get("errorId") == error_id for error in resp.json().get("errors") or [])
    except (ValueError, AttributeError, TypeError):
        return False


def _answer(resp: httpx.Response) -> dict:
    if resp.status_code != 200:
        raise _Unavailable(_status(resp))
    data = resp.json()
    if not isinstance(data, dict):
        raise _Unavailable("unreadable answer")
    return data


async def read(url: str, client_id: str, client_secret: str, timeout: float) -> dict:
    """An eBay listing or search from the Browse API, asked for no longer than a third of ``timeout`` seconds, so that
    the page can still be read.

    Returns ``{"content": markdown}``, with ``"partial": True`` when the seller's description could not be given, or
    ``{"error": message, "unavailable": True}``, with ``"key_refused": True`` when eBay did not accept the key.
    Nothing returned or logged holds the id, the secret or the token.
    """
    request = api_request(url)
    if request is None:
        return {"error": "The eBay API cannot express this URL.", "unavailable": True}
    country, postal_code = delivery_address()
    request = replace(request, country=country, postal_code=postal_code)
    finish_by = time.monotonic() + timeout
    tokens = _get_token_manager(client_id, client_secret)
    description = ""
    try:
        async with (
            asyncio.timeout(min(_API_SECONDS, timeout / 3)),
            httpx.AsyncClient(timeout=_API_SECONDS) as client,
        ):
            if request.item_id:
                content, description = await _read_listing(client, tokens, request)
            else:
                content = await _read_search(client, tokens, request, url)
        return await _with_description(content, description, finish_by - time.monotonic())
    except _Refused as exc:
        _log(str(exc))
        return {"error": str(exc), "unavailable": True, "key_refused": True}
    except _Unavailable as exc:
        reason = str(exc)
    except (TimeoutError, httpx.TimeoutException):
        reason = "request timed out"
    except Exception as exc:
        reason = f"request failed, {type(exc).__name__}"
    _log(f"no result ({reason})")
    return {"error": f"eBay API gave no result ({reason}).", "unavailable": True}


async def _read_search(client: httpx.AsyncClient, tokens: TokenManager, request: Request, url: str) -> str:
    params, items = dict(request.params), []
    for call in range(request.calls):
        offset = str(int(params["offset"]) + call * int(params["limit"]))
        data = _answer(await _call(client, tokens, request, "/item_summary/search", {**params, "offset": offset}))
        if data.get("warnings"):
            raise _Unavailable("it ignored part of the search")
        listed = {item.get("itemId") for item in items}
        items += [item for item in data.get("itemSummaries") or [] if item.get("itemId") not in listed]
        if not data.get("next"):
            break
    if not items:
        raise _Unavailable("no listings found")
    return _format_search({**data, "itemSummaries": items}, request, url)


async def _read_listing(client: httpx.AsyncClient, tokens: TokenManager, request: Request) -> tuple[str, str]:
    """``(the listing, the seller's description as HTML)``."""
    params = {"legacy_item_id": request.item_id}
    if request.variation_id:
        params["legacy_variation_id"] = request.variation_id
    resp = await _call(client, tokens, request, "/item/get_item_by_legacy_id", params)
    if not request.variation_id and resp.status_code != 200 and _has_error(resp, 11006):
        resp = await _call(
            client, tokens, request, "/item/get_items_by_item_group", {"item_group_id": request.item_id}
        )
        group = _answer(resp)
        items = group.get("items")
        if not items or not items[0].get("title"):
            raise _Unavailable("unreadable answer")
        items = [{"warnings": group.get("warnings"), **item} for item in items]
        common = [entry.get("description") for entry in group.get("commonDescriptions") or []]
        descriptions = list(dict.fromkeys(filter(None, common))) or [items[0].get("description") or ""]
        return _format_group(items, request), "<hr>".join(descriptions)
    if resp.status_code == 404:
        raise _Unavailable("no such listing")
    item = _answer(resp)
    if not item.get("title"):
        raise _Unavailable("unreadable answer")
    return _format_listing(item, request), item.get("description") or ""


async def _with_description(listing: str, description: str, left: float) -> dict:
    """``read``'s answer: ``listing`` with the seller's description, which is untrusted HTML, converted in the
    isolated process as the page eBay keeps it on is. A slow one never costs the listing. One in five has no markup and
    is quoted as it is, because starting that process takes longer than eBay's answer."""
    if not description:
        return {"content": listing}
    answer = {}
    try:
        markdown = description
        if _MARKUP_RE.search(description):
            async with asyncio.timeout(min(left - 1.0, _DESCRIPTION_SECONDS)):
                markdown, _ = await html_to_markdown(description, url=_DESCRIPTION_PAGE)
        text = quoted_description(markdown)
    except (HtmlProcessingError, TimeoutError):
        text = "The seller's description could not be converted."
        answer["partial"] = True
    answer["content"] = f"{listing}\n\n## Item description from the seller\n\n{text}" if text else listing
    return answer


def _line(value: object) -> str:
    return " ".join(str(value).split()) if value not in (None, "") else ""


def _money(amount: dict | None) -> str:
    """``USD 85.00``, naming the listing's own amount when eBay converted it."""
    if not amount or not amount.get("value"):
        return ""
    text = f"{amount.get('currency', '')} {amount['value']}".strip()
    if amount.get("convertedFromValue"):
        original = f"{amount.get('convertedFromCurrency', '')} {amount['convertedFromValue']}".strip()
        text += f" (converted from {original})"
    return text


def _price(item: dict) -> str:
    """The price, the seller's earlier one or the list price, and the price per litre or the like. eBay also gives a
    "unit price" for things sold singly, which is one of the other two again."""
    price, marketing = _money(item.get("price")), item.get("marketingPrice") or {}
    original = _money(marketing.get("originalPrice"))
    label = "list price" if marketing.get("priceTreatment") == "LIST_PRICE" else "was"
    unit, measure = _money(item.get("unitPrice")), _line(item.get("unitPricingMeasure"))
    per_unit = f"{unit} per {measure}" if unit and measure and unit not in (price, original) else ""
    notes = ", ".join(filter(None, (f"{label} {original}" if original else "", per_unit)))
    return f"{price} ({notes})" if price and notes else price


def _when(timestamp: object) -> datetime | None:
    try:
        return datetime.fromisoformat(str(timestamp).replace("Z", "+00:00")).astimezone(UTC)
    except ValueError:
        return None


def _minute(timestamp: object) -> str:
    moment = _when(timestamp)
    return moment.strftime("%Y-%m-%d %H:%M UTC") if moment else ""


def _day(timestamp: object) -> str:
    moment = _when(timestamp)
    return moment.strftime("%Y-%m-%d") if moment else ""


def _ended(item: dict) -> bool:
    ends = _when(item.get("itemEndDate"))
    return bool(ends and ends < datetime.now(UTC))


def _bid_count(item: dict) -> int | None:
    """The number of bids. A listing without any leaves the count out and gives no bidders."""
    count = item.get("bidCount")
    return 0 if count is None and item.get("uniqueBidderCount") == 0 else count


def _bids(item: dict) -> str:
    parts = []
    if (count := _bid_count(item)) is not None:
        parts.append(f"{count} bid" if count == 1 else f"{count} bids")
    if item.get("reservePriceMet") is False:
        parts.append("reserve not met")
    if ends := _minute(item.get("itemEndDate")):
        parts.append(f"{'ended' if _ended(item) else 'ends'} {ends}")
    return " · ".join(parts)


def _delivery_cost(option: dict) -> str:
    cost = option.get("shippingCost") or {}
    text = _money(cost)
    if not text:
        return ""
    try:
        free = float(cost["value"]) == 0
    except ValueError:
        free = False
    text = "Free delivery" if free else f"+{text} delivery"
    charges = _money(option.get("importCharges"))
    return f"{text}, +{charges} import charges" if charges else text


def _seller(item: dict) -> str:
    """The seller's name and feedback. A few answers leave out the name, and a score alone says nothing. A percentage of
    0 is left out: the API gives it to sellers without recent feedback, one of whom eBay's page showed at 100%."""
    seller = item.get("seller") or {}
    if not seller.get("username"):
        return ""
    parts = [_line(seller["username"])]
    if (percentage := str(seller.get("feedbackPercentage") or "")).strip("0."):
        parts.append(f"{percentage}% positive")
    if (score := seller.get("feedbackScore")) is not None:
        parts.append(f"({score})")
    return " ".join(parts)


def _link(host: str, item: dict, item_id: str = "") -> str:
    item_id = item.get("legacyItemId") or item_id
    if not item_id:
        return ""
    variation = parse_qs(urlparse(item.get("itemWebUrl") or "").query).get("var", [""])[0]
    suffix = f"?var={variation}" if _DIGITS_RE.fullmatch(variation) and variation.strip("0") else ""
    return f"https://www.{host}/itm/{item_id}{suffix}"


def _result_delivery(item: dict, request: Request) -> str:
    """The delivery cost of a result. Without an address the API gives none for some items that do ship, and names only
    the pickup for others, so pickup is never called the only way."""
    options = item.get("shippingOptions") or []
    if cost := next(filter(None, map(_delivery_cost, options)), ""):
        return cost
    depends = not request.postal_code and any(option.get("shippingCostType") == "CALCULATED" for option in options)
    return "delivery cost depends on the address" if depends else "delivery cost not given"


def _result_details(item: dict, request: Request) -> list[str]:
    options = item.get("buyingOptions") or []
    bid = _money(item.get("currentBidPrice"))
    if "AUCTION" in options:
        details = [bid or _price(item), _bids(item)]
        if "FIXED_PRICE" in options and bid and (buy_now := _price(item)):
            details.append(f"Buy It Now {buy_now}")
        elif not any(details[1:]):
            details.append("Auction")
    else:
        price = _price(item)
        details = [f"{price} for one of several versions" if price and item.get("itemGroupType") else price]
    if item.get("availableCoupons"):
        details.append("coupon on eBay's page")
    details.append(_line(item.get("condition")))
    if "FIXED_PRICE" in options and not ("AUCTION" in options and bid):
        details.append("Buy It Now")
    if "BEST_OFFER" in options:
        details.append("or Best Offer")
    if "CLASSIFIED_AD" in options:
        details.append("Classified ad")
    if item.get("pickupOptions"):
        details.append("Local pickup")
    details.append(_result_delivery(item, request))
    if country := (item.get("itemLocation") or {}).get("country"):
        details.append(f"Located in {country}")
    if seller := _seller(item):
        details.append(f"seller {seller}")
    if item.get("priorityListing"):
        details.append("Sponsored")
    if ("sort", "newlyListed") in request.params and (listed := _day(item.get("itemOriginDate"))):
        details.append(f"listed {listed}")
    return [detail for detail in details if detail]


def _likely_category(data: dict, url: str) -> str:
    """The same search in the category eBay takes the keyword to mean. eBay's page often shows only that one; the API
    searches all of them and does not tell when the page would."""
    likely = (data.get("refinement") or {}).get("dominantCategoryId")
    if not likely:
        return ""
    categories = (category for item in data["itemSummaries"] for category in item.get("categories") or [])
    name = next((_line(c.get("categoryName")) for c in categories if c.get("categoryId") == likely), "")
    label = f"{name} ({likely})" if name else f"category {likely}"
    narrowed = with_param(with_param(url, "_sacat", likely), "_pgn", None)
    return f"eBay's own page often shows only one category, here probably {label}: {narrowed}"


def _format_search(data: dict, request: Request, url: str) -> str:
    header, total = "eBay Search Results", data.get("total")
    if total is not None:
        header += f" | about {total} results"
        if "category_ids" not in dict(request.params):
            header += " in all categories"
    blocks = [f"# {_line(request.heading)} on eBay ({request.host})", header]
    if likely := _likely_category(data, url):
        blocks.append(likely)
    corrected = _line((data.get("autoCorrections") or {}).get("q"))
    if corrected and corrected.casefold() != _line(request.keyword).casefold():
        blocks.append(f"## Including results for {corrected}. Search instead for {_line(request.keyword)}")
    for number, item in enumerate(data["itemSummaries"], 1):
        details = _result_details(item, request)
        blocks.append(result_block(number, _line(item.get("title")), details, _link(request.host, item)))
    if data.get("next"):
        blocks.append(f"[Next page: {with_param(url, '_pgn', request.page + 1)}]")
    return "\n\n".join(blocks)


def _estimate(item: dict) -> dict:
    return next(iter(item.get("estimatedAvailabilities") or []), {})


def _availability(item: dict) -> tuple[str, str]:
    """``(available, sold)`` as eBay estimates them. An auction that ended without a bid still says one is available."""
    estimate = _estimate(item)
    available = ""
    if _ended(item):
        pass
    elif estimate.get("estimatedAvailabilityStatus") == "OUT_OF_STOCK":
        available = "out of stock"
    elif estimate.get("availabilityThresholdType") == "MORE_THAN" and estimate.get("availabilityThreshold"):
        available = f"more than {estimate['availabilityThreshold']}"
    elif (quantity := estimate.get("estimatedAvailableQuantity")) is not None:
        available = str(quantity)
    if available and (limit := item.get("quantityLimitPerBuyer")):
        available += f", at most {limit} per buyer"
    sold = estimate.get("estimatedSoldQuantity")
    return available, "" if sold is None else str(sold)


def _delivery(item: dict, request: Request) -> str:
    options = []
    for option in item.get("shippingOptions") or []:
        parts = [_delivery_cost(option), _line(option.get("shippingServiceCode"))]
        dates = [_day(option.get(f"{end}EstimatedDeliveryDate")) for end in ("min", "max")]
        if window := " to ".join(dict.fromkeys(filter(None, dates))):
            parts.append(f"arrives {window}")
        if text := ", ".join(filter(None, parts)):
            options.append(text)
    pickup = _LOCAL_PICKUP in (_estimate(item).get("deliveryOptions") or [])
    if options:
        return "; ".join([*options, *(["local pickup"] if pickup else [])])
    if refusal := _no_shipping_to(item, request.buyer_country):
        return ("local pickup; " if pickup else "") + refusal
    if request.postal_code:
        return ("local pickup; " if pickup else "") + "no cost given for your postal code"
    return "local pickup; if it also ships, the cost depends on the address" if pickup else "cost depends on the address"


def _places(item: dict, which: str) -> dict[str, str]:
    """``{id: name}`` of the places the seller ships to (``regionIncluded``) or does not (``regionExcluded``)."""
    places = (item.get("shipToLocations") or {}).get(which) or []
    return {place.get("regionId"): _line(place.get("regionName")) or _line(place.get("regionId")) for place in places}


def _no_shipping_to(item: dict, country: str) -> str:
    """What eBay's page says of a ``country`` the seller excludes, and of one missing from the countries they name. An
    included continent leaves it open."""
    if country in _places(item, "regionExcluded"):
        return f"does not ship to {country}"
    included = (item.get("shipToLocations") or {}).get("regionIncluded") or []
    only_countries = all(str(place.get("regionType")).startswith("COUNTRY") for place in included)
    if included and only_countries and country not in _places(item, "regionIncluded"):
        return f"may not ship to {country}; ask the seller"
    return ""


def _ships_to(item: dict, request: Request) -> str:
    """The places the seller ships to: a few by name, more by number and whether the buyer's country is one of them."""
    names, country = _places(item, "regionIncluded"), request.buyer_country
    if _WORLDWIDE_ID in names:
        exceptions = len(_places(item, "regionExcluded"))
        return "Worldwide" + (f", with {exceptions} exceptions" if exceptions else "")
    if len(names) <= _MAX_PLACES_NAMED:
        return ", ".join(filter(None, names.values()))
    if country in names:
        return f"{len(names)} countries and regions, {names[country]} included"
    return f"{len(names)} countries and regions" + (f", not {country}" if _no_shipping_to(item, country) else "")


def _condition(item: dict) -> str:
    """The condition, with what eBay keeps beside it, such as a graded card's grader and grade."""
    condition = _line(item.get("condition"))
    notes = []
    for descriptor in item.get("conditionDescriptors") or []:
        values = ", ".join(filter(None, (_line(value.get("content")) for value in descriptor.get("values") or [])))
        if values:
            notes.append(f"{_line(descriptor.get('name'))}: {values}")
    return f"{condition} ({'; '.join(notes)})" if notes else condition


def _product_rating(item: dict) -> str:
    rating = item.get("primaryProductReviewRating") or {}
    count = rating.get("reviewCount")
    if not count:
        return ""
    return f"{rating.get('averageRating')} of 5 ({count} review{'' if count == 1 else 's'})"


def _returns(item: dict) -> str:
    terms = item.get("returnTerms") or {}
    if terms.get("returnsAccepted") is None:
        return ""
    if not terms["returnsAccepted"]:
        return "not accepted"
    text = "accepted"
    period = terms.get("returnPeriod") or {}
    if period.get("value") and period.get("unit"):
        unit = str(period["unit"]).lower().replace("_", " ")
        text += f" within {period['value']} {unit}{'' if period['value'] == 1 else 's'}"
    if payer := terms.get("returnShippingCostPayer"):
        text += f", {str(payer).lower()} pays return shipping"
    return text


def _facts(item: dict, request: Request) -> dict[str, str]:
    """The labelled facts of one listing or version; those the answer does not carry are empty."""
    options = item.get("buyingOptions") or []
    bid = _money(item.get("currentBidPrice"))
    bidding = " · ".join(filter(None, (bid, _bids(item)))) if "AUCTION" in options else ""
    price = _price(item) if not bid or "FIXED_PRICE" in options else ""
    ended = _ended(item)
    available, sold = _availability(item)
    location = item.get("itemLocation") or {}
    place = (_line(location.get(part)) for part in ("city", "stateOrProvince", "country"))
    warnings = (
        _line(warning.get("message"))
        for warning in item.get("warnings") or []
        if warning.get("errorId") != _SHIPPING_NOT_CALCULATED
    )
    authenticity = item.get("authenticityGuarantee") or item.get("authenticityVerification") or {}
    one_of_several = request.variation_id and item.get("primaryItemGroup")
    return {
        "Starting bid" if _bid_count(item) == 0 else "Final bid" if ended else "Current bid": bidding,
        "Buy It Now price" if bid else "Price": price,
        "Ended" if ended else "Ends": "" if bidding else _minute(item.get("itemEndDate")),
        "Buying options": ", ".join(_BUYING_LABELS.get(option, option) for option in options),
        "Condition": _condition(item),
        "Seller's condition note": _line(item.get("conditionDescription")),
        "Authenticity": _line(authenticity.get("description")),
        "Available": available,
        "Sold": sold,
        "Seller": _seller(item),
        "Location": ", ".join(filter(None, place)),
        "Ships to": _ships_to(item, request),
        "Delivery": _delivery(item, request),
        "Returns": _returns(item),
        "Product rating": _product_rating(item),
        "Note from eBay": "; ".join(filter(None, warnings)),
        "Category": html.unescape(_line(item.get("categoryPath"))).replace("|", " > "),
        "Link": _link(request.host, item, request.item_id),
        "Other versions": f"https://www.{request.host}/itm/{request.item_id}" if one_of_several else "",
    }


def _aspects(item: dict) -> dict[str, str]:
    pairs = ((_line(a.get("name")), _line(a.get("value"))) for a in item.get("localizedAspects") or [])
    return {name: value for name, value in pairs if name and value}


def _labelled(title: str, facts: dict[str, str], aspects: dict[str, str]) -> str:
    blocks = [f"# {_line(title)}", "\n".join(f"**{label}:** {value}" for label, value in facts.items() if value)]
    if aspects:
        blocks.append("## Item specifics")
        blocks.append("\n".join(f"- **{name}:** {value}" for name, value in aspects.items()))
    return "\n\n".join(filter(None, blocks))


def _format_listing(item: dict, request: Request) -> str:
    return _labelled(item["title"], _facts(item, request), _aspects(item))


def _split(rows: list[dict[str, str]], always: tuple[str, ...] = ()) -> tuple[dict[str, str], list[str]]:
    """``(what every row shares, the names that differ between rows or are in ``always``)``."""
    names = list(dict.fromkeys(name for row in rows for name, value in row.items() if value))
    differing = [name for name in names if name in always or len({row.get(name, "") for row in rows}) > 1]
    return {name: rows[0].get(name, "") for name in names if name not in differing}, differing


def _format_group(items: list[dict], request: Request) -> str:
    """The facts the versions share once, then a table of what differs between them, price and availability."""
    facts = [_facts(item, request) for item in items]
    aspects = [_aspects(item) for item in items]
    shared_facts, fact_columns = _split(facts, ("Price", "Available", "Sold"))
    shared_aspects, aspect_columns = _split(aspects)
    columns = aspect_columns + fact_columns
    table = [columns, ["---"] * len(columns)]
    for aspect, fact in zip(aspects, facts, strict=True):
        cells = [aspect.get(name) for name in aspect_columns] + [fact.get(name) for name in fact_columns]
        table.append([(cell or "-").replace("|", "\\|") for cell in cells])
    versions = "\n".join(f"| {' | '.join(cells)} |" for cells in table) if columns else ""
    listing = _labelled(items[0]["title"], shared_facts, shared_aspects)
    return "\n\n".join(filter(None, (listing, "## Versions" if versions else "", versions)))
