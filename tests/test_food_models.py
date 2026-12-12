"""One name per nutrient, and when a label counts as complete (offline)."""

from pathlib import Path

import pytest

from fetchaller.food.models import FoodRecord, Nutrient, canonical_nutrient, label_is_complete
from fetchaller.food.render import render_record
from fetchaller.food.sites import oikos
from tests.food_fakes import FakeSession, fast_limiter, resp, runner

FIXTURES = Path(__file__).parent / "fixtures" / "food"


@pytest.mark.parametrize(
    ("raw", "name"),
    [
        ("Dietary Fiber", "Fibre"), ("Fiber", "Fibre"), ("Total Sugars", "Sugars"), ("Vitamin k", "Vitamin K"),
        ("Omega3fattyacids", "Omega-3"), ("Total Saturated + Trans", "Saturated + Trans fat"), ("Thiamin", "Thiamine"),
        ("Total Fat (<0.5 g)", "Fat (<0.5 g)"), ("↳ Saturated", "↳ Saturated fat"), ("+ Trans", "Trans fat"),
        ("Total Fat / Lipides", "Fat"), ("Lipides", "Lipides"), ("Fibres", "Fibres"), ("Vitamine A", "Vitamine A"),
        ("Linolenic Acid", "Linolenic Acid"), ("Folic acid", "Folic acid"), ("SODIUM", "Sodium"),
    ],
)
def test_label_wording_maps_onto_one_canadian_name(raw, name):
    assert canonical_nutrient(raw) == name


async def test_a_french_only_label_keeps_its_word_for_trans_fat():
    # oikos.ca's French strawberry page (recorded 2026-12-09) writes every row in French, "Trans" included: that one
    # row was renamed "Trans fat", the only English word in the table.
    oikos.transport.reset(fast_limiter())
    try:
        page = resp(text=(FIXTURES / "oikos_product_fraises_fr.html").read_text())
        out = (await runner(oikos)("https://www.oikos.ca/fr/original-2-et-plus/fraises-2", FakeSession(page)))["content"]
    finally:
        oikos.transport.reset()
    assert "| Lipides | 1.5 g | 2% |" in out and "| Trans | 0 g | - |" in out and "Trans fat" not in out


def _record(serving, nutrients, complete=True):
    return FoodRecord(
        upc="", gtin14="", name="Chips", brand=None, size=None, serving_size=serving, serving_grams=None,
        calories=150, nutrients=nutrients, ingredients=None, allergens_text=None, source="test", source_ids={},
        fetched_via="test", label_complete=complete,
    )


def test_a_record_keeps_one_name_per_nutrient():
    record = _record("1 bag", [Nutrient("Total Fat", 8, "g", 11), Nutrient("Dietary Fiber", 1, "g", 4)])
    assert [n.name for n in record.nutrients] == ["Fat", "Fibre"]


def test_a_serving_without_a_unit_is_not_a_complete_label():
    macros = [Nutrient("Fat", 8, "g", None), Nutrient("Carbohydrate", 15, "g", None), Nutrient("Protein", 2, "g", None)]
    assert label_is_complete("1 bag (28 g)", 150, macros) and not label_is_complete("1", 150, macros)
    record = _record("1", macros)
    assert not record.label_complete
    assert "- **Label complete:** no (serving size has no unit)" in render_record(record)
