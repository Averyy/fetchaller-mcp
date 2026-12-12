"""Ahold Delhaize US banners' reader (food/ahold.py): offline, on recorded answers.

ahold_<banner>_cheerios / foodlion_* / search_nutella / search_tictac are the banners' own answers (2026-12-06; the
Food Lion garlic and Sara Lee records hold the same values in Food Lion's answers of 2026-12-10); search_upc_nutella
is Stop & Shop's answer to the reader's own UPC search (2026-12-10); stopandshop_lunchables is Stop & Shop's whole
products/info answer for product 76991 (2026-12-10); the Stop & Shop home page and profile and Food Lion's bananas
search are test_food_site_ahold.py's (2026-12-10)."""

import asyncio
import json
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
import wafer

from fetchaller.food import ahold
from fetchaller.food._base import SourceError
from fetchaller.food.models import Nutrient
from fetchaller.food.render import render_record
from fetchaller.food.upc import check_digit, parse_barcode
from fetchaller.ratelimit import DomainRateLimiter

FIXTURES = Path(__file__).parent / "fixtures" / "food"
CHEERIOS_UPC = "016000124790"
CHEERIOS_GTIN14 = "00016000124790"
CHEERIOS_KEYWORD = "1600012479"
NUTELLA_UPC = "009800895007"
NUTELLA_KEYWORD = "980089500"
TICTAC_UPC = "009800001026"
TICTAC_KEYWORD = "980000102"
GARLIC_UPC = "070969003367"
SARALEE_UPC = "072945766105"


def fixture(name: str) -> dict:
    return json.loads((FIXTURES / f"ahold_{name}.json").read_text())


def response(text: str = "", status: int = 200, challenge=None, retry_after=None):
    headers = {"retry-after": str(retry_after)} if retry_after is not None else {}
    return wafer.WaferResponse(
        status_code=status,
        headers=headers,
        url="https://stopandshop.com/",
        text=text,
        challenge_type=challenge,
    )


def json_response(data: dict, status: int = 200):
    return response(json.dumps(data), status=status)


@pytest.fixture(autouse=True)
def reset_ahold(monkeypatch):
    async_factory = MagicMock()
    async_factory.side_effect = lambda **kwargs: SimpleNamespace(get=AsyncMock(), init_kwargs=kwargs)
    monkeypatch.setattr(wafer, "AsyncSession", async_factory)
    for b in ahold.BANNERS.values():
        monkeypatch.setattr(b.limiter, "_backoff_until", 0.0)
    ahold._sessions.clear()
    ahold._session_solvers.clear()
    ahold._session_cache_dirs.clear()
    ahold._session_ready.clear()
    ahold._ready_gen.clear()
    ahold._ready_locks.clear()
    ahold._service_locations.clear()
    ahold._user_ids.clear()
    yield
    ahold._sessions.clear()
    ahold._session_solvers.clear()
    ahold._session_cache_dirs.clear()
    ahold._session_ready.clear()
    ahold._ready_gen.clear()
    ahold._ready_locks.clear()
    ahold._service_locations.clear()
    ahold._user_ids.clear()


# --- Banner table, limiters and URLs -----------------------------------------


def test_banner_table_limiters_and_urls():
    expected = {
        "stopandshop": ("https://stopandshop.com", "Stop & Shop", "US", "50000014"),
        "giantfood": ("https://giantfood.com", "Giant Food", "US", "50000351"),
        "foodlion": ("https://foodlion.com", "Food Lion", "US", "50002071"),
        "hannaford": ("https://hannaford.com", "Hannaford", "US", "50002092"),
        "giantco": ("https://giantfoodstores.com", "The GIANT Company", "US", "50000262"),
    }
    assert set(ahold.BANNERS) == set(expected)
    assert ahold.SOLVER_BANNERS == frozenset(expected)
    # Every banner has its own distinct per-host limiter, zeroed in conftest.
    assert len({id(b.limiter) for b in ahold.BANNERS.values()}) == len(expected)
    for key, (origin, label, country, loc) in expected.items():
        b = ahold.BANNERS[key]
        assert (b.origin, b.label, b.country, b.default_service_location) == (origin, label, country, loc)
        assert b.limiter._min_interval == 0.0, f"{key} limiter was not zeroed in tests/conftest.py"
        assert b.limiter._jitter_max == 0.0, f"{key} limiter jitter was not zeroed in tests/conftest.py"
        assert ahold.profile_url(key) == f"{origin}/api/v6.0/user/2/profile"
        assert ahold.search_url(key, CHEERIOS_KEYWORD) == (
            f"{origin}/api/v5.0/products/2/{loc}"
            f"?sort=bestMatch+asc&filter=&start=0&rows=20&keywords={CHEERIOS_KEYWORD}"
            "&nutrition=false&flags=true&facetExcludeFilter=true&includeOutOfStock=false"
        )
        assert ahold.product_info_url(key, 1179) == (
            f"{origin}/api/v5.0/products/info/2/{loc}/1179"
            "?extendedInfo=true&flags=true&nutrition=true&substitute=true&categoryInfo=true"
        )


# --- UPC -> stripped-keyword rule & PLU rejection ----------------------------


@pytest.mark.parametrize(
    ("raw_upc", "expected_keyword"),
    [
        # One leading zero (12-digit UPC-A, 11-digit missing leading zero, 14-digit GTIN-14)
        ("016000124790", "1600012479"),
        ("16000124790", "1600012479"),
        ("00016000124790", "1600012479"),
        # Two leading zeros (Nutella & Tic Tac)
        ("009800895007", "980089500"),
        ("009800001026", "980000102"),
        # Non-zero leading UPC-A (11-digit body unchanged)
        ("688267047305", "68826704730"),
        # 4-digit PLU padded as barcode body -> must NOT produce a matchable keyword
        # body 00000004088 has GS1 check digit 4 -> 000000040884
        ("000000040884", None),
    ],
)
def test_upc_keyword_strips_leading_zeros_and_rejects_plu_length(raw_upc, expected_keyword):
    bc = parse_barcode(raw_upc)
    assert ahold.upc_keyword(bc) == expected_keyword


def test_select_matching_hit_exact_match_and_plu_rejection():
    nutella_prods = fixture("search_nutella")["response"]["products"]
    tictac_prods = fixture("search_tictac")["response"]["products"]

    hit = ahold.select_matching_hit(nutella_prods, NUTELLA_KEYWORD, "Stop & Shop")
    assert hit is not None and hit["prodId"] == 29600 and hit["upc"] == NUTELLA_KEYWORD

    hit_tt = ahold.select_matching_hit(tictac_prods, TICTAC_KEYWORD, "Stop & Shop")
    assert hit_tt is not None and hit_tt["prodId"] == 358422 and hit_tt["upc"] == TICTAC_KEYWORD

    # Non-matching UPC returns None (clean miss).
    assert ahold.select_matching_hit(nutella_prods, "9999999999", "Stop & Shop") is None

    # Food Lion's "bananas" search (2026-12-10), in the order it came: the exact match for Mt. Olive's banana
    # pepper rings (930000102) is its ninth row, and is found there.
    bananas = fixture("foodlion_search_bananas")["response"]["products"]
    assert [p["upc"] for p in bananas].index("930000102") == 8
    assert ahold.select_matching_hit(bananas, "930000102", "Food Lion")["prodId"] == 160542

    # A produce PLU never matches: its plantains rows carry 4235.
    assert any(p["upc"] == "4235" for p in bananas)
    assert ahold.select_matching_hit(bananas, "4235", "Food Lion") is None


# --- Fixture mapping: Stop & Shop, Giant Food, Hannaford, null label, edge cases ---


def test_stopandshop_cheerios_fixture_mapping():
    product = fixture("stopandshop_cheerios")["response"]["products"][0]
    record = ahold.record_from_product(
        product,
        parse_barcode(CHEERIOS_UPC),
        banner="stopandshop",
        service_location="50000014",
    )

    assert (record.upc, record.gtin14) == (CHEERIOS_UPC, CHEERIOS_GTIN14)
    assert record.name == "Cheerios Gluten Free Honey Nut Whole Grain Oat Cereal"
    assert (record.brand, record.size) == ("Cheerios", "10.8 OZ BOX")
    assert (record.serving_size, record.serving_grams, record.calories) == ("1 CUP", None, 140.0)
    assert record.label_complete is True
    assert record.allergens_text == "Contains almond ingredients."
    assert record.ingredients.startswith("Whole Grain Oats, Sugar, Corn Starch")
    assert record.source == "stopandshop"
    assert record.source_ids == {"prodId": "1179", "serviceLocationId": "50000014", "host": "stopandshop.com"}
    assert record.fetched_via == "Stop & Shop product API (stopandshop.com)"
    assert any("US product label" in note for note in record.notes)

    assert record.nutrients == [
        Nutrient("Fat", 2.0, "g", 2.0),
        Nutrient("Saturated fat", 0.0, "g", 0.0),
        Nutrient("Trans fat", 0.0, "g", None),
        Nutrient("Polyunsaturated fat", 0.5, "g", None),
        Nutrient("Monounsaturated fat", 0.5, "g", None),
        Nutrient("Cholesterol", 0.0, "mg", 0.0),
        Nutrient("Sodium", 210.0, "mg", 9.0),
        Nutrient("Carbohydrate", 30.0, "g", 11.0),
        Nutrient("Fibre", 3.0, "g", 10.0),
        Nutrient("Sugars", 12.0, "g", None),
        Nutrient("Added sugars", 12.0, "g", 24.0),  # "G" normalized to "g"
        Nutrient("Protein", 3.0, "g", None),
        Nutrient("Vitamin D", 4.0, "µg", 20.0),  # "MCG" normalized to "µg"
        Nutrient("Calcium", 130.0, "mg", 10.0),  # implicit mg
        Nutrient("Iron", 3.6, "mg", 20.0),  # implicit mg
        Nutrient("Potassium", 150.0, "mg", 4.0),
        Nutrient("Vitamin A", None, "", 10.0),  # %DV only
        Nutrient("Vitamin C", None, "", 10.0),  # %DV only
    ]

    rendered = render_record(record, tried="Stop & Shop (found)")
    assert "- **Source:** Stop & Shop\n" in rendered
    assert "- **Record:** 1179\n" in rendered
    assert "| Calories | 140 | - |\n" in rendered
    assert "| Vitamin D | 4 µg | 20% |\n" in rendered
    assert "| Vitamin A | - | 10% |\n" in rendered


def test_giantfood_and_hannaford_fixtures_match_stopandshop_label():
    sns_rec = ahold.record_from_product(
        fixture("stopandshop_cheerios")["response"]["products"][0], banner="stopandshop"
    )
    gf_rec = ahold.record_from_product(
        fixture("giantfood_cheerios")["response"]["products"][0], banner="giantfood"
    )
    hf_rec = ahold.record_from_product(
        fixture("hannaford_cheerios")["response"]["products"][0], banner="hannaford"
    )

    for rec, key, host, label in (
        (gf_rec, "giantfood", "giantfood.com", "Giant Food"),
        (hf_rec, "hannaford", "hannaford.com", "Hannaford"),
    ):
        assert (rec.upc, rec.gtin14) == (CHEERIOS_UPC, CHEERIOS_GTIN14)
        assert rec.source == key
        assert rec.fetched_via == f"{label} product API ({host})"
        assert rec.calories == sns_rec.calories == 140.0
        assert rec.nutrients == sns_rec.nutrients
        assert rec.ingredients == sns_rec.ingredients
        assert rec.allergens_text == sns_rec.allergens_text


def test_partial_fiber_pct_without_amount_stays_null_never_zero_filled():
    product = fixture("foodlion_saralee")["response"]["products"][0]
    rec = ahold.record_from_product(product, parse_barcode(SARALEE_UPC), banner="foodlion")
    assert rec.label_complete is True
    fibre = rec.nutrient("Fibre")
    assert fibre == Nutrient("Fibre", None, "g", 3.0)
    assert "Contains wheat, soy" in (rec.allergens_text or "")
    assert "Made in a bakery" in (rec.allergens_text or "")


def test_null_label_and_nutrition_show_false_yield_incomplete_record_not_error():
    # Real Food Lion garlic fixture: nutritionShow=False even though partial USDA floats exist.
    garlic = fixture("foodlion_garlic_no_label")["response"]["products"][0]
    rec = ahold.record_from_product(garlic, parse_barcode(GARLIC_UPC), banner="foodlion")
    assert rec.label_complete is False
    assert rec.serving_size is None
    assert rec.calories is None
    assert all(n.amount is None and n.percent_dv is None for n in rec.nutrients)
    assert any("no Nutrition Facts" in note for note in rec.notes)

    rendered = render_record(rec)
    assert "- **Label complete:** no (" in rendered
    assert "Food Lion gives no Nutrition Facts for this item." in rendered


def test_warnings_keep_the_allergen_sentence_and_drop_the_rest():
    # Stop & Shop's Lunchables product 76991 (products/info, 2026-12-10): its warnings run three sentences together
    # with no space after the first stop; only the allergen sentence is the allergen statement
    product = fixture("stopandshop_lunchables")["response"]["products"][0]
    assert product["extendedInfo"]["warnings"].startswith("Contains: milk, wheat, soy.Do not microwave! Keep Kids Safe")
    rec = ahold.record_from_product(product, parse_barcode("044700103203"), banner="stopandshop")
    assert rec.allergens_text == "Contains: milk, wheat, soy."


# --- Real limiter fail-fast and deadline timeout cap -------------------------


def _recorded(url: str):
    """Stop & Shop's own recorded home page and guest profile (2026-12-10), or None for an API call."""
    if url == "https://stopandshop.com/":
        return response((FIXTURES / "ahold_stopandshop_home.html").read_text())
    if "/profile" in url:
        return json_response(fixture("stopandshop_profile"))
    return None


async def test_a1_queued_caller_fails_fast_when_first_gets_429(monkeypatch, virtual_clock):
    first_sending = asyncio.Event()
    respond = asyncio.Event()
    search_calls = 0

    async def fake_get(url, **kwargs):
        nonlocal search_calls
        if (page := _recorded(url)) is not None:
            return page
        search_calls += 1
        first_sending.set()
        await respond.wait()
        raise wafer.RateLimited(url, retry_after=40)

    monkeypatch.setattr(wafer, "AsyncSession", MagicMock(return_value=SimpleNamespace(get=fake_get)))
    solver = object()
    # Warm the session first so concurrent searches queue on the limiter, not _ready_locks.
    await ahold._ensure_ready("stopandshop", solver)

    real_limiter = DomainRateLimiter(min_interval=5.0, jitter=(0.0, 0.0))
    monkeypatch.setitem(ahold.BANNERS, "stopandshop", replace(ahold.BANNERS["stopandshop"], limiter=real_limiter))
    bc = parse_barcode(CHEERIOS_UPC)

    start = time.monotonic()
    async with asyncio.timeout(1):
        first = asyncio.create_task(ahold.find_record(bc, "stopandshop", browser_solver=solver))
        await first_sending.wait()
        second = asyncio.create_task(ahold.find_record(bc, "stopandshop", browser_solver=solver))
        await asyncio.sleep(0.02)  # virtual: the second caller reaches the limiter first
        respond.set()
        with pytest.raises(SourceError, match="HTTP 429"):
            await first
        with pytest.raises(SourceError, match="on hold after HTTP 429"):
            await second
    assert time.monotonic() - start < 0.5
    assert search_calls == 1


async def test_a3_deadline_caps_timeout_and_fails_before_sending(monkeypatch):
    # The search for Nutella's UPC body is Stop & Shop's answer to it (keywords=980089500, 2026-12-10: one hit);
    # the product call after its hit gets no answer in time.
    async def get(url, **kwargs):
        if (page := _recorded(url)) is not None:
            return page
        if "keywords=980089500" in url:
            return json_response(fixture("search_upc_nutella"))
        raise wafer.WaferTimeout(url, kwargs["timeout"])

    session_get = AsyncMock(side_effect=get)
    monkeypatch.setattr(wafer, "AsyncSession", MagicMock(return_value=SimpleNamespace(get=session_get)))
    solver = object()
    await ahold._ensure_ready("stopandshop", solver)
    session_get.reset_mock()

    bc = parse_barcode(NUTELLA_UPC)
    with pytest.raises(SourceError, match="got no answer"):
        await ahold.find_record(bc, "stopandshop", browser_solver=solver, deadline=time.monotonic() + 14.0)
    timeouts = [c.kwargs["timeout"] for c in session_get.await_args_list]
    assert len(timeouts) == 2 and all(1.0 <= t <= 14.0 for t in timeouts)

    session_get.reset_mock()
    with pytest.raises(SourceError, match="out of time"):
        await ahold.find_record(bc, "stopandshop", browser_solver=solver, deadline=time.monotonic() + 1.0)
    session_get.assert_not_awaited()


@pytest.mark.parametrize(
    ("body", "is_rejected"),
    [
        # 5-digit organic produce PLUs (93000-94999) rejected
        ("00000093000", True),
        ("00000094011", True),
        ("00000094999", True),
        # Adjacent 5-digit non-PLU values allowed
        ("00000092999", False),
        ("00000095000", False),
    ],
)
def test_b5_five_digit_organic_plu_guard(body, is_rejected):
    bc = parse_barcode(body + str(check_digit(body)))
    kw = ahold.upc_keyword(bc)
    if is_rejected:
        assert kw is None
    else:
        assert kw == body.lstrip("0")
