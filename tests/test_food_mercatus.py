"""Mercatus family (Save-On-Foods, Overwaitea sisters, ShopRite) offline fixture tests.

Fixtures tests/fixtures/food/mercatus_{saveon,shoprite}_*.json are product-page states recorded from the sites and
cut to the label fields. The pages the reader is served are real pages, trimmed (the page's own doctype, head
opening, title, body and state script; the state cut to product, active store and product-error flag, members
dropped, never rewritten; after it, the script's own ``window.__GROWTHBOOK_FEATURE_FLAGS__`` cut to its ``status``,
``__NONCE__`` and ``REQUEST_ID``), captured with plain wafer as the reader asks for them: ``mercatus_page_saveon_cheerios``
(www.saveonfoods.com/product/x-id-00065633132818, 2026-12-07), ``mercatus_page_saveon_miss``
(www.saveonfoods.com/product/x-id-00012345678905, 2026-12-06) and ``mercatus_page_shoprite_cheerios``
(www.shoprite.com/product/x-id-00016000275263, 2026-12-06). ``shoprite_site_store116_page.html`` is ShopRite's own
store page (/sm/pickup/rsid/116, 2026-12-09), trimmed the same way, its product state cut to sku and name.
"""

import json
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
import wafer

from fetchaller.food import mercatus
from fetchaller.food._base import SourceError
from fetchaller.food.models import Nutrient
from fetchaller.food.render import render_record
from fetchaller.food.upc import parse_barcode

FIXTURES = Path(__file__).parent / "fixtures" / "food"
CHEERIOS_UPC = "065633132818"
SHOPRITE_CHEERIOS_UPC = "016000275263"


def fixture(name: str) -> dict:
    return json.loads((FIXTURES / f"mercatus_{name}.json").read_text())


def page_html(name: str) -> str:
    """A recorded page (trimmed real page), as the site sent it."""
    return (FIXTURES / f"{name}.html").read_text(encoding="utf-8")


def response(text: str, status: int = 200, challenge=None, retry_after=None):
    return SimpleNamespace(text=text, status_code=status, challenge_type=challenge, retry_after=retry_after)


@pytest.fixture(autouse=True)
def transport(monkeypatch):
    factory = MagicMock()
    monkeypatch.setattr(wafer, "SyncSession", factory)
    for limiter in mercatus._LIMITERS.values():
        monkeypatch.setattr(limiter, "_backoff_until", 0.0)
    return factory.return_value.__enter__.return_value.get


# --- URL construction & HTML state extraction ----------------------------------


@pytest.mark.parametrize(
    ("banner", "raw_upc", "expected_url"),
    [
        ("saveon", "65633132818", "https://www.saveonfoods.com/product/x-id-00065633132818"),
        ("saveon", "065633132818", "https://www.saveonfoods.com/product/x-id-00065633132818"),
        ("urbanfare", "065633132818", "https://www.urbanfare.com/product/x-id-00065633132818"),
        ("pricesmart", "4710304301098", "https://www.pricesmartfoods.com/product/x-id-04710304301098"),
        ("qualityfoods", "00060466161080", "https://www.qualityfoods.com/product/x-id-00060466161080"),
        ("shoprite", "016000275263", "https://www.shoprite.com/product/x-id-00016000275263"),
    ],
)
def test_product_url_uses_14_digit_gtin(banner, raw_upc, expected_url):
    assert mercatus.product_url(banner, parse_barcode(raw_upc)) == expected_url


def test_a_page_that_is_not_a_product_is_an_error_and_a_miss_is_none():
    # ShopRite's store page carries an empty product with pdpError false: a page that is not a product, never a miss.
    store_page = mercatus.extract_state(page_html("shoprite_site_store116_page"), "ShopRite")
    with pytest.raises(SourceError, match="empty product state without pdpError"):
        mercatus.product_from_state(store_page, "ShopRite")
    miss = mercatus.extract_state(page_html("mercatus_page_saveon_miss"), "Save-On-Foods")
    assert mercatus.product_from_state(miss, "Save-On-Foods") is None


# --- fixture record mapping ----------------------------------------------------


def test_saveon_cheerios_fixture_mapping():
    product = fixture("saveon_cheerios")["product"]
    record = mercatus.record_from_product(product, "saveon", parse_barcode(CHEERIOS_UPC))
    assert (record.upc, record.gtin14) == (CHEERIOS_UPC, "00065633132818")
    assert (record.name, record.brand, record.size) == (
        "General Mills - Cheerios Cereal", "General Mills", "350 g",
    )
    assert (record.serving_size, record.serving_grams, record.calories) == ("Per 1 cup", None, 100.0)
    assert record.label_complete is True
    assert record.ingredients == product["ingredients"]
    assert record.allergens_text == "Contains: OAT INGREDIENTS."
    assert record.source == "saveon"
    assert record.source_ids == {"sku": "00065633132818", "host": "www.saveonfoods.com"}
    assert record.fetched_via == "Save-On-Foods product page (www.saveonfoods.com)"
    assert "Price is per store and left out; label is the same across Overwaitea banners." in record.notes
    assert record.nutrients == [
        Nutrient("Fat", 2.0, "g", 3.0),
        Nutrient("Saturated fat", 0.4, "g", 2.0),
        Nutrient("Trans fat", 0.0, "g", None),
        Nutrient("Cholesterol", 0.0, "mg", None),
        Nutrient("Sodium", 170.0, "mg", 7.0),
        Nutrient("Carbohydrate", 20.0, "g", None),
        Nutrient("Fibre", 3.0, "g", 12.0),
        Nutrient("Sugars", 1.0, "g", None),
        Nutrient("Protein", 4.0, "g", None),
        Nutrient("Calcium", None, "", 4.0),
        Nutrient("Iron", None, "", 30.0),
        Nutrient("Vitamin A", None, "", 0.0),
        Nutrient("Vitamin C", None, "", 0.0),
    ]
    rendered = render_record(record, tried="Save-On-Foods (found)")
    assert "- **Source:** Save-On-Foods\n" in rendered
    assert "- **Record:** 00065633132818\n" in rendered
    assert 'Per 1 cup. "-" means the source gives no value.' in rendered
    assert "Per Per 1 cup" not in rendered


def test_saveon_wine_gums_keeps_truncated_serving_with_note_and_ignores_contains_no_wine():
    product = fixture("saveon_wine_gums")["product"]
    record = mercatus.record_from_product(product, "saveon", parse_barcode("057700215425"))
    assert (record.name, record.brand, record.size) == ("Maynards - Wine Gums", "Maynards", "1 kg")
    assert (record.serving_size, record.serving_grams, record.calories) == ("Per 9 piec", None, 140.0)
    assert record.label_complete is True
    assert record.allergens_text is None  # "CONTAINS NO WINE." is not an allergen statement
    assert any("truncate" in note and "Per 9 piec" in note for note in record.notes)
    assert record.nutrient("Fat") == Nutrient("Fat", 0.0, "g", 0.0)
    assert record.nutrient("Carbohydrate") == Nutrient("Carbohydrate", 32.0, "g", None)
    assert record.nutrient("Sugars") == Nutrient("Sugars", 19.0, "g", None)
    assert record.nutrient("Protein") == Nutrient("Protein", 3.0, "g", None)


def test_saveon_muffins_parses_each_size_and_uppercase_gram_serving():
    product = fixture("saveon_muffins")["product"]
    record = mercatus.record_from_product(product, "saveon", parse_barcode("020466000000"))
    assert record.size == "4 each"
    assert (record.serving_size, record.serving_grams, record.calories) == ("Per 3.5 OZ (100 G)", 100.0, 360.0)
    assert record.label_complete is True
    assert record.allergens_text is None  # "CONTAINS 2% OR LESS..." is not an allergen statement
    assert not any("truncate" in note for note in record.notes)


def test_an_in_store_bakery_sku_is_no_upc_and_its_shape_is_named():
    # Save-On's banana nut muffins ("Fresh baked in store", 2026-12-06): SKU 00020466000000 is laid out
    # 0002IIII00000C, the in-store bakery code, and passes the check digit by construction. Looked up or read, no UPC
    # and no GTIN-14.
    product = fixture("saveon_muffins")["product"]
    for barcode in (parse_barcode("020466000000"), None):
        record = mercatus.record_from_product(product, "saveon", barcode)
        assert (record.upc, record.gtin14) == ("", "")
        assert [n for n in record.notes if "0002IIII00000C" in n] == [
            "SKU 00020466000000 is an in-store bakery code, laid out 0002IIII00000C (UPC-A 02IIII00000C: item "
            "0466, a zeroed price, a check digit), not a UPC."
        ]


def test_saveon_artichoke_empty_profile_is_incomplete_record_not_error():
    product = fixture("saveon_artichoke")["product"]
    record = mercatus.record_from_product(product, "saveon")
    assert record.name == "Artichokes - Large"
    assert record.size == "1 each"
    assert (record.serving_size, record.serving_grams, record.calories) == (None, None, None)
    assert record.ingredients is None
    assert record.label_complete is False
    assert all(n.amount is None and n.percent_dv is None for n in record.nutrients)
    assert any("no Nutrition Facts" in note for note in record.notes)
    assert any("no ingredients" in note for note in record.notes)
    rendered = render_record(record)
    assert "- **Label complete:** no (serving size, calories, fat, carbohydrate, protein not given)\n" in rendered
    assert "Save-On-Foods gives no Nutrition Facts for this item." in rendered


def test_saveon_centrum_empty_profile_with_valid_gtin():
    product = fixture("saveon_centrum")["product"]
    record = mercatus.record_from_product(product, "saveon", parse_barcode("062107084703"))
    assert (record.upc, record.gtin14) == ("062107084703", "00062107084703")
    assert record.name == "Centrum - Multivitamin for Women"
    assert record.size == "90 each"
    assert record.label_complete is False
    assert record.calories is None and record.ingredients is None


def test_shoprite_cheerios_maps_all_29_nutrients_and_ignores_extra_profiles():
    product = fixture("shoprite_cheerios")["product"]
    record = mercatus.record_from_product(product, "shoprite", parse_barcode(SHOPRITE_CHEERIOS_UPC))
    assert (record.upc, record.gtin14) == (SHOPRITE_CHEERIOS_UPC, "00016000275263")
    assert record.name == "General Mills Cheerios Toasted Whole Grain Oat Cereal, 8.9 oz"
    assert (record.brand, record.size) == ("Cheerios", "8.9 oz")
    assert record.serving_size == "Per recommended serving 1 ¹/₂ cup (39g) (age 4+ years) Cheerios"
    assert record.serving_grams == 39.0
    assert record.calories == 140.0
    assert record.label_complete is True
    assert record.allergens_text == "Contains: Oats."
    assert record.source == "shoprite"
    assert record.source_ids == {"sku": "00016000275263", "host": "www.shoprite.com"}
    assert any("US product label" in note for note in record.notes)
    # 29 keys in nutritionProfiles['nutrition']: calories + 28 nutrients.
    assert len(record.nutrients) == 28
    assert record.nutrient("Fat") == Nutrient("Fat", 2.5, "g", 3.0)
    assert record.nutrient("Added sugars") == Nutrient("Added sugars", 1.0, "g", 2.0)
    assert record.nutrient("Potassium") == Nutrient("Potassium", 250.0, "mg", 6.0)
    assert record.nutrient("Vitamin D") == Nutrient("Vitamin D", 2.0, "µg", 10.0)
    assert record.nutrient("Iron") == Nutrient("Iron", 12.6, "mg", 70.0)
    assert record.nutrient("Folic acid") == Nutrient("Folic acid", 45.0, "µg", None)
    assert record.nutrient("Phosphorus") == Nutrient("Phosphorus", None, "mg", 10.0)
    assert record.nutrient("Zinc") == Nutrient("Zinc", None, "mg", 20.0)


# --- transport, misses, errors, 429 holds, auto wiring -------------------------


@pytest.mark.parametrize(
    ("banner", "page", "upc", "expected_host"),
    [
        ("saveon", "mercatus_page_saveon_cheerios", CHEERIOS_UPC, "www.saveonfoods.com"),
        ("shoprite", "mercatus_page_shoprite_cheerios", SHOPRITE_CHEERIOS_UPC, "www.shoprite.com"),
    ],
)
async def test_find_record_uses_banner_host_and_paced_session(
    banner, page, upc, expected_host, monkeypatch, transport,
):
    transport.return_value = response(page_html(page))
    wait = AsyncMock()
    monkeypatch.setattr(mercatus._LIMITERS[banner], "wait", wait)
    record = await mercatus.find_record(parse_barcode(upc), banner)
    assert record is not None and record.source == banner
    assert record.source_ids["host"] == expected_host
    wait.assert_awaited_once()
    kwargs = wafer.SyncSession.call_args.kwargs
    assert kwargs["max_retries"] == 0 and kwargs["max_rotations"] == 0
    assert kwargs["follow_redirects"] is False
    assert transport.call_args.args == (f"https://{expected_host}/product/x-id-{parse_barcode(upc).gtin14}",)


def test_all_mercatus_limiters_are_zeroed_by_conftest():
    for name, limiter in mercatus._LIMITERS.items():
        assert limiter._min_interval == 0.0, f"{name} limiter was not zeroed in tests/conftest.py"
        assert limiter._jitter_max == 0.0, f"{name} limiter jitter was not zeroed in tests/conftest.py"


async def test_deadline_caps_sync_session_timeout_and_fails_when_exhausted(transport, virtual_clock):
    # Save-On's real answer for x-id-00012345678905 (2026-12-06): a miss.
    transport.return_value = response(page_html("mercatus_page_saveon_miss"))
    bc = parse_barcode("012345678905")

    assert await mercatus.find_record(bc, "saveon", deadline=time.monotonic() + 6.5) is None
    assert wafer.SyncSession.call_args.kwargs["timeout"] == pytest.approx(6.5)

    transport.reset_mock()
    with pytest.raises(SourceError, match="out of time"):
        await mercatus.find_record(bc, "saveon", deadline=time.monotonic() + 1.0)
    assert transport.call_count == 0

