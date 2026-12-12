"""PC Express lookups using trimmed real answers: No Frills 3787 (2026-12-06: ``search_upc``, ``kefir``, ``butter``,
``pc_kefir``, ``yasso``) and Loblaws 1050 (2026-12-10: ``search_ean``, ``samyang``). Each request test sends the
request its answer was recorded for (banner, store and day)."""

import asyncio
import json
import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, call
from uuid import UUID

import pytest
import wafer

from fetchaller.food import loblaw
from fetchaller.food._base import SourceError
from fetchaller.food.models import Nutrient
from fetchaller.food.render import render_record
from fetchaller.food.upc import parse_barcode
from fetchaller.ratelimit import DomainRateLimiter

FIXTURES = Path(__file__).parent / "fixtures" / "food"
UPC = "065684116157"


def fixture(name):
    return json.loads((FIXTURES / f"loblaw_{name}.json").read_text())


def response(data, status=200, challenge=None, retry_after=None):
    return SimpleNamespace(text=json.dumps(data), status_code=status, challenge_type=challenge, retry_after=retry_after)


@pytest.fixture(autouse=True)
def transport(monkeypatch):
    factory = MagicMock()
    monkeypatch.setattr(wafer, "SyncSession", factory)
    monkeypatch.setattr(loblaw.pcexpress_limiter, "_backoff_until", 0.0)
    return factory.return_value.__enter__.return_value.request


@pytest.mark.parametrize(
    ("barcode", "search", "product", "term", "banner", "store", "origin", "day"),
    [
        ("00065684116157", "search_upc", "kefir", "06568411615", "nofrills", "3787", "https://www.nofrills.ca", 6),
        ("8801073142312", "search_ean", "samyang", "880107314231", "loblaw", "1050", "https://www.loblaws.ca", 10),
    ],
)
async def test_two_paced_requests_match_the_banner(barcode, search, product, term, banner, store, origin, day,
                                                  monkeypatch, transport):
    item = fixture(product)
    transport.side_effect = [response(fixture(search)), response(item)]
    monkeypatch.setattr(loblaw, "_now", lambda: datetime(2026, 12, day, 17, tzinfo=UTC))  # noon in Ontario
    wait = AsyncMock()
    monkeypatch.setattr(loblaw.pcexpress_limiter, "wait", wait)
    record = await loblaw.find_record(parse_barcode(barcode), banner)
    assert record.upc == (UPC if product == "kefir" else barcode)
    assert record.gtin14 == item["gtin"]
    assert record.source == "loblaw"
    assert record.source_ids == {"code": item["code"], "articleNumber": item["articleNumber"], "uom": "EA",
                                 "banner": banner, "storeId": store}
    if product == "samyang":
        assert record.allergens_text == "Contains: Wheat, Milk, Soy."
    assert wait.await_count == 2
    for invocation in wafer.SyncSession.call_args_list:
        assert invocation.kwargs["embed"] == "xhr"
        assert invocation.kwargs["embed_origin"] == origin
        assert invocation.kwargs["max_retries"] == invocation.kwargs["max_rotations"] == 0
    headers = {
        "x-apikey": "C1xujSegT5j3ap3yexJjqhOfELwGKYvz", "Site-Banner": banner,
        "Business-User-Agent": "PCXWEB", "x-loblaw-tenant-id": "ONLINE_GROCERIES",
        "Origin-Session-Header": "B", "x-application-type": "Web", "x-channel": "web", "x-preview": "false",
        "Accept-Language": "en", "Accept": "application/json, text/plain, */*", "Content-Type": "application/json",
    }
    cart_id = transport.call_args_list[0].kwargs["json"]["cartId"]
    assert UUID(cart_id).version == 4
    query = {"lang": "en", "date": f"{day:02d}122026", "pickupType": "STORE", "storeId": store, "banner": banner}
    url = "https://api.pcexpress.ca/pcx-bff/api/v1/products"
    assert transport.call_args_list == [
        call("POST", url + "/search", headers=headers,
             json={**query, "pagination": {"from": 0, "size": 48}, "cartId": cart_id,
                   "pcId": False, "offerType": "ALL", "term": term}),
        call("GET", url + "/" + item["code"], headers=headers, params=query),
    ]


def test_kefir_label_reads_quantities_and_removes_known_placeholders():
    record = loblaw.record_from_product(fixture("kefir"), parse_barcode(UPC), "nofrills")
    assert (record.name, record.brand, record.size) == ("1% Kefir, Plain", "Liberte", "1 l")
    assert (record.serving_size, record.serving_grams, record.calories) == ("¾ cup (188 ml)", None, 80)
    assert record.label_complete and record.ingredients == fixture("kefir")["ingredients"]
    assert record.nutrients == [
        Nutrient("Fat", 2, "g", 3), Nutrient("Saturated fat", 1, "g", None), Nutrient("Trans fat", 0.1, "g", None),
        Nutrient("Saturated + Trans fat", None, "", 6), Nutrient("Cholesterol", 10, "mg", None),
        Nutrient("Sodium", 100, "mg", 4), Nutrient("Carbohydrate", 8, "g", None), Nutrient("Fibre", 0, "g", 0),
        Nutrient("Sugars", 7, "g", 7), Nutrient("Protein", 7, "g", None), Nutrient("Potassium", 300, "mg", 6),
        Nutrient("Calcium", 250, "mg", 19), Nutrient("Iron", 0.1, "mg", 1), Nutrient("Vitamin D", 1.5, "µg", 7),
    ]


def test_butter_reports_gram_serving_and_genuine_zero_macros():
    item = fixture("butter")
    record = loblaw.record_from_product(item, parse_barcode(item["gtin"]), "nofrills")
    assert (record.serving_size, record.serving_grams) == ("10 g", 10)
    assert record.nutrient("Carbohydrate") == Nutrient("Carbohydrate", 0, "g", 0)
    assert record.nutrient("Protein") == Nutrient("Protein", 0, "g", None)
    assert record.label_complete


def test_french_ingredients_preserved_with_note():
    item = fixture("pc_kefir")
    record = loblaw.record_from_product(item, parse_barcode(item["gtin"]), "nofrills")
    assert record.ingredients == item["ingredients"]
    assert record.label_complete and any("French" in note for note in record.notes)


def test_a_product_with_no_label_fields_still_yields_a_record():
    # No Frills 3787, 2026-12-06: Yasso's record has null ingredients and null nutritionFacts
    item = fixture("yasso")
    record = loblaw.record_from_product(item, parse_barcode(item["gtin"]), "nofrills")
    # "Label complete" is the Nutrition Facts alone; missing ingredients are said on their own.
    assert record.label_complete is False and record.calories is None and record.serving_size is None
    assert record.nutrient("Fat").amount is None and record.ingredients is None
    text = render_record(record)
    assert "Loblaw gives no Nutrition Facts" in text and "Loblaw gives no ingredients for this item." in text


async def test_queued_caller_fails_fast_when_first_gets_429(monkeypatch, virtual_clock):
    first_sending = asyncio.Event()
    respond = asyncio.Event()
    calls = 0

    async def fake_to_thread(fn, *args, **kwargs):
        nonlocal calls
        calls += 1
        first_sending.set()
        await respond.wait()
        return response({}, 429, retry_after=45)

    real_limiter = DomainRateLimiter(min_interval=5.0, jitter=(0.0, 0.0))
    monkeypatch.setattr(loblaw, "pcexpress_limiter", real_limiter)
    monkeypatch.setattr(loblaw.asyncio, "to_thread", fake_to_thread)
    bc = parse_barcode(UPC)

    start = time.monotonic()
    async with asyncio.timeout(1):
        first = asyncio.create_task(loblaw.find_record(bc))
        await first_sending.wait()
        second = asyncio.create_task(loblaw.find_record(bc))
        await asyncio.sleep(0.02)  # virtual: the second caller reaches the limiter first
        respond.set()
        with pytest.raises(SourceError, match="HTTP 429"):
            await first
        with pytest.raises(SourceError, match="on hold after HTTP 429"):
            await second
    assert time.monotonic() - start < 0.5
    assert calls == 1


async def test_deadline_caps_sync_session_timeout_and_fails_when_exhausted(transport, monkeypatch):
    # the lookup No Frills 3787 answered on 2026-12-06: its search, then the product it found
    monkeypatch.setattr(loblaw, "_now", lambda: datetime(2026, 12, 6, 17, tzinfo=UTC))
    transport.side_effect = [response(fixture("search_upc")), response(fixture("kefir"))]
    bc = parse_barcode(UPC)

    await loblaw.find_record(bc, deadline=time.monotonic() + 8.0)
    passed_timeout = wafer.SyncSession.call_args.kwargs["timeout"]
    assert 1.0 <= passed_timeout <= 8.0

    transport.reset_mock()
    with pytest.raises(SourceError, match="out of time"):
        await loblaw.find_record(bc, deadline=time.monotonic() + 1.0)
    assert transport.call_count == 0
