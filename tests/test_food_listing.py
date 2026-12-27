"""Listing and product rendering (offline)."""

import json
from pathlib import Path

import pytest

from fetchaller.food.listing import Listing, ListingRow, render_listing
from fetchaller.food.models import FoodRecord, Nutrient
from fetchaller.food.product import Offer, render_product


def row(**kw):
    kw.setdefault("name", "Oats")
    kw.setdefault("url", "https://x.test/p/1")
    return ListingRow(**kw)


def listing(rows, **kw):
    base = dict(title="Cereal", kind="category", source="Test (API)", store="Store 12", rows=rows)
    base.update(kw)
    return Listing(**base)


def record():
    return FoodRecord(
        upc="059724101487", gtin14="00059724101487", name="Frosted Flakes", brand="Kellogg's",
        size="700 g", serving_size="1 cup", serving_grams=40, calories=150,
        nutrients=[Nutrient("Fat", 0.5, "g", 1)], ingredients="Corn, sugar.", allergens_text=None,
        source="kellogg", source_ids={}, fetched_via="test", label_complete=True,
    )


def test_missing_fields_print_dash():
    out = render_listing(listing([row()]))
    line = next(x for x in out.splitlines() if x.startswith("| 1 "))
    assert "| - |" in line and "||" not in line and "|  |" not in line


def test_sponsored_marked():
    assert "Oats (Sponsored)" in render_listing(listing([row(sponsored=True)]))


def test_row_without_url_says_so():
    assert "no URL given for this row" in render_listing(listing([row(url=None)]))


def test_next_page_exact_url():
    out = render_listing(listing([row()], next_url="https://x.test/c?page=2", page=1))
    assert "**Next page:** https://x.test/c?page=2" in out
    assert "Last page" not in out


def test_last_page_explicit():
    out = render_listing(listing([row()]))
    assert "Last page" in out and "Next page" not in out


def test_count_line_with_total_and_page():
    rows = [row(name=f"n{i}") for i in range(3)]
    out = render_listing(listing(rows, total=50, page=2, page_size=24))
    assert "Showing rows 25-27 of 50." in out


def test_count_line_without_total():
    assert "3 rows on this page (the site gives no total)" in render_listing(listing([row()] * 3))


def test_store_and_source_named_and_pipes_escaped():
    out = render_listing(listing([row(name="A|B", price="$1.00", was_price="$2.00", upc="123")]))
    assert "Store 12" in out and "Test (API)" in out and "A\\|B" in out and "$2.00" in out


def test_empty_listing():
    assert "No rows on this page." in render_listing(listing([], total=0))


def test_product_with_record_keeps_label_and_prices_store():
    out = render_product(
        record(), url="https://x.test/p", offer=Offer(price="$4.99", was_price="$5.99", store="Store 12"),
        description="Crunchy.",
    )
    assert out.count("# Frosted Flakes") == 1
    assert "$4.99" in out and "Was:** $5.99" in out and "Store 12" in out
    assert "## Ingredients" in out and "Corn, sugar." in out and "## Nutrition Facts" in out
    assert "Crunchy." in out and "059724101487" in out


def test_product_without_record_says_no_label():
    out = render_product(None, url="u", name="Milk", offer=Offer(price="$3", store="S1"), source="Shop")
    assert "Shop gives no ingredients or Nutrition Facts" in out
    assert "Was:" not in out and "- **Brand:** -" in out and "S1" in out


def test_product_unnamed_store_flagged_and_no_price():
    out = render_product(None, url="u", name="Milk", offer=Offer(price="$3"))
    assert "may vary by store" in out
    out = render_product(None, url="u", name="Milk", offer=None)
    assert "gives no price" in out


def test_extra_sections_and_details():
    out = render_product(None, url="u", name="M", details={"Origin": "Canada"}, extra_sections={"Storage": "Cool"})
    assert "**Origin:** Canada" in out and "## Storage" in out


def test_short_last_page_without_page_size_prints_no_wrong_range():
    out = render_listing(listing([row(), row()], total=50, page=3))
    assert "2 rows on page 3 of 50 total" in out and "rows 5-6" not in out


def test_short_last_page_with_page_size():
    out = render_listing(listing([row(), row()], total=50, page=3, page_size=24))
    assert "Showing rows 49-50 of 50." in out and "Last page" in out


def test_unreachable_rows_stated_when_total_exceeds_shown():
    out = render_listing(listing([row()] * 24, total=5000, page=42, page_size=24))
    assert "No further page is reachable" in out and "3992 more rows" in out
    assert "Last page" not in out


def test_unreachable_reason_shown():
    out = render_listing(listing([row()], total=1, unreachable_reason="search capped at 1000 hits"))
    assert "search capped at 1000 hits" in out


def test_link_with_pipe_round_trips():
    out = render_listing(listing([row(url="https://w.ca/s?f=brand:A|B")]))
    assert "https://w.ca/s?f=brand:A%7CB" in out


def test_next_url_and_notes_survive_truncation():
    from fetchaller.tools.fetch import truncate

    rows = [row(name="Product " + "x" * 200) for _ in range(1000)]
    out = render_listing(listing(rows, next_url="https://x.test/c?page=2", notes=["Prices per store"]))
    cut = truncate(out, 2000)
    assert "[Truncated" in cut and "https://x.test/c?page=2" in cut and "Prices per store" in cut


def test_label_has_own_heading_and_brand_once():
    out = render_product(
        record(), url="https://x.test/p", brand="Kellogg's", size="700 g",
        offer=Offer(price="$4.99", store="No Frills 3643"),
    )
    assert out.count("**Brand:**") == 1 and out.count("**Size:**") == 1 and out.count("**UPC:**") == 1
    assert "## Label" in out
    price = out.split("## Price")[1].split("## Label")[0]
    assert "Brand" not in price and "Source" not in price


def test_label_difference_is_labelled():
    r = record()
    r.size = "750 g"
    out = render_product(r, url=None, size="700 g")
    assert "**Size on the label:** 750 g" in out


def test_label_before_description_so_truncation_keeps_nutrition():
    from fetchaller.tools.fetch import truncate

    out = render_product(record(), url=None, description="word " * 5000, extra_sections={"Page content": "y" * 5000})
    cut = truncate(out, 1000)
    assert "## Nutrition Facts" in cut and "[Truncated" in cut


def test_ingredients_only_partial_label():
    out = render_product(None, url=None, upc="0123456789012", ingredients="Oats, salt.", source="Farm Boy")
    assert "**UPC:** 0123456789012" in out and "Oats, salt." in out
    assert "Farm Boy gives no Nutrition Facts" in out and "no ingredients" not in out


def test_upc_without_label():
    out = render_product(None, url=None, upc="0123456789012", source="Farm Boy")
    assert "**UPC:** 0123456789012" in out and "gives no ingredients or Nutrition Facts" in out


def test_row_numbers_continue_from_the_first_row_shown():
    out = render_listing(listing([row(), row()], page=3, page_size=100, total=250))
    assert "Showing rows 201-202 of 250." in out
    assert [x.split(" |")[0] for x in out.splitlines() if x[:3] == "| 2"] == ["| 201", "| 202"]


def test_row_numbers_start_at_one_when_the_page_size_is_unknown():
    out = render_listing(listing([row(), row()], page=2))
    assert any(x.startswith("| 1 |") for x in out.splitlines())


def test_sponsored_rows_are_unnumbered_and_outside_the_count():
    out = render_listing(listing([row(), row(sponsored=True), row()]))
    assert "plus 1 sponsored placement (not numbered)" in out
    assert "| 1 |" in out and "| 2 |" in out and "| - | Oats (Sponsored)" in out


def test_a_page_past_the_end_is_an_error_not_an_empty_shelf():
    from fetchaller.food.listing import EmptyListingError

    for kwargs in ({"total": 40}, {"page": 3}, {"total": None, "page": None, "first_row": 101}):
        with pytest.raises(EmptyListingError, match="no rows"):
            render_listing(listing([], **kwargs))


def test_label_names_a_macro_whose_row_is_absent():
    from dataclasses import replace

    from fetchaller.food.render import render_record

    partial = replace(record(), nutrients=[Nutrient("Total Fat", 0.5, "g", 1)], label_complete=False)
    assert "- **Label complete:** no (carbohydrate, protein not given)" in render_record(partial)


def test_price_without_a_figure_names_no_currency():
    out = render_product(None, url="u", name="Milk", offer=Offer(unit_price="$0.40/100 g", store="S1"))
    assert "- **Price:** -\n" in out


def test_an_offer_with_no_price_store_or_stock_prints_no_dash_lines():
    out = render_product(None, url="u", name="Milk", offer=Offer(notes=["Ask the store."]))
    price = out.split("## Price")[1].split("## ")[0]
    assert "The site gives no price for this item." in price and "- Ask the store." in price
    assert "**Store:**" not in price and "**Availability:**" not in price


def test_product_sections_are_one_blank_line_apart():
    for out in (
        render_product(record(), url=None, description="Crunchy."),
        render_product(None, url=None, label_unreadable="it could not be read", description="Crunchy."),
        render_product(None, url=None, allergens="Contains: milk."),
    ):
        assert "\n\n\n" not in out and "\n## " not in out.replace("\n\n## ", ""), out


def test_a_record_note_the_body_already_says_is_not_repeated():
    from dataclasses import replace

    from fetchaller.food.render import render_record

    bare = replace(record(), ingredients=None, notes=["Kellogg's gives no ingredients for this item."])
    assert render_record(bare).count("Kellogg's gives no ingredients for this item.") == 1


def test_search_rows_without_the_query_words_are_marked_by_the_listing():
    rows = [row(name="Rolled Oats"), row(name="Corn Flakes", brand="Kellogg's"), row(name="Flakes", brand="Oats Co")]
    out = render_listing(listing(rows, kind="search", query="oats", total=3))
    assert out.count("none of the query words in the name or brand") == 1
    assert "| Corn Flakes | Kellogg's |" in out.split("none of the query words")[0].rsplit("\n", 1)[-1]
    assert out.count("ranks rather than filters") == 1 and "not a match count" in out
    assert 'rows whose name or brand has none of the words in "oats" are marked.' in out
    nothing = render_listing(listing([row(name="Corn Flakes")], kind="search", query="oats"))
    assert "No row on this page has any of the query words in its name or brand." in nothing
    every = render_listing(listing([row(name="Rolled Oats")], kind="search", query="steel oats", query_every=True))
    assert "lacks some of the query words in the name or brand" in every
    assert 'rows whose name or brand lacks some of the words in "steel oats" are marked.' in every
    assert "query words" not in render_listing(listing([row(name="Corn Flakes")], kind="category", query="oats"))


def test_aside_rows_are_labelled_unnumbered_and_outside_the_count():
    out = render_listing(listing([row(), row(aside="other option"), row()], total=2))
    assert "| - | Oats (other option) |" in out and "| 1 |" in out and "| 2 |" in out
    assert "Showing rows 1-2 of 2, plus 1 other option (not numbered)." in out


def test_an_unpriced_listing_has_no_price_columns():
    out = render_listing(listing([row(price=None)], priced=False))
    assert "| # | Product | Brand | Size | UPC | Link | Notes |" in out
    assert "| 1 | Oats | - | - | - | https://x.test/p/1 | - |" in out


def test_a_page_whose_rows_all_lack_a_price_says_so():
    said = "No row on this page has a price"
    assert said in render_listing(listing([row(), row()]))
    assert said not in render_listing(listing([row(), row(price="$2.00")]))
    assert said not in render_listing(listing([row()], priced=False))


def test_a_search_whose_total_counts_matches_does_not_call_it_a_ranking():
    out = render_listing(listing([row(name="Corn Flakes", query_text="whole grain oats")], kind="search", query="oats",
                                 query_fields=("description",), query_count_exact=True))
    assert "ranks rather than filters" not in out and "its total counts matches" in out
    assert 'rows whose name, brand or description has none of the words in "oats" are marked' in out
    assert "none of the query words" not in out  # the description carries the word


def test_a_name_keeps_no_zero_width_characters():
    # Dairyland's recorded search answer (2026-12-09) names a recipe "\u200bMilk Bread Recipe": the invisible
    # character would follow the name into any table or database that copies it.
    answer = json.loads((Path(__file__).parent / "fixtures" / "food" / "dairyland_search_milk.json").read_text())
    name = next(hit["Name"] for hit in answer["Results"]["Results"] if "Milk Bread" in hit["Name"])
    assert name.startswith("\u200b")
    out = render_listing(listing([row(name=name, brand=name)])) + render_product(None, url=None, name=name, brand=name)
    assert "| Milk Bread Recipe | Milk Bread Recipe |" in out and "# Milk Bread Recipe\n" in out
    assert "\u200b" not in out
