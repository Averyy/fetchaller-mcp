"""Barcode parsing for the food lookup: GS1 check digits and UPC-A canonicalisation."""

import pytest

from fetchaller.food.upc import InvalidBarcodeError, check_digit, parse_barcode


@pytest.mark.parametrize(
    ("body", "expected"),
    [("03600029145", 2), ("06563323451", 2), ("400638133393", 1), ("9638507", 4)],
)
def test_check_digit_matches_published_codes(body, expected):
    assert check_digit(body) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "065633234512",
        " 0 65633-23451 2 ",
        "0065633234512",  # EAN-13 form of a UPC-A
        "00065633234512",  # GTIN-14 form of a UPC-A
    ],
)
def test_upc_a_forms_canonicalise_to_twelve_digits_without_notes(raw):
    barcode = parse_barcode(raw)
    assert barcode.code == "065633234512"
    assert barcode.upc12 == "065633234512"
    assert barcode.gtin14 == "00065633234512"
    assert barcode.notes == ()


def test_upc_a_that_lost_its_leading_zero_is_padded_and_says_so():
    barcode = parse_barcode("65633234512")
    assert barcode.code == "065633234512"
    assert barcode.notes == ("65633234512 had lost its leading zeros; asked for as 065633234512.",)


@pytest.mark.parametrize(
    ("upc_e", "upc_a"),
    [
        ("04252614", "042100005264"),  # last digit 0-2
        ("01234531", "012300000451"),  # 3
        ("01234543", "012340000053"),  # 4
        ("12345639", "123400000569"),  # number system 1
        ("00000000", "000000000000"),  # both forms give the same code
    ],
)
def test_upc_e_expands_to_its_upc_a(upc_e, upc_a):
    barcode = parse_barcode(upc_e)
    assert barcode.code == upc_a
    assert barcode.gtin14 == "00" + upc_a
    assert barcode.notes == (f"UPC-E {upc_e} expanded to UPC-A {upc_a}.",)


def test_ean8_is_padded_to_twelve_digits():
    barcode = parse_barcode("96385074")
    assert barcode.code == "000096385074"
    assert "EAN-8 96385074" in barcode.notes[0]


@pytest.mark.parametrize(
    ("raw", "upc_a", "ean8"),
    [
        ("01234558", "012345000058", "000001234558"),
        ("12345670", "123456000070", "000012345670"),
        ("01234565", "012345000065", "000001234565"),
    ],
)
def test_ambiguous_eight_digits_require_the_full_code(raw, upc_a, ean8):
    with pytest.raises(InvalidBarcodeError, match="pass the unambiguous full code") as exc:
        parse_barcode(raw)
    assert upc_a in str(exc.value)
    assert ean8 in str(exc.value)
    assert parse_barcode(upc_a).code == upc_a
    assert parse_barcode(ean8).code == ean8


def test_eight_digits_starting_with_zero_that_are_not_upc_e_fall_back_to_ean8():
    assert parse_barcode("01000016").code == "000001000016"


def test_real_ean13_stays_thirteen_digits_with_a_note():
    barcode = parse_barcode("4006381333931")
    assert barcode.code == "4006381333931"
    assert barcode.upc12 is None
    assert barcode.gtin14 == "04006381333931"
    assert "not a UPC-A" in barcode.notes[0]


def test_gtin14_with_packaging_indicator_is_kept_and_flagged():
    barcode = parse_barcode("10065633234519")
    assert barcode.code == "10065633234519"
    assert barcode.upc12 is None
    assert "packaging indicator 1" in barcode.notes[0]


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ("065633234513", "last digit should be 2"),
        ("06563323451", "last digit should be 7"),  # an 11-digit code missing its check digit
        ("4006381333932", "last digit should be 1"),
        ("01234567", "last digit should be"),  # neither UPC-E nor EAN-8
        ("06563323451X", "digits only"),
        ("０６５６３３２３４５１２", "digits only"),  # fullwidth digits
        ("", "digits only"),
        ("1234567", "8 to 14 digits, not 7"),
        ("123456789012345", "8 to 14 digits, not 15"),
    ],
)
def test_invalid_barcodes_are_rejected_with_the_reason(raw, message):
    with pytest.raises(InvalidBarcodeError, match=message):
        parse_barcode(raw)


@pytest.mark.parametrize(
    ("raw", "upc", "says"),
    [
        ("00065633134652", "065633134652", None),  # zero padding alone: no note
        ("4011", None, "produce PLU"),
        ("00000000004011", None, "produce PLU"),
        ("204053000004", None, "assigned by the store"),  # variable-measure UPC-A
        ("00000023799301", None, "assigned by the store"),  # store EAN-8 padded to a GTIN-14
        ("499993811043", None, "assigned by the store"),
        ("4001982097763", "4001982097763", "EAN-13"),
        ("6038300005", None, "fails the GS1 check digit"),
        ("065633134653", None, "fails the GS1 check digit"),
        # no barcode has these lengths: the reason is the length, never the check digit
        ("123456", None, "The site's code 123456 has 6 digits, too few for a barcode (8 to 14)"),
        ("1234567", None, "has 7 digits, too few for a barcode (8 to 14)"),
        ("123456789012345", None, "has 15 digits, too many for a barcode (8 to 14)"),
    ],
)
def test_a_retailer_code_is_a_upc_only_when_it_is_a_manufacturers_barcode(raw, upc, says):
    from fetchaller.food.upc import site_code

    found = site_code(raw)
    assert found.upc == upc
    assert (found.note is None) if says is None else (says in found.note)


def test_a_short_code_outside_the_produce_ranges_is_the_stores_own_item_code():
    from fetchaller.food.upc import site_code

    # Recorded SKUs: Urban Fare's bulk muesli 1032 and Save-On's bulk buckwheat groats 503 (2026-12-09). Only the
    # IFPS ranges (3000-4999, 83000-84999, 93000-94999) are produce PLUs.
    for raw in ("1032", "503"):
        found = site_code(raw)
        assert found.upc is None and found.note == f"The site's code {raw} is the store's own item code, not a UPC."


def test_a_stem_is_completed_only_for_a_site_known_to_drop_check_digits():
    from fetchaller.food.upc import site_code

    found = site_code("6038300005", stems=True)
    assert found.upc == "060383000059" and "without its check digit" in found.note


def test_a_stem_that_passes_the_check_by_chance_is_still_completed():
    from fetchaller.food.upc import site_code

    # 06563313465 is a stem of 065633134652, yet itself passes the check as an 11-digit code.
    assert site_code("06563313465", stems=True).upc == "065633134652"


@pytest.mark.parametrize(
    ("raw", "says"),
    [
        ("56800820621", "The site gives 56800820621 without its leading zero; read as UPC-A 056800820621."),
        ("5680082062", None),  # ten digits with no check: fails, never padded
        ("4006381333931", "The site gives EAN-13 4006381333931, which is not a UPC-A (it does not start with 0)."),
    ],
)
def test_a_retailer_codes_note_describes_the_page_not_a_lookup(raw, says):
    from fetchaller.food.upc import site_code

    note = site_code(raw).note
    assert "asked for" not in (note or "")
    if says:
        assert note == says
