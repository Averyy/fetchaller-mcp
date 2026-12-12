"""Sobeys and IGA Algolia client: the request, answer handling and record normalisation.

Fixtures in tests/fixtures/food/ are real answers captured with plain wafer, trimmed to one hit (promotions and
highlight blocks dropped). ``sobeys_find_*.json`` are Sobeys' answers to ``find_hit``'s own request for the code a
test asks (2026-12-10); the other ``sobeys_*.json`` and ``iga_*.json`` (2026-12-06) are read only as records.
sobeys_label_hits.json holds real store-0320 hits read on 2026-12-09 (a soy beverage, an orange juice, a sugar-free
gum, a granola bar and a chocolate), images and promotions dropped. algolia_404_unknown_index.json is Sobeys' app's
answer (status and body) to a query naming an index it does not have, and site_sobeys_sweep_hits.json two whole hits
read on 2026-12-10 (tests/test_food_site_sobeys.py), both 2026-12-10.
"""

import asyncio
import json
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
import wafer

from fetchaller.food import _base, algolia, label
from fetchaller.food._base import SourceError
from fetchaller.food.algolia import IGA, SOBEYS
from fetchaller.food.models import Nutrient
from fetchaller.food.upc import parse_barcode
from fetchaller.ratelimit import DomainRateLimiter

FIXTURES = Path(__file__).parent / "fixtures" / "food"


def _text(name: str) -> str:
    return (FIXTURES / name).read_text()


def _resp(text: str, status: int = 200, challenge_type=None, retry_after=None):
    return SimpleNamespace(status_code=status, text=text, challenge_type=challenge_type, retry_after=retry_after)


def _hit(name: str) -> dict:
    return json.loads(_text(name))["results"][0]["hits"][0]


def _record(name: str, code: str, source=SOBEYS):
    return algolia.record_from_hit(_hit(name), source, parse_barcode(code))


@pytest.fixture(autouse=True)
def _no_holds(monkeypatch):
    algolia._held_until.clear()
    for source in (SOBEYS, IGA):
        monkeypatch.setattr(source.limiter, "_backoff_until", 0.0)
    yield
    algolia._held_until.clear()


class _Session:
    def __init__(self, response=None, error=None):
        self.post = AsyncMock(return_value=response, side_effect=error)


async def _find(source, code, response=None, error=None):
    session = _Session(response, error)
    with patch.object(algolia, "_get_session", AsyncMock(return_value=session)):
        hit = await algolia.find_hit(source, parse_barcode(code))
    return hit, session.post


# --- the request ---------------------------------------------------------------


@pytest.mark.asyncio
async def test_session_disables_retries_and_rotations(monkeypatch):
    monkeypatch.setattr(algolia, "_session", None)
    with patch.object(wafer, "AsyncSession") as create_session:
        assert await algolia._get_session() is create_session.return_value
    assert create_session.call_args.kwargs["max_retries"] == 0
    assert create_session.call_args.kwargs["max_rotations"] == 0
    assert create_session.call_args.kwargs["follow_redirects"] is False


@pytest.mark.asyncio
async def test_sobeys_request_is_the_sites_own_search_call():
    _, post = await _find(SOBEYS, "065633234512", _resp(_text("sobeys_find_cheerios.json")))
    args, kwargs = post.await_args
    assert args == (
        "https://acsyshf8au-dsn.algolia.net/1/indexes/*/queries"
        "?x-algolia-agent=Algolia%20for%20JavaScript%20(4.24.0)%3B%20Search%20(4.24.0)%3B%20instantsearch.js"
        "&x-algolia-api-key=fe555974f588b3e76ad0f1c548113b22&x-algolia-application-id=ACSYSHF8AU",
    )
    assert kwargs == {
        "body": '{"requests":[{"indexName":"dxp_product_en","query":"065633234512","hitsPerPage":1}]}',
        "headers": {
            "Content-Type": "text/plain",
            "Origin": "https://www.sobeys.com",
            "Referer": "https://www.sobeys.com/",
        },
        "timeout": 20,
    }


@pytest.mark.asyncio
async def test_iga_request_uses_its_own_app_key_and_origin():
    _, post = await _find(IGA, "65633234512", _resp(_text("iga_cheerios_unfiltered.json")))
    args, kwargs = post.await_args
    assert args[0].startswith("https://l0apusih50-dsn.algolia.net/1/indexes/*/queries?")
    assert args[0].endswith("&x-algolia-api-key=be95713e7e44e9480d24aaf8a1c4fc20&x-algolia-application-id=L0APUSIH50")
    # The 11-digit form finds nothing, so it is always asked for zero-padded.
    assert json.loads(kwargs["body"])["requests"][0]["query"] == "065633234512"
    assert kwargs["headers"]["Origin"] == "https://www.iga.ca"
    assert kwargs["headers"]["Referer"] == "https://www.iga.ca/"


# --- answers -------------------------------------------------------------------


@pytest.mark.asyncio
async def test_exact_upc_hit_is_returned():
    hit, _ = await _find(SOBEYS, "065633234512", _resp(_text("sobeys_find_cheerios.json")))
    assert hit["objectID"] == "1363874_EA_9677"


@pytest.mark.asyncio
async def test_clean_miss_is_none_not_an_error():
    # A Kroger store-brand UPC: Sobeys answers 200 with no hits (2026-12-10)
    hit, _ = await _find(SOBEYS, "011110029942", _resp(_text("sobeys_find_miss.json")))
    assert hit is None


@pytest.mark.asyncio
async def test_any_of_several_comma_separated_upcs_matches():
    # The cremini record lists "055742386158,056243001205"; asked for the second (2026-12-10)
    hit, _ = await _find(SOBEYS, "056243001205", _resp(_text("sobeys_find_cremini.json")))
    assert hit["articleNumber"] == "192395"


@pytest.mark.asyncio
async def test_an_error_answer_is_reported_with_algolias_message():
    # 2026-12-10: Sobeys' app answers a query for an index it does not have with 404 and its own message
    recorded = json.loads(_text("algolia_404_unknown_index.json"))
    request = {"indexName": "dxp_product_zz", "query": "cheerios", "hitsPerPage": 1}
    assert json.loads(recorded["request_body"]) == {"requests": [request]}
    session = _Session(_resp(recorded["body"], status=recorded["status"]))
    with patch.object(algolia, "_get_session", AsyncMock(return_value=session)):
        with pytest.raises(SourceError) as exc:
            await algolia.search_page(SOBEYS, request)
    assert str(exc.value) == 'Sobeys search answered HTTP 404 ("Index dxp_product_zz does not exist")'


def test_referer_403_names_the_key_restriction():
    with pytest.raises(SourceError) as exc:
        algolia.read_hits(IGA, _resp(_text("algolia_403_referer.json"), status=403))
    message = str(exc.value)
    assert 'HTTP 403 ("Method not allowed with this referer")' in message
    assert "only answers requests from https://www.iga.ca" in message
    assert "rotated" in message


@pytest.mark.asyncio
async def test_429_holds_the_source_without_sending_more():
    limited = wafer.RateLimited("https://acsyshf8au-dsn.algolia.net/1/indexes/*/queries", 30)
    with pytest.raises(SourceError, match=r"rate limited \(HTTP 429\); not asking again for 30s"):
        await _find(SOBEYS, "065633234512", error=limited)
    session = _Session(_resp(_text("sobeys_find_cheerios.json")))
    with patch.object(algolia, "_get_session", AsyncMock(return_value=session)):
        with pytest.raises(SourceError, match="answered HTTP 429 recently; not asking again for 30s"):
            await algolia.find_hit(SOBEYS, parse_barcode("065633234512"))
    session.post.assert_not_awaited()
    hit, _ = await _find(IGA, "065633234512", _resp(_text("iga_cheerios_unfiltered.json")))
    assert hit is not None  # the other source is not held


@pytest.mark.asyncio
async def test_429_is_rechecked_by_a_caller_already_in_the_limiter(monkeypatch, virtual_clock):
    first_posting = asyncio.Event()
    respond_to_first = asyncio.Event()

    async def post(*args, **kwargs):
        if first_posting.is_set():
            return _resp(_text("sobeys_find_cheerios.json"))
        first_posting.set()
        await respond_to_first.wait()
        raise wafer.RateLimited("https://acsyshf8au-dsn.algolia.net/1/indexes/*/queries", 30)

    # Real DomainRateLimiter with a 5s interval so the second caller sleeps inside wait().
    limiter = DomainRateLimiter(min_interval=5.0, jitter=(0.0, 0.0))
    source = replace(SOBEYS, limiter=limiter)
    session = SimpleNamespace(post=AsyncMock(side_effect=post))
    monkeypatch.setattr(algolia, "_get_session", AsyncMock(return_value=session))
    barcode = parse_barcode("065633234512")

    start = time.monotonic()
    async with asyncio.timeout(1):
        first = asyncio.create_task(algolia.find_hit(source, barcode))
        await first_posting.wait()
        second = asyncio.create_task(algolia.find_hit(source, barcode))
        await asyncio.sleep(0.02)  # virtual: the second caller reaches the limiter first
        respond_to_first.set()
        with pytest.raises(SourceError, match="rate limited"):
            await first
        with pytest.raises(SourceError, match="on hold after HTTP 429"):
            await second
    assert time.monotonic() - start < 0.5
    session.post.assert_awaited_once()
    assert 0 < limiter.remaining_backoff <= 30


@pytest.mark.parametrize("retry_after", [None, 0, -10])
async def test_non_positive_retry_after_defaults_to_60s(retry_after):
    limited = wafer.RateLimited("https://acsyshf8au-dsn.algolia.net/1/indexes/*/queries", retry_after)
    with pytest.raises(SourceError, match="not asking again for 60s"):
        await _find(SOBEYS, "065633234512", error=limited)
    assert 55 < SOBEYS.limiter.remaining_backoff <= 60


@pytest.mark.asyncio
async def test_deadline_caps_request_timeout_and_fails_when_exhausted(monkeypatch):
    session = _Session(_resp(_text("sobeys_find_cheerios.json")))
    monkeypatch.setattr(algolia, "_get_session", AsyncMock(return_value=session))
    barcode = parse_barcode("065633234512")

    await algolia.find_hit(SOBEYS, barcode, deadline=time.monotonic() + 7.5)
    passed_timeout = session.post.await_args.kwargs["timeout"]
    assert 1.0 <= passed_timeout <= 7.5

    session.post.reset_mock()
    with pytest.raises(SourceError, match="out of time"):
        await algolia.find_hit(SOBEYS, barcode, deadline=time.monotonic() + 1.0)
    session.post.assert_not_awaited()


def test_a_later_429_cannot_shorten_the_hold(monkeypatch):
    monkeypatch.setattr(algolia, "time", SimpleNamespace(monotonic=Mock(side_effect=[100, 110])))
    assert algolia._hold(SOBEYS, 120) == 120
    assert algolia._hold(SOBEYS, 30) == 110  # a second answer in flight cannot end the first hold early
    assert algolia._held_until[SOBEYS.key] == 220


async def test_a_hostile_retry_after_is_capped_at_an_hour():
    limited = wafer.RateLimited("https://acsyshf8au-dsn.algolia.net/1/indexes/*/queries", 10**9)
    with pytest.raises(SourceError, match="not asking again for 3600s"):
        await _find(SOBEYS, "065633234512", error=limited)


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (wafer.WaferTimeout("https://acsyshf8au-dsn.algolia.net/", 20), "no answer within 20s"),
        (wafer.ConnectionFailed("https://acsyshf8au-dsn.algolia.net/", "ECONNRESET"), "ConnectionFailed (ECONNRESET)"),
        (wafer.ChallengeDetected("akamai", "https://acsyshf8au-dsn.algolia.net/", 403), "akamai challenge"),
        (wafer.RateLimited("https://acsyshf8au-dsn.algolia.net/", 15), "rate limited"),
    ],
)
@pytest.mark.asyncio
async def test_transport_failures_are_source_errors(error, message):
    with pytest.raises(SourceError, match=message.replace("(", r"\(").replace(")", r"\)")):
        await _find(SOBEYS, "065633234512", error=error)


# --- normalisation -------------------------------------------------------------


def test_cheerios_record_keeps_nulls_unknown_and_zeros_zero():
    record = _record("sobeys_cheerios.json", "065633234512")
    assert (record.upc, record.gtin14) == ("065633234512", "00065633234512")
    assert (record.name, record.brand, record.size) == ("Cheerios Cereal Honey Nut 416 g", "Cheerios", "416 g")
    assert (record.serving_size, record.serving_grams, record.calories) == ("1 cup (37 g)", 37.0, 140.0)
    assert record.nutrient("Fat") == Nutrient("Fat", 2.0, "g", 3.0)
    # saturatedFatValuePercentage and proteinValuePercentage are null: unknown, not 0%.
    assert record.nutrient("Saturated fat").percent_dv is None
    assert record.nutrient("Protein") == Nutrient("Protein", 4.0, "g", None)
    assert record.nutrient("Trans fat").amount == 0.0
    assert record.nutrient("Saturated + Trans fat") == Nutrient("Saturated + Trans fat", 0.4, "g", 2.0)
    assert record.nutrient("Sodium") == Nutrient("Sodium", 210.0, "mg", 9.0)
    # Vitamin A and C read 0 on items with no label at all, so a 0 is not reported.
    assert record.nutrient("Vitamin A") is None and record.nutrient("Vitamin C") is None
    assert record.label_complete is True
    assert record.ingredients.startswith("Whole grain oats, Sugars (sugar, honey, golden syrup)")
    assert record.allergens_text is None
    assert record.source == "sobeys"
    assert record.source_ids == {"articleNumber": "1363874", "storeId": "0320", "objectID": "1363874_EA_0320"}
    assert record.fetched_via == "Sobeys product search (Algolia app ACSYSHF8AU, index dxp_product_en)"
    assert record.notes == ["Price and stock are per store and are left out; the label is the same at every store."]


def test_serving_stated_only_in_grams_and_null_minerals():
    record = _record("sobeys_bread.json", "068820132851")
    assert (record.serving_size, record.serving_grams) == ("68 g", 68.0)
    assert record.nutrient("Calcium") == Nutrient("Calcium", None, "mg", None)
    assert record.nutrient("Cholesterol").amount == 0.0
    assert record.ingredients.endswith("*Order May Change")


def test_blank_ingredient_list_is_none_and_every_upc_is_noted():
    record = _record("sobeys_cremini_two_upcs.json", "056243001205")
    assert record.ingredients is None
    assert record.upc == "056243001205"
    assert "Sobeys files this item under several UPCs: 055742386158, 056243001205." in record.notes
    assert record.nutrient("Polyunsaturated fat") == Nutrient("Polyunsaturated fat", 0.1, "g", None)
    assert record.label_complete is True


def test_item_without_a_label_reports_nothing_as_zero():
    record = _record("sobeys_drink_no_label.json", "628942963742")
    assert (record.serving_size, record.serving_grams, record.calories) == (None, None, None)
    assert record.brand is None
    assert record.size == "250 mL"
    assert all(n.amount is None and n.percent_dv is None for n in record.nutrients)
    assert record.nutrient("Vitamin A") is None  # the source's 0 here is a default
    assert record.label_complete is False


def _label_hit(article: str) -> dict:
    hits = json.loads(_text("sobeys_label_hits.json"))["results"][0]["hits"]
    return next(h for h in hits if h["articleNumber"] == article)


def _label_record(article: str):
    hit = _label_hit(article)
    return algolia.record_from_hit(hit, SOBEYS, parse_barcode(hit["upc"].split(",")[0]))


def test_vitamins_show_only_positive_percentages():
    assert _label_record("184388").nutrient("Vitamin A") == Nutrient("Vitamin A", None, "", 11.0)  # soy beverage
    assert _label_record("181993").nutrient("Vitamin C") == Nutrient("Vitamin C", None, "", 100.0)  # orange juice
    cheerios = _record("sobeys_cheerios.json", "065633234512")  # its record reads 0 for both
    assert cheerios.nutrient("Vitamin A") is None and cheerios.nutrient("Vitamin C") is None


def test_positive_omega_fields_are_label_rows():
    # A soy beverage's record carries omega-6 2.5 g and omega-3 0.3 g (2026-12-09); the 0 most records hold is
    # a default (tests/test_food_site_sobeys.py)
    record = _label_record("184388")
    assert record.nutrient("Omega-6") == Nutrient("Omega-6", 2.5, "g", None)
    assert record.nutrient("Omega-3") == Nutrient("Omega-3", 0.3, "g", None)


def test_iga_record_names_its_source():
    record = _record("iga_cheerios_unfiltered.json", "065633234512", source=IGA)
    assert record.source == "iga"
    assert record.source_ids["objectID"] == "1363874_EA_8559"
    assert record.calories == 140.0
    assert record.fetched_via.startswith("IGA product search (Algolia app L0APUSIH50")


@pytest.mark.parametrize(
    ("fixture", "article", "grams"),
    [
        ("sobeys_cheerios.json", None, 37.0),  # "1 cup (37 g)"
        ("sobeys_bread.json", None, 68.0),  # "68 g"
        ("sobeys_label_hits.json", "211053", 3.8),  # "2 pieces (3.8 g)"
        ("sobeys_label_hits.json", "184388", None),  # "1 cup (250 mL)": a volume, no weight
    ],
)
def test_serving_grams(fixture, article, grams):
    hits = json.loads(_text(fixture))["results"][0]["hits"]
    hit = next(h for h in hits if article is None or h["articleNumber"] == article)
    assert label.serving_grams(hit["nutritionalInformation"]["servingSize"]) == grams


def test_number_never_turns_unknown_into_zero():
    hit = _hit("sobeys_cheerios.json")
    info = hit["nutritionalInformation"]
    assert label.number(info["sugarAlcoholRoundedOffValue"]) == 0.0  # a real 0 stays 0
    assert label.number(info["saturatedAndTransFatRoundedOffValue"]) == 0.4
    assert label.number(hit["itemAmountValue"]) == 416.0  # the index writes sizes as text
    assert info["saturatedFatValuePercentage"] is None and label.number(info["saturatedFatValuePercentage"]) is None
    drink = _hit("sobeys_drink_no_label.json")["nutritionalInformation"]
    assert drink["servingSize"] == "" and label.number(drink["servingSize"]) is None


@pytest.mark.parametrize(
    ("article", "expected"),
    [
        ("184388", "Contains: Soy."),  # "... Sodium bicarbonate. Contains: Soy"
        ("410475", "Contains: Oat, Wheat, Milk, Soy, And Barley Ingredients. May contain: Peanuts And Tree Nuts."),
        ("210677", "May contain: Peanuts, Tree Nuts And Eggs."),
        ("181993", None),  # orange juice: no statement
    ],
)
def test_allergen_statement_comes_from_label_text(article, expected):
    info = _label_hit(article)["nutritionalInformation"]
    ingredients = label.clean_ingredients(info["ingredients"])
    assert label.allergen_statement(ingredients, info.get("sobeysMayContain") or None) == expected


def test_the_labels_may_contain_and_sobeys_own_are_each_given_once():
    # Compliments Walnut Pieces 100 g, store 0320, read 2026-12-10 (tests/fixtures/food/site_sobeys_sweep_hits.json):
    # the ingredients close with the label's "May Contain: Peanuts, Other Tree Nuts" and sobeysMayContain carries
    # Sobeys' own longer statement; neither is dropped and neither is repeated
    hit = json.loads(_text("site_sobeys_sweep_hits.json"))["results"][0]["hits"][1]
    record = algolia.record_from_hit(hit, SOBEYS, parse_barcode("055742359794"))
    assert record.allergens_text == (
        "May contain: Peanuts, Other Tree Nuts. May contain: Peanuts, Sesame seeds, Wheat, Egg, Milk, Soya, Mustard, "
        "Sulphites, Fish, Crustaceans, Molluscs, Tree nuts.")


def test_clean_ingredients_drops_a_blank_list():
    drink = _hit("sobeys_drink_no_label.json")["nutritionalInformation"]
    assert drink["ingredients"] == [""] and label.clean_ingredients(drink["ingredients"]) is None


def test_zero_sugar_alcohols_are_a_default_not_a_label_row():
    cheerios = algolia.record_from_hit(_hit("sobeys_cheerios.json"), SOBEYS, parse_barcode("065633234512"))
    assert _hit("sobeys_cheerios.json")["nutritionalInformation"]["sugarAlcoholRoundedOffValue"] == 0
    assert "Sugar alcohols" not in [n.name for n in cheerios.nutrients]
    gum = _label_record("211053")  # Trident sugar-free gum: 3 g of sugar alcohols per 2 pieces
    assert [n.amount for n in gum.nutrients if n.name == "Sugar alcohols"] == [3.0]


async def test_wait_for_slot_refuses_a_wait_the_deadline_cannot_cover():
    limiter = DomainRateLimiter(min_interval=30.0, jitter=(0.0, 0.0))
    await _base.wait_for_slot(limiter, time.monotonic() + 5, "X search")  # first call: no wait
    with pytest.raises(SourceError, match="allows one request every 30s"):
        await _base.wait_for_slot(limiter, time.monotonic() + 5, "X search")


async def test_wait_for_slot_waits_when_the_deadline_covers_it(virtual_clock):
    limiter = DomainRateLimiter(min_interval=0.3, jitter=(0.0, 0.0))
    await _base.wait_for_slot(limiter, time.monotonic() + 10, "X search")
    started = time.monotonic()
    await _base.wait_for_slot(limiter, time.monotonic() + 10, "X search")
    assert 0.2 < time.monotonic() - started < 2
