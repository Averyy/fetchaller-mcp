"""Whole-word query matching used by ranking-search rows."""

from fetchaller.food.words import has_query_word, query_words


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
    assert query_words("Reese’s") == ["reeses"]
    assert has_query_word(query_words("reese's cups"), "Reeses Peanut Butter Cups", every=True)


def test_accents_and_ligatures_match_with_and_without_them():
    assert has_query_word(["televiseur"], "Téléviseur intelligent TCL")
    assert has_query_word(query_words("crème brûlée"), "Creme Brulee Yogurt", every=True)
    assert has_query_word(query_words("oeuf"), "Œufs blancs gros calibre")


def test_a_word_after_an_elided_french_article_is_a_word():
    """All 24 rows of a Best Buy search for "protecteur écran iphone" say "d'écran" and were marked as lacking it."""
    assert has_query_word(query_words("protecteur écran"), "Protecteur d'écran pour iPhone 16", every=True)
    assert has_query_word(query_words("protecteur d’écran"), "Protecteur écran pour iPhone 16", every=True)
    for query in ("l'oréal", "loreal", "oreal"):
        assert has_query_word(query_words(query), "L'Oréal Paris")


def test_a_fraction_adds_no_digits_to_the_number_before_it():
    assert has_query_word(query_words("1 inch pipe"), "1½ inch pipe", every=True)
