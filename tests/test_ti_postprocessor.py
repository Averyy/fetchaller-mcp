"""Tests for TI (ti.com) postprocessor and document viewer.

Both pages are real captures from 2026-12-10, trimmed of scripts, styles and SVG: the BQ25622ERYKR part-details page
and the BQ25622E HTML datasheet viewer.
"""

from functools import cache
from pathlib import Path

from fetchaller.content.html import _detect_site, _html_to_markdown_sync
from fetchaller.content.ti import (
    extract_section_urls,
    extract_ti_part_from_pdf_url,
    is_ti_document_viewer,
)

FIXTURES = Path(__file__).parent / "fixtures" / "ti"
PART_URL = "https://www.ti.com/product/BQ25622E/part-details/BQ25622ERYKR"


def _part_page() -> str:
    return (FIXTURES / "bq25622erykr_part_details.html").read_text()


def _viewer_page() -> str:
    return (FIXTURES / "bq25622e_datasheet_viewer.html").read_text()


@cache
def _part_markdown() -> str:
    out = _html_to_markdown_sync(_part_page(), url=PART_URL)
    return out[0] if isinstance(out, tuple) else out


def test_detect_ti_urls():
    assert _detect_site("https://www.ti.com/product/BQ25622E", False) == "ti"
    assert _detect_site("https://ti.com/product/BQ25622E", False) == "ti"
    assert _detect_site("https://www.ti.com/product/BQ25622E/part-details/BQ25622ERYKR", False) == "ti"
    assert _detect_site("https://example.com/ti.com", False) is None


def test_inventory_placeholders_go_and_the_page_between_them_stays():
    """The part page carries the add-to-cart slots twice (desktop and phone layouts), out-of-stock slot first.

    Every slot is a placeholder JavaScript picks between, so none of them is the part's real stock, and the
    page's own data sheet, quality, export and packaging sections sit between the two copies.
    """
    md = _part_markdown()
    assert "Out of stock" not in md
    assert "Log in to order" not in md
    assert "Log in to view inventory" not in md
    assert "[HTML](https://www.ti.com/document-viewer/BQ25622E/datasheet)" in md
    assert "## Quality information" in md
    assert "US ECCN: EAR99" in md
    assert "## Packaging information" in md


def test_removes_empty_pricing_tables():
    md = _part_markdown()
    assert "## Pricing" not in md
    assert "| — |  |" not in md
    assert "## Quality information" in md


# ---------------------------------------------------------------------------
# Document viewer detection
# ---------------------------------------------------------------------------


class TestDocumentViewerDetection:

    def test_datasheet_url(self):
        assert is_ti_document_viewer("https://www.ti.com/document-viewer/BQ25622E/datasheet")

    def test_datasheet_with_section(self):
        assert is_ti_document_viewer(
            "https://www.ti.com/document-viewer/BQ25622E/datasheet/GUID-94E28C8B-C11F-496C-8151-F7124DE91B11"
        )

    def test_lit_html_url(self):
        assert is_ti_document_viewer("https://www.ti.com/document-viewer/lit/html/SLUSFA3C")

    def test_no_www(self):
        assert is_ti_document_viewer("https://ti.com/document-viewer/BQ25622E/datasheet")

    def test_product_page_not_doc_viewer(self):
        assert not is_ti_document_viewer("https://www.ti.com/product/BQ25622E")

    def test_other_domain(self):
        assert not is_ti_document_viewer("https://example.com/document-viewer/foo")


# ---------------------------------------------------------------------------
# Section URL extraction from TOC
# ---------------------------------------------------------------------------


class TestExtractSectionUrls:

    def test_every_section_once_in_document_order(self):
        urls = extract_section_urls(_viewer_page())
        assert len(urls) == len(set(urls)) == 105
        assert urls[0] == (
            "https://www.ti.com/document-viewer/BQ25622E/datasheet/GUID-D543C8B3-7B61-4CC3-99D6-BCC521AE66A3?raw=1"
        )
        assert urls[1] == (
            "https://www.ti.com/document-viewer/BQ25622E/datasheet/GUID-94E28C8B-C11F-496C-8151-F7124DE91B11?raw=1"
        )

    def test_urls_are_absolute_raw_fragments_without_anchors(self):
        urls = extract_section_urls(_viewer_page())
        assert all(url.startswith("https://www.ti.com/document-viewer/BQ25622E/datasheet/GUID-") for url in urls)
        assert all(url.endswith("?raw=1") and "#" not in url for url in urls)

    def test_a_page_without_a_toc_has_no_sections(self):
        assert extract_section_urls(_part_page()) == []


# ---------------------------------------------------------------------------
# PDF URL → part number extraction (for PDF→viewer upgrade)
# ---------------------------------------------------------------------------


class TestExtractTiPartFromPdfUrl:

    def test_ds_symlink(self):
        assert extract_ti_part_from_pdf_url("https://www.ti.com/lit/ds/symlink/bq25622e.pdf") == "bq25622e"

    def test_gpn(self):
        assert extract_ti_part_from_pdf_url("https://www.ti.com/lit/gpn/BQ25622E") == "BQ25622E"

    def test_ds_symlink_no_www(self):
        assert extract_ti_part_from_pdf_url("https://ti.com/lit/ds/symlink/lm358.pdf") == "lm358"

    def test_non_ti_domain_returns_none(self):
        assert extract_ti_part_from_pdf_url("https://example.com/lit/ds/symlink/bq25622e.pdf") is None

    def test_non_datasheet_lit_returns_none(self):
        """Application notes (/lit/an/) are not datasheets — don't upgrade."""
        assert extract_ti_part_from_pdf_url("https://www.ti.com/lit/an/slva704/slva704.pdf") is None

    def test_product_page_returns_none(self):
        assert extract_ti_part_from_pdf_url("https://www.ti.com/product/BQ25622E") is None
