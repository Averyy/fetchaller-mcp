"""Tests for ui.com: store, tech specs, and installation guides.

Two invariants carry most of the weight here.

The store's HTML has a price on it but no specifications — those render from
``__NEXT_DATA__`` behind a "Technical" tab — so every assertion about a spec
value is an assertion that the payload was read rather than the markup.

Installation guides ship as JavaScript assets whose wording is outlined vector
art, and ``dl.ui.com`` answers 200 with an app shell for a slug that has no
guide. So "no guide here" must be distinguishable from "an empty guide", and
the pages have to survive a round trip through the parser to be reproducible.

Every site answer is a real capture from 2026-12-10 (``fixtures/ubiquiti``): store and tech-specs pages cut down
to their ``__NEXT_DATA__``, guide shells and page assets kept whole.
"""

from pathlib import Path

import pytest

from fetchaller.ubiquiti.api import (
    ROUTE_SPECS_PRODUCT,
    ROUTE_STORE_COLLECTION_PRODUCT,
    ROUTE_STORE_PRODUCT,
    guide_slug,
    is_ubiquiti,
    is_ui_guide,
    is_ui_store,
    is_ui_techspecs,
    page_props,
    parse_next_data,
    store_category_products,
    store_product,
    techspecs_groups,
    techspecs_product,
)
from fetchaller.ubiquiti.guide import (
    GuideNotFoundError,
    asset_url,
    discover,
    page_svg,
    parse_asset,
    read_page,
)
from fetchaller.ubiquiti.manual import safe_slug
from fetchaller.ubiquiti.render import (
    availability,
    price_line,
    render_category,
    render_guide,
    render_product,
    render_techspecs_category,
    spec_badges,
    spec_sections,
)

FIXTURES = Path(__file__).parent / "fixtures" / "ubiquiti"

U7_PRO_WALL_CA = "https://ca.store.ui.com/ca/en/category/wifi-wall/products/u7-pro-wall"
WIFI_WALL_CA = "https://ca.store.ui.com/ca/en/category/wifi-wall"
U7_GUIDE = "https://dl.ui.com/qig/u7-pro-wall/"
U7_INDEX_ASSET = "qig_u7_pro_wall_index-e9pqUsSS.js"
U6_B_ASSET = "qig_u6_pro_B-33MUgxJ6.js"


def _text(name: str) -> str:
    return (FIXTURES / name).read_text()


def _next(name: str) -> dict:
    return parse_next_data(_text(name))


def _product(name: str) -> dict:
    return store_product(_next(name))


def _category_product(name: str, title: str) -> dict:
    for _group, items in store_category_products(_next(name)):
        for product in items:
            if product.get("shortTitle") == title:
                return product
    raise AssertionError(f"{title} not in {name}")


def _u7_spec() -> dict:
    return _product("store_u7_pro_wall_ca.html")["technicalSpecification"]


def _future(value):
    import asyncio

    loop = asyncio.get_event_loop()
    fut = loop.create_future()
    fut.set_result(value)
    return fut


class _Response:
    def __init__(self, url: str, text: str, status: int = 200):
        self.url = url
        self.text = text
        self.status_code = status


# ---------------------------------------------------------------------------
# URL detection
# ---------------------------------------------------------------------------


class TestUrlDetection:
    @pytest.mark.parametrize(
        "url",
        [
            "https://store.ui.com/us/en/category/wifi-wall",
            "https://ca.store.ui.com/ca/en/category/wifi-wall/products/u7-pro-wall",
            "https://eu.store.ui.com/eu/en/category/wifi-wall",
        ],
    )
    def test_store_hosts(self, url):
        assert is_ui_store(url)
        assert is_ubiquiti(url)

    def test_techspecs(self):
        assert is_ui_techspecs("https://techspecs.ui.com/unifi/wifi/u7-pro-wall")
        assert not is_ui_store("https://techspecs.ui.com/unifi/wifi")

    @pytest.mark.parametrize(
        "url",
        [
            "https://ui.com/qig/u7-pro-wall",
            "https://dl.ui.com/qig/u7-pro-wall/",
            "https://dl.ui.com/qig/u6-pro/#index",
        ],
    )
    def test_guides(self, url):
        assert is_ui_guide(url)
        assert is_ubiquiti(url)

    def test_guide_root_without_slug_is_not_a_guide(self):
        assert not is_ui_guide("https://dl.ui.com/qig/")

    def test_other_ui_pages_are_left_alone(self):
        # The blog, help centre and downloads portal render fine as HTML.
        assert not is_ubiquiti("https://ui.com/download/unifi")
        assert not is_ubiquiti("https://help.ui.com/hc/en-us/articles/123")

    def test_lookalike_domains_are_rejected(self):
        assert not is_ubiquiti("https://store.ui.com.evil.example/us/en/category/x")
        assert not is_ubiquiti("https://notui.com/qig/u7-pro-wall")
        assert not is_ui_store("https://store.ui.com.attacker.net/")

    def test_guide_slug(self):
        assert guide_slug("https://ui.com/qig/u7-pro-wall") == "u7-pro-wall"
        assert guide_slug("https://dl.ui.com/qig/u6-pro/#index") == "u6-pro"
        assert guide_slug("https://ca.store.ui.com/ca/en") is None


# ---------------------------------------------------------------------------
# __NEXT_DATA__ extraction
# ---------------------------------------------------------------------------


class TestNextData:
    def test_parse_next_data(self):
        assert _next("store_u7_pro_wall_ca.html")["page"] == ROUTE_STORE_PRODUCT

    def test_parse_next_data_missing(self):
        # A guide shell is not a Next.js page.
        assert parse_next_data(_text("qig_u7_pro_wall.html")) is None

    def test_parse_next_data_invalid_json(self):
        html = '<script id="__NEXT_DATA__" type="application/json">{oops</script>'
        assert parse_next_data(html) is None

    def test_store_product_prefers_the_url_s_product(self):
        """A collection payload lists its siblings; ``currentProductId`` names the second one here."""
        data = _next("store_ua_g2_pro_jp.html")
        products = data["props"]["pageProps"]["collection"]["products"]
        assert [p["displaySku"] for p in products] == ["UA-G3-Pro", "UA-G2-Pro"]
        assert store_product(data)["title"] == "Access G2 Reader Pro"

    def test_collection_routes_are_product_routes(self):
        """Door access and cameras file products under a collection."""
        data = _next("store_ua_g2_pro_jp.html")
        assert data["page"] == ROUTE_STORE_COLLECTION_PRODUCT
        assert store_product(data)["displaySku"] == "UA-G2-Pro"

    def test_store_product_absent(self):
        assert store_product(_next("store_category_wifi_wall_ca.html")) is None

    def test_category_groups_follow_the_payload(self):
        groups = store_category_products(_next("store_category_wifi_wall_ca.html"))
        assert [(gid, len(items)) for gid, items in groups] == [
            ("wifi-enterprise", 5), ("wifi-flagship", 10), ("wifi-wall", 7), ("wifi-outdoor", 8),
            ("wifi-mega-capacity", 2), ("wifi-bridging", 7), ("wifi-special-devices", 3), ("wifi-whole-home-wifi", 1),
        ]

    def test_techspecs_product(self):
        data = _next("techspecs_u7_pro_wall.html")
        assert data["page"] == ROUTE_SPECS_PRODUCT
        assert techspecs_product(data)["title"] == "Access Point U7 Pro Wall"


class TestSoft404:
    """The store answers 200 and renders its home page for an unknown category."""

    @pytest.mark.asyncio
    async def test_unknown_category_is_reported_not_rendered(self, monkeypatch):
        from fetchaller.ubiquiti import api as ubiquiti_api

        class _Session:
            async def get(self, url, **kwargs):
                return _Response("https://ca.store.ui.com/ca/en", _text("store_all_cameras_ca.html"))

        monkeypatch.setattr(ubiquiti_api, "get_session", lambda: _future(_Session()))
        with pytest.raises(LookupError, match="no such category"):
            await ubiquiti_api.fetch_page("https://ca.store.ui.com/ca/en/category/all-cameras")

    @pytest.mark.asyncio
    async def test_the_real_store_home_page_still_falls_through(self, monkeypatch):
        """Only a URL that *claims* a category is a soft 404."""
        from fetchaller.ubiquiti import api as ubiquiti_api

        class _Session:
            async def get(self, url, **kwargs):
                return _Response("https://ca.store.ui.com/ca/en", _text("store_home_ca.html"))

        monkeypatch.setattr(ubiquiti_api, "get_session", lambda: _future(_Session()))
        assert await ubiquiti_api.fetch_page("https://ca.store.ui.com/ca/en") is None


# ---------------------------------------------------------------------------
# Specification rendering (the U7 Pro Wall's own tree)
# ---------------------------------------------------------------------------


class TestSpecSections:
    def test_text_and_note(self):
        out = spec_sections(_u7_spec())
        assert "### Overview" in out
        assert "- WiFi Standard: WiFi 7 (With 6 GHz support)" in out

    def test_flags_render_presence_and_absence(self):
        """Absent must be visible: 'no 6 GHz radio' differs from 'unstated'."""
        out = spec_sections(_u7_spec())
        assert "- Zero-Wait DFS: —" in out
        assert "- Band Steering: ✓" in out
        assert "- Real-Time Spectral Analysis: — (For enhanced channel selection)" in out

    def test_groups_nest_children_by_parent_id(self):
        out = spec_sections(_u7_spec())
        mimo = out.index("- **MIMO**")
        assert out[mimo + 1 : mimo + 4] == [
            "  - 6 GHz: 2 x 2 (DL/UL MU-MIMO)",
            "  - 5 GHz: 2 x 2 (DL/UL MU-MIMO)",
            "  - 2.4 GHz: 2 x 2 (DL/UL MU-MIMO)",
        ]
        # A row that is not part of a group stays at the top level.
        assert "- Max. BSSIDs: 8 per Radio" in out

    def test_multiline_values_stay_readable(self):
        out = spec_sections(_u7_spec())
        row = out.index("- Operating Frequency: (For worldwide, it depends on the regulatory region)")
        assert out[row + 1 : row + 3] == ["  US/CA:", "  2400 - 2472 MHz"]
        dimensions = out.index("- Dimensions:")
        assert out[dimensions + 1 : dimensions + 3] == ["  150 x 103 x 36 mm", '  (5.9 x 4.1 x 1.4")']

    def test_compare_grid_is_skipped_on_a_product(self):
        """The Overview-typed grid duplicates the visible Overview section."""
        out = spec_sections(_u7_spec())
        assert "### Grid overview" not in out
        assert "- Spatial Streams: 6" in out
        assert "- Spatial Streams: 6 Streams" not in out

    def test_badges_read_only_the_grid(self):
        assert spec_badges(_u7_spec()) == [
            "6 Streams", "2.5 GbE", "MLO Support", "6/5/2.4 GHz", "WiFi 7", "Wall Mount", "300+ connected devices",
        ]

    def test_empty_spec_renders_nothing(self):
        assert spec_sections({}) == []
        assert spec_sections(None) == []


# ---------------------------------------------------------------------------
# Price and availability
# ---------------------------------------------------------------------------


class TestPriceLine:
    def test_surcharge_is_named_and_the_charged_price_leads(self):
        assert price_line(_product("store_u7_pro_wall_ca.html")) == "296.00 CAD (base 269.00 CAD + Memory surcharge)"

    def test_zero_decimal_currency_is_not_divided_by_100(self):
        """jp.store.ui.com prices in whole yen: 37167 is ¥37,167, not ¥371.67."""
        assert price_line(_product("store_u7_pro_wall_jp.html")) == "37,167 JPY (base 33,727 JPY + Memory surcharge)"

    def test_multi_variant_price_says_it_is_the_lowest(self):
        """minDisplayPrice is the minimum; bare, it reads as the price. The Flex Mini is 39/119/189 CAD."""
        assert price_line(_product("store_usw_flex_mini_ca.html")) == "from 39.00 CAD"

    def test_variants_at_one_price_are_not_hedged(self):
        """The G2 Reader Pro's two variants both cost 57,273 JPY, with no surcharge."""
        assert price_line(_product("store_ua_g2_pro_jp.html")) == "57,273 JPY"


class TestAvailability:
    def test_available(self):
        assert availability(_product("store_u7_pro_wall_ca.html")) == "Available"

    def test_sold_out_reports_dates(self):
        product = _category_product("store_category_wifi_wall_ca.html", "U6 Extender")
        assert availability(product) == "SoldOut, since 2026-11-12, restock 2026-12-30"

    def test_restock_date_is_shown(self):
        product = _category_product("store_category_all_wifi_jp.html", "U7 Long-Range")
        assert availability(product) == "SoldOut, restock 2027-02-04"

    def test_missing_restock_date_is_said(self):
        product = _category_product("store_category_wifi_wall_ca.html", "AC Mesh")
        assert availability(product) == (
            "UAP-AC-M-US: SoldOut, since 2026-11-23, no restock date given; "
            "UAP-AC-M-5-US: SoldOut, no restock date given"
        )

    def test_multiple_variants_are_labelled(self):
        product = _category_product("store_category_wifi_wall_ca.html", "UniFi Express 7")
        assert availability(product) == (
            "UX7-3-US: SoldOut, since 2026-11-17, restock 2027-01-13; UX7-2-US: Available; UX7-US: Available"
        )


# ---------------------------------------------------------------------------
# Page rendering
# ---------------------------------------------------------------------------


class TestRenderProduct:
    def _out(self) -> str:
        data = _next("store_u7_pro_wall_ca.html")
        return render_product(store_product(data), page_props(data), U7_PRO_WALL_CA)

    def test_renders_price_specs_and_documents(self):
        out = self._out()
        assert out.startswith(
            "# Access Point U7 Pro Wall\n\n"
            "**SKU:** U7-Pro-Wall | **Family:** Unifi | **Store:** CA\n"
            "**Price:** 296.00 CAD (base 269.00 CAD + Memory surcharge)\n"
            "**Availability:** Available"
        )
        assert "## Technical specifications\n### Overview" in out
        assert "- Spatial Streams: 6" in out
        assert "- 2.5G PoE+ Adapter (30W) — 27.00 CAD" in out
        assert "- Installation Guide: https://ui.com/qig/u7-pro-wall" in out
        assert out.endswith(f"Source: {U7_PRO_WALL_CA}")

    def test_description_html_is_flattened(self):
        out = self._out()
        assert "<p>" not in out
        assert "Wall-mounted WiFi 7 AP with 6 spatial streams and 6 GHz support" in out

    def test_key_features_lose_their_icons(self):
        out = self._out()
        assert "## Key features\n- WiFi 7 with 6 GHz support\n- 6 spatial streams" in out
        assert "wifi7.svg" not in out


class TestRenderCategory:
    def _wifi_wall(self) -> str:
        data = _next("store_category_wifi_wall_ca.html")
        return render_category(store_category_products(data), page_props(data), WIFI_WALL_CA)

    def test_renders_the_named_group_with_badges(self):
        out = self._wifi_wall()
        assert out.startswith("# Ubiquiti Store — WiFi Wall\n\n7 products\n")
        assert (
            "- **U7 Pro Wall** (U7-Pro-Wall) — 296.00 CAD (base 269.00 CAD + Memory surcharge) | Available"
            " | 2.5 GbE, MLO Support, 6/5/2.4 GHz, WiFi 7, Wall Mount"
        ) in out

    def test_sibling_groups_are_named_not_expanded(self):
        out = self._wifi_wall()
        assert "Sibling categories in this payload:" in out
        assert "- WiFi Outdoor (8) — https://ca.store.ui.com/ca/en/category/wifi-outdoor" in out
        # The flagship group's products are named only by count.
        assert "**U7 Pro Max**" not in out

    def test_store_links_keep_the_products_segment(self):
        assert f"  {WIFI_WALL_CA}/products/u7-pro-wall" in self._wifi_wall()

    def test_techspecs_links_omit_the_stores_products_segment(self):
        """techspecs hangs a slug straight off its category; `products/` 404s."""
        out = render_techspecs_category(
            techspecs_groups(_next("techspecs_wifi.html")), "https://techspecs.ui.com/unifi/wifi"
        )
        assert out.startswith("# Ubiquiti Tech Specs — UniFi / WiFi\n\n49 products\n")
        assert "## WiFi Enterprise (5)" in out
        assert "- **E7 Audience** (E7-Audience-US)\n  https://techspecs.ui.com/unifi/wifi/e7-audience-us" in out
        assert "/products/" not in out

    def test_unknown_category_lists_everything(self):
        """``all-wifi`` names no sub-category, so every group is shown under its own heading."""
        data = _next("store_category_all_wifi_jp.html")
        out = render_category(
            store_category_products(data), page_props(data), "https://jp.store.ui.com/jp/en/category/all-wifi"
        )
        assert out.startswith("# Ubiquiti Store — All WiFi\n\n23 products\n")
        assert "## WiFi Flagship (10)" in out
        assert "## WiFi Bridging (2)" in out
        assert "Sibling categories" not in out


# ---------------------------------------------------------------------------
# Installation guides
# ---------------------------------------------------------------------------


class TestGuideDiscovery:
    def test_modern_runtime_declares_its_pages(self):
        found = discover(_text("qig_u7_pro_wall.html"), U7_GUIDE)
        assert found["title"] == "U7 Pro Wall"
        assert found["description"] == "How to install and set up U7 Pro Wall; Set up your U7-Pro-Wall for the first time."
        assert found["pages"] == [
            ("index", "index-e9pqUsSS.js"), ("A", "A-e9pqUsSS.js"), ("B", "B-e9pqUsSS.js"), ("C", "C-e9pqUsSS.js"),
        ]

    def test_legacy_runtime_is_recovered_from_css_and_build_hash(self):
        found = discover(_text("qig_u6_pro.html"), "https://dl.ui.com/qig/u6-pro/")
        assert found["title"] == "U6 Professional"
        assert found["pages"] == [("index", "index-33MUgxJ6.js")] + [
            (page, f"{page}-33MUgxJ6.js") for page in "ABCDE"
        ]

    def test_missing_guide_is_not_an_empty_guide(self):
        """dl.ui.com bounces an unknown slug to techspecs.ui.com's home page, with HTTP 200."""
        with pytest.raises(GuideNotFoundError):
            discover(_text("qig_not_found.html"), "https://techspecs.ui.com/")

    def test_base_gains_a_trailing_slash(self):
        found = discover(_text("qig_u7_pro_wall.html"), "https://dl.ui.com/qig/u7-pro-wall")
        assert found["base"] == U7_GUIDE


class TestAssetUrl:
    def test_resolves_against_the_guide_directory(self):
        assert (
            asset_url("https://dl.ui.com/qig/u7-pro-wall/", "A-x.js")
            == "https://dl.ui.com/qig/u7-pro-wall/A-x.js"
        )

    def test_refuses_to_leave_ui_com(self):
        with pytest.raises(ValueError, match="off ui.com"):
            asset_url("https://dl.ui.com/qig/x/", "https://evil.example/a.js")


def _first_node(node, test):
    """Depth-first search of a parsed asset tree."""
    if isinstance(node, list) and node and isinstance(node[0], str):
        if test(node):
            return node
        for child in node[2] if len(node) > 2 and isinstance(node[2], list) else []:
            found = _first_node(child, test)
            if found is not None:
                return found
    return None


class TestAssetParsing:
    def test_bare_identifier_keys_are_accepted(self):
        """The literal is JS, not JSON: `viewBox:` has no quotes, `"xmlns:xlink":` has."""
        tree = parse_asset(_text(U7_INDEX_ASSET))
        assert tree[0] == "index"
        assert tree[1][:2] == ["div", {"data-page": "index"}]
        svg = tree[1][2][0]
        assert svg[1]["viewBox"] == "0 0 320 519.26"
        assert svg[1]["xmlns:xlink"] == "http://www.w3.org/1999/xlink"

    def test_text_nodes_and_numbers(self):
        tree = parse_asset(_text(U7_INDEX_ASSET))
        style = _first_node(tree[1], lambda n: n[0] == "style")
        assert style[2][0][0] == 0
        assert style[2][0][1].startswith(".st0{fill:none;stroke:#006FFF;stroke-width:2.6;")
        # A group with no attributes is registered as `["g",0,[...]]`.
        assert _first_node(tree[1], lambda n: n[0] == "g" and n[1] == 0) is not None

    def test_unpaired_surrogate_is_dropped_not_kept(self):
        """Hostile input: a lone surrogate escape would make the parsed text unencodable."""
        tree = parse_asset('!function(t,s,c){}({},(function(t){return t}),["A",["g",{d:"a\\ud800b"},[]]])')
        tree[1][1]["d"].encode("utf-8")  # would raise if the surrogate survived

    def test_unparsable_asset_returns_none(self):
        assert parse_asset("not an asset at all") is None


class TestReadPage:
    def test_links_are_extracted_without_parsing_path_data(self):
        texts, links = read_page(_text(U6_B_ASSET))
        assert texts == []
        assert links == [
            "https://www.youtube.com/watch?v=Oja-PE0fFew",
            "https://account.ui.com/mysupport",
            "https://help.ui.com/hc/en-us/categories/6583256751383",
            "https://play.google.com/store/apps/details?id=com.ubnt.easyunifi",
            "https://apps.apple.com/us/app/unifi-network/id1057750338",
            "https://youtu.be/v4SwAB5fhaE?t=121",
        ]

    def test_illustrator_id_suffix_is_stripped_from_links(self):
        """u6-pro ships its video link with Illustrator's export id stuck on the end."""
        js = _text(U6_B_ASSET)
        assert "watch?v=Oja-PE0fFew_00000132791733571700852050000017163782674405169838_" in js
        _texts, links = read_page(js)
        assert links[0] == "https://www.youtube.com/watch?v=Oja-PE0fFew"
        assert not any("_00000" in link for link in links)

    def test_stylesheets_are_not_mistaken_for_content(self):
        js = _text(U7_INDEX_ASSET)
        texts, _links = read_page(js, parse_asset(js))
        assert texts == []


class TestPageSvg:
    def test_modern_wrapper(self):
        svg = page_svg(parse_asset(_text(U7_INDEX_ASSET)))
        assert svg.startswith('<?xml version="1.0" encoding="UTF-8"?><svg version="1.1"')
        assert 'viewBox="0 0 320 519.26"' in svg

    def test_legacy_top_level_svg(self):
        """Older guides register the <svg> directly, with no <div> wrapper."""
        tree = parse_asset(_text(U6_B_ASSET))
        assert tree[1][0] == "svg"
        assert 'viewBox="0 0 320 5266.98"' in page_svg(tree)

    def test_class_styles_are_inlined(self):
        """MuPDF ignores CSS selectors; without inlining every shape renders black."""
        svg = page_svg(parse_asset(_text(U7_INDEX_ASSET)))
        assert (
            '<polygon class="st1" points="219.33,207.76 214.22,210.47'
            in svg
        )
        polygon = svg[svg.index('<polygon class="st1" points="219.33,207.76') :]
        polygon = polygon[: polygon.index("/>")]
        assert 'style="fill:none;stroke:#FFFFFF;stroke-width:0.1667;stroke-linejoin:round;stroke-miterlimit:10;"' in polygon

    def test_inline_style_wins_over_the_class(self):
        """Class declarations go first so the element's own style still overrides."""
        svg = page_svg(parse_asset(_text(U7_INDEX_ASSET)))
        assert (
            '<rect id="" x="109.25" y="471.1" class="st50" width="101.25" height="19.16" fill="transparent" '
            'style="opacity:0;fill:#212125;fill: transparent; stroke: transparent; opacity: 0;"/>'
        ) in svg

    def test_attribute_values_are_escaped(self):
        """Hostile input: markup in an attribute value must not break out of the SVG."""
        tree = parse_asset('!function(t,s,c){}({},(function(t){return t}),["A",["svg",{title:"a<b&c\\""},[]]])')
        assert 'title="a&lt;b&amp;c&quot;"' in page_svg(tree)

    def test_non_svg_payload(self):
        assert page_svg(None) is None


class TestPaintReferences:
    """MuPDF implements no gradients: every `fill:url(#…)` would paint black.

    The u6-pro page B asset carries 52 gradients and 333 paint references to ids defined nowhere.
    """

    GRADIENT = "SVGID_00000085231225996334814770000001525756637493264806_"
    DANGLING = "SVGID_00000082368507794713818520000011629884194868589715_"
    CLIP = "SVGID_00000039111602030001787250000013781465400149152186_"

    def _svg(self) -> str:
        return page_svg(parse_asset(_text(U6_B_ASSET)))

    def test_gradient_becomes_its_average_stop_colour(self):
        js = _text(U6_B_ASSET)
        assert f'style:"fill:none;stroke:url(#{self.GRADIENT});stroke-miterlimit:10;"' in js
        svg = self._svg()
        assert f"url(#{self.GRADIENT})" not in svg
        assert '<path style="fill:none;stroke:#007CFF;stroke-miterlimit:10;" d="M139.79,5049.95' in svg

    def test_dangling_reference_paints_none_per_spec(self):
        """These guides reference ids that exist nowhere; SVG 1.1 says `none`."""
        assert f".st640{{fill:url(#{self.DANGLING});}}" in _text(U6_B_ASSET)
        svg = self._svg()
        assert ".st640{fill:none;}" in svg
        assert self.DANGLING not in svg

    def test_structural_references_are_never_rewritten(self):
        """clip-path/mask point at geometry, not paint, even when the id is defined nowhere."""
        assert self._svg().count(f"clip-path:url(#{self.CLIP})") == _text(U6_B_ASSET).count(
            f"clip-path:url(#{self.CLIP})"
        ) == 2

    def test_gradients_referenced_from_a_class_rule_are_flattened(self):
        svg = self._svg()
        assert not any(f"url(#{gid})" in svg for gid in self._gradient_ids())
        # Every u6-pro class rule names an undefined id; the u7-pro-wall index
        # page's .st10 names a defined gradient, whose stops are #007AFF.
        js = _text(U7_INDEX_ASSET)
        assert ".st10{fill:none;stroke:url(#SVGID_1_);stroke-width:1;" in js
        u7 = page_svg(parse_asset(js))
        assert ".st10{fill:none;stroke:#007AFF;stroke-width:1;stroke-miterlimit:10;stroke-dasharray:3,4;}" in u7
        assert "url(#SVGID_1_)" not in u7

    def _gradient_ids(self) -> list[str]:
        tree = parse_asset(_text(U6_B_ASSET))
        ids: list[str] = []

        def walk(node):
            if isinstance(node, list) and node and isinstance(node[0], str):
                if node[0] in ("linearGradient", "radialGradient") and isinstance(node[1], dict):
                    ids.append(node[1]["id"])
                for child in node[2] if len(node) > 2 and isinstance(node[2], list) else []:
                    walk(child)

        walk(tree[1])
        assert len(ids) == 52
        return ids


class TestRenderGuide:
    def _data(self, texts=()):
        return {
            "title": "U7 Pro Wall",
            "description": "How to install and set up U7 Pro Wall",
            "source": "https://dl.ui.com/qig/u7-pro-wall/",
            "dropped_pages": 0,
            "links": ["https://help.ui.com/hc/en-us/categories/123"],
            "pages": [
                {"id": "index", "svg": "<svg/>", "texts": list(texts), "links": []},
                {"id": "A", "svg": "<svg/>", "texts": [], "links": []},
            ],
        }

    def test_states_plainly_that_there_is_no_text(self):
        out = render_guide(self._data())
        assert "no machine-readable text" in out
        assert "2 pages: index, A" in out
        assert "https://help.ui.com/hc/en-us/categories/123" in out

    def test_a_text_layer_is_shown_when_it_exists(self):
        out = render_guide(self._data(texts=["Step 1"]))
        assert "- Step 1" in out
        assert "no machine-readable text" not in out

    def test_unreconstructed_pages_are_reported(self):
        data = self._data()
        data["pages"][1]["svg"] = None
        out = render_guide(data)
        assert "1 page(s) could not be reconstructed: A" in out


class TestFetchGuideResilience:
    """One unreachable asset must cost that page, never the whole guide."""

    @pytest.mark.asyncio
    async def test_a_failing_asset_does_not_cancel_its_siblings(self, monkeypatch):
        import wafer

        from fetchaller.ubiquiti import manual

        class _Session:
            async def get(self, url, **kwargs):
                if url == U7_GUIDE:
                    return _Response(url, _text("qig_u7_pro_wall.html"))
                if url == U7_GUIDE + "index-e9pqUsSS.js":
                    return _Response(url, _text(U7_INDEX_ASSET))
                raise wafer.WaferError("transport blew up")

        monkeypatch.setattr(manual.api, "get_session", lambda: _future(_Session()))
        data = await manual.fetch_guide(U7_GUIDE)
        by_id = {p["id"]: p for p in data["pages"]}
        assert by_id["index"]["svg"].startswith('<?xml version="1.0" encoding="UTF-8"?><svg')
        assert [(p, by_id[p]["svg"], by_id[p]["error"]) for p in "ABC"] == [
            (p, None, "WaferError") for p in "ABC"
        ]

    @pytest.mark.asyncio
    async def test_a_missing_guide_is_named_by_the_url_asked_for(self, monkeypatch):
        """dl.ui.com bounces an unknown slug to techspecs.ui.com; the error must not send the reader there."""
        from fetchaller.ubiquiti import manual

        class _Session:
            async def get(self, url, **kwargs):
                return _Response("https://techspecs.ui.com/", _text("qig_not_found.html"))

        monkeypatch.setattr(manual.api, "get_session", lambda: _future(_Session()))
        with pytest.raises(GuideNotFoundError, match=r"no installation guide published at https://dl\.ui\.com/qig/definitely-not-real/"):
            await manual.fetch_guide("https://dl.ui.com/qig/definitely-not-real/")

    @pytest.mark.asyncio
    async def test_transport_failure_is_reported_not_raised(self, monkeypatch):
        import wafer

        from fetchaller.ubiquiti import manual

        class _Session:
            async def get(self, url, **kwargs):
                raise wafer.WaferError("nope")

        monkeypatch.setattr(manual.api, "get_session", lambda: _future(_Session()))
        result = await manual.download_manual("https://ui.com/qig/u7-pro-wall")
        assert "error" in result
        assert "WaferError" in result["error"]


class TestSafeSlug:
    @pytest.mark.parametrize(
        "value,expected",
        [
            ("u7-pro-wall", "u7-pro-wall"),
            ("../../etc/passwd", "etc-passwd"),
            ("U7 Pro Wall", "u7-pro-wall"),
            ("", "guide"),
            ("///", "guide"),
        ],
    )
    def test_never_escapes_its_directory(self, value, expected):
        result = safe_slug(value)
        assert result == expected
        assert "/" not in result and ".." not in result
