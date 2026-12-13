"""AliExpress product detail — MTop API with Chrome-based fallback."""

from __future__ import annotations

import asyncio
import json
import math
import re
import sys
import time
from datetime import UTC, datetime
from urllib.parse import urlparse

import wafer

from ..config import get_wafer_cache_dir
from ..content._bounded import bounded
from ..content._numeric import bounded_number_text
from ..content._price import has_positive_price, normalize_currency_signs
from ..content.aliexpress import _trade_description, new_shopper_label
from ..ratelimit import aliexpress_limiter
from ..security.xss import safe_log_text
from ..shopping_locale import locale_cookies, shopping_locale
from .mtop import MTopClient
from .reviews import fetch_reviews

_PRODUCT_ID_RE = re.compile(r"(?:aliexpress\.com/item/|(?<!\d))(\d{8,20})(?!\d)(?:\.html)?")
_EMBEDDED_PRODUCT_ID_RE = re.compile(r"\d{8,20}\Z")
_MAX_TITLE_CHARS = 500
_MAX_STORE_CHARS = 500
_MAX_FIELD_CHARS = 256
_MAX_DETAIL_LINE_CHARS = 1_000
_MAX_REVIEW_CHARS = 200
_MAX_VARIANTS = 20
_MAX_VARIANT_VALUES = 20
_MAX_SPECS = 40
_MAX_SKU_PRICES = 20
_MAX_REVIEWS = 5
_MAX_OUTPUT_CHARS = 100_000
_OUTPUT_OMISSION_MARKER = (
    "[Additional AliExpress product fields omitted to enforce the output limit.]"
)

# MTop API methods to try, in order of preference
_MTOP_APIS = [
    ("mtop.aliexpress.pdp.pc.query", "1.0"),
    ("mtop.aliexpress.itemdetail.pc.asyncPCDetail", "1.0"),
    ("mtop.aliexpress.itemdetail.msite", "1.0"),
]


def _log(msg: str) -> None:
    print(
        f"[{datetime.now(UTC).isoformat()}] aliexpress product: "
        f"{safe_log_text(msg)}",
        file=sys.stderr,
    )


def extract_product_id(input_str: str) -> str | None:
    """Extract numeric product ID from a URL or bare ID string."""
    m = _PRODUCT_ID_RE.search(input_str)
    return m.group(1) if m else None


def _as_dict(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _as_list(value: object) -> list:
    return value if isinstance(value, list) else []


def _first_dict(*values: object) -> dict:
    for value in values:
        if isinstance(value, dict) and value:
            return value
    return {}


def _first_list(*values: object) -> list:
    for value in values:
        if isinstance(value, list) and value:
            return value
    return []


def _bounded_scalar(value: object, maximum: int = _MAX_FIELD_CHARS) -> str:
    """Return compact finite scalar text, rejecting nested/oversized fields."""

    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return ""
    if isinstance(value, float) and not math.isfinite(value):
        return ""
    try:
        text = " ".join(str(value).split())
    except (OverflowError, ValueError):
        return ""
    return text if text and len(text) <= maximum else ""


def _bounded_percent(value: object) -> str:
    text = _bounded_scalar(value, 32).removesuffix("%")
    return bounded_number_text(
        text,
        minimum=0,
        maximum=100,
        minimum_exclusive=True,
    )


def _mtop_locale() -> tuple[str, str]:
    """The ``(country, currency)`` MTop is asked to price in; USD/US by default."""

    return shopping_locale()


# A "$" with no country in front of it: not "US $", "C$", "A$" or "S$".
_BARE_DOLLAR_RE = re.compile(r"(?<![A-Za-z])(?<![A-Za-z] )\$(?=\s?\d)")


def _display_price(text: str) -> str:
    """Fullwidth signs mapped, and a bare ``$`` named when MTop was asked for USD.

    The search page prices in the egress IP's currency ("C$ 38.02" from Canada)
    while MTop is asked for USD, so a bare "$1.09" beside it reads as the same
    currency. It is not: say "US $" when USD is what was asked for. Any other
    requested currency keeps the sign MTop gave it.
    """

    text = normalize_currency_signs(text)
    if _mtop_locale()[1] == "USD":
        text = _BARE_DOLLAR_RE.sub("US $", text)
    return text


def _normalized_mtop_price(
    *formatted_values: object,
    raw_value: object = None,
) -> str:
    """Normalize a formatted or currency-bound raw MTop price for display.

    MTop answers in the ``_currency`` it was asked for (``_mtop_locale``), so a
    bare amount is labelled with that currency. GBP comes back with the
    fullwidth ``￡``, which is mapped to ``£``.
    """

    for value in formatted_values:
        if isinstance(value, dict):
            value = value.get("formatedAmount") or value.get("formattedAmount")
        text = _bounded_scalar(value, _MAX_FIELD_CHARS)
        if has_positive_price(text, require_currency=True):
            return _display_price(text)

    if isinstance(raw_value, dict):
        formatted = (
            raw_value.get("formatedAmount")
            or raw_value.get("formattedAmount")
        )
        formatted_text = _bounded_scalar(formatted, _MAX_FIELD_CHARS)
        if has_positive_price(formatted_text, require_currency=True):
            return _display_price(formatted_text)
        raw_value = raw_value.get("value")
    raw_text = _bounded_scalar(raw_value, _MAX_FIELD_CHARS)
    if has_positive_price(raw_text, require_currency=True):
        return _display_price(raw_text)
    if has_positive_price(raw_value, require_currency=False):
        return f"{_mtop_locale()[1]} {raw_text}"
    return ""


def _bounded_count(value: object, *, allow_plus: bool = False) -> str:
    text = _bounded_scalar(value, 32)
    suffix = "+" if allow_plus and text.endswith("+") else ""
    numeric = text.removesuffix("+")
    validated = bounded_number_text(
        numeric,
        minimum=0,
        maximum=1_000_000_000,
        integral=True,
        allow_grouping=True,
    )
    return f"{validated}{suffix}" if validated else ""


def _has_letters(value: object) -> bool:
    return isinstance(value, str) and any(character.isalpha() for character in value)


def _sold_count(value: object) -> str:
    """A sold count as AliExpress gives it: "4,000+" (MTop, the product page) or
    "4K+" (the abbreviated form UK search cards carry, kept by the search snapshot)."""

    count = _bounded_count(value, allow_plus=True)
    if count:
        return count
    text = _bounded_scalar(value, 32)
    return text if text and _trade_description(f"{text} sold") else ""


def _bounded_output(lines: list[str]) -> str:
    """Join complete lines under the MCP output contract."""

    output: list[str] = []
    length = 0
    for line in lines:
        if not isinstance(line, str):
            continue
        separator = 1 if output else 0
        if length + separator + len(line) > _MAX_OUTPUT_CHARS:
            while output:
                removed = output.pop()
                length -= len(removed) + (1 if output else 0)
                marker_separator = 1 if output else 0
                if (
                    length + marker_separator + len(_OUTPUT_OMISSION_MARKER)
                    <= _MAX_OUTPUT_CHARS
                ):
                    break
            output.append(_OUTPUT_OMISSION_MARKER)
            break
        output.append(line)
        length += separator + len(line)
    return "\n".join(output).strip()


def _more_line(hidden: object) -> list[str]:
    """The list item that says a capped list went on, or nothing."""
    if isinstance(hidden, int) and not isinstance(hidden, bool) and hidden > 0:
        return [f"  +{hidden} more"]
    return []


def _bounded_detail_block(
    value: object,
    *,
    maximum_lines: int,
) -> str:
    if not isinstance(value, str):
        return ""
    lines: list[str] = []
    for line in value.splitlines()[:maximum_lines]:
        if (
            line
            and len(line) <= _MAX_DETAIL_LINE_CHARS
            and any(character.isalpha() for character in line)
        ):
            lines.append(line)
    return "\n".join(lines)


def _bounded_sku_price_block(value: object) -> str:
    if not isinstance(value, str):
        return ""
    lines: list[str] = []
    for line in value.splitlines()[:_MAX_SKU_PRICES]:
        _, separator, price = line.partition(":")
        if (
            separator
            and len(line) <= _MAX_DETAIL_LINE_CHARS
            and has_positive_price(price.strip(), require_currency=True)
        ):
            lines.append(line)
    return "\n".join(lines)


def _format_rating_breakdown(stats: dict) -> str:
    """Format rating breakdown from productEvaluationStatistic."""
    if not isinstance(stats, dict):
        return ""
    parts = []
    star_names = {5: "five", 4: "four", 3: "three", 2: "two", 1: "one"}
    for stars, name in star_names.items():
        rate = bounded_number_text(
            stats.get(f"{name}StarRate"),
            minimum=0,
            maximum=100,
        )
        if rate:
            parts.append(f"★{stars}: {rate}%")
    return " | ".join(parts)


def _format_reviews(review_list: list[dict]) -> str:
    """Format review list into readable text."""
    lines = []
    for review in _as_list(review_list)[:_MAX_REVIEWS]:
        if not isinstance(review, dict):
            continue
        buyer_eval = bounded_number_text(
            review.get("buyerEval"),
            minimum=0,
            maximum=100,
            integral=True,
        )
        rating = int(buyer_eval) // 20 if buyer_eval else 0
        stars = f"★{rating}" if rating else ""
        country = _bounded_scalar(review.get("buyerCountry"), 32)
        date = _bounded_scalar(review.get("evalDate"), 64)
        sku = _bounded_scalar(review.get("skuInfo"), 256)

        # Prefer translated feedback, fall back to original. Not through
        # _bounded_scalar, whose size guard dropped a long review's text whole.
        feedback = review.get("buyerTranslationFeedback") or review.get("buyerFeedback")
        kept, marker = bounded(" ".join(feedback.split()) if isinstance(feedback, str) else "", _MAX_REVIEW_CHARS)
        text = kept + marker

        images = _as_list(review.get("images"))
        photo_note = f" [{len(images)} photo{'s' if len(images) != 1 else ''}]" if images else ""

        header_parts = [s for s in [stars, country, date, sku] if s]
        header = " | ".join(header_parts)

        if text:
            lines.append(f"  {header}\n  {text}{photo_note}")
        else:
            lines.append(f"  {header}{photo_note}")
    return "\n\n".join(lines)


def _extract_product_data(result: dict) -> dict:
    """Extract structured product info from MTop response.

    Handles multiple response formats (pdp.pc.query, asyncPCDetail, msite).
    """
    if not isinstance(result, dict):
        return {}
    data = result.get("data", {})
    # pdp.pc.query wraps in data.result
    if not isinstance(data, dict):
        return {}
    if isinstance(data.get("result"), dict):
        data = data["result"]

    info: dict = {
        "product_id": "",
        "title": "",
        "sale_price": "",
        "original_price": "",
        "discount": "",
        "sku_prices": "",
        "rating": "",
        "review_count": "",
        "store_name": "",
        "positive_rate": "",
        "stock": "",
        "orders": "",
        "shipping": "",
        "ship_to": "",
        "delivery_days": "",
        "variants": "",
        "specs": "",
    }

    # A successful MTop response must bind its detail to the requested item.
    # Different supported endpoints place that identifier either alongside the
    # modules or in GLOBAL_DATA.globalData.  Keep every known source explicit;
    # accepting an unbound title/price shell is worse than rejecting an
    # unfamiliar response shape.
    global_module = data.get("GLOBAL_DATA")
    global_data = (
        global_module.get("globalData", {})
        if isinstance(global_module, dict)
        else {}
    )
    id_candidates = [
        data.get("itemId"),
        data.get("item_id"),
        data.get("productId"),
        data.get("product_id"),
        global_data.get("itemId") if isinstance(global_data, dict) else None,
        global_data.get("item_id") if isinstance(global_data, dict) else None,
        global_data.get("productId") if isinstance(global_data, dict) else None,
        global_data.get("product_id") if isinstance(global_data, dict) else None,
    ]
    normalized_ids = {
        str(candidate)
        for candidate in id_candidates
        if not isinstance(candidate, bool)
        and _EMBEDDED_PRODUCT_ID_RE.fullmatch(str(candidate))
    }
    # Multiple conflicting IDs are not a trustworthy binding.  Preserve an
    # empty value so the semantic gate fails closed rather than guessing.
    info["product_id"] = normalized_ids.pop() if len(normalized_ids) == 1 else ""

    # Title
    title_mod = _first_dict(data.get("PRODUCT_TITLE"), data.get("titleModule"))
    info["title"] = _bounded_scalar(
        title_mod.get("text") or title_mod.get("subject"),
        _MAX_TITLE_CHARS,
    )

    # Price
    price_mod = _first_dict(data.get("PRICE"), data.get("priceModule"))
    target = _first_dict(
        price_mod.get("targetSkuPriceInfo"),
        price_mod.get("formattedActivityPrice"),
    )
    sale = _normalized_mtop_price(
        target.get("salePriceString"),
        target.get("salePriceLocal"),
        price_mod.get("formattedPrice"),
        raw_value=target.get("salePrice"),
    )
    info["sale_price"] = sale
    orig = _normalized_mtop_price(
        target.get("originalPriceString"),
        price_mod.get("formattedOriginalPrice"),
        raw_value=target.get("originalPrice"),
    )
    info["original_price"] = orig
    info["discount"] = _bounded_percent(
        target.get("discount") or price_mod.get("discount")
    )

    # SKU pricing map
    sku_map = price_mod.get("skuPriceInfoMap", {})
    if isinstance(sku_map, dict):
        sku_prices = []
        for sku_id, sku_info in list(sku_map.items())[:_MAX_SKU_PRICES]:
            if not isinstance(sku_info, dict):
                continue
            sku_id_text = _bounded_scalar(sku_id, 64)
            sp = _normalized_mtop_price(
                sku_info.get("salePriceString"),
                raw_value=sku_info.get("salePrice"),
            )
            if (
                sku_id_text
                and has_positive_price(sp, require_currency=True)
            ):
                sku_prices.append(f"  SKU {sku_id_text}: {sp}")
        info["sku_prices"] = "\n".join(sku_prices)
        info["sku_prices_more"] = max(len(sku_map) - _MAX_SKU_PRICES, 0)

    # Rating
    rating_mod = _first_dict(data.get("PC_RATING"), data.get("titleModule"))
    info["rating"] = bounded_number_text(
        rating_mod.get("rating") or rating_mod.get("averageStar"),
        minimum=0,
        maximum=5,
    )
    info["review_count"] = _bounded_count(
        rating_mod.get("totalValidNum") or rating_mod.get("feedbackCount")
    )

    # Store
    store_mod = _first_dict(data.get("SHOP_CARD_PC"), data.get("storeModule"))
    info["store_name"] = _bounded_scalar(
        store_mod.get("storeName"),
        _MAX_STORE_CHARS,
    )
    info["positive_rate"] = _bounded_percent(
        store_mod.get("sellerPositiveRate")
        or store_mod.get("positiveRate")
    )

    # Quantity
    qty_mod = _first_dict(data.get("QUANTITY_PC"), data.get("quantityModule"))
    info["stock"] = _bounded_count(qty_mod.get("totalAvailableInventory"))

    # Trade/orders. pdp.pc.query has no TRADE module: its sold count is the
    # rating module's "4,000+ sold" (2026-12-10).
    trade_mod = _first_dict(data.get("TRADE"), data.get("tradeModule"))
    info["orders"] = _bounded_count(
        trade_mod.get("tradeCount") or trade_mod.get("formatTradeCount"),
        allow_plus=True,
    )
    if not info["orders"]:
        count, _, word = _bounded_scalar(rating_mod.get("otherText"), 64).partition(" ")
        if word.casefold() == "sold":
            info["orders"] = _bounded_count(count, allow_plus=True)

    # Shipping
    ship_mod = _first_dict(data.get("SHIPPING"), data.get("shippingModule"))
    freight = _as_dict(ship_mod.get("generalFreightInfo"))
    ship_list = _first_list(
        ship_mod.get("originalLayoutResultList"),
        freight.get("originalLayoutResultList"),
        # Asked for CA (2026-12-11) the same bizData came as deliveryLayoutInfo.
        ship_mod.get("deliveryLayoutInfo"),
    )
    if ship_list:
        first = _as_dict(ship_list[0])
        biz = _as_dict(first.get("bizData"))
        display_amount = _bounded_scalar(
            biz.get("displayAmount"),
            _MAX_FIELD_CHARS,
        )
        if display_amount.lower() == "free shipping":
            shipping = display_amount
        elif not display_amount and biz.get("shippingFee") == "free":
            shipping = "Free shipping"
        else:
            # pdp.pc.query's bizData (2026-12-10): displayAmount is a bare 1.99,
            # shippingFee the word "charge", and formattedAmount "$1.99" (or
            # "￡1.99" asked for GBP) is the fee as the page shows it.
            shipping = _normalized_mtop_price(
                biz.get("formattedAmount"),
                display_amount,
                raw_value=biz.get("shippingFee"),
            )
        if shipping:
            info["shipping"] = shipping
            # The fee is for one destination, which need not be the one asked
            # for: asked for GB, MTop quoted shipping to the United States.
            ship_to = _bounded_scalar(biz.get("shipTo"), 128)
            if _has_letters(ship_to):
                info["ship_to"] = ship_to
        info["delivery_days"] = bounded_number_text(
            biz.get("deliveryDayMax"),
            minimum=0,
            maximum=3650,
            integral=True,
            minimum_exclusive=True,
        )

    # Variants (SKU properties)
    sku_mod = _first_dict(data.get("SKU"), data.get("skuModule"))
    props = _first_list(
        sku_mod.get("skuProperties"),
        sku_mod.get("productSKUPropertyList"),
    )
    if props:
        variants = []
        info["variants_more"] = max(len(props) - _MAX_VARIANTS, 0)
        for prop in props[:_MAX_VARIANTS]:
            if not isinstance(prop, dict):
                continue
            name = _bounded_scalar(prop.get("skuPropertyName"), 128)
            values = _as_list(prop.get("skuPropertyValues"))
            hidden_values = max(len(values) - _MAX_VARIANT_VALUES, 0)
            val_names = [
                value_name
                for value in values[:_MAX_VARIANT_VALUES]
                if isinstance(value, dict)
                and (
                    value_name := _bounded_scalar(
                        value.get("propertyValueDisplayName")
                        or value.get("propertyValueName"),
                        256,
                    )
                )
            ]
            if name and val_names:
                shown_values = ", ".join(val_names)
                if hidden_values:
                    shown_values += f", +{hidden_values} more"
                line = f"  {name}: {shown_values}"
                if len(line) <= _MAX_DETAIL_LINE_CHARS and _has_letters(line):
                    variants.append(line)
        info["variants"] = "\n".join(variants)

    # Specifications
    spec_mod = _first_dict(
        data.get("PRODUCT_PROP_PC"),
        data.get("productPropModule"),
    )
    shown = _first_list(
        spec_mod.get("showedProps"),
        spec_mod.get("outerProps"),
        spec_mod.get("props"),
    )
    if shown:
        specs = []
        for spec in shown[:_MAX_SPECS]:
            if not isinstance(spec, dict):
                continue
            name = _bounded_scalar(
                spec.get("name") or spec.get("attrName"),
                256,
            )
            value = _bounded_scalar(
                spec.get("value") or spec.get("attrValue"),
                512,
            )
            line = f"  {name}: {value}"
            if (
                name
                and value
                and len(line) <= _MAX_DETAIL_LINE_CHARS
                and _has_letters(line)
            ):
                specs.append(line)
        info["specs"] = "\n".join(specs)
        info["specs_more"] = max(len(shown) - _MAX_SPECS, 0)

    return info


def _has_useful_product_data(
    product_data: dict | None,
    *,
    expected_product_id: str | None = None,
) -> bool:
    """Whether data is a bound, substantive, purchasable product record.

    MTop may return a nominal SUCCESS response for a challenge or page shell.
    The product tool therefore requires the item ID echoed by the supported
    payload or exact browser-rendered product document, a positive displayed
    price, and one real product-detail attribute: seller/store identity, SKU
    variants, or specifications. A separately validated live-search snapshot
    may satisfy the narrower, explicitly labeled listing contract. These are
    source-aware gates, not arbitrary field counts.
    """

    if not isinstance(product_data, dict):
        return False
    title = product_data.get("title")
    if not isinstance(title, str) or not title.strip():
        return False
    if not any(character.isalpha() for character in title):
        return False
    embedded_id = product_data.get("product_id")
    if not isinstance(embedded_id, str) or not _EMBEDDED_PRODUCT_ID_RE.fullmatch(
        embedded_id
    ):
        return False
    if expected_product_id is not None and embedded_id != expected_product_id:
        return False
    # A title from Open Graph alone is a page shell, not product detail.  This
    # tool's contract requires an actual displayed numeric price or range;
    # stock only describes availability and cannot substitute for it.
    if not has_positive_price(
        product_data.get("sale_price"),
        require_currency=True,
    ):
        return False

    # Each value below comes from a product-specific MTop module or from the
    # exact canonical browser-rendered product document. Do not let ratings,
    # stock, or reviews alone substitute for product detail: those fields can
    # be present on challenge shells as well.
    for field in ("store_name", "variants", "specs"):
        value = product_data.get(field)
        if isinstance(value, str) and any(
            character.isalpha() for character in value
        ):
            return True
    # A live search offer is already validated against an exact canonical
    # product ID, human title, and positive price. It is useful but narrower
    # than full product modules, so the formatter labels it explicitly.
    return product_data.get("_source") == "search_listing"


def _extract_from_chrome_html(html: str) -> dict:
    """Extract product data from Chrome-rendered HTML.

    Falls back to JSON-LD structured data and DOM scraping when MTop API fails.
    AliExpress product pages are SPA-rendered, so this only works with
    Chrome-rendered HTML (not raw HTTP responses).
    """
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "html.parser")
    info: dict = {}

    # 1. JSON-LD structured data (most reliable source for core fields)
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            ld = json.loads(script.string or "")
            if isinstance(ld, list):
                ld = ld[0] if ld else {}
            if isinstance(ld, dict) and ld.get("@type") == "Product":
                title = _bounded_scalar(ld.get("name"), _MAX_TITLE_CHARS)
                info["title"] = title.removesuffix(" - AliExpress").strip()
                offers = _as_dict(ld.get("offers"))
                currency = _bounded_scalar(offers.get("priceCurrency"), 16)
                price = _bounded_scalar(offers.get("price"), 128)
                if price and currency:
                    candidate_price = _bounded_scalar(f"{currency} {price}")
                elif price:
                    candidate_price = _bounded_scalar(price)
                else:
                    candidate_price = ""
                if has_positive_price(candidate_price, require_currency=True):
                    info["sale_price"] = candidate_price
                rating_data = _as_dict(ld.get("aggregateRating"))
                info["rating"] = bounded_number_text(
                    rating_data.get("ratingValue"),
                    minimum=0,
                    maximum=5,
                )
                info["review_count"] = _bounded_count(
                    rating_data.get("reviewCount")
                )
                brand = ld.get("brand", {})
                if isinstance(brand, dict):
                    info["brand"] = _bounded_scalar(brand.get("name"), 256)
                seller = _as_dict(offers.get("seller"))
                seller_name = _bounded_scalar(seller.get("name"), _MAX_STORE_CHARS)
                if _has_letters(seller_name):
                    info["store_name"] = seller_name
                break
        except (AttributeError, json.JSONDecodeError, TypeError):
            continue

    # 2. og:title fallback
    if not info.get("title"):
        og = soup.find("meta", property="og:title")
        if og and og.get("content"):
            title = _bounded_scalar(og["content"], _MAX_TITLE_CHARS)
            info["title"] = title.removesuffix(" - AliExpress").strip()

    # 3. DOM scraping for fields not in JSON-LD
    # Variants (SKU properties)
    sku_titles = soup.find_all(class_=lambda c: c and "sku-item--title" in c)
    if sku_titles:
        variants = []
        for el in sku_titles[:5]:
            text = _bounded_scalar(
                el.get_text(strip=True).replace("\xa0", " "),
                _MAX_DETAIL_LINE_CHARS,
            )
            if text:
                variants.append(f"  {text}")
        if variants:
            info["variants"] = "\n".join(variants)
            info["variants_more"] = max(len(sku_titles) - 5, 0)

    # Specifications — structure: ul > li > div.prop > (div.title + div.desc)
    # Each li contains 2 props (two-column layout).
    spec_el = soup.find(class_=lambda c: c and "specification--list" in c)
    if spec_el:
        props = spec_el.find_all(class_=lambda c: c and "specification--prop" in c)
        specs = []
        for prop in props[:_MAX_SPECS]:
            title_el = prop.find(class_=lambda c: c and "specification--title" in c)
            desc_el = prop.find(class_=lambda c: c and "specification--desc" in c)
            if title_el and desc_el:
                name = _bounded_scalar(title_el.get_text(strip=True), 256)
                value = _bounded_scalar(desc_el.get_text(strip=True), 512)
                if name and value and value != "None" and _has_letters(
                    f"{name}: {value}"
                ):
                    specs.append(f"  {name}: {value}")
        if specs:
            info["specs"] = "\n".join(specs)
            info["specs_more"] = max(len(props) - _MAX_SPECS, 0)

    # JSON-LD commonly carries a genuine product brand even when the rendered
    # specification accordion is collapsed. Preserve it as a specification so
    # an exact canonical product document still satisfies the detail contract
    # without inventing seller or variant data.
    brand = _bounded_scalar(info.get("brand"), 256)
    specs = _bounded_detail_block(
        info.get("specs"),
        maximum_lines=_MAX_SPECS,
    )
    if _has_letters(brand) and not re.search(
        rf"(?mi)^\s*Brand:\s*{re.escape(brand)}\s*$",
        specs,
    ):
        brand_line = f"  Brand: {brand}"
        kept_specs = specs.splitlines()
        if len(kept_specs) >= _MAX_SPECS:
            # The brand line takes a slot; the spec it displaces is counted.
            info["specs_more"] = int(info.get("specs_more") or 0) + len(kept_specs) - _MAX_SPECS + 1
            specs = "\n".join(kept_specs[: _MAX_SPECS - 1])
        info["specs"] = f"{brand_line}\n{specs}" if specs else brand_line

    # Orders sold (from body text)
    body_text = soup.get_text()
    sold_match = re.search(r"([\d,]+\+?)\s+sold", body_text)
    if sold_match:
        info["orders"] = sold_match.group(1)

    # Store name
    store_el = soup.find(class_=lambda c: c and "store-name" in c)
    if store_el:
        info["store_name"] = _bounded_scalar(
            store_el.get_text(strip=True),
            _MAX_STORE_CHARS,
        )

    return info


def _is_exact_product_document(url: str, product_id: str) -> bool:
    """Require the browser result to remain on the requested canonical item."""

    try:
        parsed = urlparse(url)
        port = parsed.port
    except (TypeError, ValueError):
        return False
    return (
        parsed.scheme == "https"
        and (parsed.hostname or "").rstrip(".").casefold()
        == "www.aliexpress.com"
        and port in (None, 443)
        and parsed.username is None
        and parsed.password is None
        and parsed.path == f"/item/{product_id}.html"
        and not parsed.params
        and not parsed.query
        and not parsed.fragment
    )


def _get_recent_search_product(product_id: str) -> dict | None:
    """Read the exact bounded snapshot retained by a preceding live search."""

    from .search import get_recent_product_snapshot

    return get_recent_product_snapshot(product_id)


async def _fetch_browser_product(
    product_id: str,
    *,
    browser_solver,
    deadline: float,
) -> dict | None:
    """Render the exact product page through wafer after MTop is unavailable."""

    if browser_solver is None:
        return None
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("AliExpress product deadline exhausted")
    product_url = f"https://www.aliexpress.com/item/{product_id}.html"
    try:
        async with wafer.AsyncSession(
            browser_solver=browser_solver,
            cache_dir=get_wafer_cache_dir(),
            max_response_size=10 * 1024 * 1024,
        ) as session:
            # The configured SHOPPING_* currency, as MTop is asked for it.
            # wafer >= 0.7.11 seeds add_cookie() cookies into the render's
            # browser; without this the page priced in the IP's currency.
            for cookie in locale_cookies(product_url):
                session.add_cookie(cookie, product_url)
            response = await session.render(
                product_url,
                timeout=remaining,
                max_response_size=10 * 1024 * 1024,
            )
        if (
            response.status_code >= 400
            or not _is_exact_product_document(response.url, product_id)
        ):
            _log("browser fallback did not return the exact product document")
            return None
        html = response.text
        if not isinstance(html, str):
            return None
        product_data = await asyncio.to_thread(_extract_from_chrome_html, html)
        product_data["product_id"] = product_id
        # Read from the rendered page, not MTop's modules: the formatter says so.
        product_data["_source"] = "browser_render"
        if _has_useful_product_data(
            product_data,
            expected_product_id=product_id,
        ):
            return product_data
        _log("browser fallback returned no useful product detail")
    except TimeoutError:
        raise
    except wafer.WaferError as exc:
        _log(f"browser fallback failed ({type(exc).__name__})")
    except Exception as exc:
        _log(f"browser fallback failed ({type(exc).__name__})")
    return None


def _mtop_refusal(product_data: dict) -> str:
    """What MTop said when it gave no product, as the rest of "its product API (MTop) ..."."""
    codes = [
        code
        for code in _as_list(product_data.get("_mtop_refused"))
        if isinstance(code, str) and re.fullmatch(r"(?:FAIL|SITEM)_[A-Z0-9_]{1,60}", code)
    ]
    tip = product_data.get("_mtop_tip")
    why = f"refused the read ({', '.join(codes)})" if codes else "was unavailable"
    ship_to = product_data.get("_mtop_country")
    if codes and isinstance(tip, str) and tip:
        why = f'withheld the product ({", ".join(codes)}: "{tip}")'
        if isinstance(ship_to, str) and re.fullmatch(r"[A-Z]{2}", ship_to):
            why = (
                f'answered for ship-to {ship_to} that it is not sold there ({", ".join(codes)}: '
                f'"{tip}"; SHOPPING_COUNTRY sets the ship-to country)'
            )
    return why


def _format_output(
    product_id: str,
    product_data: dict | None,
    reviews_data: dict | None,
) -> str:
    """Format merged product + reviews into structured text."""
    lines = []

    if isinstance(product_data, dict):
        title = _bounded_scalar(product_data.get("title"), _MAX_TITLE_CHARS)
        if _has_letters(title):
            lines.append(title)
        lines.append(f"https://www.aliexpress.com/item/{product_id}.html")
        lines.append("")

        # Price line
        price_parts = []
        sale_price = normalize_currency_signs(_bounded_scalar(product_data.get("sale_price")))
        original_price = normalize_currency_signs(_bounded_scalar(product_data.get("original_price")))
        discount = _bounded_percent(product_data.get("discount"))
        if has_positive_price(sale_price, require_currency=True):
            price_parts.append(sale_price)
        if has_positive_price(original_price, require_currency=True):
            price_parts.append(f"(was {original_price})")
        if discount:
            price_parts.append(f"-{discount}%")
        if product_data.get("new_shopper_price") is True and has_positive_price(sale_price, require_currency=True):
            price_parts.append(new_shopper_label(product_data.get("new_shopper_saving")))
        if price_parts:
            lines.append(f"Price: {' '.join(price_parts)}")

        # Rating line
        rating_parts = []
        rating = bounded_number_text(
            product_data.get("rating"),
            minimum=0,
            maximum=5,
        )
        review_count = _bounded_count(product_data.get("review_count"))
        orders = _sold_count(product_data.get("orders"))
        stock = _bounded_count(product_data.get("stock"))
        if rating:
            r = f"★{rating}"
            if review_count:
                r += f" ({review_count} reviews)"
            rating_parts.append(r)
        if orders:
            rating_parts.append(f"{orders} sold")
        if stock:
            rating_parts.append(f"{stock} in stock")
        if rating_parts:
            lines.append(" | ".join(rating_parts))

        # Store
        store_name = _bounded_scalar(
            product_data.get("store_name"),
            _MAX_STORE_CHARS,
        )
        positive_rate = _bounded_percent(product_data.get("positive_rate"))
        if _has_letters(store_name):
            store = f"Store: {store_name}"
            if positive_rate:
                store += f" ({positive_rate}% positive)"
            lines.append(store)

        # Shipping
        shipping = normalize_currency_signs(_bounded_scalar(product_data.get("shipping")))
        delivery_days = bounded_number_text(
            product_data.get("delivery_days"),
            minimum=0,
            maximum=3650,
            integral=True,
            minimum_exclusive=True,
        )
        ship_to = _bounded_scalar(product_data.get("ship_to"), 128)
        if shipping.lower() == "free shipping" or has_positive_price(
            shipping,
            require_currency=True,
        ):
            ship = f"Shipping to {ship_to}: {shipping}" if _has_letters(ship_to) else f"Shipping: {shipping}"
            if delivery_days:
                ship += f" (est. {delivery_days} days)"
            lines.append(ship)

        if product_data.get("_source") == "search_listing":
            source = "Source: verified AliExpress search listing snapshot; full product modules were unavailable."
            if product_data.get("_mtop_refused"):
                source += f" Its product API (MTop) {_mtop_refusal(product_data)}."
            lines.append(source)
        elif product_data.get("_source") == "browser_render":
            lines.append(
                "Source: the product page as AliExpress rendered it in a browser; "
                f"its product API (MTop) {_mtop_refusal(product_data)}, so SKU pricing, shipping "
                "and the store's positive rate may be missing."
            )

        lines.append("")

        # Variants
        variants = _bounded_detail_block(
            product_data.get("variants"),
            maximum_lines=_MAX_VARIANTS,
        )
        if variants:
            lines.append("Variants:")
            lines.extend(variants.splitlines())
            lines.extend(_more_line(product_data.get("variants_more")))
            lines.append("")

        # SKU pricing
        sku_prices = _bounded_sku_price_block(product_data.get("sku_prices"))
        if sku_prices:
            lines.append("SKU Pricing:")
            lines.extend(sku_prices.splitlines())
            lines.extend(_more_line(product_data.get("sku_prices_more")))
            lines.append("")

        # Specs
        specs = _bounded_detail_block(
            product_data.get("specs"),
            maximum_lines=_MAX_SPECS,
        )
        if specs:
            lines.append("Specifications:")
            lines.extend(specs.splitlines())
            lines.extend(_more_line(product_data.get("specs_more")))
            lines.append("")

    # Reviews section (appended to product data, or standalone if we only have reviews)
    if isinstance(reviews_data, dict) and "error" not in reviews_data:
        stats = _as_dict(reviews_data.get("productEvaluationStatistic"))
        if stats and stats.get("totalNum") in (0, "0"):
            # An unreviewed item reports averageStar 0.0; printed as a rating
            # that reads as "rated zero stars", which is a different claim.
            lines.append("Rating: no reviews yet")
            lines.append("")
        elif stats:
            avg = bounded_number_text(
                stats.get("evarageStar"),
                minimum=0,
                maximum=5,
            )
            total = _bounded_count(stats.get("totalNum"))
            if avg:
                review_suffix = f" ({total} reviews)" if total else ""
                lines.append(f"Rating: ★{avg}{review_suffix}")
            breakdown = _format_rating_breakdown(stats)
            if breakdown:
                lines.append(f"Rating breakdown: {breakdown}")
            if avg or breakdown:
                lines.append("")

        review_list = _as_list(reviews_data.get("evaViewList"))
        if review_list:
            formatted_reviews = _format_reviews(review_list)
        else:
            formatted_reviews = ""
        if formatted_reviews:
            lines.append("Recent reviews:")
            lines.extend(formatted_reviews.splitlines())
            lines.extend(_more_line(len(review_list) - _MAX_REVIEWS))
    elif (
        isinstance(product_data, dict)
        and isinstance(reviews_data, dict)
        and "error" in reviews_data
    ):
        # A failed reviews call is not "no reviews": say which it was.
        timed_out = any(word in str(reviews_data.get("error")).lower() for word in ("timed out", "timeout"))
        lines.append(
            "Reviews: unavailable - AliExpress's reviews service "
            f"{'did not answer within the timeout' if timed_out else 'did not answer'}, so none are shown."
        )

    if not lines:
        return ""

    return _bounded_output(lines)


# Shared client instance (created on first use)
_client: MTopClient | None = None
_client_lock = asyncio.Lock()


async def close_client() -> None:
    """Release the shared MTopClient (for shutdown cleanup)."""
    global _client
    if _client is not None:
        await _client.close()
        _client = None


async def _get_client(browser_solver=None) -> MTopClient:
    global _client

    needs_create = _client is None or (browser_solver and not _client.browser_solver)
    if needs_create:
        async with _client_lock:
            needs_create = _client is None or (browser_solver and not _client.browser_solver)
            if needs_create:
                # Release old client (sets session to None for GC)
                if _client is not None:
                    await _client.close()
                _client = MTopClient(browser_solver=browser_solver)
    return _client


async def _fetch_mtop(
    product_id: str,
    browser_solver=None,
    deadline: float | None = None,
) -> dict | None:
    """Try MTop APIs in fallback order. Returns product data dict or None."""
    client = await _get_client(browser_solver)

    # Include locale params that the browser sends — the API may return
    # empty data without them. ``country`` is the ship-to country, so it also
    # decides the VAT in the price (GB: 20% included).
    country, currency = _mtop_locale()
    data = {
        "productId": product_id,
        # The page sends its language with the ship-to region, and MTop takes
        # the location from it: en_US with country CA is answered for the US.
        "_lang": f"en_{country}",
        "_currency": currency,
        "country": country,
        "clientType": "pc",
    }

    last_codes: list[str] = []
    for index, api_name_version in enumerate(_MTOP_APIS):
        api_name, version = api_name_version
        try:
            if deadline is not None and deadline <= time.monotonic():
                raise TimeoutError("AliExpress product deadline exhausted")
            if index:
                # A fallback API is another call to acs.aliexpress.com: paced
                # like the first, never sent in the same instant.
                await asyncio.wait_for(
                    aliexpress_limiter.wait(),
                    timeout=None if deadline is None else max(0.0, deadline - time.monotonic()),
                )
            result = await client.request(
                api_name, version, data, deadline=deadline
            )
            if not isinstance(result, dict):
                _log(f"MTop {api_name} returned a malformed response")
                continue

            # Check for errors
            ret = result.get("ret", [])
            if isinstance(ret, list):
                ret_str = " ".join(ret)
            else:
                ret_str = str(ret)

            # Success
            if "SUCCESS" in ret_str:
                # Check for product-level errors (API returns SUCCESS but item is gone)
                inner = _as_dict(_as_dict(result.get("data")).get("result"))
                global_module = _as_dict(inner.get("GLOBAL_DATA"))
                global_data = _as_dict(global_module.get("globalData"))
                error_code = global_data.get("errorCode", "")
                if error_code == "SITEM_NOT_EXIST":
                    _log(f"product {product_id} does not exist (delisted)")
                    return {"_error": "product_not_found"}
                if isinstance(error_code, str) and error_code.startswith("SITEM_BAN"):
                    # Not sold to this ship-to country: a stub with no product
                    # modules. Another API would say no more, so stop and say
                    # what MTop said, and for which country.
                    _log(f"MTop {api_name} withheld the product ({error_code[:64]})")
                    tip = global_data.get("bigBossBanTip")
                    return {
                        "_mtop_refused": [error_code],
                        "_mtop_tip": " ".join(tip.split())[:200] if isinstance(tip, str) else "",
                        "_mtop_country": country,
                    }

                extracted = _extract_product_data(result)
                if _has_useful_product_data(
                    extracted, expected_product_id=product_id
                ):
                    return extracted
                _log(f"MTop {api_name} returned SUCCESS but no useful product data")
                continue

            # Anti-bot triggered — client already attempted TMD solve internally,
            # so don't retry with other APIs
            if "FAIL_SYS_USER_VALIDATE" in ret_str or "RGV587_ERROR" in ret_str:
                _log(f"MTop blocked ({api_name})")
                return None

            # Name MTop's own code (``FAIL_SYS_TOKEN_EXOIRED``, ...), not just
            # "failed": after a solved captcha the retry was failing with no
            # way to tell why from the log.
            codes = [part.split("::", 1)[0] for part in ret_str.split() if "::" in part]
            _log(f"MTop {api_name} failed ({', '.join(codes[:3])[:120] or 'no ret code'})")
            last_codes = codes[:3]
            if "FAIL_SYS_TRAFFIC_LIMIT" in codes:
                # MTop's rate limit covers every API on the host: asking the
                # next one at once only adds to it.
                break
        except TimeoutError:
            raise
        except Exception as e:
            _log(f"MTop {api_name} exception: {type(e).__name__}")

    return {"_mtop_refused": last_codes} if last_codes else None


async def get_product(
    product_id: str,
    cache=None,
    config=None,
    browser_solver=None,
    timeout: int = 180,
    finish_by: float | None = None,
) -> dict:
    """Get AliExpress product details with reviews.

    Tries MTop API first. Reviews are always fetched in parallel.

    Args:
        product_id: Numeric product ID or full AliExpress URL.
        cache: ResponseCache instance.
        config: Config instance.
        browser_solver: Optional BrowserSolver for browser-based challenges.
        timeout: End-to-end operation deadline in seconds (1 through 180).
        finish_by: A ``time.monotonic()`` moment to finish by when that is sooner: the caller's own deadline,
            so what MTop answered is reported before the caller gives up, even with under a second left.

    Returns:
        Dict with ``content`` (formatted text) or ``error``.
    """
    if type(timeout) is not int or not 1 <= timeout <= 180:
        return {"error": "timeout must be an integer from 1 to 180."}
    deadline = time.monotonic() + timeout
    if finish_by is not None:
        deadline = min(deadline, finish_by)

    def remaining() -> float:
        value = deadline - time.monotonic()
        if value <= 0:
            raise TimeoutError("AliExpress product retrieval timed out")
        return value

    def consume_detached_task(task: asyncio.Task) -> None:
        """Retrieve a late task outcome without extending the tool deadline."""

        try:
            task.exception()
        except BaseException:
            pass

    def cancel_and_detach(*tasks: asyncio.Task) -> None:
        for task in tasks:
            if task.done():
                consume_detached_task(task)
                continue
            task.cancel()
            task.add_done_callback(consume_detached_task)

    # Extract product ID from URL if needed
    pid = extract_product_id(product_id)
    if not pid:
        return {"error": f"Could not extract product ID from: {product_id}"}

    # Domain-level rate limiting (shared with aliexpress search).
    # No extra_delay → 3.0s base interval between product fetches.
    # Reviews (feedback.aliexpress.com) are exempt — different service.
    try:
        left = remaining()  # before the limiter's coroutine exists, so an expired deadline leaves none unawaited
        await asyncio.wait_for(aliexpress_limiter.wait(), timeout=left)
    except TimeoutError:
        return {"error": "AliExpress product retrieval timed out."}

    # Fetch MTop and reviews in parallel
    mtop_task = asyncio.create_task(
        _fetch_mtop(pid, browser_solver=browser_solver, deadline=deadline)
    )
    try:
        reviews_timeout = remaining()
    except TimeoutError:
        cancel_and_detach(mtop_task)
        return {"error": "AliExpress product retrieval timed out."}
    reviews_task = asyncio.create_task(fetch_reviews(pid, timeout=reviews_timeout))

    try:
        done, pending = await asyncio.wait(
            {mtop_task, reviews_task},
            timeout=remaining(),
        )
    except TimeoutError:  # the deadline passed while the two were being started
        cancel_and_detach(mtop_task, reviews_task)
        return {"error": "AliExpress product retrieval timed out."}
    except asyncio.CancelledError:
        cancel_and_detach(mtop_task, reviews_task)
        raise

    if pending:
        cancel_and_detach(mtop_task, reviews_task)
        if mtop_task in pending:
            return {"error": "AliExpress product retrieval timed out."}
        # Only the reviews ran out of time: what MTop answered (a product or a refusal) still stands.

    # A provider may cancel itself or fail: an ordinary retrieval failure, not cancellation of the MCP
    # caller (handled around asyncio.wait). Each is read on its own, so a failed reviews call never
    # discards what MTop answered (a refusal included).
    try:
        product_data = mtop_task.result()
    except (asyncio.CancelledError, Exception):  # noqa: BLE001
        return {"error": "Could not retrieve product details. MTop API may be blocked."}
    if reviews_task in pending:
        reviews_data = {"error": "the reviews request timed out"}
    else:
        try:
            reviews_data = reviews_task.result()
        except (asyncio.CancelledError, Exception):  # noqa: BLE001
            reviews_data = {"error": "the reviews request failed"}

    if not isinstance(reviews_data, dict) or (
        "error" not in reviews_data and not isinstance(reviews_data.get("productEvaluationStatistic"), dict)
    ):  # null, a bare value or an empty object where the reviews belong (an unreviewed item counts zero of them)
        reviews_data = {"error": "the reviews service answered without its reviews"}
    # A read whose reviews did not come back is answered but not cached: a retry may get them
    partial = {"partial": True} if "error" in reviews_data else {}

    # Product delisted — return clear error
    if product_data and product_data.get("_error") == "product_not_found":
        return {"error": f"Product {pid} not found (delisted or unavailable)."}

    # MTop succeeded — format structured data + reviews
    if _has_useful_product_data(product_data, expected_product_id=pid):
        content = _format_output(pid, product_data, reviews_data)
        return {"content": content, **partial}

    refusal = {
        key: product_data[key]
        for key in ("_mtop_refused", "_mtop_tip", "_mtop_country")
        if isinstance(product_data, dict) and key in product_data
    }

    product_data = _get_recent_search_product(pid)
    if _has_useful_product_data(product_data, expected_product_id=pid):
        return {"content": _format_output(pid, {**product_data, **refusal}, reviews_data), **partial}

    # MTop is the preferred structured source, but wafer 0.4.3 also exposes a
    # validated real-browser render contract. The Chrome extractor above was
    # previously dead code, so a recoverable MTop/TMD failure became a hard
    # product failure even when the canonical page itself was readable.
    try:
        product_data = await _fetch_browser_product(
            pid,
            browser_solver=browser_solver,
            deadline=deadline,
        )
    except TimeoutError:
        if refusal.get("_mtop_refused"):  # MTop's answer stands; only the page it might have been read from timed out
            return {"error": f"Could not retrieve product {pid}: its product API (MTop) {_mtop_refusal(refusal)}, "
                             "and the time left was not enough to read the product page in a browser."}
        return {"error": "AliExpress product retrieval timed out."}
    if _has_useful_product_data(product_data, expected_product_id=pid):
        product_data.update(refusal)
        return {"content": _format_output(pid, product_data, reviews_data), **partial}

    # Reviews do not identify a purchasable product or provide its price,
    # variants, or specifications.  Returning them as a successful product
    # detail response masks an MTop/TMD failure and violates this tool's
    # contract, so preserve the failure explicitly instead.
    if reviews_data and "error" not in reviews_data:
        _log("MTop product detail unavailable; refusing reviews-only success")
    if refusal.get("_mtop_refused"):
        return {"error": f"Could not retrieve product {pid}: its product API (MTop) {_mtop_refusal(refusal)}."}
    return {"error": "Could not retrieve product details. MTop API may be blocked."}
