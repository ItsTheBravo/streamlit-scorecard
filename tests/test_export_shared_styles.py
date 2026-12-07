from __future__ import annotations

import sys
from pathlib import Path

from jinja2 import Template
from plotly.offline import get_plotlyjs

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from chart_builder import DEFAULT_THEME
from export_pdf import PDF_TEMPLATE, _launch_playwright_browser, _set_export_page_content
from export_shared_styles import (
    CHART_JS_VENDOR_PATH,
    energy_availability_chartjs_bootstrap_js,
    energy_availability_chartjs_css,
    load_chart_js_source,
    periodic_summary_css,
    shared_chart_container_css,
)


def test_periodic_summary_css_resolves_theme_values() -> None:
    css = periodic_summary_css(theme=DEFAULT_THEME, kpi_min_height_px=70, call_value_font_size_px=22)
    assert "{{ theme." not in css
    assert str(DEFAULT_THEME["delta_positive"]) in css
    assert str(DEFAULT_THEME["delta_negative"]) in css
    assert str(DEFAULT_THEME["delta_flat"]) in css
    assert str(DEFAULT_THEME["accent"]) in css
    assert str(DEFAULT_THEME["surface_soft"]) in css


def test_shared_chart_container_css_resolves_theme_values() -> None:
    css = shared_chart_container_css(theme=DEFAULT_THEME)
    assert "{{ theme." not in css
    assert str(DEFAULT_THEME["surface"]) in css
    assert str(DEFAULT_THEME["grid"]) in css


def test_chart_js_is_loaded_from_vendored_asset() -> None:
    source = load_chart_js_source()

    assert CHART_JS_VENDOR_PATH.exists()
    assert len(source) > 100_000
    assert "Chart" in source


def test_vendored_chart_js_renders_with_all_network_requests_blocked() -> None:
    pages = [
        {
            "page_number": 1,
            "title": "Energy Availability",
            "subtitle": "Offline Chart.js proof",
            "rows": 1,
            "columns": 1,
            "is_dense": False,
            "show_header": True,
            "is_branded_page": False,
            "table_centered": False,
            "charts": [
                {
                    "chart_type": "line",
                    "is_table": False,
                    "is_sku_card": True,
                    "sku_name": "Energy Original 380ML",
                    "sku_tag": "",
                    "wow_delta_text": "▲ +1.0% week-on-week",
                    "wow_delta_class": "delta-positive",
                    "packshot_data_uri": None,
                    "plot_html": "",
                    "chartjs_payload": {
                        "labels": ["W35", "W36"],
                        "values": [0.91, 0.92],
                        "lineColor": DEFAULT_THEME["accent"],
                        "pointColor": DEFAULT_THEME["accent_alt"],
                        "axisColor": DEFAULT_THEME["muted_text"],
                        "gridColor": DEFAULT_THEME["grid"],
                        "labelColor": DEFAULT_THEME["text"],
                        "gradientTopColor": DEFAULT_THEME["surface"],
                        "gradientMidColor": DEFAULT_THEME["accent_subtle"],
                        "gradientBottomColor": DEFAULT_THEME["background"],
                    },
                }
            ],
        }
    ]
    html = Template(PDF_TEMPLATE).render(
        pages=pages,
        generated_at="2026-09-11 00:00:00",
        theme=DEFAULT_THEME,
        periodic_summary_css=periodic_summary_css(
            theme=DEFAULT_THEME,
            kpi_min_height_px=70,
            call_value_font_size_px=22,
        ),
        shared_chart_container_css=shared_chart_container_css(theme=DEFAULT_THEME),
        energy_chartjs_css=energy_availability_chartjs_css(theme=DEFAULT_THEME),
        energy_chartjs_bootstrap_js=energy_availability_chartjs_bootstrap_js(),
        chart_js_source=load_chart_js_source(),
        plotly_js=get_plotlyjs(),
    )

    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = _launch_playwright_browser(playwright)
        try:
            page = browser.new_page(viewport={"width": 1600, "height": 900})
            page.route("**/*", lambda route: route.abort())
            _set_export_page_content(
                page,
                html=html,
                expected_plotly_charts=0,
                expected_chartjs_charts=1,
            )
            state = page.evaluate(
                "() => ({ ready: window.__chartjs_ready, rendered: window.__chartjs_rendered })"
            )
        finally:
            browser.close()

    assert state == {"ready": True, "rendered": 1}
