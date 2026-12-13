"""The RSC flight-data resolver (food/sites/_rsc.py) that Costco.ca and London Drugs read their pages through."""

import pytest

from fetchaller.food._base import SourceError
from fetchaller.food.sites._rsc import MAX_NODES, Resolver, resolve, rsc_rows


def test_a_row_that_refers_to_itself_is_dropped_not_expanded():
    rows = {"1": ("J", '{"name": "Oats", "self": "$1"}')}
    assert resolve(rows, "$1") == {"name": "Oats", "self": None}


def test_rows_that_fan_out_past_the_cap_are_an_error_not_a_stalled_server():
    # 60 references a level, four levels: 13 million nodes if each reference is expanded where it stands
    rows = {str(i): ("J", "[" + ",".join([f'"${i + 1}"'] * 60) + "]") for i in range(4)}
    rows["4"] = ("J", '"leaf"')
    with pytest.raises(SourceError, match="too large"):
        resolve(rows, "$0")


def test_plain_strings_and_dropped_fields_count_against_the_cap():
    with pytest.raises(SourceError, match="too large"):
        resolve({}, ["item"] * MAX_NODES)
    rows = {"1": ("J", "{" + ",".join(f'"f{i}": "$undefined"' for i in range(300)) + "}")}
    with pytest.raises(SourceError, match="too large"):
        resolve(rows, ["$1"] * 1000)


def test_a_long_text_row_costs_its_length_each_time_it_is_referred_to():
    rows = {"1": ("T", "x" * 1000)}
    with pytest.raises(SourceError, match="too large"):
        resolve(rows, ["$1"] * 12_500)


def test_a_cycle_through_two_rows_resolves_the_same_whatever_the_sibling_order():
    rows = {"1": ("J", '{"to": "$3"}'), "2": ("J", '{"to": "$3"}'), "3": ("J", '{"back": "$1"}')}
    one, two = resolve(rows, ["$1", "$2"])
    two_first = resolve(rows, ["$2", "$1"])
    assert [two_first[1], two_first[0]] == [one, two]


def test_long_keys_count_against_the_cap_on_every_reference():
    key = "k" * 4096
    rows = {"1": ("J", f'{{"{key}": "$1"}}')}  # a self-referencing row, so it is resolved anew on each path
    with pytest.raises(SourceError, match="too large"):
        resolve(rows, ["$1"] * 4000)


def test_a_long_dollar_string_is_text_charged_by_its_length_not_a_reference():
    rows = {"1": ("J", '{"self": "$1", "id": "$' + "a" * 32_768 + '"}')}
    with pytest.raises(SourceError, match="too large"):
        resolve(rows, ["$1"] * 1000)


def test_a_row_kept_from_one_path_is_not_reused_where_it_would_hold_its_own_ancestor():
    # rows 0-11 form a ring; 20-30 is a chain into it at row 11. Reached through the chain first, row 0's
    # expansion stops at the depth limit without meeting itself, and was then reused inside row 0.
    rows = {str(i): ("J", f'{{"n": {i}, "next": "${(i + 1) % 12}"}}') for i in range(12)}
    rows.update({str(20 + i): ("J", f'{{"next": "${21 + i if i < 10 else 11}"}}') for i in range(11)})
    alone = resolve(rows, "$0")
    chain_first = resolve(rows, ["$20", "$0"])[1]
    assert chain_first == alone


def test_one_page_resolver_spends_one_budget_across_its_values():
    page = Resolver({})
    page.resolve(["x"] * (MAX_NODES // 2))
    with pytest.raises(SourceError, match="too large"):
        page.resolve(["x"] * (MAX_NODES // 2))


def test_a_row_with_an_id_too_long_to_name_is_skipped_whole_not_misread():
    long_id = "a" * 17
    rows = rsc_rows(f'{long_id}:T9,x\n1:"bad"1:"good"\n2:"two"\n')
    assert rows == {"1": ("J", '"good"'), "2": ("J", '"two"')}


def test_what_is_kept_of_many_short_chains_counts_against_the_cap():
    # 3,000 chains of 13 rows each: each resolves to one value, but every row of each is kept with the rows inside it
    rows = {}
    heads = []
    for chain in range(3000):
        ids = [format(chain * 16 + k, "x") for k in range(13)]
        for here, there in zip(ids, ids[1:]):
            rows[here] = ("J", f'"${there}"')
        rows[ids[-1]] = ("J", "1")
        heads.append(f"${ids[0]}")
    with pytest.raises(SourceError, match="too large"):
        resolve(rows, heads)
