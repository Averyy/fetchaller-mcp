"""Barcode parsing: the GS1 check digit and the 12-digit UPC-A grocers index."""

from __future__ import annotations

import re
from dataclasses import dataclass


class InvalidBarcodeError(ValueError):
    """Not a barcode that can be looked up; the message says why."""


@dataclass(frozen=True)
class Barcode:
    code: str  # asked of each source: 12-digit UPC-A, else the 13- or 14-digit GTIN
    gtin14: str
    notes: tuple[str, ...] = ()

    @property
    def upc12(self) -> str | None:
        return self.gtin14[2:] if self.gtin14.startswith("00") else None


def check_digit(body: str) -> int:
    """GS1 mod-10 check digit of ``body`` (every digit but the check digit)."""
    total = sum(int(d) * (3 if i % 2 == 0 else 1) for i, d in enumerate(reversed(body)))
    return (10 - total % 10) % 10


def _expand_upc_e(code: str) -> str | None:
    """The UPC-A an 8-digit UPC-E stands for, or None when ``code`` is not one."""
    if code[0] not in "01":
        return None
    d, last = code[1:7], code[6]
    if last in "012":
        body = code[0] + d[:2] + last + "0000" + d[2:5]
    elif last == "3":
        body = code[0] + d[:3] + "00000" + d[3:5]
    elif last == "4":
        body = code[0] + d[:4] + "00000" + d[4]
    else:
        body = code[0] + d[:5] + "0000" + last
    return body + code[7] if check_digit(body) == int(code[7]) else None


def parse_barcode(raw: str) -> Barcode:
    """Validate a scanned or typed barcode and canonicalise it.

    Unambiguous UPC-E expands to UPC-A, and a code with leading zeros (EAN-13,
    GTIN-14, or a UPC-A that lost its zeros) becomes the 12-digit UPC-A. An
    EAN-13 that does not start with 0 is not a UPC-A and is kept at 13 digits.
    """
    digits = re.sub(r"[\s-]+", "", raw or "")
    if not re.fullmatch(r"[0-9]+", digits):
        raise InvalidBarcodeError("a barcode is digits only (spaces and hyphens are allowed)")
    if not 8 <= len(digits) <= 14:
        raise InvalidBarcodeError(f"a barcode has 8 to 14 digits, not {len(digits)}")
    expected = check_digit(digits[:-1])
    if len(digits) == 8:
        upc_a = _expand_upc_e(digits)
        if upc_a:
            ean8 = digits.zfill(12)
            if expected == int(digits[-1]) and upc_a != ean8:
                raise InvalidBarcodeError(
                    f"{digits} is ambiguous. UPC-E expands to UPC-A {upc_a} and EAN-8 pads to {ean8}. "
                    "Please pass the unambiguous full code."
                )
            return Barcode(upc_a, upc_a.zfill(14), (f"UPC-E {digits} expanded to UPC-A {upc_a}.",))
    if expected != int(digits[-1]):
        raise InvalidBarcodeError(
            f"{digits} fails its check digit (the last digit should be {expected} for the digits "
            "before it); re-scan or re-type the whole barcode"
        )
    gtin14 = digits.zfill(14)
    notes: list[str] = []
    if len(digits) == 8:
        notes.append(f"EAN-8 {digits} is asked for as {gtin14[2:]}.")
    elif len(digits) < 12:
        notes.append(f"{digits} had lost its leading zeros; asked for as {gtin14[2:]}.")
    if gtin14.startswith("00"):
        code = gtin14[2:]
    elif gtin14[0] == "0":
        code = gtin14[1:]
        notes.append(f"EAN-13 {code} is not a UPC-A (it does not start with 0).")
    else:
        code = gtin14
        notes.append(
            f"GTIN-14 {gtin14} has packaging indicator {gtin14[0]}, which usually marks a case "
            "rather than the retail unit."
        )
    return Barcode(code, gtin14, tuple(notes))


def complete_stem(code: str) -> tuple[str, str]:
    """(full code, kind) for a retailer code that dropped its check digit.

    Eleven digits are a UPC-A stem; twelve are an EAN-13 stem (an EAN-13 starting with 0 is the UPC-A
    without that zero). The result is a completion of what the site gave, never a scan."""
    if not re.fullmatch(r"[0-9]{11,12}", code):
        raise InvalidBarcodeError(f"{code} is not an 11- or 12-digit stem")
    full = code + str(check_digit(code))
    if len(code) == 11:
        return full, "UPC-A"
    return (full[1:], "UPC-A") if full.startswith("0") else (full, "EAN-13")


def is_produce_plu(code: str) -> bool:
    """An IFPS produce PLU: 3000-4999, or one of those after an 8 (retired) or 9 (organic). Other 4-5 digit codes
    are the store's own lookup codes (bulk foods, deli)."""
    return code.isdecimal() and (
        (len(code) == 4 and "3000" <= code <= "4999") or (len(code) == 5 and code[0] in "89" and "3" <= code[1] <= "4")
    )


def short_code(raw: str | int | None) -> str | None:
    """The digits of a code too short to be a barcode (at most five once padding zeros are dropped: a PLU's
    width), else None."""
    digits = str(raw if raw is not None else "").strip()
    significant = digits.lstrip("0")
    return significant if digits.isascii() and digits.isdecimal() and 0 < len(significant) <= 5 else None


def short_code_kind(code: str) -> str:
    """The one rule for a code too short to be a barcode: inside the IFPS produce ranges (3000-4999, 83000-84999,
    93000-94999) it is a produce PLU; any other is the store's own item code (bulk foods, deli). Neither is a UPC."""
    return "a produce PLU" if is_produce_plu(code.lstrip("0")) else "the store's own item code"


def short_code_label(code: str) -> str:
    """A short code as a table cell shows it: "PLU 4011", or "store code 1032" outside the produce ranges."""
    significant = code.lstrip("0")
    return f"PLU {significant}" if is_produce_plu(significant) else f"store code {significant}"


def short_code_note(code: str, who: str = "The site's code") -> str:
    """'<who> <code> is a produce PLU (4011), not a UPC.' (the parenthesis only for a zero-padded code)."""
    significant = code.lstrip("0")
    padded = f" ({significant})" if significant != code else ""
    return f"{who} {code} is {short_code_kind(significant)}{padded}, not a UPC."


def is_store_code(full: str) -> bool:
    """A code the store assigns, not a manufacturer: UPC-A starting 2 (variable measure) or 4 (numbers used
    inside one company, GS1 prefixes 040-049), EAN-13 prefixes 20-29 (in-store numbers) and EAN-8 starting 2
    (restricted distribution)."""
    return (len(full) in (8, 12, 13) and full.startswith("2")) or (len(full) == 12 and full.startswith("4"))


@dataclass(frozen=True)
class SiteCode:
    """What to show for a code a site calls its UPC. ``upc`` is set only for a manufacturer's barcode that
    passes (or, from a stem, is completed with) the GS1 check digit; ``note`` says what was made of the site's
    code whenever that is anything but the code itself; ``short`` holds a PLU's or store item code's digits."""

    upc: str | None
    gtin14: str | None
    note: str | None
    short: str | None = None


def _page_note(digits: str, found: Barcode) -> str | None:
    """What was made of a code read off a page, in the page's terms (``parse_barcode``'s notes describe a lookup)."""
    if len(digits) == 8:
        if found.code != digits.zfill(12):
            return f"The site gives UPC-E {digits}; read as UPC-A {found.code}."
        return f"The site gives EAN-8 {digits}; read as {found.code}."
    if len(digits) < 12:
        zeros = 12 - len(digits)
        return f"The site gives {digits} without its leading zero{'s' if zeros > 1 else ''}; read as UPC-A {found.code}."
    if found.gtin14.startswith("00"):
        return None
    if found.gtin14[0] == "0":
        return f"The site gives EAN-13 {found.code}, which is not a UPC-A (it does not start with 0)."
    return (f"The site gives GTIN-14 {found.gtin14}; its packaging indicator {found.gtin14[0]} usually marks a case "
            "rather than the retail unit.")


def site_code(raw: str | int | None, *, stems: bool = False) -> SiteCode:
    """The one rule for a retailer's barcode field. A code of five digits or fewer (padding zeros aside) is a
    produce PLU or the store's own item code (``short_code_kind``), and like a store-assigned code it is never
    shown as a UPC. ``stems``: the site always drops the check digit, so a 10-12 digit code is a stem and is
    completed and marked even when it happens to pass the check itself (about one in ten does). Otherwise a
    code of a length no barcode has (under 8 or over 14 digits) or failing the check digit is not a UPC, and the
    note gives that reason. A valid code is canonicalised as ``parse_barcode`` does
    (GTIN-14 with leading zeros -> UPC-A)."""
    digits = re.sub(r"\D", "", str(raw or ""))
    if not digits or not digits.strip("0"):
        return SiteCode(None, None, None)
    if significant := short_code(digits):  # also one zero-padded to a GTIN's width
        return SiteCode(None, None, short_code_note(digits), significant)
    note = None
    if stems and 10 <= len(digits) <= 12:
        full, kind = complete_stem(digits.zfill(11) if len(digits) == 10 else digits)
        found = parse_barcode(full)
        note = f"The site gives {digits} without its check digit; completed as {kind} {found.code}."
    elif not 8 <= len(digits) <= 14:  # no barcode is this long (a short code's digits were taken above)
        return SiteCode(None, None, f"The site's code {digits} has {len(digits)} digits, too "
                                    f"{'few' if len(digits) < 8 else 'many'} for a barcode (8 to 14), so it is not "
                                    "shown as a UPC.")
    else:
        try:
            found = parse_barcode(digits)
        except InvalidBarcodeError:
            return SiteCode(None, None, f"The site's code {digits} fails the GS1 check digit, so it is not shown as a UPC.")
    if note is None:  # zero padding alone (a GTIN-14 of a UPC-A) is not worth a note
        note = _page_note(digits, found)
    # A GTIN-14 with six leading zeros is a GTIN-8 (EAN-8), whatever width the site padded it to.
    gtin8 = found.gtin14[6:] if found.gtin14.startswith("000000") else None
    if is_store_code(found.code) or (gtin8 is not None and gtin8.startswith("2")):
        return SiteCode(None, None, f"The site's code {digits} is assigned by the store (variable-measure or in-store), "
                                    "not a manufacturer's UPC.")
    return SiteCode(found.code, found.gtin14, note)
