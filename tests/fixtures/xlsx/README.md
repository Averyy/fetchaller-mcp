# Workbook fixtures

Unmodified files. The first five were downloaded on 2026-12-24 with wafer.

| File | Source | Used for |
| --- | --- | --- |
| `lump_sum_worksheet.xlsx` | https://sco.ca.gov/Files-PPSD/lump_sum_worksheet.xlsx | Date cells, three sheets |
| `state-geocodes-v2023.xlsx` | https://www2.census.gov/programs-surveys/popest/geographies/2023/state-geocodes-v2023.xlsx | Codes with leading zeros |
| `test1.xls` | https://raw.githubusercontent.com/pandas-dev/pandas/main/pandas/tests/io/data/excel/test1.xls | Old `.xls` refusal |
| `example_password.xlsx` | https://raw.githubusercontent.com/nolze/msoffcrypto-tool/master/tests/inputs/example_password.xlsx | Password-protected refusal |
| `test1.xlsm` | https://raw.githubusercontent.com/pandas-dev/pandas/main/pandas/tests/io/data/excel/test1.xlsm | `.xlsm`, built-in date-times, a number Excel wrote with 17 digits |

Three were written by the scripts below, on 2026-12-24 and 2026-12-25.

`openpyxl_rules.xlsx`, one cell per rule and three small sheets, with `uv run --offline --no-project --with openpyxl==3.1.5 python <script> openpyxl_rules.xlsx`:

```python
import sys
from datetime import datetime, time, timedelta

import openpyxl
from openpyxl.cell.rich_text import CellRichText, TextBlock
from openpyxl.cell.text import InlineFont

RULES = [
    ("elapsed", timedelta(hours=40), "[h]:mm:ss"),
    ("percent", 0.0628, "0.0%"),
    ("last half second", datetime(2026, 12, 31, 23, 59, 59, 997000), "yyyy-mm-dd"),
    ("fraction", time(0, 3, 43, 130000), "mm:ss.00"),
    ("ssn", 12345678, "000\\-00\\-0000"),
    ("zip", 2134, "00000"),
    ("zip+4", 21341234, "[<=99999]00000;00000\\-0000"),
    ("euro", 1234.5, "[$\u20ac-407]\\ #,##0.00"),
    ("volume", 750, '0.000\\ "ML"'),
    ("loss", -1200, '"$"#,##0_);\\("$"#,##0\\)'),
    ("millions", 1234567, '"$"0.0,,"M"'),
    ("quoted percent", 5.5, '0.0"%"'),
    ("formula", "=SUM(H2:I2)", "General"),
    ("escape", "line one_x000D_\nline two", "General"),
    ("boolean", True, "General"),
    ("error", "#N/A", "General"),
    ("inline", CellRichText("plain ", TextBlock(InlineFont(b=True), "bold")), "General"),
    ("unquoted dollars", 1234.5, "US$ #,##0.00"),
    ("unquoted pounds", 12.5, "0.0 lbs"),
    ("thousands", 1234567, '"$"#,##0,'),
    ("positive in brackets", 1200, "\\(#,##0\\)"),
    ("words", 1, '"Yes";;"No"'),
    ("built-in accounting", 42.5, openpyxl.styles.numbers.BUILTIN_FORMATS[44]),
    ("telephone", 612345678, '0#" "##" "##" "##" "##'),
    ("spaced thousands", 1234567, "#\\ ##0"),
    ("days and hours", 1.5, 'd "days" h "hours"'),
]
MIXED = [("Fiscal year", 2024, '0"A"'), ("Employees", 1200, "#,##0"), ("Budget", 52000, '"$"#,##0'),
         ("Reserve", 8000, '"$"#,##0'), ("Sites", 14, "0")]

book = openpyxl.Workbook()
sheet = book.active
sheet.title = "Rules"
for column, (name, value, code) in enumerate(RULES, 1):
    sheet.cell(1, column, name)
    sheet.cell(2, column, value).number_format = code
sheet = book.create_sheet("Mixed")
for row, (name, value, code) in enumerate(MIXED, 1):
    sheet.cell(row, 1, name)
    sheet.cell(row, 2, value).number_format = code
sheet = book.create_sheet("Switching")
for row in range(1, 61):
    sheet.cell(row, 1, row).number_format = '0" CAD"' if row % 2 else '0" USD"'
hidden = book.create_sheet("Old")
hidden.sheet_state = "hidden"
hidden["A1"] = "x"
book.save(sys.argv[1])
```

`xlsxwriter_placeholders.xlsx`, formulas stored with XlsxWriter's placeholder 0, with `uv run --no-project --with xlsxwriter==3.2.9 python <script> xlsxwriter_placeholders.xlsx`:

```python
import sys

import xlsxwriter

book = xlsxwriter.Workbook(sys.argv[1])
sheet = book.add_worksheet("Totals")
sheet.write_formula("A1", "=SUM(B1:C1)")
sheet.write_formula("B1", "=2+3", None, 5)
sheet.write_number("C1", 0)
book.close()
```

`xlsxwriter_left_out.xlsx`, a sheet with hidden rows and columns and everything its cells do not hold (notes, a link, pictures in and over the cells, a chart, a text box), and a chart sheet, with `uv run --no-project --with xlsxwriter==3.2.9 python <script> xlsxwriter_left_out.xlsx`:

```python
import base64
import io
import sys

import xlsxwriter

DOT = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")

book = xlsxwriter.Workbook(sys.argv[1])
sheet = book.add_worksheet("Parts")
hidden = {"hidden": True}
for row, (part, stock) in enumerate([("Part", "Stock"), ("Bolt", 40), ("Nut", 0), ("Washer", 12), ("Screw", 7)]):
    sheet.write_row(row, 0, [part, stock])
for row in (2, 3):
    sheet.set_row(row, None, None, hidden)
sheet.set_column("B:B", None, None, hidden)
sheet.set_column("F:Z", None, None, hidden)
sheet.write_comment("A2", "Sold by the hundred")
sheet.write_comment("B2", "Counted on Friday")
sheet.write_url("C2", "https://example.com/bolt", string="Data sheet")
sheet.embed_image("D2", "dot.png", {"image_data": io.BytesIO(DOT)})
sheet.insert_image("E8", "dot.png", {"image_data": io.BytesIO(DOT)})
sheet.insert_textbox("E12", "Prices change on Monday")
chart = book.add_chart({"type": "column"})
chart.add_series({"values": "=Parts!$B$2:$B$5"})
sheet.insert_chart("E16", chart)
whole = book.add_chart({"type": "line"})
whole.add_series({"values": "=Parts!$B$2:$B$5"})
book.add_chartsheet("Stock chart").set_chart(whole)
book.close()
```
