"""Kellogg's Canada (wkkellogg.ca Yext smartLabel) offline fixture tests.

kellogg_frosted_flakes.json is smartLabel's real answer for Frosted Flakes (2026-12-07): fr-CA, en-US and en-CA docs.
kellogg_smartlabel_scan_*.json are smartLabel's answers to an unfiltered read (``limit=50``, no GTIN) on 2026-12-10,
its first page (apple_jacks) and second page (kashi_go_cup, bear_naked), each cut to one label's docs: Apple Jacks
(en-US only), Kashi GO Mixed Berry Crunch FS Cup (fr-CA, en-US, en-CA) and Bear Naked Maple Pecan Crumble Granola
(fr-CA, en-US). No GTIN was asked for, so they are read with ``select_doc`` and ``record_from_doc``, never answered to
a lookup. The 429 below is a status-only answer (no body): it carries nothing of the site's.
"""

import asyncio
import json
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
import wafer

from fetchaller.food import kellogg
from fetchaller.food._base import SourceError
from fetchaller.food.models import Nutrient
from fetchaller.food.render import render_record
from fetchaller.food.sites._maker import SAT_TRANS_NOTE
from fetchaller.food.upc import parse_barcode
from fetchaller.ratelimit import DomainRateLimiter

FIXTURES = Path(__file__).parent / "fixtures" / "food"
FF_UPC = "059724101487"
FF_GTIN14 = "00059724101487"


def fixture(name: str) -> dict:
    return json.loads((FIXTURES / f"kellogg_{name}.json").read_text())


def response(data, status: int = 200, challenge=None, retry_after=None):
    text = data if isinstance(data, str) else json.dumps(data)
    return SimpleNamespace(text=text, status_code=status, challenge_type=challenge, retry_after=retry_after)


@pytest.fixture(autouse=True)
def transport(monkeypatch):
    factory = MagicMock()
    monkeypatch.setattr(wafer, "SyncSession", factory)
    monkeypatch.setattr(kellogg.yext_limiter, "_backoff_until", 0.0)
    return factory.return_value.__enter__.return_value.get


# --- URL construction & headers -----------------------------------------------


@pytest.mark.parametrize(
    ("raw_upc", "expected_gtin14"),
    [
        ("59724101487", FF_GTIN14),
        (FF_UPC, FF_GTIN14),
        (FF_GTIN14, FF_GTIN14),
        ("00064100108226", "00064100108226"),
        ("4006381333931", "04006381333931"),
    ],
)
def test_smartlabel_url_uses_14_digit_gtin(raw_upc, expected_gtin14):
    url = kellogg.smartlabel_url(parse_barcode(raw_upc))
    assert url == (
        "https://cdn.yextapis.com/v2/accounts/me/content/smartLabel"
        f"?api_key={kellogg.YEXT_PUBLIC_API_KEY}&v=20250103&c_GTINListContent={expected_gtin14}"
    )


async def test_find_record_sends_headers_and_paced_session(monkeypatch, transport):
    transport.return_value = response(fixture("frosted_flakes"))
    wait = AsyncMock()
    monkeypatch.setattr(kellogg.yext_limiter, "wait", wait)
    record = await kellogg.find_record(parse_barcode(FF_UPC))
    assert record is not None and record.source == "kellogg"
    wait.assert_awaited_once()
    kwargs = wafer.SyncSession.call_args.kwargs
    assert kwargs["max_retries"] == 0 and kwargs["max_rotations"] == 0
    assert kwargs["follow_redirects"] is False
    assert transport.call_args.args == (kellogg.smartlabel_url(parse_barcode(FF_UPC)),)
    assert transport.call_args.kwargs["headers"] == {
        "Accept": "application/json",
        "Origin": "https://www.wkkellogg.ca",
        "Referer": "https://www.wkkellogg.ca/",
    }


def test_yext_limiter_is_zeroed_by_conftest():
    assert kellogg.yext_limiter._min_interval == 0.0
    assert kellogg.yext_limiter._jitter_max == 0.0


# --- locale selection & fixture field mapping ---------------------------------


def test_select_doc_picks_en_ca_and_ignores_en_us():
    docs = fixture("frosted_flakes")["response"]["docs"]
    assert [d["$key"]["locale"] for d in docs] == ["fr-CA", "en-US", "en-CA"]
    selected, locale = kellogg.select_doc(docs)
    assert locale == "en-CA"
    assert selected["c_nL_Serving_Size_Description"] == "Per 1 cup"
    assert selected["c_nL_Allergen_Information_Complete"] == "Contains: Barley."


def test_select_doc_falls_back_to_fr_ca_and_refuses_en_us_only():
    # Bear Naked Maple Pecan Crumble's label has a fr-CA doc and no en-CA one; Apple Jacks' has only en-US
    selected, locale = kellogg.select_doc(fixture("smartlabel_scan_bear_naked")["response"]["docs"])
    assert locale == "fr-CA" and selected["$key"] == {"locale": "fr-CA", "primary_key": "2080179144"}
    record = kellogg.record_from_doc(selected, parse_barcode("884623486188"), locale=locale, brand="Bear Naked")
    assert "Only the fr-CA smartLabel record was returned (no en-CA doc)." in record.notes
    with pytest.raises(SourceError, match="no Canadian"):
        kellogg.select_doc(fixture("smartlabel_scan_apple_jacks")["response"]["docs"])


def test_a_label_with_no_product_name_or_ingredients_is_read_and_says_so():
    # Kashi GO Mixed Berry Crunch's Canadian doc names no product and gives no ingredients; its Nutrition Facts stand.
    # The stand-in name once said "Kellogg's product" for this Kashi item.
    doc, locale = kellogg.select_doc(fixture("smartlabel_scan_kashi_go_cup")["response"]["docs"])
    record = kellogg.record_from_doc(doc, parse_barcode("018627117414"), locale=locale, brand="Kashi")
    assert record.name == "Kashi product (name not provided by smartLabel)" and record.brand == "Kashi"
    assert "Kellogg's smartLabel did not provide a product name." in record.notes
    assert record.ingredients is None and "Kellogg's gives no ingredients for this item." in record.notes
    assert (record.serving_size, record.calories, record.label_complete) == ("60 g", 210.0, True)


def test_a_canadian_record_holding_a_us_label_is_read_as_one():
    # The same Canadian doc is a US-format label: % Daily Values for carbohydrate, added sugars and protein, none for
    # sugars. The carbohydrate %DV was dropped unsaid, and the Canadian note that the saturated fat %DV covers trans
    # fat too was given, which a US label's does not.
    doc, locale = kellogg.select_doc(fixture("smartlabel_scan_kashi_go_cup")["response"]["docs"])
    record = kellogg.record_from_doc(doc, parse_barcode("018627117414"), locale=locale, brand="Kashi")
    assert record.nutrient("Carbohydrate") == Nutrient("Carbohydrate", 42.0, "g", 15.0)
    assert record.nutrient("Protein") == Nutrient("Protein", 10.0, "g", 17.0)
    assert record.nutrient("Saturated fat") == Nutrient("Saturated fat", 0.0, "g", 0.0)
    assert SAT_TRANS_NOTE not in record.notes
    assert (
        "This en-CA smartLabel record is a US-format label: it gives a % Daily Value for carbohydrate, added sugars "
        "and protein, which a Canadian label does not print, so its saturated fat % Daily Value is for saturated fat "
        "alone."
    ) in record.notes
    assert not any("does not map" in note for note in record.notes)


def test_frosted_flakes_mapping_strips_tags_and_uses_per_serving_values():
    docs = fixture("frosted_flakes")["response"]["docs"]
    en_ca, locale = kellogg.select_doc(docs)
    # c_amountPerServing says per 100g, but the values are per 38 g serving.
    assert "100g" in en_ca["c_amountPerServing"]
    record = kellogg.record_from_doc(en_ca, parse_barcode(FF_UPC), locale=locale)

    assert (record.upc, record.gtin14) == (FF_UPC, FF_GTIN14)
    assert (record.name, record.brand, record.size) == ("Frosted Flakes", "Kellogg's", None)
    assert (record.serving_size, record.serving_grams, record.calories) == ("Per 1 cup (38 g)", 38.0, 140.0)
    assert record.label_complete is True
    assert record.allergens_text == "Contains: Barley."
    assert record.source == "kellogg"
    assert record.source_ids == {
        "smartlabel_id": "Nutrition-1364184",
        "nli": "17860",
        "primary_key": "1082849541",
    }
    assert record.fetched_via == "Kellogg's Canada smartLabel (cdn.yextapis.com)"
    # HTML tags stripped (<sub>3</sub> -> 3) and double spaces collapsed.
    assert "vitamin D3" in record.ingredients
    assert "<sub>" not in record.ingredients
    assert "  " not in record.ingredients
    assert any("16 pack sizes" in note for note in record.notes)
    assert any("2025-10-05" in note for note in record.notes)

    assert record.nutrients == [
        Nutrient("Fat", 0.0, "g", 0.0),
        Nutrient("Saturated fat", 0.0, "g", 0.0),
        Nutrient("Trans fat", 0.0, "g", None),
        Nutrient("Cholesterol", 0.0, "mg", None),
        Nutrient("Sodium", 180.0, "mg", 8.0),
        Nutrient("Carbohydrate", 34.0, "g", None),
        Nutrient("Fibre", 1.0, "g", 4.0),
        Nutrient("Sugars", 14.0, "g", 14.0),
        Nutrient("Protein", 2.0, "g", None),
        Nutrient("Potassium", 40.0, "mg", 1.0),
        Nutrient("Calcium", 0.0, "mg", 0.0),
        Nutrient("Iron", 5.0, "mg", 28.0),
        Nutrient("Vitamin D", 1.5, "µg", 8.0),
        Nutrient("Thiamine", 0.75, "mg", 63.0),
        Nutrient("Riboflavin", 0.95, "mg", 73.0),
        Nutrient("Niacin", 2.0, "mg", 13.0),
        Nutrient("Vitamin B6", 0.225, "mg", 13.0),
        Nutrient("Folate", 40.0, "µg", 10.0),
        Nutrient("Pantothenate", 0.6, "mg", 12.0),
    ]

    rendered = render_record(record, tried="Kellogg's (found)")
    assert "# Frosted Flakes\n" in rendered
    assert "- **Brand:** Kellogg's\n" in rendered
    assert "- **Size:** -\n" in rendered
    assert "- **Source:** Kellogg's\n" in rendered
    assert "- **Record:** Nutrition-1364184\n" in rendered
    assert 'Per 1 cup (38 g). "-" means the source gives no value.' in rendered
    assert "| Carbohydrate | 34 g | - |\n" in rendered


def test_a_less_than_amount_is_kept_as_written_never_read_as_the_number():
    # smartLabel writes "<" as the tag <lt/>; the amount was refused as malformed and the whole label was lost
    doc = fixture("smartlabel_scan_apple_jacks")["response"]["docs"][0]
    assert doc["c_nL_Protein_Serving_Size"] == "<lt/>1 g"
    record = kellogg.record_from_doc(doc, parse_barcode(doc["c_GTINListContent"][0]), locale="en-US", wanted="en-US")
    assert record.nutrient("Protein (<1 g)") == Nutrient("Protein (<1 g)", None, "", None)
    assert record.nutrient("Protein") is None and record.label_complete is False
    assert record.nutrient("Fat") == Nutrient("Fat", 0.5, "g", 1.0)
    assert "| Protein (<1 g) | - | - |" in render_record(record, tried="Kellogg's (found)")


async def test_smartlabel_reads_manganese(transport):
    # kellogg_smartlabel_mini_wheats_brown_sugar.json: smartLabel's answer for GTIN 00064100142237 (2026-12-10)
    transport.return_value = response(fixture("smartlabel_mini_wheats_brown_sugar"))
    record = await kellogg.find_record(parse_barcode("064100142237"))
    assert record.nutrient("Manganese") == Nutrient("Manganese", 1.75, "mg", 76.0)
    assert not any("does not map" in note for note in record.notes)


async def test_vitamin_e_and_the_fibre_parts_are_label_rows(transport):
    # Special K Original's Canadian label gives Vitamin E and Kashi GO's soluble and insoluble fibre: all three were
    # left out of the table, named only in a note as fields the reader does not map
    transport.return_value = response(fixture("smartlabel_special_k"))  # its answer for GTIN 00059724101388
    record = await kellogg.find_record(parse_barcode("059724101388"))
    assert record.nutrient("Vitamin E") == Nutrient("Vitamin E", 1.5, "mg", 10.0)
    assert not any("does not map" in note for note in record.notes)
    doc, locale = kellogg.select_doc(fixture("smartlabel_scan_kashi_go_cup")["response"]["docs"])
    record = kellogg.record_from_doc(doc, parse_barcode("018627117414"), locale=locale, brand="Kashi")
    assert record.nutrient("Soluble fibre") == Nutrient("Soluble fibre", 6.0, "g", None)
    assert record.nutrient("Insoluble fibre") == Nutrient("Insoluble fibre", 4.0, "g", None)


def test_fr_ca_fallback_adds_note():
    fr_ca = fixture("frosted_flakes")["response"]["docs"][0]
    record = kellogg.record_from_doc(fr_ca, parse_barcode(FF_UPC), locale="fr-CA")
    assert record.allergens_text == "Contient : Orge."
    assert any("fr-CA" in note for note in record.notes)


async def test_queued_caller_fails_fast_when_first_gets_429(monkeypatch, virtual_clock):
    first_sending = asyncio.Event()
    respond = asyncio.Event()
    calls = 0

    async def fake_to_thread(fn, *args, **kwargs):
        nonlocal calls
        calls += 1
        first_sending.set()
        await respond.wait()
        return response("", 429, retry_after=40)

    real_limiter = DomainRateLimiter(min_interval=5.0, jitter=(0.0, 0.0))
    monkeypatch.setattr(kellogg, "yext_limiter", real_limiter)
    monkeypatch.setattr(kellogg.asyncio, "to_thread", fake_to_thread)
    bc = parse_barcode(FF_UPC)

    start = time.monotonic()
    async with asyncio.timeout(1):
        first = asyncio.create_task(kellogg.find_record(bc))
        await first_sending.wait()
        second = asyncio.create_task(kellogg.find_record(bc))
        await asyncio.sleep(0.02)  # virtual: the second caller reaches the limiter first
        respond.set()
        with pytest.raises(SourceError, match="HTTP 429"):
            await first
        with pytest.raises(SourceError, match="on hold after HTTP 429"):
            await second
    assert time.monotonic() - start < 0.5
    assert calls == 1


async def test_deadline_caps_sync_session_timeout_and_fails_when_exhausted(transport, virtual_clock):
    transport.return_value = response(fixture("frosted_flakes"))
    bc = parse_barcode(FF_UPC)

    await kellogg.find_record(bc, deadline=time.monotonic() + 7.0)
    assert wafer.SyncSession.call_args.kwargs["timeout"] == pytest.approx(7.0)  # the 7 s left, not smartLabel's own 20 s

    transport.reset_mock()
    with pytest.raises(SourceError, match="out of time"):
        await kellogg.find_record(bc, deadline=time.monotonic() + 1.0)
    assert transport.call_count == 0
