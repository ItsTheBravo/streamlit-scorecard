from __future__ import annotations

import sys
from html import unescape
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from export_pdf import _launch_playwright_browser
from streamlit_app import _build_deck_preview_html


def test_build_deck_preview_html_uses_export_template_structure() -> None:
    pages = [
        {
            "page_number": 1,
            "title": "Cover",
            "subtitle": "",
            "rows": 1,
            "columns": 1,
            "is_dense": False,
            "show_header": False,
            "table_centered": False,
            "charts": [
                {
                    "chart_type": "cover",
                    "cover_title": "Impulse Weekly Scorecard",
                    "cover_client": "Client",
                    "cover_range": "WC 31/08/2026",
                    "logo_data_uri": "data:image/png;base64,AAA",
                    "is_table": False,
                    "is_sku_card": False,
                }
            ],
        },
        {
            "page_number": 24,
            "title": "Closing",
            "subtitle": "",
            "rows": 1,
            "columns": 1,
            "is_dense": False,
            "show_header": False,
            "table_centered": False,
            "charts": [
                {
                    "chart_type": "closing",
                    "logo_data_uri": "data:image/png;base64,AAA",
                    "is_table": False,
                    "is_sku_card": False,
                }
            ],
        },
    ]

    html = _build_deck_preview_html(
        pages=pages,
        generated_at="2026-09-09 12:10:00",
        plotly_js="window.Plotly = window.Plotly || {};",
    )
    assert "Impulse Weekly Scorecard" in html
    assert "Client" in unescape(html)
    assert "WC 31/08/2026" in html
    assert "cover-card" in html
    assert "closing-card" in html
    assert "agency-cover-range-row" in html
    assert "deck-preview-boundaries" in html
    assert "deck-preview-responsive-fit" in html
    assert "preview-page-shell" in html
    assert "chartjs-energy-bootstrap" in html
    assert 'id="chartjs-vendor"' in html
    assert "cdn.jsdelivr.net/npm/chart.js" not in html
    assert 'data-page-number="1"' in html
    assert 'data-page-number="24"' in html


def test_preview_scales_pages_to_narrow_viewport_without_horizontal_overflow() -> None:
    pages = [
        {
            "page_number": 1,
            "title": "Cover",
            "subtitle": "",
            "rows": 1,
            "columns": 1,
            "is_dense": False,
            "show_header": False,
            "is_branded_page": True,
            "table_centered": False,
            "charts": [
                {
                    "chart_type": "cover",
                    "cover_title": "Impulse Weekly Scorecard",
                    "cover_client": "Client",
                    "cover_range": "WC 31/08/2026",
                    "cover_image_data_uri": None,
                    "logo_data_uri": None,
                    "is_table": False,
                    "is_sku_card": False,
                }
            ],
        },
        {
            "page_number": 2,
            "title": "Closing",
            "subtitle": "",
            "rows": 1,
            "columns": 1,
            "is_dense": False,
            "show_header": False,
            "is_branded_page": True,
            "table_centered": False,
            "charts": [
                {
                    "chart_type": "closing",
                    "closing_image_data_uri": None,
                    "logo_data_uri": None,
                    "is_table": False,
                    "is_sku_card": False,
                }
            ],
        },
    ]
    html = _build_deck_preview_html(
        pages=pages,
        generated_at="2026-09-14 12:00:00",
        plotly_js="window.Plotly = window.Plotly || {};",
    )

    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = _launch_playwright_browser(playwright)
        try:
            page = browser.new_page(viewport={"width": 800, "height": 900})
            page.set_content(html, wait_until="domcontentloaded")
            geometry = page.evaluate(
                """() => {
                    const shells = Array.from(document.querySelectorAll(".preview-page-shell"));
                    const firstPage = document.querySelector(".pdf-page");
                    const shellRect = shells[0].getBoundingClientRect();
                    return {
                        shellCount: shells.length,
                        shellWidth: shellRect.width,
                        shellHeight: shellRect.height,
                        transform: getComputedStyle(firstPage).transform,
                        scrollWidth: document.documentElement.scrollWidth,
                        clientWidth: document.documentElement.clientWidth
                    };
                }"""
            )
        finally:
            browser.close()

    assert geometry["shellCount"] == 2
    assert geometry["shellWidth"] == 768
    assert geometry["shellHeight"] == 432
    assert geometry["transform"] != "none"
    assert geometry["scrollWidth"] <= geometry["clientWidth"]
