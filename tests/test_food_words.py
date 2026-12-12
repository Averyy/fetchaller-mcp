"""Whole-word query matching used by ranking-search rows."""

from fetchaller.food.words import has_query_word


def test_singular_and_plural_match():
    assert has_query_word(["cookies"], "Farm Boy Oatmeal Cookie (300 g)")
    assert has_query_word(["cookie"], "Ginger Cookies")
    assert has_query_word(["oats"], "Rolled Oat Flakes")
    assert has_query_word(["batteries"], "AA Battery")
    assert has_query_word(["berry"], "Mixed Berries")


def test_a_word_inside_another_word_does_not_match():
    assert not has_query_word(["oats"], "Organic Buckwheat Groats")
    assert not has_query_word(["nut"], "Peanut Butter")
    assert not has_query_word(["cookies"], "Chocolate Bar")


def test_every_word_must_match_when_asked():
    assert has_query_word(["oat", "milk"], "Oat Milk Barista", every=True)
    assert not has_query_word(["oat", "milk"], "Chocolate Milk", every=True)
    assert has_query_word(["oat", "milk"], "Chocolate Milk")


def test_an_apostrophe_does_not_split_a_word():
    from fetchaller.food.words import query_words

    assert query_words("Reese’s") == ["reeses"]
    assert has_query_word(query_words("reese's cups"), "Reeses Peanut Butter Cups", every=True)
