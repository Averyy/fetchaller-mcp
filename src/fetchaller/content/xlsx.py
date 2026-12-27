"""Excel workbooks (``.xlsx``/``.xlsm``) as JSON, from untrusted bytes."""

from __future__ import annotations

import codecs
import io
import json
import math
import operator
import posixpath
import re
import unicodedata
import zipfile
import zlib
from collections import Counter
from datetime import date, timedelta
from decimal import Decimal
from typing import NamedTuple
from urllib.parse import urlparse

from lxml import etree

MAX_DECOMPRESSED_BYTES = 256 * 1024 * 1024

_XLSX_MIMES = frozenset(
    {
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "application/vnd.ms-excel.sheet.macroenabled.12",
    }
)
_XLS_MIME = "application/vnd.ms-excel"
_XLSB_MIME = "application/vnd.ms-excel.sheet.binary.macroenabled.12"
_EXCEL_MIMES = _XLSX_MIMES | {_XLS_MIME, _XLSB_MIME}
_ODS_MIME = "application/vnd.oasis.opendocument.spreadsheet"
_GENERIC_MIMES = frozenset({"", "application/octet-stream", "binary/octet-stream", "application/zip"})

_ZIP_MAGIC = b"PK\x03\x04"
_OLE_MAGIC = b"\xd0\xcf\x11\xe0"
_UTF_16_MARKS = (codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)
_CONTROLS = re.compile(r"[\x00-\x08\x0b\x0e-\x1f]")
_CHARSET = re.compile(r"charset\s*=\s*[\"']?([\w.:-]+)", re.IGNORECASE)


def _stream_name(name: str) -> bytes:
    return (name + "\0").encode("utf-16-le")


_XLS_STREAM = _stream_name("Workbook")
_ENCRYPTED_STREAM = _stream_name("EncryptedPackage")
_OTHER_OFFICE_STREAMS = (_stream_name("WordDocument"), _stream_name("PowerPoint Document"))

_OLD_XLS = "This is an old Excel .xls workbook, which cannot be read; only .xlsx and .xlsm workbooks can."
_ENCRYPTED = "This is a password-protected Excel workbook, which cannot be read."
_XLSB = "This is an Excel binary .xlsb workbook, which cannot be read; only .xlsx and .xlsm workbooks can."
_ODS = "This is an OpenDocument .ods spreadsheet, which cannot be read; only .xlsx and .xlsm workbooks can."
_OLE_OTHER = "This is an OLE compound file, not an .xlsx workbook, and cannot be read."
_NOT_A_WORKBOOK = "The server calls this file an Excel workbook, but its content is not one."
_DAMAGED = "The Excel workbook is damaged and cannot be read."
_NO_SHEET = "The Excel workbook has no worksheet that can be read."

_MAIN_NAMESPACES = (
    "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
    "http://purl.oclc.org/ooxml/spreadsheetml/main",
)
_TAGS = {
    f"{{{namespace}}}{name}": name
    for namespace in _MAIN_NAMESPACES
    for name in (
        "workbook", "workbookPr", "calcPr", "f", "sheet", "styleSheet", "numFmts", "numFmt", "cellXfs", "xf", "sst", "si", "is",
        "t", "rPh", "worksheet", "sheetData", "col", "row", "c", "v",
    )
}
_RELATIONSHIP = "{http://schemas.openxmlformats.org/package/2006/relationships}Relationship"

_MAX_ROW = 1_048_576
_MAX_COLUMN = 16_384
_MAX_NUMBER_CHARS = 4000
"""Python refuses to parse an integer of more than 4,300 digits, so a longer one stays text."""
_MAX_FORMAT_CHARS = 255
_MAX_UNIT_RUNS = 50
_MAX_HIDDEN_RUNS = 50
_SHOWN_AS = " shown as "
_CELL_REF = re.compile(r"([A-Za-z]{1,3})[0-9]*")
_ROW_REF = re.compile(r"0*([0-9]{1,8})(?:\.0*)?")
_NUMBER = re.compile(r"([+-]?)([0-9]*)(\.[0-9]*)?([eE][+-]?[0-9]+)?")
_FORMAT_TOKEN = re.compile(
    r'"[^"]*"?|\\.|[_*].|\[[^\]]*\]?|general|(?<=[0#?.])e[+-](?=[0#?])|.', re.DOTALL | re.IGNORECASE
)
_PLACES = ("0", "#", "?")
_DATE_LETTERS = frozenset("ymdhs")
_ERA_LETTERS = frozenset("egab")
_SECOND_FRACTION = re.compile(r"(?<![a-rt-z])s+[.,]0+")
_CERTAIN_DATE = re.compile(r"yy|h:m|m:s")
_ANY_DIGIT = re.compile(r"[0#?]|general")
_THOUSANDS = re.compile(r"(?<=0),+(?![,0])")
_MINUS_SIGNS = ("-", "\u2013", "\u2212")
_GROUP_SEPARATORS = " \u00a0\u2009\u202f'\u2019.,"
_SCALE_WORDS = frozenset(
    "k m mm b bn t tn mn mil mill mio mln mld mrd thousand thousands million millions billion billions".split()
)
_ELAPSED = re.compile(r"\[(h+|m+|s+)\]", re.IGNORECASE)
_CONDITION = re.compile(r"\[(<=|>=|<>|<|>|=)\s*(-?[0-9]+(?:\.[0-9]+)?)\]")
_SYMBOL = re.compile(r"\[\$([^-\]]*)[^\]]*\]")
_ESCAPE = re.compile(
    r"_x([Dd][89ABab][0-9A-Fa-f]{2})__x([Dd][C-Fc-f][0-9A-Fa-f]{2})_|_x([0-9A-Fa-f]{4})_"
)
_COMPARISONS = {
    "<": operator.lt,
    "<=": operator.le,
    ">": operator.gt,
    ">=": operator.ge,
    "=": operator.eq,
    "<>": operator.ne,
}

_BUILTIN_CODES = {
    **dict.fromkeys((5, 6, 7, 8, 42, 44), '#,##0" currency"'),
    9: "0%",
    10: "0.00%",
    **dict.fromkeys((14, 15, 16, 17, *range(27, 37), *range(50, 59)), "yyyy-m-d"),
    **dict.fromkeys((18, 19, 20, 21, 45, 47), "h:mm"),
    22: "yyyy-m-d h:mm",
    46: "[h]:mm:ss",
}
"""What the formats that a file only numbers stand for. The currency of 5 to 8, 42 and 44 is the reader's own."""

_LEFT_OUT = {
    "note": "notes",
    "picture": "pictures",
    "chart": "charts",
    "diagram": "diagrams",
    "text box": "text boxes",
    "link address": "link addresses",
    "embedded file": "embedded files",
    "unreadable part": "unreadable parts",
}


class _Section(NamedTuple):
    """One ``;`` section of a number format.

    ``kind`` is "elapsed", "date", "percent", "mask", "number", or "text" for one that shows ``text`` in place of the
    number. ``unit`` is what ``units`` says of a number, and ``as_negative`` what it says of one above 0 that the
    section shows like a negative one.
    """

    condition: tuple | None
    kind: str
    shows_date: bool = False
    shows_time: bool = False
    counts_days: bool = False
    mask: tuple[tuple[bool, str], ...] = ()
    unit: str = ""
    as_negative: str = ""
    text: str = ""


class _XlsxError(Exception):
    """A workbook that cannot be read, in one sentence for the caller."""


_DAMAGE = (
    zipfile.BadZipFile,
    zlib.error,
    etree.LxmlError,
    ArithmeticError,
    EOFError,
    LookupError,
    NotImplementedError,
    OSError,
    RuntimeError,
    ValueError,
)


def is_spreadsheet(data: bytes, mime: str) -> bool:
    """Whether ``workbook_worker`` should look at a body: a cheap test that parses nothing."""
    if mime in _EXCEL_MIMES or mime == _ODS_MIME:
        return True
    if data.startswith(_ZIP_MAGIC) and b"xl/workbook.xml" in data:
        return True
    if mime not in _GENERIC_MIMES:
        return False
    if data.startswith(_ZIP_MAGIC):
        return b"xl/workbook.bin" in data or _is_ods(data)
    return data.startswith(_OLE_MAGIC) and (_XLS_STREAM in data or _ENCRYPTED_STREAM in data)


def text_export(data: bytes, content_type: str) -> str | None:
    """The text of a body under an Excel type that is plain text, as CSV exports and error messages often are.

    It is read as UTF-16 when it starts with that mark, else as UTF-8, as the charset the server names, or as
    Windows-1252, in which Excel saves a CSV file on a Western computer.
    """
    mime, _, parameters = content_type.partition(";")
    if mime.strip().lower() not in _EXCEL_MIMES or not data.strip():
        return None
    named = _CHARSET.search(parameters)
    charsets = ("utf-16",) if data.startswith(_UTF_16_MARKS) else ("utf-8-sig", named and named.group(1), "cp1252")
    for charset in filter(None, charsets):
        try:
            text = data.decode("cp1252" if codecs.lookup(charset).name in ("iso8859-1", "ascii") else charset)
        except (LookupError, UnicodeError):
            continue
        return None if _CONTROLS.search(text) else text
    return None


def _is_ods(data: bytes) -> bool:
    return data[30:38] == b"mimetype" and data[38 : 38 + len(_ODS_MIME)] == _ODS_MIME.encode()


def _part_key(name: str) -> str:
    """A part name as packages compare them: without case, ``\\`` read as ``/``."""
    return name.replace("\\", "/").lstrip("/").lower()


def workbook_worker(data: bytes, mime: str, url: str, max_json_bytes: int) -> tuple[str, object]:
    """``("ok", JSON bytes)``, ``("error", sentence)``, or ``("other", None)`` for a file that is no spreadsheet."""
    excel = mime in _EXCEL_MIMES
    try:
        if _is_ods(data):
            raise _XlsxError(_ODS)
        if data.startswith(_OLE_MAGIC):
            return _refuse_ole(data, excel, url)
        if not data.startswith(_ZIP_MAGIC):
            raise _XlsxError(_ODS if mime == _ODS_MIME else _NOT_A_WORKBOOK)
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            book = _Workbook(archive, max_json_bytes)
            if "xl/workbook.bin" in book.parts:
                raise _XlsxError(_XLSB)
            if "xl/workbook.xml" not in book.parts:
                if mime in (_ODS_MIME, _XLSB_MIME):
                    raise _XlsxError(_ODS if mime == _ODS_MIME else _XLSB)
                if not excel:
                    return "other", None
            return "ok", book.to_json()
    except _XlsxError as exc:
        return "error", str(exc)
    except _DAMAGE:
        return "error", _DAMAGED


def _refuse_ole(data: bytes, excel: bool, url: str) -> tuple[str, object]:
    """An OLE file is never read; it is named when its streams, type or URL say what it is."""
    named = excel or urlparse(url).path.lower().endswith((".xls", ".xlsx", ".xlsm", ".xlsb"))
    if any(stream in data for stream in _OTHER_OFFICE_STREAMS) and not named:
        return "other", None
    if _XLS_STREAM in data:
        return "error", _OLD_XLS
    if not named:
        return "other", None
    return "error", _ENCRYPTED if _ENCRYPTED_STREAM in data else _OLE_OTHER


class _Target:
    """A parser target, so no tree is ever built. A DOCTYPE stops the parse before any of it is used."""

    root = ""

    def __init__(self) -> None:
        self._seen_root = False

    def doctype(self, name, public_id, system_url) -> None:
        raise _XlsxError("The Excel workbook has a part with a DOCTYPE, which is refused.")

    def start(self, tag, attributes) -> None:
        if not self._seen_root:
            if self.root and _TAGS.get(tag) != self.root:
                raise _XlsxError(_DAMAGED)
            self._seen_root = True
        self.open(_TAGS.get(tag), tag, attributes)

    def end(self, tag) -> None:
        self.shut(_TAGS.get(tag))

    def open(self, name, tag, attributes) -> None:
        pass

    def shut(self, name) -> None:
        pass

    def data(self, text) -> None:
        pass

    def close(self) -> None:
        pass


class _Relationships(_Target):
    def __init__(self, folder: str) -> None:
        super().__init__()
        self.folder = folder
        self.found: dict[str, tuple[str, str | None]] = {}

    def open(self, name, tag, attributes) -> None:
        if tag != _RELATIONSHIP:
            return
        kind = attributes.get("Type", "").rsplit("/", 1)[-1]
        target = attributes.get("Target", "").replace("\\", "/")
        if attributes.get("TargetMode") == "External":
            path = None
        elif target.startswith("/"):
            path = posixpath.normpath(target.lstrip("/"))
        else:
            path = posixpath.normpath(posixpath.join(self.folder, target))
        self.found[attributes.get("Id", "")] = (kind, path)


class _Sheets(_Target):
    root = "workbook"

    def __init__(self) -> None:
        super().__init__()
        self.sheets: list[tuple[str, bool, str]] = []
        self.date1904 = False
        self.full_calc = False

    def open(self, name, tag, attributes) -> None:
        if name == "calcPr":
            self.full_calc = _is_true(attributes.get("fullCalcOnLoad"))
        elif name == "workbookPr":
            self.date1904 = _is_true(attributes.get("date1904"))
        elif name == "sheet":
            relationship = next(
                (value for key, value in attributes.items() if key.endswith("relationships}id")),
                "",
            )
            hidden = attributes.get("state") in ("hidden", "veryHidden")
            self.sheets.append((attributes.get("name", ""), hidden, relationship))


class _Styles(_Target):
    root = "styleSheet"

    def __init__(self) -> None:
        super().__init__()
        self.codes: dict[int, str] = {}
        self.style_formats: list[int] = []
        self._inside = ""

    def open(self, name, tag, attributes) -> None:
        if name in ("numFmts", "cellXfs"):
            self._inside = name
        elif name == "numFmt" and self._inside == "numFmts":
            self.codes[int(attributes.get("numFmtId", ""))] = attributes.get("formatCode", "")
        elif name == "xf" and self._inside == "cellXfs":
            self.style_formats.append(int(attributes.get("numFmtId", "0")))

    def shut(self, name) -> None:
        if name in ("numFmts", "cellXfs"):
            self._inside = ""


class _LeftOut(_Target):
    """Counts what a notes or drawing part adds to a sheet; what is drawn again for old programs counts once."""

    def __init__(self) -> None:
        super().__init__()
        self.counts: Counter[str] = Counter()
        self._fallbacks = 0
        self._shape = False

    def open(self, name, tag, attributes) -> None:
        local = tag.rpartition("}")[2]
        if local == "Fallback":
            self._fallbacks += 1
        elif self._fallbacks:
            return
        elif local == "comment":
            self.counts["note"] += 1
        elif local == "pic":
            self.counts["picture"] += 1
        elif local == "sp":
            self._shape = True
        elif local == "graphicData":
            uri = attributes.get("uri", "")
            for kind in ("chart", "diagram"):
                self.counts[kind] += kind in uri

    def end(self, tag) -> None:
        local = tag.rpartition("}")[2]
        if local == "Fallback":
            self._fallbacks -= 1
        elif local == "sp":
            self._shape = False

    def data(self, text) -> None:
        if self._shape and not self._fallbacks and text.strip():
            self.counts["text box"] += 1
            self._shape = False


class _Text(_Target):
    """Collects the ``t`` runs of one string item, leaving out phonetic ones.

    What is collected is counted against ``room`` as it arrives, so one huge string is refused before it is held.
    """

    def __init__(self, limit: int) -> None:
        super().__init__()
        self.limit = limit
        self.room = limit
        self.pieces: list[str] | None = None
        self._phonetic = 0
        self._collecting = False

    def open_text(self, name) -> None:
        if name == "rPh":
            self._phonetic += 1
        elif name == "t" and self.pieces is not None and not self._phonetic:
            self._collecting = True

    def shut_text(self, name) -> None:
        if name == "rPh":
            self._phonetic -= 1
        elif name == "t":
            self._collecting = False

    def keep(self, pieces: list[str], text: str) -> None:
        self.room -= len(text) if text.isascii() else len(text.encode())
        if self.room < 0:
            raise _too_large(self.limit)
        pieces.append(text)

    def data(self, text) -> None:
        if self._collecting:
            self.keep(self.pieces, text)


class _SharedStrings(_Text):
    root = "sst"

    def __init__(self, limit: int) -> None:
        super().__init__(limit)
        self.strings: list[str] = []

    def open(self, name, tag, attributes) -> None:
        if name == "si":
            self.pieces = []
        else:
            self.open_text(name)

    def shut(self, name) -> None:
        if name == "si" and self.pieces is not None:
            self.strings.append(_unescape("".join(self.pieces)))
            self.pieces = None
        else:
            self.shut_text(name)


def _too_large(limit: int) -> _XlsxError:
    return _XlsxError(f"The workbook's JSON would exceed the {limit // (1024 * 1024)}MB limit.")


def _unescape(text: str) -> str:
    """OOXML's ``_xHHHH_`` escapes decoded; a lone surrogate stays as stored, ``\\r\\n`` becomes ``\\n``."""
    if "_x" in text:
        text = _ESCAPE.sub(_unescaped, text)
    return text.replace("\r\n", "\n")


def _unescaped(match: re.Match) -> str:
    high, low, single = match.groups()
    if single is None:
        return chr(0x10000 + ((int(high, 16) - 0xD800) << 10) + int(low, 16) - 0xDC00)
    code = int(single, 16)
    return match.group(0) if 0xD800 <= code <= 0xDFFF else chr(code)


class _Output:
    """The JSON as it is written, refused as soon as it passes the cap."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.size = 0
        self.pieces: list[bytes] = []
        self._pending: list[str] = []

    def count(self, text: str) -> None:
        self.size += len(text) if text.isascii() else len(text.encode())
        if self.size > self.limit:
            raise _too_large(self.limit)

    def write(self, text: str) -> None:
        self.count(text)
        self.add(text)

    def add(self, text: str) -> None:
        """Append text that has already been counted."""
        self._pending.append(text)
        if len(self._pending) >= 1000:
            self._flush()

    def reserve(self) -> int:
        """Keep a place for text that is only known later; ``fill`` it by the number returned."""
        self._flush()
        self.pieces.append(b"")
        return len(self.pieces) - 1

    def fill(self, place: int, text: str) -> None:
        """Put text that has already been counted in a reserved place."""
        self.pieces[place] = text.encode()

    def _flush(self) -> None:
        self.pieces.append("".join(self._pending).encode())
        self._pending.clear()

    def value(self) -> bytes:
        self._flush()
        return b"".join(self.pieces)


class _Worksheet(_Text):
    root = "worksheet"

    def __init__(self, book: _Workbook) -> None:
        super().__init__(book.output.limit)
        self.book = book
        self.output = book.output
        self.numbers: set[int] = set()
        self.units: dict[int, list[list]] = {}
        self.crowded: set[int] = set()
        self.in_order = True
        self.row = 0
        self.values: list[str] | None = None
        self.column = 0
        self.cell: tuple[str, int] | None = None
        self.value: list[str] | None = None
        self.formula: list[str] | None = None
        self.rows_written = 0
        self.pictures = 0
        self._into: list[str] | None = None
        self._rich = False
        self._shared: str | None = None
        self._shared_by: dict[str, str] = {}
        self._widest = 0
        self._hidden_row = False
        self._hidden_rows: list[list[int]] = []
        self._hidden_columns: list[list[int]] = []

    def open(self, name, tag, attributes) -> None:
        if name == "c":
            self._open_cell(attributes)
        elif name == "v":
            if self.cell is not None:
                self.value = self._into = []
        elif name == "f":
            if self.cell is not None:
                self.formula = self._into = []
                self._shared = attributes.get("si") if attributes.get("t") == "shared" else None
        elif name == "row":
            self._open_row(attributes.get("r"))
            self._hidden_row = _is_true(attributes.get("hidden"))
        elif name == "col":
            first, last = attributes.get("min", ""), attributes.get("max", "")
            if _is_true(attributes.get("hidden")) and first.isdecimal() and last.isdecimal():
                _add_run(self._hidden_columns, int(first), int(last))
        elif name == "is":
            if self.cell is not None:
                self.pieces = []
        else:
            self.open_text(name)

    def shut(self, name) -> None:
        if name == "c":
            self._shut_cell()
        elif name in ("v", "f"):
            self._into = None
        elif name == "row":
            self._shut_row()
        else:
            self.shut_text(name)

    def data(self, text) -> None:
        if self._into is not None:
            self.keep(self._into, text)
        else:
            super().data(text)

    def _open_row(self, reference: str | None) -> None:
        if self.values is not None:
            raise _XlsxError(_DAMAGED)
        if reference is None:
            number = self.row + 1
        else:
            match = _ROW_REF.fullmatch(reference)
            number = int(match.group(1)) if match else 0
        if not 1 <= number <= _MAX_ROW:
            raise _XlsxError("The Excel workbook has a row number outside Excel's 1 to 1,048,576.")
        if number in self.numbers:
            raise _XlsxError(f"The Excel workbook has row {number} twice and cannot be read.")
        self.numbers.add(number)
        self.in_order = self.in_order and number > self.row
        self.row = number
        self.values = []
        self.column = 0

    def _open_cell(self, attributes) -> None:
        if self.values is None:
            return
        if self.cell is not None:
            raise _XlsxError(_DAMAGED)
        reference = attributes.get("r")
        if reference is None:
            self.column += 1
        else:
            match = _CELL_REF.fullmatch(reference)
            if match is None:
                raise _XlsxError(_DAMAGED)
            self.column = 0
            for letter in match.group(1).upper():
                self.column = self.column * 26 + ord(letter) - ord("A") + 1
        if self.column > _MAX_COLUMN:
            raise _XlsxError("The Excel workbook has a cell past Excel's last column, XFD.")
        self.cell = (attributes.get("t", "n"), int(attributes.get("s", "0")))
        self.room = self.limit
        self.value = self.formula = self.pieces = self._shared = None
        self._rich = "vm" in attributes

    def _shut_cell(self) -> None:
        if self.cell is None:
            return
        kind, style = self.cell
        value = None if self.value is None else "".join(self.value)
        formula = None if self.formula is None else self._formula_text()
        if self._rich and kind == "e":
            if formula:
                value = None
            elif self.book.has_cell_pictures:
                self.pictures += 1
                kind, value = "n", None
        encoded, unit = self.book.encode(
            kind, style, value, None if self.pieces is None else "".join(self.pieces), formula, self._shared is not None
        )
        self.cell = None
        self.value = self.formula = self.pieces = self._into = None
        if encoded is None:
            return
        self._widest = max(self._widest, self.column)
        if unit is not None:
            encoded = self._note_unit(encoded, unit)
        gap = self.column - 1 - len(self.values)
        if gap > 0:
            self.output.count("null," * gap)
            self.values.extend(["null"] * gap)
        self.output.count(encoded + ",")
        if gap >= 0:
            self.values.append(encoded)
        else:
            self.values[self.column - 1] = encoded

    def _formula_text(self) -> str:
        """The cell's formula; one that a cell only shares is told by the cell that has it."""
        text = "".join(self.formula)
        if self._shared is None:
            return text
        if text:
            self._shared_by.setdefault(self._shared, f"{_column_letters(self.column)}{self.row}")
            return text
        source = self._shared_by.get(self._shared)
        return f"(the formula of {source}, moved to this cell)" if source else ""

    def _shut_row(self) -> None:
        if self.values is None:
            return
        if self.values:
            opening = f'{"," if self.rows_written else ""}"{self.row}":['
            self.output.count(opening + "]")
            self.output.add(opening + ",".join(self.values) + "]")
            self.rows_written += 1
            if self._hidden_row:
                _add_run(self._hidden_rows, self.row, self.row)
        self.values = None

    def hidden_json(self) -> str:
        """The ``hidden_rows`` and ``hidden_columns`` members with their commas: those that hold something."""
        columns = [
            (first, min(last, self._widest)) for first, last in self._hidden_columns if 0 < first <= min(last, self._widest)
        ]
        members = []
        for name, runs, label in (("hidden_rows", self._hidden_rows, str), ("hidden_columns", columns, _column_letters)):
            spans = [_span(label(first), label(last)) for first, last in runs[:_MAX_HIDDEN_RUNS]]
            if more := sum(last - first + 1 for first, last in runs[_MAX_HIDDEN_RUNS:]):
                spans.append(f"and {more} more")
            if spans:
                members.append(f'"{name}":{_dumps(", ".join(spans))},')
        return "".join(members)

    def _note_unit(self, literal: str, unit: str) -> str:
        """Keep a number's unit ("" for none) as a run of rows in its column, and give the number as it is written.

        A column that changes units more than ``_MAX_UNIT_RUNS`` times has them in its cells from there on.
        """
        if self.column in self.crowded:
            return _dumps(f"{literal} ({unit})" if _SHOWN_AS in unit else f"{literal} {unit}") if unit else literal
        runs = self.units.setdefault(self.column, [])
        if runs and runs[-1][2] == unit and runs[-1][1] < self.row:
            runs[-1][1] = self.row
            return literal
        if len(runs) == _MAX_UNIT_RUNS:
            self.crowded.add(self.column)
            return self._note_unit(literal, unit)
        if unit:
            self.output.count(f'"{_cells(self.column, self.row, _MAX_ROW)}":{_dumps(unit)},')
        runs.append([self.row, self.row, unit])
        return literal

    def units_json(self) -> str:
        """The sheet's ``units`` member with its comma, empty when no number has one.

        A column whose numbers all have one unit is named by its letters, any other by the cells that have it. Rows
        stored out of order make no ranges, so there a mixed column only says that it is one.
        """
        members = []
        for column, runs in sorted(self.units.items()):
            units = dict.fromkeys(unit for _, _, unit in runs)
            if column not in self.crowded and len(units) == 1:
                named = [(_column_letters(column), runs[0][2])]
            elif self.in_order:
                named = [(_cells(column, first, last), unit) for first, last, unit in runs]
            else:
                told = " / ".join(unit for unit in units if unit)
                named = [(_column_letters(column), told and f"{told} in some rows")]
            members += [f'"{cells}":{_dumps(unit)}' for cells, unit in named if unit]
        return f'"units":{{{",".join(members)}}},' if members else ""


def _column_letters(column: int) -> str:
    letters = ""
    while column > 0:
        column, rest = divmod(column - 1, 26)
        letters = chr(ord("A") + rest) + letters
    return letters


def _span(first: str, last: str) -> str:
    return first if first == last else f"{first}:{last}"


def _cells(column: int, first: int, last: int) -> str:
    """One column's cells from row ``first`` to ``last`` as Excel writes them."""
    letters = _column_letters(column)
    return _span(f"{letters}{first}", f"{letters}{last}")


def _add_run(runs: list[list[int]], first: int, last: int) -> None:
    if runs and runs[-1][1] == first - 1:
        runs[-1][1] = last
    else:
        runs.append([first, last])


def _is_true(value: str | None) -> bool:
    return (value or "").lower() in ("1", "true", "on")


class _Workbook:
    def __init__(self, archive: zipfile.ZipFile, max_json_bytes: int) -> None:
        self.archive = archive
        self.parts = {_part_key(info.filename): info for info in archive.infolist()}
        self.output = _Output(max_json_bytes)
        self.decompressed = 0
        self.strings: list[str] = []
        self.formats: list[tuple[_Section, ...] | None] = []
        self.date1904 = False
        self.full_calc = False
        self.has_cell_pictures = "xl/richdata/richvaluerel.xml" in self.parts

    def parse(self, name: str, target: _Target) -> _Target:
        """Stream one part into ``target``, counting what actually comes out of the archive.

        Only stored and deflated members are read: ``zipfile`` bounds what one read can inflate to for those alone.
        """
        info = self.parts.get(_part_key(name))
        if info is None:
            raise _XlsxError(f"The Excel workbook is missing its part {name[:100]} and cannot be read.")
        if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise _XlsxError(_DAMAGED)
        parser = etree.XMLParser(
            target=target, resolve_entities="internal", no_network=True, load_dtd=False, huge_tree=False
        )
        with self.archive.open(info) as member:
            while chunk := member.read(65_536):
                self.decompressed += len(chunk)
                if self.decompressed > MAX_DECOMPRESSED_BYTES:
                    limit = MAX_DECOMPRESSED_BYTES // (1024 * 1024)
                    raise _XlsxError(f"The workbook decompresses to more than the {limit}MB limit.")
                parser.feed(chunk)
        parser.close()
        return target

    def _main_part(self) -> str:
        if "_rels/.rels" in self.parts:
            for kind, path in self.parse("_rels/.rels", _Relationships("")).found.values():
                if kind == "officeDocument" and path is not None:
                    return path
        return "xl/workbook.xml"

    def to_json(self) -> bytes:
        main = self._main_part()
        workbook = self.parse(main, _Sheets())
        self.date1904 = workbook.date1904
        self.full_calc = workbook.full_calc
        folder, name = posixpath.split(main)
        relationships = self.parse(
            posixpath.join(folder, "_rels", f"{name}.rels"), _Relationships(folder)
        ).found
        related = {kind: path for kind, path in relationships.values() if path is not None}
        if "sharedStrings" in related:
            self.strings = self.parse(related["sharedStrings"], _SharedStrings(self.output.limit)).strings
        if "styles" in related:
            styles = self.parse(related["styles"], _Styles())
            compiled = {
                number: _compile(styles.codes.get(number, _BUILTIN_CODES.get(number)))
                for number in set(styles.style_formats)
            }
            self.formats = [compiled[number] for number in styles.style_formats]

        self.output.write("{")
        index = self.output.reserve()
        self.output.write('"sheets":[')
        rows: list[tuple[str, int]] = []
        read = 0
        for name, hidden, relationship in workbook.sheets:
            if not relationship:
                continue
            if relationship not in relationships:
                raise _XlsxError(_DAMAGED)
            kind, path = relationships[relationship]
            self.output.write(f'{"," if rows else ""}{{"name":{_dumps(name)},{"\"hidden\":true," if hidden else ""}')
            if kind != "worksheet" or path is None:
                whole = "the whole sheet, a chart" if kind == "chartsheet" else "the whole sheet"
                self.output.write(f'"not_given":{_dumps(whole)},"rows":{{}}}}')
                rows.append((name, 0))
                continue
            head = self.output.reserve()
            self.output.write('"rows":{')
            sheet = self.parse(path, _Worksheet(self))
            left_out = self._left_out(path, sheet.pictures)
            aside = f'"not_given":{_dumps(left_out)},' if left_out else ""
            aside += sheet.hidden_json()
            self.output.count(aside)
            self.output.fill(head, aside + sheet.units_json())
            self.output.write("}}")
            rows.append((name, sheet.rows_written))
            read += 1
        if not read:
            raise _XlsxError(_NO_SHEET)
        if len(rows) > 1:
            members = ",".join(f"{_dumps(name)}:{count}" for name, count in rows)
            contents = f'"sheet_rows":{{{members}}},'
            self.output.count(contents)
            self.output.fill(index, contents)
        self.output.write("]}")
        return self.output.value()

    def _left_out(self, path: str, pictures: int) -> str:
        """What a sheet holds that its rows do not give, as in "75 notes, 1 picture"; "" for nothing."""
        folder, name = posixpath.split(path)
        beside = posixpath.join(folder, "_rels", f"{name}.rels")
        counts = Counter(picture=pictures)
        if _part_key(beside) in self.parts:
            try:
                related = list(self.parse(beside, _Relationships(folder)).found.values())
                parts = {kind: part for kind, part in related if kind in ("comments", "drawing") and part is not None}
                counts["link address"] = sum(kind == "hyperlink" for kind, _ in related)
                counts["embedded file"] = sum(kind in ("oleObject", "package") for kind, _ in related)
                for part in parts.values():
                    counts.update(self.parse(part, _LeftOut()).counts)
            except (_XlsxError, *_DAMAGE):
                if self.decompressed > MAX_DECOMPRESSED_BYTES:
                    raise
                counts["unreadable part"] += 1
        return ", ".join(
            f"{counts[one]} {one if counts[one] == 1 else many}" for one, many in _LEFT_OUT.items() if counts[one]
        )

    def encode(
        self, kind: str, style: int, value: str | None, inline: str | None, formula: str | None, shared: bool = False
    ) -> tuple[str | None, str | None]:
        """One cell's JSON (None for a cell that holds nothing) and, for a number, the unit its format shows.

        The unit is "" for a number shown without one, and None for a 0 shown without one, since 0 of anything reads
        the same. A formula with no stored result gives its text. In a workbook that asks to be recalculated on load,
        a 0 beside a formula is a placeholder, so the text is given there too, but not for a shared formula, which
        only a program that calculates writes.
        """
        if formula is not None:
            if kind == "inlineStr":
                stored = inline is not None
            else:
                stored = value is not None and (kind == "str" or bool(value.strip()))
            if not stored or (formula and not shared and self.full_calc and kind == "n" and _is_zero(value)):
                return (_dumps(f"={formula}") if formula else "null"), None
        if kind == "inlineStr":
            return (None if inline is None else _dumps(_unescape(inline))), None
        if value is None:
            return None, None
        if kind == "str":
            return _dumps(_unescape(value)), None
        if kind in ("e", "d"):
            return _dumps(value), None
        text = value.strip()
        if not text:
            return None, None
        if kind == "s":
            if not (text.isascii() and text.isdigit() and int(text) < len(self.strings)):
                raise _XlsxError("The Excel workbook points at a shared string it does not have.")
            return _dumps(self.strings[int(text)]), None
        if kind == "b":
            return {"1": "true", "true": "true", "0": "false", "false": "false"}.get(text) or _dumps(value), None
        literal = _literal(text)
        if literal is None:
            return _dumps(value), None
        number = float(literal)
        no_unit = "" if number else None
        sections = self.formats[style] if 0 <= style < len(self.formats) else None
        section = None if sections is None else _choose(sections, number)
        if section is None:
            return literal, no_unit
        if section.kind in ("number", "text"):
            return literal, (number > 0 and section.as_negative) or section.unit or no_unit
        if section.kind == "date" and section.counts_days and number < 32:
            shown = _elapsed_text(number)
        elif section.kind == "date":
            shown = _date_text(number, section.shows_date, section.shows_time, self.date1904)
        elif section.kind == "elapsed":
            shown = _elapsed_text(number)
        elif section.kind == "percent":
            shown = _percent_text(literal)
        else:
            shown = _mask_text(literal, section.mask)
        return (literal, no_unit) if shown is None else (_dumps(shown), None)


def _dumps(text: str) -> str:
    return json.dumps(text, ensure_ascii=False)


def _literal(text: str) -> str | None:
    """A stored number as a JSON literal with the same value, or None when the text is no number.

    Excel writes doubles with 17 digits, so a long fraction or exponent form becomes the shortest spelling of the
    same double. An integer keeps all its digits.
    """
    match = _NUMBER.fullmatch(text)
    if match is None or len(text) > _MAX_NUMBER_CHARS:
        return None
    sign, whole, fraction, exponent = match.groups(default="")
    if not whole and len(fraction) < 2:
        return None
    fraction = fraction if len(fraction) > 1 else ""
    literal = f"{'-' if sign == '-' else ''}{whole.lstrip('0') or '0'}{fraction}{exponent}"
    significant = len((whole + fraction[1:]).lstrip("0"))
    if significant >= 16 and (fraction or exponent):
        number = float(literal)
        if number and math.isfinite(number):
            return repr(number)
    return literal


def _is_zero(value: str) -> bool:
    literal = _literal(value.strip())
    return literal is not None and Decimal(literal) == 0


def _compile(code: str | None) -> tuple[_Section, ...] | None:
    """A format code as its ``;`` sections for numbers, or None for one that reads as General.

    A last section with ``@`` is for text, unless it is the only one.
    """
    if code is None or len(code) > _MAX_FORMAT_CHARS:
        return None
    split: list[list[str]] = [[]]
    for token in _FORMAT_TOKEN.findall(code):
        if token == ";":
            split.append([])
        else:
            split[-1].append(token)
    if len(split) > 1 and "@" in split[-1]:
        split.pop()
    sections = [_section(tokens) for tokens in split[:3]]
    if words := _words_shown(sections):
        shared = next((section.unit for section in sections if section.unit), "")
        for at, section in enumerate(sections):
            if section.kind in ("number", "text"):
                unit = section.unit or shared
                sections[at] = section._replace(unit=f"{unit} ({words})" if unit else words)
    return tuple(sections)


def _words_shown(sections: list[_Section]) -> str:
    """Which numbers the format shows as words, as in "0 shown as n/a"; "" when it shows none so."""
    if len(sections) == 1:
        return sections[0].text and f"shown as {sections[0].text}"
    if any(section.condition for section in sections):
        which = [section.condition and f"{section.condition[0]}{section.condition[1]:g}" for section in sections]
    else:
        which = ["above 0", "below 0", "0"] if len(sections) == 3 else ["0 and above", "below 0"]
    return ", ".join(
        f"{numbers or 'others'}{_SHOWN_AS}{section.text}" for numbers, section in zip(which, sections) if section.text
    )


def _section(tokens: list[str]) -> _Section:
    condition = None
    elapsed = False
    for token in tokens:
        if token[0] == "[":
            if match := _CONDITION.fullmatch(token):
                condition = (match.group(1), float(match.group(2)))
            elapsed = elapsed or bool(_ELAPSED.fullmatch(token))
    if elapsed:
        return _Section(condition, "elapsed")
    bare = [token for token in tokens if token[0] not in '"\\_*[']
    letters = {character for character in "".join(bare).lower() if character.isalpha()}
    era = bool(letters) and letters <= _ERA_LETTERS
    if (letters & _DATE_LETTERS or era) and _is_date(tokens):
        shows_time = bool(letters & {"h", "s"})
        shows_date = era or bool(letters & {"y", "d"}) or ("m" in letters and not shows_time)
        counts_days = shows_time and "d" in letters and "y" not in letters
        return _Section(condition, "date", shows_date, shows_time, counts_days)
    if "%" in bare:
        return _Section(condition, "percent")
    if not any(token in _PLACES or token == "@" or len(token) > 1 for token in bare):
        text = "".join(map(_shown_literal, tokens)).strip()
        return _Section(condition, "text", text=text if any(map(_says_something, text)) else "")
    if mask := _digit_mask(tokens, bare):
        return _Section(condition, "mask", mask=mask)
    unit, as_negative = _units(tokens)
    return _Section(condition, "number", unit=unit, as_negative=as_negative)


def _is_date(tokens: list[str]) -> bool:
    """Whether a section with a date letter shows a date, and not a number beside unquoted letters as in ``US$ 0``.

    A date asks for digits only after its seconds. Zeros written into one, as in ``yyyy-mm-dd 00:00``, leave it a date.
    """
    code = ""
    for token in tokens:
        shown = _shown_literal(token)
        code += token if token[0] not in '"\\_*[' else shown if shown in (".", ",") else " "
    code = code.lower()
    return bool(_CERTAIN_DATE.search(code)) or not _ANY_DIGIT.search(_SECOND_FRACTION.sub("", code))


def _digit_mask(tokens: list[str], bare: list[str]) -> tuple[tuple[bool, str], ...]:
    """The digit places and the text of a section that shows a code or a telephone number, () for a quantity.

    Such a section has zeros alone, a 0 before a ``#``, or text between its digits that is no thousands separator.
    """
    if any(token in (".", ",", "/", "@") or len(token) > 1 for token in bare):
        return ()
    pieces = [(token in _PLACES, _shown_literal(token)) for token in tokens]
    pieces = [piece for piece in pieces if piece[1]]
    groups, between = [""], [""]
    for is_place, shown in pieces:
        if not is_place:
            between[-1] += shown if groups[-1] else ""
        elif between[-1]:
            groups.append(shown)
            between.append("")
        else:
            groups[-1] += shown
    places = "".join(groups)
    if len(places) < 2:
        return ()
    thousands = all(len(group) == 3 for group in groups[1:]) and not any(
        text.strip(_GROUP_SEPARATORS) for text in between[:-1]
    )
    is_mask = set(places) == {"0"} or "0#" in places or "0?" in places or (len(groups) > 1 and not thousands)
    return tuple(pieces) if is_mask else ()


def _shown_literal(token: str) -> str:
    """The characters a format token prints as they are; padding, fill and colours print none."""
    if token[0] == '"':
        return token[1:].removesuffix('"')
    if token[0] == "\\":
        return token[1:]
    if token[0] == "[":
        match = _SYMBOL.fullmatch(token)
        return match.group(1) if match else ""
    return "" if token[0] in "_*" else token


def _says_something(character: str) -> bool:
    """Whether a character beside a number can change what it means, as brackets, dashes and spaces cannot."""
    return character.isalnum() or unicodedata.category(character)[0] == "S" or character in "%\u2030'\"\u2032\u2033"


def _without_sign(text: str) -> str:
    """Literal text less the minus or the lone bracket that marks a negative number."""
    text = text.strip(" \u00a0+-\u2013\u2212")
    return text if text.count("(") == text.count(")") else text.strip(" \u00a0()")


def _units(tokens: list[str]) -> tuple[str, str]:
    """What ``units`` says of a number the section shows, and of one above 0 that it shows like a negative one.

    That is the currency sign or unit that only the format shows, "" for none. A comma that no digit follows divides
    what is shown by 1,000. The number given is the stored one, so a "K" or an "M" beside it is left out, and a
    format that shows thousands without such a word is told by an example: "1000 shown as $1".
    """
    before, after = _text_around(tokens)
    outline = "".join("0" if token in _PLACES else token if token in (",", ".") else "x" for token in tokens)
    stored = 1000 ** sum(map(len, _THOUSANDS.findall(outline)))
    said = [_unit_in(run) for run in (*before, *after)]
    unit = " ".join(dict.fromkeys(filter(None, said)))
    lead, tail = "".join(before), "".join(after)
    if stored > 1:
        lead_unit, tail_unit = _unit_in(lead), _unit_in(tail)
        if tail_unit.strip(". ").lower() in _SCALE_WORDS:
            unit = lead_unit
        else:
            space = " " if lead_unit and lead[-1:].isspace() else ""
            gap = " " if tail_unit and tail[:1].isspace() else ""
            unit = f"{stored}{_SHOWN_AS}{lead_unit}{space}1{gap}{tail_unit}"
    opening = lead.strip()
    in_brackets = opening.count("(") > opening.count(")") and ")" in tail
    if in_brackets or opening[:1] in _MINUS_SIGNS or opening[-1:] in _MINUS_SIGNS:
        return unit, f"{stored}{_SHOWN_AS}{opening}1{tail.rstrip()}"
    return unit, ""


def _unit_in(run: str) -> str:
    unit = _without_sign(run)
    return unit if any(map(_says_something, unit)) else ""


def _text_around(tokens: list[str]) -> tuple[list[str], list[str]]:
    """The runs of text a section shows before its first digit, and those after it.

    A letter without quotes counts as text, and so do a dot, a comma or a digit that follows one, as in ``Rs.`` or
    ``m2``, and a slash that makes no fraction.
    """
    before, after = [""], [""]
    runs = before
    previous = ""
    for token in tokens:
        if token in _PLACES or token.lower() == "general" or token[:1] in "eE" and len(token) == 2:
            runs = after
            literal = False
        elif token in (".", ","):
            literal = previous.isalpha()
        elif token == "/":
            literal = previous not in _PLACES and not previous.isdecimal()
        elif token.isdecimal():
            literal = runs[-1][-1:].isalnum()
        else:
            literal = token[0] not in "_*@%" and (token[0] != "[" or token.startswith("[$"))
        if literal:
            runs[-1] += _shown_literal(token)
        elif runs[-1]:
            runs.append("")
        previous = token
    return before, after


def _choose(sections: tuple[_Section, ...], value: float) -> _Section | None:
    """The section Excel shows ``value`` with: by its conditions, else positive, negative, zero."""
    if all(section.condition is None for section in sections):
        if value < 0 and len(sections) > 1:
            return sections[1]
        if value == 0 and len(sections) > 2:
            return sections[2]
        return sections[0]
    for at, section in enumerate(sections):
        condition = section.condition
        if condition is None and at == 0:
            condition = (">", 0)
        elif condition is None and at == 1 and len(sections) > 2 and sections[0].condition is None:
            condition = ("<", 0)
        if condition is None or _COMPARISONS[condition[0]](value, condition[1]):
            return section
    return None


def _clock(milliseconds: int) -> str:
    """``MM:SS`` of a duration in milliseconds, with its fraction of a second only when it has one."""
    seconds, fraction = divmod(milliseconds % 3_600_000, 1000)
    text = f"{seconds // 60:02}:{seconds % 60:02}"
    return f"{text}.{fraction:03}".rstrip("0") if fraction else text


def _elapsed_text(serial: float) -> str | None:
    if not 0 <= serial < 10_000_000:
        return None
    total = round(serial * 86_400_000)
    return f"{total // 3_600_000}:{_clock(total)}"


def _percent_text(literal: str) -> str | None:
    number = Decimal(literal)
    if not -300 < number.adjusted() < 300:
        return None
    sign, digits, exponent = number.as_tuple()
    text = format(Decimal((sign, digits, exponent + 2)), "f")
    return f"{text.rstrip('0').rstrip('.') if '.' in text else text}%"


def _mask_text(literal: str, mask: tuple[tuple[bool, str], ...]) -> str | None:
    """A whole, non-negative number with its digits filled into the mask from the right."""
    number = Decimal(literal)
    if number < 0 or number.adjusted() >= 255 or number != number.to_integral_value():
        return None
    places = "".join(shown for is_place, shown in mask if is_place)
    zeros_from = places.find("0") if "0" in places else len(places)
    digits = str(int(number)) if number else ""
    missing = max(0, len(places) - len(digits))
    blanks = ["0" if at >= zeros_from else " " if places[at] == "?" else "" for at in range(missing)]
    extra = max(0, len(digits) - len(places))
    filled = iter([*blanks, *([digits[: extra + 1], *digits[extra + 1 :]] if digits else ())])
    return "".join(next(filled) if is_place else shown for is_place, shown in mask).strip()


def _date_text(serial: float, shows_date: bool, shows_time: bool, date1904: bool) -> str | None:
    """ISO text for an Excel serial, or None when it names no moment in the calendar."""
    end_of_calendar = 2_957_004 if date1904 else 2_958_466
    if not 0 <= serial < end_of_calendar:
        return None
    days, milliseconds = divmod(round(serial * 86_400_000), 86_400_000)
    if days >= end_of_calendar:
        return None
    clock = f"{milliseconds // 3_600_000:02}:{_clock(milliseconds)}"
    if days == 0 and not (date1904 and shows_date):
        return clock if milliseconds or shows_time else None
    if date1904:
        day = date(1904, 1, 1) + timedelta(days)
    elif days == 60:
        return None
    else:
        day = date(1899, 12, 31 if days < 60 else 30) + timedelta(days)
    return f"{day.isoformat()}T{clock}" if milliseconds or shows_time else day.isoformat()
