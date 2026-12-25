"""Amazon-specific HTML cleanup and postprocessing.

Exports the standard site interface (SELECTORS_LIST, is_amazon,
strip_amazon_junk, postprocess_amazon).

Covers all Amazon TLDs: .com, .ca, .co.uk, .de, .fr, .it, .es,
.co.jp, .com.au, .in, .com.br, .com.mx, .nl, .sg, .ae, .sa, .pl,
.se, .com.be, .com.tr, .eg.
"""

import re
from html import escape
from urllib.parse import urlparse

from bs4 import BeautifulSoup, Tag

# ---------------------------------------------------------------------------
# URL detection
# ---------------------------------------------------------------------------

# Every marketplace this module handles, with the currency it prices in. The
# host pattern is built from it, so a marketplace cannot be recognised without
# a currency (``shopping_locale.locale_cookies`` reads it).
MARKETPLACE_CURRENCIES = {
    "com": "USD",
    "ca": "CAD",
    "co.uk": "GBP",
    "de": "EUR",
    "fr": "EUR",
    "it": "EUR",
    "es": "EUR",
    "co.jp": "JPY",
    "com.au": "AUD",
    "in": "INR",
    "com.br": "BRL",
    "com.mx": "MXN",
    "nl": "EUR",
    "sg": "SGD",
    "ae": "AED",
    "sa": "SAR",
    "pl": "PLN",
    "se": "SEK",
    "com.be": "EUR",
    "com.tr": "TRY",
    "eg": "EGP",
}

_AMAZON_HOSTS = re.compile(
    r"(?:^|\.)amazon\.(" + "|".join(map(re.escape, MARKETPLACE_CURRENCIES)) + r")$"
)


def amazon_marketplace(url: str) -> str | None:
    """The marketplace suffix of an Amazon URL (``co.uk``), or None."""
    match = _AMAZON_HOSTS.search(urlparse(url).hostname or "")
    return match.group(1) if match else None


def is_amazon(url: str) -> bool:
    """Check if URL is an Amazon page."""
    return amazon_marketplace(url) is not None


def is_amazon_store(url: str) -> bool:
    """Check if URL is an Amazon store/brand page (JS-rendered, not supported)."""
    if not is_amazon(url):
        return False
    path = urlparse(url).path.lower()
    return path.startswith("/stores/") or path.startswith("/stores?")


# ---------------------------------------------------------------------------
# CSS selectors for elements to remove before markdown conversion
# ---------------------------------------------------------------------------

# Amabot slots are Amazon's merchandising placements (ads, promos, upsells),
# each a ``*_feature_div`` named for it (``pocdAmabot_feature_div``,
# ``ad-endcap-1-dramabot_feature_div``). None carries the product's own data,
# and some ship an empty skeleton the page fills after load.
AMABOT_SLOT_SELECTOR = '[id$="_feature_div"][id*="amabot" i]'

SELECTORS_LIST = [
    # --- Navigation & chrome ---
    "#navbar",
    "#navbar-main",
    "#shortcut-menu",
    "#nav-belt",
    "#nav-main",
    "#nav-subnav",
    "#nav-progressive-subnav",
    "#nav-flyout-ewc",
    "#nav-flyout-shopAll",
    "#skiplink",
    "#skippedLink",
    "#searchDropdownBox",

    # --- Sponsored product carousels (biggest bloat source) ---
    "#sp_detail",
    "#sp_detail2",
    '[id^="sp_detail"]',
    "#sims-simsContainer_feature_div_01",
    "#sims-sponsoredProducts2_feature_div_01",
    "#sims-discoveryAndInspiration_feature_div_01",
    "#sims-productBundle_feature_div_01",

    # --- "Frequently bought together", "Compare with similar" ---
    "#sims-fbt",
    "#HLCXComparisonWidget_feature_div",
    "#cardStack",
    "#similarities_feature_div",
    "#anonCarousel1",  # "4 stars and above" carousel
    "#anonCarousel2",
    "#anonCarousel3",

    # --- Buy box noise (wish list, add-on prompts) ---
    "#addToWishlist_feature_div",
    "#wishlistButtonStack",
    "#attachAccessoryModal_feature_div",
    "#attachSideSheet_feature_div",
    "#tellAFriendBox_feature_div",
    "#primeDPUpsellStaticContainerNPA",
    "#trustBadge_feature_div",

    # --- Product quick-view overlay (duplicates main content) ---
    "#productQuickView_feature_div",

    # --- Pricing feedback modal ---
    "#pricingFeedback_contentContainer",
    '[id^="a-popover-pricingFeedback"]',
    "#productDetails_feedback_sections",

    # --- Footer ---
    "#navFooter",
    "#rhf",  # "Recently viewed" + footer helper

    # --- Image block thumbnails (small 40px sprites, not the main image) ---
    "#imageBlock_feature_div",

    # --- Variant picker swatches (thumbnail grids, not the selected value) ---
    "#variation_color_name",
    "#variation_size_name",
    "#variation_style_name",

    # --- Buy box action panel (buttons) ---
    "#addToCart_feature_div",
    "#buyNow_feature_div",
    "#qualityBadge_feature_div",

    # --- Gift options ---
    "#gift-wrap_feature_div",

    # --- Breadcrumbs (additional IDs on .ca / international) ---
    "#wayfinding-breadcrumbs_feature_div",
    '[data-feature-name="wayfinding-breadcrumbs"]',

    # --- Misc chrome ---
    "#above-dp-container",
    "#desktop-dp-ilm_feature_div_01",
    "#desktop-dp-lpo_feature_div_01",
    "#prime-desktop-dp_feature_div_01",
    "#desktop-breadcrumbs_feature_div",
    "#iesABBanner_feature_div",
    "#orderInformationGroup",
    "#companyCompliancePolicies_feature_div",
    "#fodcx_feature_div",
    "#nav-global-location-toaster-script-container",
    "#dp-ads-center-promo_feature_div",
    "#promoGrid_feature_div",
    "#beautyRecommendations_feature_div",
    "#browseToSearch_feature_div",

    # --- Review noise (histogram, aspect tags, image gallery, review images) ---
    "#cm_cr_dp_d_rating_histogram",
    '[id^="rh_controls_aspect_"]',
    ".cr-widget-FocalReviews",
    "#cr-media-gallery-popover",
    ".cr-lighthouse-terms",

    # --- Brand story carousel ---
    "#aplusBrandStory_feature_div",

    # --- Compatibility finder ---
    "#compatibilityContainerDesktop",
    "#compatibilityFinder_feature_div",

    # --- "Report" links for reviews ---
    'a[href*="/hz/reviews-render/report-review"]',

    # --- Brand insights ---
    '[id^="brandInsights_feature_div"]',

    # --- Popover overlays ---
    '[id^="a-popover-"]',

    # --- Twister (variant picker) inline elements ---
    "#twisterPlusBuyBoxMessage_feature_div",

    # --- Duplicate "Product details" bullet list (tables already present) ---
    "#detailBullets_feature_div",
    "#detailBulletsWrapper_feature_div",

    # --- Safety documents section (just PDF links, not content) ---
    "#productSafety_feature_div",

    # --- "Newer version" upsell ---
    "#newer-version_feature_div",

    # --- Customer review images carousel ---
    ".cr-media-gallery",
    "[data-hook='cr-media-gallery-popover']",

    # --- "Brand in this category" / "Brands related" sponsored sections ---
    "#sims-brand-in-category_feature_div",
    "#brand-in-category-sims",
    "#similarities_feature_div",
    "#sims-consolidated-2_feature_div",
    "#sims-consolidated-1_feature_div",
    '[id^="sims-"]',

    # --- "Customers who viewed/bought this" carousels ---
    "#p13n-sims-content-1",
    "#p13n-sims-content-2",
    "#p13n-sims-content-3",
    "#p13n-sims-content-4",
    "#p13n-sims-content-5",

    # --- Sponsored brand store ---
    '[data-component-type="sp-brand-store"]',

    # --- Product videos container ---
    "#product-videos-container",

    # --- Lower price / Tell-a-friend ---
    "#tellAFriend_feature_div",
    "#valuePick_feature_div",

    # --- Review histogram and aspect tags ---
    "#histogramTable",
    '[data-hook="cr-summarization-attributes-list"]',
    '[data-hook="cr-insights-widget-aspects"]',

    # --- Sponsored product ad containers (data-component-type) ---
    '[data-component-type="sp-detail"]',
    '[data-component-type="sp-detail-2"]',
    '[data-ad-details]',

    '[id^="deals_countdown_timer_from_"]',

    # --- Amabot merchandising slots ---
    AMABOT_SLOT_SELECTOR,
]


def collect_shell_evidence(html: str) -> tuple[tuple[str, ...], dict[str, object]]:
    """``js_render.collect_shell_evidence`` for the page fetch renders.

    The JS-render check reads the raw document, and an Amabot slot can ship an
    empty skeleton spinner (amazon.com's ``#pocdAmabot_feature_div``) that read
    as a section still loading. The slots are dropped from the output, so they
    are dropped here too. Runs in the isolated parser process.
    """
    from . import js_render

    soup = BeautifulSoup(html, "lxml")
    slots = soup.select(AMABOT_SLOT_SELECTOR)
    if not slots:
        return js_render.collect_shell_evidence(html)
    for slot in slots:
        slot.decompose()
    return js_render.collect_shell_evidence(str(soup))


# ---------------------------------------------------------------------------
# Pre-CSS-selector extraction (runs BEFORE [id^="sims-"] nukes everything)
# ---------------------------------------------------------------------------


_PRICE_PART_CLASSES = ("a-price-symbol", "a-price-whole", "a-price-fraction")


def _split_price_text(visible: Tag) -> str:
    """Rebuild an amount from an ``a-price``'s split parts, decimal point included.

    Returns "" unless the parts hold a whole part and a digit fraction.
    """
    whole = visible.find("span", class_="a-price-whole")
    fraction = visible.find("span", class_="a-price-fraction")
    if whole is None or fraction is None or not fraction.get_text(strip=True).isdigit():
        return ""
    pieces = []
    for part in visible.find_all("span", class_=list(_PRICE_PART_CLASSES)):
        if part is whole:
            # The decimal span sits inside the whole part; leave it out and
            # put the point back explicitly, since that is what went missing.
            pieces.append("".join(part.find_all(string=True, recursive=False)).strip())
            pieces.append(".")
        else:
            pieces.append(part.get_text(strip=True))
    text = "".join(pieces)
    return text if re.search(r"\d\.\d", text) else ""


def normalize_prices(soup: BeautifulSoup) -> None:
    """Leave every ``a-price`` holding its amount once, with its decimal point.

    An ``a-price`` carries the amount twice: screen-reader text
    (``a-offscreen``) and an ``aria-hidden`` copy split into symbol, whole,
    decimal and fraction. Both survived markdownify ("$14.99$14.99"), and
    ``postprocess_amazon`` only collapsed dollar-sign pairs. On carousel cards
    Amazon also leaves the decimal out of both copies: amazon.com, 2026-11-02,
    "3 offers from" $82.49 shipped ``a-offscreen`` "$8249" and an empty
    ``a-price-decimal``, which rendered as "$8249$8249", a price 100 times too
    high (and "CAD11532" for CAD 115.32 in the converted view). So the
    screen-reader text is rebuilt from the split parts when it does not end in
    a separator and the fraction, and the hidden copy is dropped.
    """

    for price in soup.select("span.a-price"):
        offscreen = price.find("span", class_="a-offscreen")
        visible = price.find("span", attrs={"aria-hidden": "true"})
        if offscreen is None or visible is None:
            continue
        text = offscreen.get_text(strip=True)
        if not re.search(r"\d", text):
            continue
        fraction = visible.find("span", class_="a-price-fraction")
        fraction_text = fraction.get_text(strip=True) if fraction is not None else ""
        if fraction_text and not re.search(r"[.,]" + re.escape(fraction_text) + r"\D*$", text):
            rebuilt = _split_price_text(visible)
            if rebuilt:
                offscreen.string = rebuilt
        visible.decompose()


def extract_related_products(soup: BeautifulSoup) -> None:
    """Extract 'Frequently bought together' into compact HTML before CSS selectors remove sims-* sections.

    Called from clean_html() before CSS selectors fire. Finds FBT product names,
    prices, and links, then replaces the heavy carousel HTML with a lightweight
    list that survives markdownify cleanly.
    """
    fbt = soup.find(id="sims-productBundle_feature_div_01")
    if not fbt:
        return

    items: list[tuple[str, str, str]] = []  # (title, price, href)
    seen_titles: set[str] = set()

    for a in fbt.find_all("a", href=True):
        href = a["href"]
        if "/dp/" not in href:
            continue
        title = a.get_text(strip=True)
        if not title or len(title) < 10 or "out of 5" in title:
            continue
        if title in seen_titles:
            continue
        seen_titles.add(title)

        # Find price: walk up a few levels from the link to find .a-offscreen
        price = ""
        parent = a.parent
        for _ in range(4):
            if parent is None:
                break
            price_el = parent.find("span", class_="a-offscreen")
            if price_el:
                price = price_el.get_text(strip=True)
                break
            parent = parent.parent

        # Clean the href — strip tracking params and ref path segment
        clean_href = href.split("?")[0] if "?" in href else href
        clean_href = re.sub(r"/ref=[^/]*$", "", clean_href)

        items.append((title, price, clean_href))

    if not items:
        return

    # Build compact replacement HTML
    parts = ["<h4>Frequently bought together</h4>", "<ul>"]
    for title, price, href in items:
        price_str = f" — {price}" if price else ""
        parts.append(f'<li><a href="{escape(href, quote=True)}">{escape(title)}</a>{escape(price_str)}</li>')
    parts.append("</ul>")

    # Replace the heavy FBT div with our compact version
    new_tag = BeautifulSoup("".join(parts), "html.parser")
    fbt.clear()
    fbt["id"] = "amazon-fbt-compact"  # Rename so [id^="sims-"] won't match
    for child in list(new_tag.children):
        fbt.append(child)


# ---------------------------------------------------------------------------
# Soup-level cleanup (before markdownify)
# ---------------------------------------------------------------------------


def strip_amazon_junk(soup: BeautifulSoup) -> None:
    """Remove Amazon-specific junk that CSS selectors can't easily target."""
    # Remove all <input> elements (hidden form fields, CSRF tokens)
    for el in soup.find_all("input"):
        el.decompose()

    # Remove all <form> elements (lower price, sign-in, feedback forms)
    for form in soup.find_all("form"):
        form.decompose()

    # Remove all <select> elements (quantity pickers, province dropdowns)
    for sel in soup.find_all("select"):
        sel.decompose()

    # Remove review "Report" links
    for a in soup.find_all("a", href=True):
        if "/hz/reviews-render/report-review" in a["href"]:
            a.decompose()

    # Remove "Translate review to English" / "Translate all reviews" links
    for a in soup.find_all("a", string=re.compile(r"Translate.*(?:review|English)", re.I)):
        a.decompose()

    # Remove "Read more" links in reviews
    for span in soup.find_all("span", string=re.compile(r"^Read more$")):
        span.decompose()
    for a in soup.find_all("a", string=re.compile(r"^Read more$")):
        a.decompose()

    # Remove sign-in links (wish list, feedback, etc.)
    for a in soup.find_all("a", href=True):
        if "/ap/signin" in a["href"]:
            a.decompose()

    # Remove links with aax tracking URLs (sponsored ad links)
    for a in soup.find_all("a", href=True):
        if "aax-us-east" in a["href"] or "aax-eu" in a["href"]:
            a.decompose()

    # Remove /sspa/click links (sponsored product links)
    for a in soup.find_all("a", href=True):
        if "/sspa/click" in a["href"]:
            a.decompose()

    # Replace images with alt text (variant names etc.) or remove entirely.
    # LLMs can't view image URLs — pure waste tokens.
    for img in soup.find_all("img"):
        alt = (img.get("alt") or "").strip()
        if alt and alt.lower() not in ("", "icon", "image", "logo"):
            img.replace_with(alt)
        else:
            img.decompose()


# ---------------------------------------------------------------------------
# Markdown post-processing (after markdownify)
# ---------------------------------------------------------------------------

# Patterns to remove from final markdown
_POSTPROCESS_PATTERNS: list[tuple[re.Pattern, str]] = [
    # "Sponsored" section headers
    (re.compile(r"(?:^|\n)\[Sponsored\]\(#[^\)]*\)\n?"), "\n"),
    # "Page X of Y" carousel navigation
    (re.compile(r"(?:^|\n)Page \d+ of \d+\s*(?:Start over)?\n?"), "\n"),
    # "Previous/Next page of related Sponsored Products"
    (re.compile(r"(?:^|\n)\*(?:Previous|Next) page of related (?:Sponsored )?Products\*\n?"), "\n"),
    # "Feedback" labels that appear after each sponsored product
    (re.compile(r"(?:^|\n)\s*Feedback\n"), "\n"),
    # "Show More" / "Show Less" expandable text markers
    (re.compile(r"(?:^|\n)Show (?:More|Less)\n"), "\n"),
    # "See more product details" links
    (re.compile(r"(?:^|\n)›\s*\[See more product details\]\([^\)]*\)\n"), "\n"),
    # "Report an issue with this product or seller" links
    (re.compile(r"(?:^|\n)\[Report an issue with this product[^\]]*\]\([^\)]*\)\n?"), "\n"),
    # Duplicate "Product summary presents key product information" header (may be at EOF)
    (re.compile(r"(?:^|\n)# Product summary presents key product information[^\n]*(?:\n|$)"), "\n"),
    # "Keyboard shortcut" hints
    (re.compile(r"---\s*Keyboard\s*shortcut[^\n]*"), ""),
    # "Did you find this product summary feature useful?" feedback block
    (re.compile(
        r"(?:^|\n)## Feedback\n\n"
        r"Did you find this product summary feature useful\?\n"
        r"(?:.*\n)*?"
        r"Change your feedback\n?"
    ), "\n"),
    # "How are ratings calculated?" explanatory paragraph
    (re.compile(
        r"(?:^|\n)How are ratings calculated\?\n"
        r"(?:.*\n)*?"
        r"(?:verify trustworthiness\.\n)"
    ), "\n"),
    # "Customers say" AI-generated summary header + aspect mentions
    (re.compile(
        r"\d+ customers mention[^\n]*\n"
    ), ""),
    # Aspect expand/collapse images
    (re.compile(r"!\[\]\(https://m\.media-amazon\.com/images/G/01/cf-at-glance/[^\)]+\)\n?"), ""),
    # "Select to learn more" instruction
    (re.compile(r"(?:^|\n)#### Select to learn more\n"), "\n"),
    # "View Image Gallery" link
    (re.compile(r"(?:^|\n)View Image Gallery\n"), "\n"),
    # "Verified Purchase" labels (redundant noise), bare or, as review blocks
    # carry it since 2026-12, a link to the help page. Lookahead on the trailing
    # \n so back-to-back occurrences don't leak (a match that eats the \n strips
    # the next line's own (?:^|\n) anchor — the pitfall the sibling modules avoid).
    (re.compile(r"(?:^|\n)[ \t]*(?:Verified Purchase|\[Verified Purchase\]\([^\)\n]*\))(?=\n|$)"), ""),
    # Bare "Back to top" link
    (re.compile(r"(?:^|\n)Back to top\n"), "\n"),
    # Footer section headers (use lookahead to avoid consuming the \n needed by next match)
    (re.compile(r"(?:^|\n)(?:Get to Know Us|Make Money with Us|Amazon Payment Products|Let Us Help You)(?=\n|$)"), ""),
    # Subsidiary links block (Amazon Music, AbeBooks, AWS, etc.)
    (re.compile(r"- ##### (?:Amazon (?:Music|Advertising|Business|Drive|Web Services|Photos|Resale|Renewed)|AbeBooks|Goodreads|IMDb|Shopbop|Whole Foods|Blink)\n(?:\s+[^\n]+\n)+"), ""),
    # Legal footer
    (re.compile(r"(?:^|\n)- \[Conditions of Use\].*$", re.DOTALL), ""),
    # Copyright line
    (re.compile(r"(?:^|\n)©\s*\d{4}-\d{4},?\s*Amazon\.com[^\n]*\n?"), ""),
    # Amazon address line
    (re.compile(r"(?:^|\n)- Amazon\.com\.ca ULC[^\n]*\n?"), ""),
    # Language/country selectors in footer
    (re.compile(r"(?:^|\n)\[(?:English|Canada|United States)\]\([^\)]*\)\n?"), ""),
    # "Top reviews from other countries" header (reviews are kept)
    (re.compile(r"(?:^|\n)### Top reviews from other countries\n"), "\n"),
    # "VIDEOS / 360° VIEW / IMAGES" media tab labels
    (re.compile(r"(?:^|\n)- (?:VIDEOS|360° VIEW|IMAGES)(?=\n|$)"), ""),
    # "Image Unavailable" blocks
    (re.compile(r"(?:^|\n)-\s*####\s*Image Unavailable\n(?:\s+[^\n]+\n)*"), "\n"),
    # "Currently unavailable" duplicate (keep first occurrence)
    (re.compile(r"(Currently unavailable\..*?\n)(?:.*?Currently unavailable\..*?\n)"), r"\1"),
    # /sspa/click tracking URLs (sponsored product links that survived)
    (re.compile(r"\[([^\]]*)\]\(/sspa/click[^\)]*\)"), ""),
    # "Sign in to continue" prompt
    (re.compile(r"(?:^|\n)Sign in to continue\n"), "\n"),
    # Wish list error messages
    (re.compile(r"(?:^|\n)(?:Added to|Unable to add item to Wish List[^\n]*|### Sorry, there was a problem\.\n(?:\s+[^\n]+\n)*)\n?"), "\n"),
    # Delivery location line
    (re.compile(r"(?:^|\n)Delivering to [^\n]+ – Update location\n"), "\n"),
    # "See more reviews" link
    (re.compile(r"(?:^|\n)\[See more reviews\]\([^\)]*\)\n"), "\n"),
    # "Reviews with images" section header + "See all photos"
    (re.compile(r"(?:^|\n)### Reviews with images\n"), "\n"),
    (re.compile(r"(?:^|\n)See all photos\n"), "\n"),
    # "Previous/Next slide" carousel navigation
    (re.compile(r"(?:^|\n)\*(?:Previous|Next) slide\*\n"), "\n"),
    # "AI Generated from the text of customer reviews" label
    (re.compile(r"(?:^|\n)AI Generated from the text of customer reviews[^\n]*\n"), "\n"),
    # Aspect tags like "Quality(174)" on their own line (lookahead to avoid consuming \n)
    (re.compile(r"(?:^|\n)[A-Z][a-z ]+\(\d+\)(?=\n|$)"), ""),
    # "Brief/Full content visible" toggle instructions
    (re.compile(r"(?:^|\n)(?:Brief|Full) content visible[^\n]*\n"), "\n"),
    # "Report an issue with this product[ or seller]" (no link variant)
    (re.compile(r"(?:^|\n)Report an issue with this product(?: or seller)?\n"), "\n"),
    # "Documents and guides" header (under Safety section, no content)
    (re.compile(r"(?:^|\n)Documents and guides\n"), "\n"),
    # "Safety Information (PDF)" link text
    (re.compile(r"(?:^|\n)Safety Information \(PDF\)\n"), "\n"),
    # Bare "# Feedback" heading (pricing feedback section)
    (re.compile(r"(?:^|\n)# Feedback\n"), "\n"),
    # "See more" expand links
    (re.compile(r"(?:^|\n)See more\n"), "\n"),
    # Empty "Make a Size/Colour/Style Name selection" prompt
    (re.compile(r"(?:^|\n)Make a (?:Size|Colour|Style)(?: Name)? selection\s*\n"), "\n"),
    # "Colour Name: Green（70cm）" variant label (info is in specs table). These
    # cluster (Colour + Size + Style on consecutive lines); lookahead on the
    # trailing \n so the middle one isn't skipped when its neighbour eats the \n.
    (re.compile(r"(?:^|\n)(?:Colour|Color|Size|Style)(?: Name)?:\s+[^\n]+(?=\n|$)"), ""),
    # "Add gift options" link
    (re.compile(r"(?:^|\n)Add gift options\n"), "\n"),
    # "Other sellers on Amazon" section
    (re.compile(r"(?:^|\n)Other sellers on Amazon\n"), "\n"),
    # "See 0 options with no featured offers"
    (re.compile(r"(?:^|\n)See \d+ options with no featured offers\n"), "\n"),
    # Raw JSON buybox data blob (twisterPlusWWDesktop leaks this)
    (re.compile(r'\{"desktop_buybox_group_1":\[.*?\]\}'), ""),
    # "Purchase options and add-ons" header (empty after JSON removal)
    (re.compile(r"(?:^|\n)### Purchase options and add-ons\n"), "\n"),
    # Buy box action buttons and cart UI noise (often back-to-back → lookahead)
    (re.compile(r"(?:^|\n)Add to cart(?=\n|$)"), ""),
    (re.compile(r"(?:^|\n)Buy Now(?=\n|$)"), ""),
    (re.compile(r"(?:^|\n)×\s*\n"), "\n"),
    (re.compile(r"(?:^|\n)# Added to cart\n"), "\n"),
    (re.compile(r"(?:^|\n)Cart\s+Proceed to checkout\n"), "\n"),
    # "Size chart" link
    (re.compile(r"(?:^|\n)Size chart(?=\n|$)"), ""),
    # Bare "Details" label (buy box expandable)
    (re.compile(r"(?:^|\n)Details(?=\n|$)"), ""),
    # Empty "Safety and product resources" sections (header with no content)
    (re.compile(r"(?:^|\n)##? Safety and product resources\n+(?:###? Safety documents\n)?"), "\n"),
    # "Customers say" section header
    (re.compile(r"(?:^|\n)### Customers say\n"), "\n### Customers say\n"),
    # Bare "Generated from the text of customer reviews" remnant
    (re.compile(r"Generated from the text of customer reviews\n"), ""),
    # "Brand in this category on Amazon" section (sponsored brand carousel)
    (re.compile(r"(?:^|\n)##? (?:Brand in this category|Brands related to this category) on Amazon\n"), "\n"),
    # "Sponsored" bare labels (not links)
    (re.compile(r"(?:^|\n)Sponsored\n"), "\n"),

    # --- Section-level removals (biggest impact) ---

    # "Products related to this item" sponsored sections (entire block to next --- or ##)
    (re.compile(
        r"(?:^|\n)## Products related to this item\n"
        r"[\s\S]*?"
        r"(?=\n---\n|\n## |\Z)"
    ), "\n"),

    # "BRAND products customers bought together" sections (entire block)
    (re.compile(
        r"(?:^|\n)## .+? products customers bought together\n"
        r"[\s\S]*?"
        r"(?=\n---\n|\n## |\Z)"
    ), "\n"),

    # "Found a lower price?" / "Where did you see a lower price?" form section
    (re.compile(
        r"(?:^|\n)Found a lower price\?[\s\S]*?Submit Feedback\n"
    ), "\n"),

    # "Where did you see a lower price?" section (variant heading)
    (re.compile(
        r"(?:^|\n)## Where did you see a lower price\?\n"
        r"[\s\S]*?"
        r"(?:Submit Feedback\n|(?=\n---\n|\n## |\Z))"
    ), "\n"),

    # --- Buy box chrome ---

    # Duplicated price: "$14.99$14.99" → "$14.99"
    (re.compile(r"\$(\d+\.\d{2})\$\1"), r"$\1"),
    # Variant without dot separator: "$$14.9914.99" → "$14.99"
    (re.compile(r"\$\$(\d+\.\d{2})\d+\.\d{2}"), r"$\1"),

    # Per-count price noise: "($14.99$14.99 / count)" or "$14.99 per count($14.99$14.99 / count)"
    (re.compile(r"\$\d+\.\d{2} per count\(\$\d+\.\d{2}\$\d+\.\d{2}\s*/\s*count\)"), ""),
    (re.compile(r"\(\$\d+\.\d{2}\$\d+\.\d{2}\s*/\s*count\)"), ""),
    # Per-count noise after dedup: "$14.99 per count($14.99 / count)" or bare "($14.99 / count)"
    (re.compile(r"\$\d+\.\d{2} per count\(\$\d+\.\d{2}\s*/\s*count\)"), ""),
    (re.compile(r"\(\$\d+\.\d{2}\s*/\s*count\)"), ""),
    # Empty parens left after per-count removal
    (re.compile(r"(?:^|\n)\(\)\s*\n"), "\n"),

    # "Includes selected options" / "Includes initial monthly payment"
    (re.compile(r"(?:^|\n)\s*Includes (?:selected options|initial monthly payment)[^\n]*\n"), "\n"),

    # Ships from / Sold by DUPLICATE blocks (keeps first, removes the repeated copy)
    (re.compile(
        r"(Ships from\n+"
        r"(?:\[[^\]]*\]\([^\)]*\)\n+)?"
        r"\s*Amazon\s*)\n+"
        r"Ships from\n+"
        r"(?:\[[^\]]*\]\([^\)]*\)\n+)?"
    ), r"\1\n"),
    (re.compile(
        r"(Sold by\n+"
        r"(?:\[[^\]]*\]\([^\)]*\)\n+)?"
        r"\s*\S+\s*)\n+"
        r"Sold by\n+"
        r"(?:\[[^\]]*\]\([^\)]*\)\n+)?"
    ), r"\1\n"),

    # Returns policy — keep brief "Eligible for Return..." line, remove expanded paragraph
    (re.compile(
        r"(Eligible for Return, Refund or Replacement[^\n]*)\n+"
        r"Eligible for Return, Refund or Replacement[^\n]*\n"
        r"[\s\S]*?"
        r"\[Read full return policy\]\([^\)]*\)\n?"
    ), r"\1\n"),

    # Payment security — remove entire block (just boilerplate "payment is encrypted")
    # Short form: just "Payment\nSecure transaction"
    # Long form: includes "Your transaction is secure..." + [Learn more] link
    (re.compile(
        r"(?:^|\n)Payment\n+"
        r"Secure transaction[^\n]*\n"
        r"(?:[\s\S]*?\[Learn more\]\([^\)]*\)\n?)?"
    ), "\n"),

    # "%cardName%" template strings
    (re.compile(r"(?:^|\n)%cardName%\n"), "\n"),
    (re.compile(r"(?:^|\n)\$\{cardName\}[^\n]*\n"), "\n"),

    # "The enhancements that you chose aren't available" message block
    (re.compile(
        r"(?:^|\n)The enhancements that you chose[^\n]*\n"
        r"(?:\s+[^\n]+\n)*"
    ), "\n"),

    # "Add both to Cart" / "Choose items to buy together" / "Try again!"
    (re.compile(r"(?:^|\n)(?:Add both to Cart|Choose items to buy together|Try again!)\n"), "\n"),

    # "Total price:" / "To see our price"
    (re.compile(r"(?:^|\n)(?:Total price:|To see our price[^\n]*)\n"), "\n"),

    # "Subtotal" lines and price breakdown noise
    (re.compile(r"(?:^|\n)Subtotal\n"), "\n"),
    (re.compile(r"(?:^|\n)Initial payment breakdown\n"), "\n"),
    (re.compile(r"(?:^|\n)Shipping cost, delivery date[^\n]*\n"), "\n"),
    (re.compile(r"(?:^|\n)Price\s+\(\$\d+\.\d{2}x\)\n"), "\n"),

    # --- Review cleanup ---

    # Review quote blocks from aspect expansions: "...quote..." [Read more](/gp/customer-reviews/...)
    # Uses \n prefix (not \n?) to avoid consuming trailing newline needed by next match.
    (re.compile(r'\n"[^"\n]*"\s*\[Read more\]\(/gp/customer-reviews/[^\)]+\)'), ""),

    # "Helpful" links in reviews
    (re.compile(r"\[Helpful\]\([^\)]*\)\n?"), ""),

    # "Report" links in reviews (another format)
    (re.compile(r"\[Report\]\([^\)]*\)\n?"), ""),

    # Rating histogram star breakdown lines
    (re.compile(
        r"(?:^|\n)-\s*\[5 star4 star3 star2 star1 star[^\]]*\]\([^\)]*\)\n?"
    ), "\n"),

    # Review profile links with avatar images
    (re.compile(
        r"(?:^|\n)-\s*\[!\[\]\([^\)]*\)\n\n\s*[^\]]+\]\(/gp/profile/[^\)]*\)\n?"
    ), "\n"),
    # Simpler profile links
    (re.compile(r"\[!\[\]\([^\)]*\)\n\n\s*[^\]]+\]\(/gp/profile/[^\)]*\)\n?"), ""),

    # "MoreHide" toggle text
    (re.compile(r"(?:^|\n)MoreHide\n"), "\n"),

    # "All photos" heading (review images section)
    (re.compile(r"(?:^|\n)All photos\n"), "\n"),

    # Customer review images (numbered list of thumbnails)
    (re.compile(
        r"(?:^|\n)\d+\.\s*!\[Customer (?:I|i)mage[^\]]*\]\([^\)]+\)\n?"
    ), ""),

    # "Please sign in to provide feedback" type prompts
    (re.compile(r"(?:^|\n)Please \[sign in\]\([^\)]*\)[^\n]*\n"), "\n"),

    # --- Video / A+ content noise ---

    # "The video showcases/guides/compares/shows" descriptions
    (re.compile(r"\nThe video (?:showcases|guides|compares|shows)[^\n]*"), ""),

    # "Merchant video" label
    (re.compile(r"\n\s*Merchant video(?=\n|$)"), ""),

    # "Reviewed in ... on ..." date + colour variant lines (keep date, drop variant)
    (re.compile(
        r"(Reviewed in \S+ on [^\n]+)\n+"
        r"\s*Colour Name:[^\n]*"
    ), r"\1"),

    # Standalone "This item:" label (bought-together remnant)
    (re.compile(r"(?:^|\n)This item:\s*"), "\n"),

    # "Sold by BRAND and ships from Amazon Fulfillment." (bought-together filler)
    (re.compile(r"(?:^|\n)Sold by \S+ and ships from Amazon Fulfillment\.\n"), "\n"),
]


def postprocess_amazon(markdown: str) -> str:
    """Clean up Amazon-specific markdown noise."""
    for pattern, replacement in _POSTPROCESS_PATTERNS:
        markdown = pattern.sub(replacement, markdown)

    # Collapse variant swatch duplicates: "- X\n  ---\n  X" → "- X"
    # Each swatch has two <img> → two alt texts with an <hr> between them.
    # Group 1 = "- ", Group 2 = variant text. Second copy is indented without "- ".
    markdown = re.sub(
        r"(- )([^\n]+)[\s]+---[\s]+\2(?=\n)", r"\1\2", markdown,
    )

    # Final whitespace cleanup
    markdown = re.sub(r"\n{3,}", "\n\n", markdown).strip()

    return markdown
