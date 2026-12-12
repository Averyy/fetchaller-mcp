"""Kroger (US) product page reader (food/kroger.py): offline, on recorded fixtures.

kroger_cheerios_state / kroger_fredmeyer_cheerios: product records captured 2026-12-06, cut to the members the
reader reads (no store; the label's drawn HTML, which it does not read, left out).
kroger_reader_honeynut.html: the page the reader's own request (www.kroger.com/p/x/0001600012479, plain wafer, no
store cookie) read on 2026-12-10, cut to its <h1> and its state script, which keeps the site's bytes and escaping
and only the product record's members the reader reads (no store). kroger_site_product_honeynut.html and
kroger_site_category_fruit.html are test_food_site_kroger.py's pages, read through fetchaller's default store."""

import asyncio
import json
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
import wafer

from fetchaller.food import kroger
from fetchaller.food._base import SourceError
from fetchaller.food.models import Nutrient
from fetchaller.food.render import render_record
from fetchaller.food.upc import parse_barcode
from fetchaller.ratelimit import DomainRateLimiter

FIXTURES = Path(__file__).parent / "fixtures" / "food"
CHEERIOS_UPC = "016000275263"
CHEERIOS_GTIN14 = "00016000275263"
CHEERIOS_ID13 = "0001600027526"


def fixture(name: str) -> dict:
    return json.loads((FIXTURES / f"kroger_{name}.json").read_text())


def response(text: str, status: int = 200, challenge=None, retry_after=None):
    headers = {"retry-after": str(retry_after)} if retry_after is not None else {}
    return wafer.WaferResponse(
        status_code=status,
        headers=headers,
        url="https://www.kroger.com/",
        text=text,
        challenge_type=challenge,
    )


@pytest.fixture(autouse=True)
def transport(monkeypatch):
    sync_factory = MagicMock()
    monkeypatch.setattr(wafer, "SyncSession", sync_factory)
    async_factory = MagicMock()
    async_factory.side_effect = lambda **kwargs: SimpleNamespace(get=AsyncMock(), init_kwargs=kwargs)
    monkeypatch.setattr(wafer, "AsyncSession", async_factory)
    for b in kroger.BANNERS.values():
        monkeypatch.setattr(b.limiter, "_backoff_until", 0.0)
    kroger._sessions.clear()
    kroger._session_solvers.clear()
    kroger._session_cache_dirs.clear()
    yield sync_factory.return_value.__enter__.return_value.get
    kroger._sessions.clear()
    kroger._session_solvers.clear()
    kroger._session_cache_dirs.clear()


# --- URL & 13-digit ID construction -------------------------------------------


@pytest.mark.parametrize(
    ("raw_upc", "expected_id", "expected_url"),
    [
        # Leading-zero UPC-A (12 digits and 11 digits missing leading zero)
        ("016000275263", "0001600027526", "https://www.kroger.com/p/x/0001600027526"),
        ("16000275263", "0001600027526", "https://www.kroger.com/p/x/0001600027526"),
        ("00016000275263", "0001600027526", "https://www.kroger.com/p/x/0001600027526"),
        # Double leading-zero UPC-A
        ("006410015894", "0000641001589", "https://www.kroger.com/p/x/0000641001589"),
        # Non-zero leading UPC-A
        ("757528028268", "0075752802826", "https://www.kroger.com/p/x/0075752802826"),
        # EAN-13
        ("4006381333931", "0400638133393", "https://www.kroger.com/p/x/0400638133393"),
    ],
)
def test_kroger_id_and_url_construction(raw_upc, expected_id, expected_url):
    bc = parse_barcode(raw_upc)
    assert kroger.kroger_id(bc) == expected_id
    assert kroger.product_url(bc) == expected_url


# --- fixture mapping (Kroger + Fred Meyer) ------------------------------------


def test_kroger_cheerios_fixture_mapping():
    state = fixture("cheerios_state")
    data = kroger.product_from_state(state, CHEERIOS_ID13)
    assert data is not None
    record = kroger.record_from_product(data, parse_barcode(CHEERIOS_UPC))

    assert (record.upc, record.gtin14) == (CHEERIOS_UPC, CHEERIOS_GTIN14)
    assert (record.name, record.brand, record.size) == ("General Mills Cheerios™ Cereal", "Cheerios", "8.9 oz")
    assert (record.serving_size, record.serving_grams, record.calories) == ("1 1/2 cup", None, 140.0)
    assert record.label_complete is True
    assert record.allergens_text == "Contains Oats. Free from Cereals and Their Derivatives."
    assert "\n" not in record.ingredients
    assert "Preserve Freshness. Vitamins and Minerals: Calcium Carbonate" in record.ingredients
    assert record.source == "kroger"
    assert record.source_ids == {"kroger_id": CHEERIOS_ID13, "product_id": "1000033635", "host": "www.kroger.com"}
    assert record.fetched_via == "Kroger product page (www.kroger.com)"
    assert any("US product label" in note for note in record.notes)
    assert any("Unprepared" in note and "Prepared (1 1/2 cup with 3/4 cup skim milk)" in note for note in record.notes)

    assert record.nutrients == [
        Nutrient("Fat", 2.5, "g", 3.0),
        Nutrient("Saturated fat", 0.5, "g", 3.0),
        Nutrient("Trans fat", 0.0, "g", None),
        Nutrient("Polyunsaturated fat", 1.0, "g", None),
        Nutrient("Monounsaturated fat", 1.0, "g", None),
        Nutrient("Cholesterol", 0.0, "mg", 0.0),
        Nutrient("Sodium", 190.0, "mg", 8.0),
        Nutrient("Carbohydrate", 29.0, "g", 10.0),
        Nutrient("Fibre", 4.0, "g", 15.0),
        Nutrient("Soluble fibre", 2.0, "g", None),
        Nutrient("Sugars", 2.0, "g", None),
        Nutrient("Added sugars", 1.0, "g", 2.0),
        Nutrient("Protein", 5.0, "g", None),
        Nutrient("Vitamin D", 4.0, "µg", 20.0),
        Nutrient("Calcium", 130.0, "mg", 10.0),
        Nutrient("Iron", 12.6, "mg", 70.0),
        Nutrient("Potassium", 250.0, "mg", 6.0),
        Nutrient("Folic acid", 45.0, "µg", None),
    ]

    rendered = render_record(record, tried="Kroger (found)")
    assert "- **Source:** Kroger\n" in rendered
    assert f"- **Record:** {CHEERIOS_ID13}\n" in rendered
    assert 'Per 1 1/2 cup. "-" means the source gives no value.' in rendered


def test_fred_meyer_fixture_matches_kroger_label():
    fm_data = fixture("fredmeyer_cheerios")
    kr_data = fixture("cheerios_state")["calypso"]["domains"]["products"][CHEERIOS_ID13]["data"]
    fm_rec = kroger.record_from_product(fm_data)
    kr_rec = kroger.record_from_product(kr_data)
    assert (fm_rec.upc, fm_rec.gtin14) == (CHEERIOS_UPC, CHEERIOS_GTIN14)
    assert fm_rec.calories == kr_rec.calories == 140.0
    assert fm_rec.nutrients == kr_rec.nutrients
    assert fm_rec.ingredients == kr_rec.ingredients
    assert fm_rec.allergens_text == kr_rec.allergens_text


# --- transport, misses, errors, 429 holds, explicit-only wiring ---------------


async def test_find_record_uses_paced_session(monkeypatch, transport):
    transport.return_value = response((FIXTURES / "kroger_reader_honeynut.html").read_text())
    wait = AsyncMock()
    monkeypatch.setattr(kroger.kroger_limiter, "wait", wait)
    record = await kroger.find_record(parse_barcode("016000124790"))
    assert record is not None and record.source == "kroger" and record.upc == "016000124790"
    wait.assert_awaited_once()
    kwargs = wafer.SyncSession.call_args.kwargs
    assert kwargs["max_retries"] == 0 and kwargs["max_rotations"] == 0
    assert kwargs["follow_redirects"] is False
    assert transport.call_args.args == ("https://www.kroger.com/p/x/0001600012479",)


def test_kroger_limiter_is_zeroed_by_conftest():
    for name, banner in kroger.BANNERS.items():
        assert banner.limiter._min_interval == 0.0, f"{name} limiter was not zeroed in tests/conftest.py"
        assert banner.limiter._jitter_max == 0.0, f"{name} limiter jitter was not zeroed in tests/conftest.py"


def test_banner_table_and_urls():
    bc = parse_barcode(CHEERIOS_UPC)
    expected = {
        "kroger": ("https://www.kroger.com", "Kroger", "US", False),
        "fredmeyer": ("https://www.fredmeyer.com", "Fred Meyer", "US", True),
        "harristeeter": ("https://www.harristeeter.com", "Harris Teeter", "US", True),
        "ralphs": ("https://www.ralphs.com", "Ralphs", "US", True),
        "kingsoopers": ("https://www.kingsoopers.com", "King Soopers", "US", True),
    }
    assert set(kroger.BANNERS) == set(expected)
    assert kroger.SOLVER_BANNERS == frozenset({"fredmeyer", "harristeeter", "ralphs", "kingsoopers"})
    # Every banner has its own distinct per-host limiter.
    assert len({id(b.limiter) for b in kroger.BANNERS.values()}) == len(expected)
    for key, (origin, label, country, needs_solver) in expected.items():
        b = kroger.BANNERS[key]
        assert (b.origin, b.label, b.country, b.needs_solver) == (origin, label, country, needs_solver)
        assert kroger.product_url(bc, key) == f"{origin}/p/x/{CHEERIOS_ID13}"


async def test_queued_caller_fails_fast_when_first_gets_429(monkeypatch, virtual_clock):
    first_sending = asyncio.Event()
    respond = asyncio.Event()
    calls = 0

    async def fake_get(url, **kwargs):
        nonlocal calls
        calls += 1
        first_sending.set()
        await respond.wait()
        raise wafer.RateLimited(url, retry_after=30)

    real_limiter = DomainRateLimiter(min_interval=5.0, jitter=(0.0, 0.0))
    monkeypatch.setitem(kroger.BANNERS, "fredmeyer", replace(kroger.BANNERS["fredmeyer"], limiter=real_limiter))
    monkeypatch.setattr(wafer, "AsyncSession", MagicMock(return_value=SimpleNamespace(get=fake_get)))
    bc = parse_barcode(CHEERIOS_UPC)
    solver = object()

    start = time.monotonic()
    async with asyncio.timeout(1):
        first = asyncio.create_task(kroger.find_record(bc, "fredmeyer", browser_solver=solver))
        await first_sending.wait()
        second = asyncio.create_task(kroger.find_record(bc, "fredmeyer", browser_solver=solver))
        await asyncio.sleep(0.02)  # virtual: the second caller reaches the limiter first
        respond.set()
        with pytest.raises(SourceError, match="HTTP 429"):
            await first
        with pytest.raises(SourceError, match="on hold after HTTP 429"):
            await second
    assert time.monotonic() - start < 0.5
    assert calls == 1


async def test_deadline_caps_solver_timeout_and_fails_when_exhausted(monkeypatch):
    # a banner read through the browser solver; the answer is a bare status: only the time it was given is read
    session_get = AsyncMock(return_value=response("", 404))
    monkeypatch.setattr(wafer, "AsyncSession", MagicMock(return_value=SimpleNamespace(get=session_get)))
    bc = parse_barcode("016000275645")
    solver = object()

    with pytest.raises(SourceError, match="HTTP 404"):
        await kroger.find_record(bc, "harristeeter", browser_solver=solver, deadline=time.monotonic() + 12.0)
    passed_timeout = session_get.await_args.kwargs["timeout"]
    assert 1.0 <= passed_timeout <= 12.0

    session_get.reset_mock()
    with pytest.raises(SourceError, match="out of time"):
        await kroger.find_record(bc, "harristeeter", browser_solver=solver, deadline=time.monotonic() + 1.0)
    session_get.assert_not_awaited()


def test_a_record_with_no_nutrition_is_an_incomplete_label_not_an_error():
    # kroger.com/pl/fresh-fruit/06111, 2026-12-10 (test_food_site_kroger.py's category_fruit page): the raspberries'
    # record carries no nutrition member at all, as recorded
    state = kroger.extract_state((FIXTURES / "kroger_site_category_fruit.html").read_text())
    data = kroger.product_from_state(state, "0003338321000")
    assert "nutrition" not in data
    rec = kroger.record_from_product(data)
    assert (rec.upc, rec.name, rec.size) == ("033383210001", "Fresh Red Raspberries - 6 OZ Clamshell", "6 oz")
    assert rec.label_complete is False and rec.calories is None and rec.serving_size is None
    assert all(n.amount is None and n.percent_dv is None for n in rec.nutrients)
    assert "Kroger gives no Nutrition Facts for this item." in rec.notes
    assert "Kroger gives no ingredients for this item." in rec.notes
    assert "- **Label complete:** no (serving size, calories, fat, carbohydrate, protein not given)" in render_record(rec)


def test_preparation_state_prefers_unprepared_when_the_label_lists_prepared_first():
    # kroger.com, 2026-12-10: Honey Nut Cheerios' label lists "Prepared" (with milk) before "Unprepared"
    state = kroger.extract_state((FIXTURES / "kroger_site_product_honeynut.html").read_text())
    data = kroger.product_from_state(state, "0001600012479")
    rec = kroger.record_from_product(data)
    assert (rec.serving_size, rec.calories) == ("1 cup", 140.0)
    assert any("shown for Unprepared (1 cup)" in n and "Prepared (with 3/4 cup skim milk)" in n for n in rec.notes)
