"""eBay-specific HTML cleanup and post-processing.

Exports the standard site interface (SELECTORS_LIST, is_ebay,
extract_ebay_jsonld, strip_ebay_junk, postprocess_ebay).

Covers all eBay TLDs (.com, .ca, .co.uk, .de, .fr, .it, .es, .com.au), the
mobile and second-language sites (m., cafr., befr., benl.), and ebay.us and
ebay.io, whose links eBay's app shares and which redirect to one of the others.
Product pages include JSON-LD with structured data (price, condition,
availability, seller, brand) which we extract before scripts are removed.
"""

import json
import re
from urllib.parse import parse_qs, urlparse

from bs4 import BeautifulSoup

# ---------------------------------------------------------------------------
# URL detection
# ---------------------------------------------------------------------------

_EBAY_HOST_RE = re.compile(
    r"^(?:www\.)?(?:(?:m|cafr|befr|benl)\.)?ebay\."
    r"(?:com|ca|co\.uk|de|fr|it|es|com\.au|at|ch|ie|nl|be|pl|ph|com\.sg|com\.my|us|io)$"
)


def is_ebay(url: str) -> bool:
    """Check if URL is an eBay page."""
    hostname = (urlparse(url).hostname or "").lower()
    return bool(_EBAY_HOST_RE.match(hostname))


def is_description_page(url: str) -> bool:
    """Check if URL is the page eBay keeps a seller's own description on."""
    return (urlparse(url).hostname or "").lower().endswith(".ebaydesc.com")


def sign_in_redirect_error(current_url: str, next_url: str) -> str | None:
    """The error for an eBay page that redirects to eBay's sign-in page, or None.

    eBay sends logged-out readers of sold and completed listings there. Asked
    for on its own, that page draws eBay's captcha, so following it only ends
    in a bot-protection error that hides the real answer.
    """
    if not is_ebay(current_url):
        return None
    host = (urlparse(next_url).hostname or "").lower()
    if not _EBAY_HOST_RE.match(host.removeprefix("signin.")) or not host.startswith("signin."):
        return None
    return (
        f"eBay redirected {current_url} to its sign-in page ({host}): it shows this "
        "page only to signed-in accounts (sold and completed listings are among them), "
        "and fetchaller reads eBay logged out."
    )


def is_ebay_search_url(url: str) -> bool:
    """Check if URL is an eBay search results page (/sch/)."""
    if not is_ebay(url):
        return False
    return "/sch/" in urlparse(url).path


# ---------------------------------------------------------------------------
# CSS selectors for elements to remove before markdown conversion
# ---------------------------------------------------------------------------

SELECTORS_LIST = [
    # Global header (logo, search, cart, sign in)
    "#gh",
    "#gh-top",
    "#gh-header",
    "#gh-cat",
    "#gh-minicart-hover",
    "#gh-eb",
    "#gh-p",
    "#gh-ac",
    "#gh-shipto-click",
    # Global footer
    "#glbfooter",
    "#Footer",
    # Search-related
    ".srp-related_searches",
    ".srp-save-null-search",
    # Merchandising / sponsored cards
    ".merch-card",
    "[class*='merch-card']",
    ".vlp-merch",
    # Store information sidebar
    "#STORE_INFORMATION",
    # Seller banner / promotional
    ".seller-banner",
    "[class*='seller-banner']",
    # "Report this item" link
    "#report-button",
    # Breadcrumb navigation
    ".seo-breadcrumbs",
    "[class*='breadcrumb']",
    # Tab navigation on product pages
    ".tabbed-content-tabs",
    # Watch / save buttons
    "[class*='watchBtn']",
    # Share buttons
    "[class*='socialShare']",
    # Ad placements
    ".adSlot",
    "[class*='adSlot']",
    "[id*='rtm_html']",
    # Feedback / review form links
    "#UserFeedback",
    # Similar / sponsored items carousels
    "[class*='sim-list']",
    "[class*='recentlyViewed']",
    "[class*='merch__items']",
    # Notification banners
    "[class*='toastNotification']",
    # Top bar (category nav)
    "#mainContent .hl-cat-nav",
    # Sign in prompt overlays
    "[class*='signin']",
    # Item location map
    "[class*='itemLocation'] iframe",
    # eBay refurbished certification badge (noise)
    "[class*='rr-certification']",
    # Search page: "Skip to main content" link
    ".gh-ar-topbar",
    # Search page: category navigation
    "#gh-cat-box",
    # Search page: category/filter sidebar
    ".srp-rail__left",
    ".x-refine",
    "[class*='srp-sidebar']",
    # Search page: related searches
    ".srp-related-searches",
    ".srp-related_searches__container",
    # Search page: "Shop by category" menu
    "#gh-shop-a",
    "[class*='gh-shop']",
    # Search page: sort/view controls
    ".srp-controls",
    "[class*='srp-format']",
    # Search page: results count bar
    ".srp-controls__count",
    # "Include description" checkbox
    "[class*='cbx-search']",
    # "Advanced" search link
    "[class*='gh-search-helpers']",
    # Top deals / promotional banners
    "[class*='top-deals']",
    "[class*='vlp-merch']",
    # Search page: river-answer blocks (carousels, FAQs, pagination, Popular Filters)
    ".srp-river-answer",
    # Search page: related searches (bottom of page)
    ".srp-refinements-guidance",
    # Search page: "Shop on eBay" ad cards (wrapped in div.s-clipped)
    "div.s-clipped",
    # Search page: SRP footer (items per page, currency disclaimer)
    "[class*='srp-footer']",
    # Visually-hidden accessibility text ("Opens in a new window or tab", etc.)
    "span.clipped",
    "span.s-clipped",
]


# ---------------------------------------------------------------------------
# JSON-LD extraction (runs BEFORE CSS selectors fire)
# ---------------------------------------------------------------------------

_JSONLD_MARKER = "__EBAY_JSONLD__"


def extract_ebay_jsonld(soup: BeautifulSoup) -> None:
    """Extract structured product data from JSON-LD and inject as a marker.

    eBay product pages include `<script type="application/ld+json">` with
    @type: "Product" containing price, condition, availability, seller, brand.

    Called from clean_html() before CSS selectors fire (which remove scripts).
    Injects a <div> marker that survives markdownify.
    """
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.string or "")
        except (json.JSONDecodeError, TypeError):
            continue

        # Handle both single object and array of objects
        items = data if isinstance(data, list) else [data]
        for item in items:
            if not isinstance(item, dict):
                continue
            if item.get("@type") != "Product":
                continue

            lines = []

            # Brand
            brand = item.get("brand")
            if isinstance(brand, dict):
                brand_name = brand.get("name")
            else:
                brand_name = brand
            if brand_name:
                lines.append(f"**Brand:** {brand_name}")

            # Offers (price, condition, availability)
            offers = item.get("offers")
            if isinstance(offers, dict):
                offers = [offers]
            if isinstance(offers, list):
                for offer in offers:
                    if not isinstance(offer, dict):
                        continue
                    price = offer.get("price")
                    currency = offer.get("priceCurrency", "")
                    if price:
                        amount = _two_decimals(price)
                        label, bids = _price_label(soup, amount, str(offer.get("availability")).endswith("OutOfStock"))
                        lines.append(f"**{label}:** {currency} {amount}{bids}")

                    # itemCondition/availability are usually schema.org URL
                    # strings but can arrive as nested objects — guard the type
                    # before .rsplit so a dict/list doesn't crash extraction.
                    condition = offer.get("itemCondition", "")
                    if isinstance(condition, str) and condition:
                        # Extract human-readable from URL like "NewCondition"
                        cond_label = condition.rsplit("/", 1)[-1].replace("Condition", "")
                        lines.append(f"**Condition:** {cond_label}")

                    avail = offer.get("availability", "")
                    if isinstance(avail, str) and avail:
                        avail_label = avail.rsplit("/", 1)[-1]
                        lines.append(f"**Availability:** {avail_label}")

                    seller = offer.get("seller")
                    if isinstance(seller, dict):
                        seller_name = seller.get("name")
                        if seller_name:
                            lines.append(f"**Seller:** {seller_name}")

            if lines:
                body = soup.find("body")
                if body is not None:
                    marker = soup.new_tag("div", id="ebay-jsonld-marker")
                    marker.string = _JSONLD_MARKER + "\n".join(lines) + _JSONLD_MARKER
                    body.insert(0, marker)
                return  # Only process the first Product


def _two_decimals(price: object) -> str:
    """eBay's 112.5 as its page shows it, 112.50."""
    try:
        return f"{float(str(price)):.2f}"
    except ValueError:
        return str(price)


def _price_label(soup: BeautifulSoup, amount: str, over: bool) -> tuple[str, str]:
    """``("Current bid", " (1 bid, Ends in 3d)")`` when ``amount`` is what an auction stands at, else ``("Price", "")``.

    ``amount`` is in the site's currency, which the page shows as approximate for an auction in another one. An
    auction that is ``over`` still says "Ends in", without a time; its end stands in a timer of its own.
    """
    bids = soup.select_one(".x-bid-price .x-bid-count")
    shown = soup.select(".x-bid-price .x-price-primary, .x-bid-price .x-price-approx__price")
    if not bids or re.sub(r"\D", "", amount) not in {re.sub(r"\D", "", _visible_text(el)) for el in shown}:
        return "Price", ""
    count, ends = _visible_text(bids), soup.select_one(".x-timer-module" if over else ".x-bid-price .x-end-time")
    label = "Starting bid" if count.startswith("0 ") else "Final bid" if over else "Current bid"
    return label, f" ({', '.join(filter(None, (count, _visible_text(ends) if ends else '')))})"


_DESCRIPTION_NOTE = "The seller's description is on a page of its own: "
_DESCRIPTION_NOTE_RE = re.compile(
    re.escape(_DESCRIPTION_NOTE) + r"(?P<address>https://(?:[\w-]+\.)+ebaydesc\.com/itmdesc/(?P<item>\d+))(?!\S)"
)


def name_description_page(soup: BeautifulSoup) -> None:
    """Name the page a listing embeds for the seller's description, which reads as an empty section without it."""
    frame = soup.select_one("iframe#desc_ifr[src]")
    if frame is None:
        return
    note = soup.new_tag("p")
    note.string = _DESCRIPTION_NOTE + str(frame["src"]).split("?")[0]
    frame.replace_with(note)


def description_page(markdown: str, listing_url: str) -> str | None:
    """The address of the seller's description named in the converted listing at ``listing_url``, or None.

    Only that listing's own page: the sentence naming it is one a seller can type into another field.
    """
    items = re.findall(r"\d+", urlparse(listing_url).path)
    for note in _DESCRIPTION_NOTE_RE.finditer(markdown):
        if note["item"] in items:
            return note["address"]
    return None


def quoted_description(description: str) -> str:
    """The seller's converted description as a quotation, so that nothing in it reads as a section of eBay's."""
    text = re.sub(r"\A# eBay(?:\n|\Z)", "", description).strip()
    return "\n".join(f"> {line}".rstrip() for line in text.splitlines())


def with_description(markdown: str, address: str, description: str) -> str:
    """A converted listing with the seller's description where it named the page at ``address``."""
    text = quoted_description(description) or f"The seller's description page has no text: {address}"
    return markdown.replace(_DESCRIPTION_NOTE + address, text, 1)


# ---------------------------------------------------------------------------
# Search result extraction (runs BEFORE CSS selectors fire)
# ---------------------------------------------------------------------------

_SEARCH_MARKER = "__EBAY_SEARCH__"
_NOTICE_PREFIX = "## "
_NEXT_PAGE_PREFIX = "[Next page: "

_NOTICE_CLASS = "srp-river-answer--REWRITE_START"
# A carousel below the results, sent empty with a spinner and filled after load.
LATE_CAROUSEL_SELECTOR = ".srp-bos-items"
_CARD_ROWS = ".su-card-container__attributes__primary"
_CARD_PRICE = ".s-card__price, .su-item-card__price"
_RESULT_COUNT_RE = re.compile(r"\d[\d.,\s]*\+?")


def _names_a_category(url: str) -> bool:
    parsed = urlparse(url)
    named = re.findall(r"/sch/(?:[^/]+/)?(\d+)/", parsed.path) + parse_qs(parsed.query).get("_sacat", [])
    return any(category.strip("0") for category in named)


def extract_ebay_search_results(soup: BeautifulSoup, url: str) -> None:
    """Extract structured search results from eBay search page DOM.

    Lists the result cards in page order, under the notices eBay puts among
    them ("Including results for ...", "Results matching fewer words"): what
    follows one does not match the search as typed. Carousels and other
    ``srp-river-answer`` blocks are promotions, not results. For many keywords
    eBay shows only one category, and its link to all of them carries ``_oac=1``.

    Called from clean_html() before CSS selectors fire.
    """
    if not soup.select_one("ul.srp-results"):
        return

    blocks: list[str] = []
    found = 0
    for el in soup.select(f".{_NOTICE_CLASS}, ul.srp-results > li"):
        classes = el.get("class") or []
        if _NOTICE_CLASS in classes:
            if notice := _visible_text(el):
                blocks.append(_NOTICE_PREFIX + re.sub(r" \.(?!\S)", ".", notice))
            continue
        if "srp-river-answer" in classes:
            continue
        if result := _extract_result(el):
            found += 1
            title, item_url, details = result
            blocks.append(result_block(found, title, details, item_url))

    header, count = "eBay Search Results", ""
    for sel in (".srp-controls__count-heading", "h1.srp-controls__count-heading", "h2"):
        count_el = soup.select_one(sel)
        if count_el and (m := _RESULT_COUNT_RE.match(count_el.get_text(strip=True))):
            count = m.group().strip()
            header += f" | {count} results"
            break
    if not found and count != "0":
        return
    everything = soup.select_one("a[href*='_oac=1']")
    if count and everything and not _names_a_category(url):
        header += f" in one category that eBay chose; in all categories: {everything['href']}"

    next_link = soup.select_one("a.pagination__next[href*='/sch/']")
    if next_link and next_link.get("aria-disabled") != "true":
        blocks.append(f"{_NEXT_PAGE_PREFIX}{next_link['href']}]")

    body = soup.find("body")
    if body is not None:
        marker = soup.new_tag("div", id="ebay-search-marker")
        results = "\n\n".join([header, *blocks]).replace(_SEARCH_MARKER, "")
        marker.string = _SEARCH_MARKER + results + _SEARCH_MARKER
        body.insert(0, marker)


def result_block(number: int, title: str, details: list[str], url: str) -> str:
    """One numbered search result: its title, its details on a line, its link."""
    return "\n   ".join(filter(None, (f"{number}. {title}", " | ".join(details), url)))


def _visible_text(el) -> str:
    """The text of ``el`` on one line."""
    return " ".join(el.get_text(" ").split())


def _extract_result(item) -> tuple[str, str, list[str]] | None:
    """A result card as ``(title, link, details)``; None for anything else in the list.

    An auction's price is its current bid, so its bids and time left stand beside it.
    """
    if not item.select_one(_CARD_ROWS):
        return _extract_generic_result(item)
    link = item.find("a", href=lambda h: h and "/itm/" in h)
    title_el = item.select_one(".s-card__title, .su-item-card__title")
    if not link or not title_el:
        return _extract_generic_result(item)

    stars = item.select_one(".x-star-rating .clipped")
    rating = _visible_text(stars) if stars else ""
    for hidden in item.select(".clipped"):
        hidden.decompose()
    title = _NEW_LISTING_RE.sub("", _visible_text(title_el)).strip()
    if not title or title.lower() in _SKIP_TITLES:
        return None

    details = [_card_price(item)]
    details += [_visible_text(row) for row in item.select(".s-card__subtitle-row, .su-item-card__subtitle")]
    for row in item.select_one(_CARD_ROWS).find_all(True, recursive=False):
        if row.select_one(_CARD_PRICE):
            continue
        text = _visible_text(row)
        if row.select_one(".s-card__time-left"):
            details.insert(1, text)
        elif row_stars := row.select_one(".star-rating[aria-label]"):
            details.append(_rating(row_stars["aria-label"], text))
        else:
            details.append(text)
    if reviews := item.select_one(".s-card__reviews"):
        details.append(_rating(rating, _visible_text(reviews)))
    for row in item.select(".su-card-container__attributes__secondary > *"):
        text = _visible_text(row)
        details.append(f"seller {text}" if "%" in text else text)
    details += [_visible_text(signal) for signal in item.select(".signal")]
    return title, link["href"].split("?")[0], [detail for detail in details if detail]


def _card_price(item) -> str:
    """A card's price: its whole range, the earlier price it strikes through, and a unit price that differs."""
    prices = item.select(_CARD_PRICE)
    shown = [_visible_text(el) for el in prices]
    price = " ".join(shown)
    if was := item.select_one(".strikethrough"):
        price += f" (was {_visible_text(was)})"
    for el in prices[-1].find_next_siblings("span") if prices else ():
        unit = _visible_text(el)
        if "strikethrough" in (el.get("class") or []) or unit.strip("()").split("/")[0] in ("", *shown):
            continue
        price += f" {unit}"
    return price


def _rating(stars: str, count: str) -> str:
    return f"{stars.rstrip('.')} ({count.strip('()')})" if stars else count


# Price pattern: a currency symbol/code followed by digits.
# Covers $, £, €, C $, AU $, and EUR/GBP/USD prefix formats.
# A currency indicator is REQUIRED — previously both the symbol and code were
# optional, so bare numbers ("2024", "12", "1,234") matched as prices in the
# class-agnostic search fallback (item numbers, quantities, years leaked in).
_PRICE_RE = re.compile(
    r"^(?:"
    r"[A-Z]{0,3}\s*[£€$¥]"  # currency symbol, optional leading region/code (C $, AU $, $)
    r"|[A-Z]{2,3}\s+"       # or a bare currency-code prefix (EUR 15,00, USD 12.00)
    r")"
    r"\s*[\d.,]+(?:\s*(?:to|bis|-)\s*(?:[A-Z]{2,3}\s+)?[£€$¥]?[\d.,]+)?$"
)

# Known eBay condition labels (English + common locales)
_CONDITIONS = frozenset({
    "new", "brand new", "new (other)", "new with defects", "new with tags",
    "new without tags", "open box", "certified refurbished", "refurbished",
    "excellent - refurbished", "very good - refurbished", "good - refurbished",
    "seller refurbished", "like new", "pre-owned", "used", "for parts or not working",
    "parts only",
    # German
    "neu", "gebraucht", "vom verkäufer generalüberholt", "als ersatzteil / defekt",
    # French
    "neuf", "occasion", "reconditionné",
    # Italian
    "nuovo", "usato", "ricondizionato",
    # Spanish
    "nuevo", "usado", "reacondicionado",
})

# Keywords that identify shipping/delivery text (English + common locales)
_SHIPPING_KEYWORDS = (
    "delivery", "shipping", "postage", "pickup", "free",
    "livraison", "versand", "spedizione", "envío", "verzending",  # localized
    "lieferung", "fracht",  # German
)
# Whole words only: a "Freenove" case kit's title is not its shipping.
_SHIPPING_RE = re.compile(r"\b(?:" + "|".join(_SHIPPING_KEYWORDS) + r")\b", re.I)

# Title text patterns to skip (ads, promotions, non-listing cards)
_SKIP_TITLES = frozenset({"shop on ebay", "results matching fewer words"})

# Accessibility text eBay appends to link/title text (all locales)
_ACCESSIBILITY_RE = re.compile(
    r"(?:"
    r"Opens in a new (?:window|tab)(?:\s+or\s+(?:window|tab))?"  # English
    r"|Wird in neuem Fenster oder Tab ge[öo]ffnet"  # German
    r"|S'ouvre dans une nouvelle fen[eê]tre ou un nouvel onglet"  # French
    r"|Si apre in una nuova finestra o scheda"  # Italian
    r"|Se abre en una nueva ventana o pesta[ñn]a"  # Spanish
    r"|Opens in een nieuw venster of tabblad"  # Dutch
    r"|Otwiera si[ęe] w nowym oknie lub karcie"  # Polish
    r")",
    re.I,
)

# "New Listing" label prefixed to recently listed items (all locales)
_NEW_LISTING_RE = re.compile(
    r"^(?:"
    r"New [Ll]isting"  # English
    r"|Neues Angebot"  # German
    r"|Nouvelle annonce"  # French
    r"|Nuovo [Ii]nserzione"  # Italian
    r"|Nuevo anuncio"  # Spanish
    r"|Nieuwe advertentie"  # Dutch
    r"|Nowa oferta"  # Polish
    r")",
)


def _is_leaf_element(el) -> bool:
    """Check if element is leaf-ish (no block-level children)."""
    return not el.find(["div", "ul", "ol", "table", "section", "article"])


def _extract_generic_result(item) -> tuple[str, str, list[str]] | None:
    """A result in a card design this module does not know, by heuristics.

    From the ``<li>``, extracts:
    - **URL**: from the ``a[href*='/itm/']`` link (most stable anchor)
    - **Title**: link text or first heading, with accessibility noise stripped
    - **Price**: element whose text matches ``$NNN.NN`` pattern, or class-based
    - **Condition**: element matching known condition labels, or class-based
    - **Shipping**: element containing delivery/shipping keywords
    """
    # URL — the /itm/ link is the most stable eBay pattern
    link_el = item.find("a", href=lambda h: h and "/itm/" in h)
    if not link_el:
        return None
    item_url = link_el.get("href", "")
    if "?" in item_url:
        item_url = item_url.split("?")[0]

    # Title — try class-based selectors first, fall back to link text
    title = ""
    for sel in (".s-card__title", ".s-item__title"):
        title_el = item.select_one(sel)
        if title_el:
            title = title_el.get_text(strip=True)
            break
    if not title:
        # Fall back to the text of a link to the item. The first one is not
        # always it: eBay's 2026 cards (li.su-item-card) open with an image
        # link that has no text, and the title is a later link to the item.
        for item_link in item.find_all("a", href=lambda h: h and "/itm/" in h):
            title = _ACCESSIBILITY_RE.sub("", item_link.get_text(strip=True)).strip()
            if title:
                break
    # Strip accessibility noise (all eBay locales)
    title = _ACCESSIBILITY_RE.sub("", title).strip()
    # Strip "New Listing" / "Neues Angebot" etc. prefix
    title = _NEW_LISTING_RE.sub("", title).strip()
    if not title or title.lower() in _SKIP_TITLES:
        return None

    # Price — try class-based, fall back to $-pattern heuristic
    price = ""
    for sel in (".s-card__price", ".s-item__price"):
        price_el = item.select_one(sel)
        if price_el:
            price = price_el.get_text(strip=True)
            break
    if not price:
        for el in item.find_all(["span", "div"]):
            if not _is_leaf_element(el):
                continue
            text = el.get_text(strip=True)
            if _PRICE_RE.match(text):
                price = text
                break

    # Condition — try class-based, fall back to known labels
    condition = ""
    for sel in (".s-card__subtitle", ".SECONDARY_INFO"):
        cond_el = item.select_one(sel)
        if cond_el:
            condition = cond_el.get_text(strip=True)
            break
    if not condition:
        for el in item.find_all(["span", "div"]):
            if not _is_leaf_element(el):
                continue
            text = el.get_text(strip=True)
            if text.lower() in _CONDITIONS:
                condition = text
                break

    # Shipping — try class-based, fall back to keyword heuristic
    shipping = ""
    for sel in (".s-item__shipping", ".s-item__freeXDays"):
        ship_el = item.select_one(sel)
        if ship_el:
            shipping = ship_el.get_text(strip=True)
            break
    if not shipping:
        for el in item.find_all(["span", "div"]):
            if not _is_leaf_element(el):
                continue
            text = el.get_text(strip=True)
            if text == title or len(text) >= 80 or not _SHIPPING_RE.search(text):
                continue
            # The innermost match: a row of inline spans (2026 cards put
            # "Buy It Now", "+$10.95 delivery", "Located in ..." side by
            # side) reads as one run-together string at the row level.
            if any(
                _SHIPPING_RE.search(child.get_text(strip=True))
                for child in el.find_all(["span", "div"])
            ):
                continue
            shipping = text
            break

    return title, item_url, [detail for detail in (price, condition, shipping) if detail]


# ---------------------------------------------------------------------------
# Soup-level cleanup (before markdownify)
# ---------------------------------------------------------------------------


def strip_ebay_junk(soup: BeautifulSoup) -> None:
    """Remove eBay-specific junk that CSS selectors can't easily target."""
    # Remove all <input> elements (hidden form fields, CSRF tokens)
    for el in list(soup.find_all("input")):
        el.decompose()

    for stock in soup.select(".x-quantity__availability"):
        stock.string = ", ".join(" ".join(part.split()) for part in stock.stripped_strings)

    # Remove tracking pixels (1x1 images)
    for img in list(soup.find_all("img")):
        width = img.get("width", "")
        height = img.get("height", "")
        if width in ("0", "1") or height in ("0", "1"):
            img.decompose()


# ---------------------------------------------------------------------------
# Markdown post-processing (after markdownify)
# ---------------------------------------------------------------------------

_POSTPROCESS_PATTERNS: list[tuple[re.Pattern, str]] = [
    # NOTE: Use (?=\n|$) lookahead instead of consuming \n at pattern end.
    # This prevents consecutive lines from being missed when the same pattern
    # matches multiple adjacent lines (consuming \n makes it unavailable as
    # the leading \n for the next match).

    # -----------------------------------------------------------------------
    # Global header/nav noise
    # -----------------------------------------------------------------------
    (re.compile(r"(?:^|\n)\[?Sign in\]?(?:\([^\)]*\))?(?=\n|$)", re.I), "\n"),
    (re.compile(r"(?:^|\n)\[?Register\]?(?:\([^\)]*\))?(?=\n|$)", re.I), "\n"),
    (re.compile(r"(?:^|\n)\[?eBay Home\]?(?:\([^\)]*\))?(?=\n|$)", re.I), "\n"),
    (re.compile(r"(?:^|\n)\[Skip to main content\]\([^\)]*\)(?=\n|$)"), "\n"),
    (re.compile(r"(?:^|\n)Shop by category(?=\n|$)"), "\n"),
    (re.compile(r"(?:^|\n)Expand Cart(?=\n|$)"), "\n"),

    # -----------------------------------------------------------------------
    # Image gallery noise (product pages)
    # -----------------------------------------------------------------------
    # "Picture N of M" text (standalone or heading)
    (re.compile(r"(?:^|\n)(?:#{1,4}\s+)?Picture \d+ of \d+(?=\n|$)", re.I), "\n"),
    # "Opens image gallery" text
    (re.compile(r"(?:^|\n)Opens image gallery(?=\n|$)"), "\n"),
    # Image gallery: repeated thumbnail images (![Picture N of M](url))
    (re.compile(r"(?:^|\n)!\[Picture \d+ of \d+\]\([^\)]+\)(?=\n|$)"), "\n"),
    # Inline concatenated gallery thumbnails (multiple on one line)
    (re.compile(r"!\[Picture \d+ of \d+\]\([^\)]+\)"), ""),
    # "Gallery" standalone text
    (re.compile(r"(?:^|\n)Gallery(?=\n|$)"), "\n"),

    # -----------------------------------------------------------------------
    # Action buttons and links
    # -----------------------------------------------------------------------
    (re.compile(r"(?:^|\n)-?\s*\[?Add to (?:Watchlist|cart)\]?(?:\([^\)]*\))?(?=\n|$)", re.I), "\n"),
    (re.compile(r"(?:^|\n)-?\s*\[?Buy It Now\]?(?:\([^\)]*\))?(?=\n|$)", re.I), "\n"),
    (re.compile(r"(?:^|\n)-?\s*\[?Make Offer\]?(?:\([^\)]*\))?(?=\n|$)", re.I), "\n"),
    (re.compile(r"(?:^|\n)-?\s*\[?Place bid\]?(?:\([^\)]*\))?(?=\n|$)", re.I), "\n"),
    (re.compile(r"(?:^|\n)\[?Report this item[^\]]*\]?(?:\([^\)]*\))?(?=\n|$)", re.I), "\n"),
    (re.compile(r"(?:^|\n)\[?(?:Back to home page|Return to top)\]?(?:\([^\)]*\))?(?=\n|$)", re.I), "\n"),
    (re.compile(r"(?:^|\n)\[?See other items\]?(?:\([^\)]*\))?(?=\n|$)", re.I), "\n"),
    (re.compile(r"(?:^|\n)\[?Contact seller\]?(?:\([^\)]*\))?(?=\n|$)", re.I), "\n"),
    (re.compile(r"(?:^|\n)\[?Save seller\]?(?:\([^\)]*\))?(?=\n|$)", re.I), "\n"),
    (re.compile(r"(?:^|\n)\[?See all\]?(?:\([^\)]*\))?(?=\n|$)", re.I), "\n"),
    (re.compile(r"(?:^|\n)\[Seller's other items\]\([^\)]*\)(?=\n|$)"), "\n"),

    # -----------------------------------------------------------------------
    # Social proof / urgency (product pages)
    # -----------------------------------------------------------------------
    # "In N carts" / "N active offers"
    (re.compile(r"(?:^|\n)(?:In )?\d+ (?:active offers?|carts?)(?=\n|$)", re.I), "\n"),
    # "This one's trending. N have already sold."
    (re.compile(r"(?:^|\n)This one.s trending\.[^\n]*(?=\n|$)"), "\n"),
    # "People want this. N people are watching this."
    (re.compile(r"(?:^|\n)People want this\.[^\n]*(?=\n|$)"), "\n"),
    # "N have added this to their watchlist."
    (re.compile(r"(?:^|\n)(?:People are checking this out\.\s*)?[\d,]+ have added this to their watchlist\.?(?=\n|$)"), "\n"),
    # "N sold" standalone
    (re.compile(r"(?:^|\n)\d+ sold(?=\n|$)"), "\n"),
    # "Quantity:" followed by availability lines
    (re.compile(r"(?:^|\n)Quantity:(?=\n|$)"), "\n"),

    # -----------------------------------------------------------------------
    # Price explanation noise
    # -----------------------------------------------------------------------
    (re.compile(r"What does this price mean\?"), ""),  # inline or standalone
    (re.compile(r"(?:^|\n)Recent sales price provided by the seller(?=\n|$)"), "\n"),
    (re.compile(r"(?:^|\n)Price details(?=\n|$)"), "\n"),
    # "Ask a question" link
    (re.compile(r"(?:^|\n)\[?Ask a question\]?(?:\([^\)]*\))?(?=\n|$)"), "\n"),

    # -----------------------------------------------------------------------
    # SKU / variant selection noise
    # -----------------------------------------------------------------------
    (re.compile(r"(?:^|\n)Most popular(?=\n|$)"), "\n"),
    (re.compile(r"(?:^|\n)Please select a[^\n]*(?=\n|$)"), "\n"),
    # "Select X:Select" header and standalone "Select" lines
    (re.compile(r"(?:^|\n)Select [^:\n]+:Select(?=\n|$)"), "\n"),
    (re.compile(r"(?:^|\n)Select(?=\n|$)"), "\n"),

    # -----------------------------------------------------------------------
    # Sold listing noise
    # -----------------------------------------------------------------------
    # "See original listing" link
    (re.compile(r"(?:^|\n)\[?See original listing\]?(?:\([^\)]*\))?(?=\n|$)"), "\n"),
    # "SOLD" standalone
    (re.compile(r"(?:^|\n)SOLD(?=\n|$)"), "\n"),
    # "Sold" standalone (triggers sold summary)
    (re.compile(r"(?:^|\n)Sold(?=\n\n)"), "\n"),
    # "It's free to sell on eBay" promotional
    (re.compile(r"(?:^|\n)It.s free to sell on eBay(?=\n|$)"), "\n"),
    # "Excludes Vehicles and business sellers"
    (re.compile(r"(?:^|\n)Excludes [^\n]*(?:sellers|vehicles)(?=\n|$)", re.I), "\n"),
    # "New" standalone after sold block (sell prompt)
    # Handled by the general "standalone short words" approach below

    # -----------------------------------------------------------------------
    # Live streaming event banner
    # -----------------------------------------------------------------------
    (re.compile(r"(?:^|\n)\[LIVE[^\]]*\]\([^\)]*ebaylive[^\)]*\)(?=\n|$)"), "\n"),
    (re.compile(r"(?:^|\n)Streaming now[^\n]*(?=\n|$)"), "\n"),
    (re.compile(r"(?:^|\n)Shop exclusive items[^\n]*(?=\n|$)"), "\n"),
    (re.compile(r"(?:^|\n)Join event(?=\n|$)"), "\n"),

    # -----------------------------------------------------------------------
    # Sale event banners
    # -----------------------------------------------------------------------
    # "SAVE UP TO N%" + "See all eligible items and terms" link
    (re.compile(r"(?:^|\n)(?:!\[[^\]]*\]\([^\)]+\))?SAVE UP TO \d+%[^\n]*(?=\n|$)"), "\n"),
    (re.compile(r"(?:^|\n)\[?See all eligible items and terms\]?(?:\([^\)]*\))?(?=\n|$)"), "\n"),

    # -----------------------------------------------------------------------
    # Trust badges and boilerplate
    # -----------------------------------------------------------------------
    (re.compile(r"(?:^|\n)(?:#{1,4}\s+)?Shop with confidence(?=\n|$)", re.I), "\n"),
    (re.compile(r"(?:^|\n)eBay Money Back Guarantee(?=\n|$)"), "\n"),
    (re.compile(r"(?:^|\n)Get the item you ordered or your money back\.[^\n]*(?=\n|$)"), "\n"),
    (re.compile(r"(?:^|\n)Seller assumes all responsibility for this listing\.?(?=\n|$)"), "\n"),
    (re.compile(r"(?:^|\n)About this item(?=\n|$)"), "\n"),
    (re.compile(r"(?:^|\n)Last updated on [^\n]+\[View all revisions\]\([^\)]+\)(?=\n|$)"), "\n"),
    (re.compile(r"(?:^|\n)eBay item number:\s*\d+(?=\n|$)", re.I), "\n"),
    # "Special financing available" + "Learn more" link
    (re.compile(r"(?:^|\n)Special financing available\.[^\n]*(?=\n|$)"), "\n"),

    # -----------------------------------------------------------------------
    # Delivery estimates boilerplate
    # -----------------------------------------------------------------------
    # "[Estimated delivery dates](...) include seller's handling time..." paragraph
    (re.compile(r"(?:^|\n)\[Estimated delivery dates\][^\n]*(?=\n|$)"), "\n"),
    # "Delivery times may vary" addendum
    (re.compile(r"(?:^|\n)Delivery times may vary[^\n]*(?=\n|$)"), "\n"),

    # -----------------------------------------------------------------------
    # International shipping boilerplate
    # -----------------------------------------------------------------------
    # Multi-line customs processing block (various forms)
    (re.compile(
        r"(?:^|\n)International shipm(?:ent|ping)[^\n]*customs processing[^\n]*(?=\n|$)",
        re.I,
    ), "\n"),
    (re.compile(
        r"(?:^|\n)International shipping - items may be subject to[^\n]*(?=\n|$)",
        re.I,
    ), "\n"),
    # "Your country's customs office..." line
    (re.compile(r"(?:^|\n)Your country.s customs office[^\n]*(?=\n|$)"), "\n"),
    # Customs sub-bullets
    (re.compile(r"(?:^|\n)• (?:Delays from customs|Import duties|Brokerage fees)[^\n]*(?=\n|$)"), "\n"),
    # "Sellers declare the item's customs value" line
    (re.compile(r"(?:^|\n)Sellers declare the item.s customs value[^\n]*(?=\n|$)"), "\n"),
    # "As the buyer, you should be aware of possible:"
    (re.compile(r"(?:^|\n)As the buyer, you should be aware of possible:(?=\n|$)"), "\n"),

    # -----------------------------------------------------------------------
    # Global Shipping Programme boilerplate (UK eBay)
    # -----------------------------------------------------------------------
    # "This item will be sent through eBay's Global Shipping Programme." + description
    (re.compile(
        r"(?:^|\n)This item will be sent through eBay.s Global Shipping Programme\.[^\n]*(?=\n|$)"
    ), "\n"),
    # "Includes international tracking, simplified customs clearance..." standalone
    (re.compile(
        r"(?:^|\n)Includes (?:international tracking|customs clearance)[^\n]*(?=\n|$)"
    ), "\n"),
    # GSP terms: "This amount includes seller specified domestic postage..."
    (re.compile(
        r"(?:^|\n)This amount includes (?:seller specified|applicable)[^\n]*(?=\n|$)"
    ), "\n"),
    # "For additional information, see the Global Shipping Programme terms and conditions"
    (re.compile(
        r"(?:^|\n)For additional information, see the Global Shipping Programme[^\n]*(?=\n|$)"
    ), "\n"),
    # GSP/import terms and conditions link
    (re.compile(
        r"(?:^|\n)\[terms and conditions\]\([^\)]*globalshipping[^\)]*\)(?=\n|$)"
    ), "\n"),
    # Import charges section header + estimate
    (re.compile(r"(?:^|\n)Import charges:(?=\n|$)"), "\n"),
    (re.compile(r"(?:^|\n)Est\.\s*[£€$]\d[\d.,]*\s*Amount confirmed at checkout(?=\n|$)"), "\n"),

    # -----------------------------------------------------------------------
    # Payment boilerplate
    # -----------------------------------------------------------------------
    # "Get more time to pay." + PayPal/credit link
    (re.compile(r"(?:^|\n)Get more time to pay\.[^\n]*(?=\n|$)"), "\n"),
    # "International postage and import charges paid to Pitney Bowes Inc."
    (re.compile(r"(?:^|\n)International postage and import charges paid to[^\n]*(?=\n|$)"), "\n"),

    # -----------------------------------------------------------------------
    # Seller business information (UK/EU)
    # -----------------------------------------------------------------------
    (re.compile(r"(?:^|\n)#{1,4}\s+Seller business information(?=\n|$)"), "\n"),
    (re.compile(
        r"(?:^|\n)I certify that all my selling activities will comply with all EU laws[^\n]*(?=\n|$)"
    ), "\n"),
    (re.compile(r"(?:^|\n)Seller contact information(?=\n|$)"), "\n"),
    (re.compile(r"(?:^|\n)Registered as a business seller(?=\n|$)"), "\n"),
    (re.compile(r"(?:^|\n)Business(?=\n\n)"), "\n"),
    # "Ask about this item" (UK variant of "Ask a question")
    (re.compile(r"(?:^|\n)\[?Ask about this item\]?(?:\([^\)]*\))?(?=\n|$)"), "\n"),

    # -----------------------------------------------------------------------
    # Sold listing summary block (appears at top of ended listings)
    # -----------------------------------------------------------------------
    # Sold date line: "Mon, 23 Feb, 11:13" or "Sat, Feb 22, 2025, 3:00 PM"
    (re.compile(
        r"(?:^|\n)(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun), [\d]{1,2}\s+\w+(?:,\s*\d{2,4})?,?\s+\d{1,2}:\d{2}(?:\s*[AP]M)?(?=\n|$)"
    ), "\n"),
    # US-style date: "Mon, Feb 22, 2025, 3:00 PM"
    (re.compile(
        r"(?:^|\n)(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun), \w+ \d{1,2}, \d{4},?\s+\d{1,2}:\d{2}(?:\s*[AP]M)?(?=\n|$)"
    ), "\n"),
    # Standalone "New" after sold block (sell prompt, not "New" condition).
    # A live listing prints its condition the same way under "Condition".
    (re.compile(r"(?<!Condition\n)(?<!Condition:\n)(?:^|\n)New(?=\n\n)"), "\n"),

    # -----------------------------------------------------------------------
    # "More to explore" / "Shop Top Sellers" / "Related searches" sections
    # These are entire sections at the bottom — remove heading + content
    # -----------------------------------------------------------------------
    # "## More to explore :" heading + bulleted list following
    (re.compile(
        r"(?:^|\n)#{1,4}\s+More to explore\s*:?\s*\n"
        r"(?:\n?- \[[^\]]*\]\([^\)]*\),?\n?)*",
    ), "\n"),
    # "## Shop Top Sellers..." heading + "### Best Sellers" + "### Top Rated" + bulleted lists
    (re.compile(
        r"(?:^|\n)#{1,4}\s+Shop Top Sellers[^\n]*\n"
        r"(?:\n?#{1,4}\s+(?:Best Sellers|Top Rated)\n(?:\n?- \[[^\]]*\]\([^\)]*\)\n?)*)*",
    ), "\n"),
    # "## Related searches" heading + bulleted list
    (re.compile(
        r"(?:^|\n)#{1,4}\s+Related [Ss]earches\s*\n"
        r"(?:\n?- \[[^\]]*\]\([^\)]*\)\n?)*",
    ), "\n"),
    # Standalone "### Best Sellers" / "### Top Rated" headings (when parent heading was removed)
    (re.compile(r"(?:^|\n)#{1,4}\s+(?:Best Sellers|Top Rated)(?=\n|$)"), "\n"),
    # eBay internal /b/ category links (appear in "More to explore" even when heading is gone)
    (re.compile(r"(?:^|\n)- \[[^\]]*\]\(https://www\.ebay\.[^/]+/b/[^\)]*\),?(?=\n|$)"), "\n"),
    # eBay /p/ product links (appear in "Best Sellers"/"Top Rated" lists)
    (re.compile(r"(?:^|\n)- \[[^\]]*\]\(https://www\.ebay\.[^/]+/p/[^\)]*\)(?=\n|$)"), "\n"),
    # eBay /shop/ links (appear in "Related searches" lists)
    (re.compile(r"(?:^|\n)- \[[^\]]*\]\(https://www\.ebay\.[^/]+/shop/[^\)]*\)(?=\n|$)"), "\n"),

    # -----------------------------------------------------------------------
    # Product ratings cleanup
    # -----------------------------------------------------------------------
    # "Learn more" link right after "## Product ratings and reviews"
    (re.compile(r"(?:^|\n)\[Learn more\]\(https://www\.ebay\.com/help/selling/listings/product-reviews[^\)]*\)(?=\n|$)"), "\n"),
    # Duplicate review text (eBay doubles the review body)
    # The pattern: "text.text." where both halves are identical
    # We handle this in a dedicated function below instead of regex

    # -----------------------------------------------------------------------
    # Search page noise
    # -----------------------------------------------------------------------
    (re.compile(r"(?:^|\n)#{1,4}\s+Filter(?=\n|$)"), "\n"),
    (re.compile(r"(?:^|\n)Search(?=\n|$)"), "\n"),
    (re.compile(r"(?:^|\n)Include description(?=\n|$)"), "\n"),
    (re.compile(r"(?:^|\n)\[?Advanced\]?(?:\([^\)]*\))?(?=\n|$)"), "\n"),
    (re.compile(r"(?:^|\n)Related:(?=\n|$)"), "\n"),
    (re.compile(r"(?:^|\n)-?\s*\[Tell us what you think[^\]]*\]\([^\)]*\)(?=\n|$)"), "\n"),
    (re.compile(r"(?:^|\n)-?\s*(?:\[?\d+)?Items Per Page[^\n]*(?=\n|$)"), "\n"),
    (re.compile(r"(?:^|\n)Save this search(?=\n|$)"), "\n"),
    (re.compile(r"(?:^|\n)Customize(?=\n|$)"), "\n"),
    (re.compile(r"(?:^|\n)-?\s*\[?Gallery View\]?(?:\([^\)]*\))?(?=\n|$)"), "\n"),
    (re.compile(r"(?:^|\n)Sort:[^\n]*(?=\n|$)"), "\n"),

    # Sponsored label
    (re.compile(r"(?:^|\n)\s*Sponsored(?=\n|$)"), "\n"),

    # Accessibility text (inline, sometimes survives CSS removal)
    (re.compile(r"Opens in a new (?:window|tab)(?:\s+or\s+(?:window|tab))?"), ""),
    (re.compile(r"Wird in neuem Fenster oder Tab ge[öo]ffnet"), ""),

    # Footer pricing/currency disclaimer block
    (re.compile(
        r"(?:^|\n)\[?\*Learn about pricing\]?(?:\([^\)]*\))?"
        r"[\s\S]*?"
        r"(?:See each listing for international shipping[^\n]*)(?=\n|$)",
    ), "\n"),

    # "Feedback" standalone
    (re.compile(r"(?:^|\n)Feedback(?=\n|$)"), "\n"),
    (re.compile(r"(?:^|\n)\[Leave feedback[^\]]*\]\([^\)]*\)(?=\n|$)"), "\n"),

    # Duplicate title line (eBay repeats page title in body: "X for sale | eBay")
    (re.compile(r"(?:^|\n)[^\n]+ for sale \| eBay(?=\n|$)"), "\n"),

    # Buying format / condition filter labels in search
    (re.compile(r"(?:^|\n)(?:Buying Format|Any Condition)[^\n]*(?:Filter Applied)?(?=\n|$)"), "\n"),

    # Category dropdown options
    (re.compile(r"(?:^|\n)All Categories[^\n]*(?=\n|$)"), "\n"),

    # "Have one to sell?" / "Sell one like this" / "Sell something else"
    (re.compile(r"(?:^|\n)Have one to sell\?(?=\n|$)"), "\n"),
    (re.compile(r"(?:^|\n)\[Sell (?:one like this|something else)\]\([^\)]*\)(?=\n|$)"), "\n"),

    # "Share" standalone
    (re.compile(r"(?:^|\n)Share(?=\n|$)"), "\n"),

    # "show original title" / "Original Text"
    (re.compile(r"(?:^|\n)show original title(?=\n|$)"), "\n"),
    (re.compile(r"(?:^|\n)Original Text(?=\n|$)"), "\n"),

    # Standalone large number (watchers, sold count leftover)
    (re.compile(r"(?:^|\n)\d{2,}(?=\n\n)"), "\n"),

    # "See details" standalone or at end of line
    (re.compile(r"(?:^|\n)See details(?=\n|$)"), "\n"),
    (re.compile(r"\.\s*See details$", re.M), "."),

    # Standalone period (leftover from ". See details" or GSP terms removal)
    (re.compile(r"(?:^|\n)\.[^\S\n]*(?=\n|$)"), "\n"),

    # "[See all condition definitions](...)" link — must run BEFORE condition dedup
    (re.compile(r"\[See all condition definitions\]\([^\)]*\)"), ""),

    # Condition definition: "... Read moreNew: ..." → "..."
    # The "Read more" link expands the full definition inline.
    # IMPORTANT: Use [^\S\n]* (not \s*) at the end to avoid eating newlines.
    # The text after "full details" varies: "full details." or
    # "full details and description of any imperfections."
    (re.compile(
        r"(\.{3})[^\S\n]*Read more[^\S\n]*"
        r"(?:New|Used|Open Box|Refurbished|Pre-Owned|Certified|Like New)"
        r".+?See the seller.s listing for full details[^\n]*?\.?[^\S\n]*",
    ), r"\1"),
    # Fallback without "Read more" (some conditions skip it)
    (re.compile(
        r"(\.{3})[^\S\n]*"
        r"(?:New|Used|Open Box|Refurbished|Pre-Owned|Certified|Like New)"
        r".+?See the seller.s listing for full details[^\n]*?\.?[^\S\n]*",
    ), r"\1"),

    # "Read more" at end of condition descriptions (standalone)
    (re.compile(r"\.\.\.\s*Read more"), "..."),

    # Seller store tiny avatar images (< 100px)
    (re.compile(r"(?:^|\n)\[!\[\]\([^\)]+/s-l64\.\w+\)\]\([^\)]+\)(?=\n|$)"), "\n"),
    # Standalone seller avatar
    (re.compile(r"(?:^|\n)!\[\]\([^\)]+/s-l64\.\w+\)(?=\n|$)"), "\n"),
]

# Replace JSONLD markers with clean content
_JSONLD_MARKER_RE = re.compile(
    r"__EBAY_JSONLD__([\s\S]*?)__EBAY_JSONLD__\n*"
)

# Replace search result markers with clean content
_SEARCH_MARKER_RE = re.compile(
    r"__EBAY_SEARCH__([\s\S]*?)__EBAY_SEARCH__\n*"
)

_EXCESSIVE_NEWLINES = re.compile(r"\n{3,}")

_EMPTY_SECTION_LABEL_RE = re.compile(
    r"(?:^|\n)(?:Payments|Postage):(?=\s*(?:\n#|\n[A-Z][^\n]{0,40}:\n|$))"
)

_SEARCH_ITEM_START_RE = re.compile(r"^\d+\. ")


def _relayout_search_results(block: str) -> str:
    """The extracted result list, laid out again after markdown conversion.

    markdownify folds the marker's blank lines and indentation away, which ran
    every result into the next. The header is the first line, each "N. title"
    starts a result, eBay's notices and the next page stand alone, and every
    other line belongs to the result above it.
    """
    lines = [line.strip() for line in block.splitlines() if line.strip()]
    out = lines[:1]
    for line in lines[1:]:
        if _SEARCH_ITEM_START_RE.match(line) or line.startswith((_NOTICE_PREFIX, _NEXT_PAGE_PREFIX)):
            out.extend(("", line))
        else:
            out.append(f"   {line}")
    return "\n".join(out)


def _dedup_reviews(markdown: str) -> str:
    """Fix eBay's review text duplication.

    eBay product pages render each review body twice (once visible, once
    as a hidden expanded block). After markdownify both end up concatenated.
    Detect and remove the duplicate half.
    """
    return re.sub(
        r"(  (?:[A-Z]|[a-z]).{40,})\1",
        lambda m: m.group(1),
        markdown,
    )


# "About this product" section duplicates the Item specifics data.
# Remove the entire section (heading + following key-value lines until next heading).
_ABOUT_THIS_PRODUCT_RE = re.compile(
    r"\n## About this product\n+"
    r"(?:## Product Identifiers\n+(?:[^\n#]+\n+)*)*"
    r"(?:## Product Key Features\n+(?:[^\n#]+\n+)*)*"
)


def postprocess_ebay(markdown: str) -> str:
    """Clean up eBay-specific markdown noise."""
    # Search results: if we extracted structured data, use it directly
    # and discard the noisy markdownified HTML
    sm = _SEARCH_MARKER_RE.search(markdown)
    if sm:
        return _relayout_search_results(sm.group(1))

    # Strip "| eBay" suffix from title heading and standalone title line
    markdown = re.sub(r"^(# .+?)\s*\|\s*eBay\s*$", r"\1", markdown, count=1, flags=re.M)
    # Also strip from non-heading title lines (prepended by the pipeline)
    markdown = re.sub(r"^([^\n#]+?)\s*\|\s*eBay\s*$", r"\1", markdown, count=1, flags=re.M)

    # Extract and reformat JSON-LD marker.
    # Place structured data at the very top of the markdown so it's visible
    # immediately. The pipeline will prepend a title heading above this.
    m = _JSONLD_MARKER_RE.search(markdown)
    jsonld_content = ""
    if m:
        jsonld_content = m.group(1).strip()
        markdown = markdown[:m.start()] + markdown[m.end():]
        markdown = markdown.lstrip()  # clean leading whitespace after marker removal

    # Remove duplicate "About this product" section
    markdown = _ABOUT_THIS_PRODUCT_RE.sub("\n", markdown)

    # Note: duplicate title removal happens after JSON-LD injection below

    # Deduplicate review text
    markdown = _dedup_reviews(markdown)

    for pattern, replacement in _POSTPROCESS_PATTERNS:
        markdown = pattern.sub(replacement, markdown)
    markdown = _EXCESSIVE_NEWLINES.sub("\n\n", markdown).strip()

    # If no heading at start, find and promote the first # heading to top.
    # This ensures the pipeline won't prepend a duplicate title heading.
    # (Sold listings have the title heading in the middle after the summary block.)
    if not markdown.startswith("# "):
        heading_m = re.search(r"(?:^|\n)(# [^\n]+)\n", markdown)
        if heading_m:
            heading_text = heading_m.group(1)
            # Remove from current position and prepend
            markdown = (
                markdown[:heading_m.start()]
                + markdown[heading_m.end():]
            ).strip()
            markdown = f"{heading_text}\n\n{markdown}"

    # Inject JSON-LD structured data after the first heading (or at top)
    if jsonld_content:
        heading_m = re.match(r"(# [^\n]+\n)", markdown)
        if heading_m:
            insert_pos = heading_m.end()
            markdown = markdown[:insert_pos] + f"\n{jsonld_content}\n" + markdown[insert_pos:]
        else:
            markdown = f"{jsonld_content}\n\n{markdown}"

    # Remove duplicate title heading/text. The first heading is now at the top;
    # remove any later duplicate (heading or plain text).
    heading_m = re.match(r"(# [^\n]+)\n", markdown)
    if heading_m:
        first_title = heading_m.group(1)[2:].strip()  # strip "# " and whitespace
        escaped = re.escape(first_title)
        # Remove duplicate as heading (# Title) — whitespace-tolerant
        dm = re.search(r"\n# " + escaped + r"\s*\n", markdown[heading_m.end():])
        if dm:
            pos = heading_m.end() + dm.start()
            markdown = markdown[:pos] + "\n" + markdown[pos + dm.end() - dm.start():]
        # Remove duplicate as plain text (sold listings show title without #)
        pm = re.search(r"\n" + escaped + r"\s*\n", markdown[heading_m.end():])
        if pm:
            pos = heading_m.end() + pm.start()
            markdown = markdown[:pos] + "\n" + markdown[pos + pm.end() - pm.start():]

    # Remove empty section headers left behind after content cleanup: one whose
    # next line is a heading, another label or nothing. A blank line follows
    # every label, so that alone does not make it empty.
    markdown = _EMPTY_SECTION_LABEL_RE.sub("\n", markdown)

    markdown = _EXCESSIVE_NEWLINES.sub("\n\n", markdown).strip()

    return markdown
