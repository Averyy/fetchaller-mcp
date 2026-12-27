"""Excel workbooks read by ``fetch`` as JSON (``content/xlsx.py``)."""

from __future__ import annotations

import io
import json
import zipfile
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from fetchaller.cache.part_store import PartStore
from fetchaller.security.ssrf import HostVerdict
from fetchaller.tools.fetch import default_timeout, fetch_url

pytestmark = pytest.mark.asyncio

_FIXTURES = Path(__file__).parent / "fixtures" / "xlsx"
_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
_MARK = "_fetchaller_truncated"
_TIMEOUT = 120
"""Each read starts parser processes, which take seconds to start on a loaded Mac."""


class _Response:
    status_code = 200

    def __init__(self, body: bytes, content_type: str, url: str):
        self.content = body
        self.headers = {"content-type": content_type}
        self.url = url


class _Site:
    """Serves one file and counts the requests that reach it."""

    def __init__(self, body: bytes, content_type: str = _XLSX, url: str = "https://files.example.com/book.xlsx"):
        self.answer = _Response(body, content_type, url)
        self.requests = 0
        self.parts = PartStore()

    async def get(self, url, **_kwargs):
        self.requests += 1
        return self.answer

    def add_cookie(self, *_args):
        pass

    async def read(self, **kwargs) -> dict:
        with (
            patch("fetchaller.tools.fetch.wafer.AsyncSession", return_value=self),
            patch(
                "fetchaller.tools.fetch.check_host",
                new=AsyncMock(return_value=HostVerdict("files.example.com", False, [])),
            ),
        ):
            return await fetch_url(self.answer.url, parts=self.parts, timeout=_TIMEOUT, **kwargs)


def _fixture(name: str) -> bytes:
    return (_FIXTURES / name).read_bytes()


async def _sheets(site: _Site) -> list[dict]:
    result = await site.read()
    assert "error" not in result, result
    assert result["content_type"] == "json"
    return json.loads(result["content"])["sheets"]


async def test_sheets_come_in_order_with_dates_and_their_own_row_numbers():
    sheets = await _sheets(_Site(_fixture("lump_sum_worksheet.xlsx")))
    assert [sheet["name"] for sheet in sheets] == ["LS Calculator", "Disclaimer", "Resources"]
    first = sheets[0]["rows"]
    assert first["1"][9] == "2019-08-07"
    assert first["3"][9] == 16
    assert "4" not in first
    assert first["1"][1:7] == [None] * 6
    assert first["40"][9] == "00"


async def test_a_mislabelled_workbook_keeps_text_cells_as_stored():
    site = _Site(_fixture("state-geocodes-v2023.xlsx"), "application/octet-stream")
    rows = (await _sheets(site))[0]["rows"]
    assert rows["6"] == ["1", 0, "00", "Northeast Region"]
    assert rows["8"] == ["1", "1", "09", "Connecticut"]


async def test_a_long_workbook_is_read_to_the_end_through_next_offset():
    """A pointer into a row ("/sheets/0/rows/8/2") starts that row's part at that column."""
    site = _Site(_fixture("state-geocodes-v2023.xlsx"))
    whole = (await _sheets(site))[0]["rows"]
    site.requests = 0
    rows: dict[str, list] = {}
    offset = None
    for reads in range(1, 40):
        result = await site.read(max_tokens=150, offset=offset)
        assert "error" not in result, result
        part = json.loads(result["content"])
        pointer = offset.partition("#")[0].split("/") if offset else []
        for number, cells in part["sheets"][0]["rows"].items():
            column = int(pointer[5]) if len(pointer) > 5 and pointer[4] == number else 0
            assert number not in rows or (len(pointer) > 4 and pointer[4] == number)
            rows[number] = rows.get(number, [])[:column] + cells
        offset = part.get(_MARK, {}).get("next_offset")
        if offset is None:
            break
    assert offset is None and reads > 2
    assert list(rows) == list(whole)
    assert rows == whole
    assert site.requests == 1


_RULES = {
    "A": "40:00:00",
    "B": "6.28%",
    "C": "2026-12-31T23:59:59.997",
    "D": "00:03:43.13",
    "E": "012-34-5678",
    "F": "02134",
    "G": "02134-1234",
    "H": Decimal("1234.5"),
    "I": 750,
    "J": -1200,
    "K": 1234567,
    "L": Decimal("5.5"),
    "M": "=SUM(H2:I2)",
    "N": "line one\nline two",
    "O": True,
    "P": "#N/A",
    "Q": "plain bold",
    "R": Decimal("1234.5"),
    "S": Decimal("12.5"),
    "T": 1234567,
    "U": 1200,
    "V": 1,
    "W": Decimal("42.5"),
    "X": "06 12 34 56 78",
    "Y": 1234567,
    "Z": "36:00:00",
}


async def test_each_cell_states_what_excel_shows_and_units_are_told_only_where_they_apply():
    result = await _Site(_fixture("openpyxl_rules.xlsx")).read()
    rules, mixed, switching, old = json.loads(result["content"], parse_float=Decimal)["sheets"]
    assert dict(zip(_RULES, rules["rows"]["2"], strict=True)) == _RULES
    assert rules["units"] == {
        "H": "\u20ac",
        "I": "ML",
        "J": "$",
        "K": "$",
        "L": "%",
        "R": "US$",
        "S": "lbs",
        "T": "1000 shown as $1",
        "U": "1 shown as (1)",
        "V": "above 0 shown as Yes, 0 shown as No",
        "W": "currency",
    }
    assert mixed["units"] == {"B1": "A", "B3:B4": "$"}
    assert (switching["units"]["A49"], switching["units"]["A50"]) == ("CAD", "USD")
    assert (switching["rows"]["50"], switching["rows"]["51"]) == ([50], ["51 CAD"])
    assert old == {"name": "Old", "hidden": True, "rows": {"1": ["x"]}}


async def test_a_cut_workbook_names_every_sheet_and_opens_any_of_them():
    site = _Site(_fixture("lump_sum_worksheet.xlsx"))
    cut = json.loads((await site.read(max_tokens=300))["content"])
    assert cut["sheet_rows"] == {"LS Calculator": 40, "Disclaimer": 8, "Resources": 9}
    assert [sheet["name"] for sheet in cut["sheets"]] == ["LS Calculator"]
    last = json.loads((await site.read(offset="/sheets/2"))["content"])
    assert [sheet["name"] for sheet in last["sheets"]] == ["Resources"]


async def test_a_sheet_says_what_it_hides_and_what_is_not_given():
    parts, chart = await _sheets(_Site(_fixture("xlsxwriter_left_out.xlsx")))
    assert parts["not_given"] == "2 notes, 2 pictures, 1 chart, 1 text box, 1 link address"
    assert (parts["hidden_rows"], parts["hidden_columns"]) == ("3:4", "B")
    assert parts["rows"]["2"] == ["Bolt", 40, "Data sheet"]
    assert chart == {"name": "Stock chart", "not_given": "the whole sheet, a chart", "rows": {}}


async def test_hidden_columns_past_those_named_are_counted():
    columns = "".join(f'<col min="{n}" max="{n}" hidden="1"/>' for n in range(2, 142, 2))
    sheet = _worksheet('<row r="1"><c r="EL1"><v>1</v></c></row>').replace(
        b"<sheetData>", f"<cols>{columns}</cols><sheetData>".encode()
    )
    assert (await _sheets(_Site(_book(sheet))))[0]["hidden_columns"].endswith("CV, and 20 more")


async def test_a_stored_zero_is_no_result_in_a_workbook_that_recalculates_on_load():
    sheets = await _sheets(_Site(_fixture("xlsxwriter_placeholders.xlsx")))
    assert sheets[0]["rows"]["1"] == ["=SUM(B1:C1)", 5, 0]


async def test_a_shared_formula_keeps_its_stored_zero_and_says_whose_it_is_without_a_result():
    first = '<c r="A1"><f t="shared" ref="A1:A3" si="0">B1-1</f><v>6</v></c>'
    follower = '<f t="shared" si="0"/>'
    rows = (
        f'<row r="1">{first}</row><row r="2"><c r="A2">{follower}<v>0</v></c></row>'
        f'<row r="3"><c r="A3">{follower}</c></row>'
    )
    sheets = await _sheets(_Site(_book(_worksheet(rows), '<calcPr fullCalcOnLoad="1"/>')))
    assert sheets[0]["rows"] == {"1": [6], "2": [0], "3": ["=(the formula of A1, moved to this cell)"]}


async def test_a_macro_workbook_gives_built_in_date_times_and_the_shortest_spelling_of_a_number():
    """Excel stored this number as 0.98026851377699997."""
    site = _Site(_fixture("test1.xlsm"), "application/vnd.ms-excel.sheet.macroEnabled.12")
    result = await site.read()
    row = json.loads(result["content"], parse_float=Decimal)["sheets"][0]["rows"]["2"]
    assert row[:2] == ["2000-01-03T00:00:00", Decimal("0.980268513777")]


@pytest.mark.parametrize(
    ("name", "content_type", "says"),
    [
        ("test1.xls", "application/vnd.ms-excel", "old Excel .xls workbook"),
        ("example_password.xlsx", _XLSX, "password-protected"),
    ],
)
async def test_a_workbook_that_cannot_be_read_is_named(name, content_type, says):
    result = await _Site(_fixture(name), content_type).read()
    assert says in result["error"]
    assert "content" not in result


@pytest.mark.parametrize("charset", ["utf-8", "cp1252", "utf-16"])
async def test_text_sent_under_an_excel_type_is_given_as_text(charset):
    text = "SKU,Name\n00018,Caf\u00e9 \u2013 12 \u20ac\n"
    result = await _Site(text.encode(charset), "application/vnd.ms-excel").read()
    assert (result["content_type"], result["content"]) == ("text", text)


async def test_bytes_under_an_excel_type_that_are_no_text_are_refused():
    result = await _Site(b"\x89\x00\x01", "application/vnd.ms-excel").read()
    assert "its content is not one" in result["error"]


async def test_a_workbook_address_gets_time_for_the_conversion():
    assert default_timeout("https://files.example.com/lists/Book.XLSX?v=2", 10) == 45


async def test_a_zip_that_is_no_workbook_is_still_unsupported():
    other = _archive({"notes.txt": b"xl/workbook.xml"}, zipfile.ZIP_STORED)
    result = await _Site(other, "application/zip").read()
    assert result["error"] == "Unsupported content type: application/zip"


_MAIN = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'


def _archive(members: dict[str, bytes | list[bytes]], compression: int = zipfile.ZIP_DEFLATED) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression) as archive:
        for name, content in members.items():
            with archive.open(name, "w") as member:
                for chunk in [content] if isinstance(content, bytes) else content:
                    member.write(chunk)
    return buffer.getvalue()


def _book(sheet: bytes | list[bytes], settings: str = "") -> bytes:
    """A minimal workbook around one worksheet."""
    relationships = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    return _archive(
        {
            "xl/workbook.xml": (
                f'<workbook {_MAIN} xmlns:r="{relationships}">'
                f'<sheets><sheet name="s" sheetId="1" r:id="rId1"/></sheets>{settings}</workbook>'
            ).encode(),
            "xl/_rels/workbook.xml.rels": (
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                f'<Relationship Id="rId1" Type="{relationships}/worksheet" Target="worksheets/sheet1.xml"/>'
                "</Relationships>"
            ).encode(),
            "xl/worksheets/sheet1.xml": sheet,
        }
    )


def _worksheet(rows: str) -> bytes:
    return f"<worksheet {_MAIN}><sheetData>{rows}</sheetData></worksheet>".encode()


@pytest.mark.parametrize(
    ("sheet", "says"),
    [
        pytest.param(
            [b"<worksheet ", _MAIN.encode(), b">", *[b" " * 1_048_576] * 257, b"</worksheet>"],
            "256MB limit",
            id="zip-bomb",
        ),
        pytest.param(
            b'<!DOCTYPE worksheet [<!ENTITY a "aaaaaaaaaa">]>' + _worksheet('<row><c t="str"><v>&a;</v></c></row>'),
            "DOCTYPE",
            id="doctype",
        ),
        pytest.param(_worksheet('<row><c r="ZZZ1"><v>1</v></c></row>'), "XFD", id="past-the-last-column"),
        pytest.param(_worksheet('<row><c r="XFD1"><v>1</v></c></row>' * 700), "50MB limit", id="far-columns"),
    ],
)
async def test_a_hostile_workbook_is_refused(sheet, says):
    result = await _Site(_book(sheet)).read()
    assert says in result["error"]
    assert "content" not in result
