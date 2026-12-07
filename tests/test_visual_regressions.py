from __future__ import annotations

import os
import sys
from functools import lru_cache
from io import BytesIO
from pathlib import Path

import pandas as pd
import pytest
from jinja2 import Template
from PIL import Image, ImageChops, ImageStat
from plotly.offline import get_plotlyjs

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import export_pdf
from chart_builder import DEFAULT_THEME
from export_shared_styles import (
    energy_availability_chartjs_bootstrap_js,
    energy_availability_chartjs_css,
    load_chart_js_source,
    periodic_summary_css,
    shared_chart_container_css,
)

GOLDEN_DIR = Path(__file__).resolve().parent / "golden"


def _regression_fixture() -> tuple[pd.DataFrame, list[dict]]:
    rows = [
        {"product": None, "fascia": "Convenience", "period": "W35 2026", "period_label": "P9 2026", "metric": "Coverage %", "value": 0.986, "source": "test", "chart_group": "summary", "tier": None, "sku": None, "region": None, "wow_delta": None, "wow_delta_label": None},
        {"product": None, "fascia": "Convenience", "period": "W36 2026", "period_label": "P9 2026", "metric": "Coverage %", "value": 0.940, "source": "test", "chart_group": "summary", "tier": None, "sku": None, "region": None, "wow_delta": None, "wow_delta_label": None},
        {"product": None, "fascia": "Convenience", "period": "W35 2026", "period_label": "P9 2026", "metric": "Share of Shelf %", "value": 0.228, "source": "test", "chart_group": "summary", "tier": None, "sku": None, "region": None, "wow_delta": None, "wow_delta_label": None},
        {"product": None, "fascia": "Convenience", "period": "W36 2026", "period_label": "P9 2026", "metric": "Share of Shelf %", "value": 0.230, "source": "test", "chart_group": "summary", "tier": None, "sku": None, "region": None, "wow_delta": None, "wow_delta_label": None},
        {"product": None, "fascia": "Convenience", "period": "W35 2026", "period_label": "P9 2026", "metric": "Cases Transferred", "value": 24462.0, "source": "test", "chart_group": "summary", "tier": None, "sku": None, "region": None, "wow_delta": None, "wow_delta_label": None},
        {"product": None, "fascia": "Convenience", "period": "W36 2026", "period_label": "P9 2026", "metric": "Cases Transferred", "value": 24613.0, "source": "test", "chart_group": "summary", "tier": None, "sku": None, "region": None, "wow_delta": None, "wow_delta_label": None},
        {"product": None, "fascia": "Convenience", "period": "W35 2026", "period_label": "P9 2026", "metric": "Distribution %", "value": 0.936, "source": "test", "chart_group": "distribution_tier_trend", "tier": "Tier 1", "sku": None, "region": None, "wow_delta": None, "wow_delta_label": None},
        {"product": None, "fascia": "Convenience", "period": "W36 2026", "period_label": "P9 2026", "metric": "Distribution %", "value": 0.922, "source": "test", "chart_group": "distribution_tier_trend", "tier": "Tier 1", "sku": None, "region": None, "wow_delta": None, "wow_delta_label": None},
        {"product": None, "fascia": "Convenience", "period": "W35 2026", "period_label": "P9 2026", "metric": "Distribution %", "value": 0.737, "source": "test", "chart_group": "distribution_tier_trend", "tier": "Tier 2", "sku": None, "region": None, "wow_delta": None, "wow_delta_label": None},
        {"product": None, "fascia": "Convenience", "period": "W36 2026", "period_label": "P9 2026", "metric": "Distribution %", "value": 0.739, "source": "test", "chart_group": "distribution_tier_trend", "tier": "Tier 2", "sku": None, "region": None, "wow_delta": None, "wow_delta_label": None},
        {"product": None, "fascia": "Convenience", "period": "W35 2026", "period_label": "P9 2026", "metric": "Distribution %", "value": 0.534, "source": "test", "chart_group": "distribution_tier_trend", "tier": "Tier 3", "sku": None, "region": None, "wow_delta": None, "wow_delta_label": None},
        {"product": None, "fascia": "Convenience", "period": "W36 2026", "period_label": "P9 2026", "metric": "Distribution %", "value": 0.591, "source": "test", "chart_group": "distribution_tier_trend", "tier": "Tier 3", "sku": None, "region": None, "wow_delta": None, "wow_delta_label": None},
        {"product": "Energy", "fascia": "Convenience", "period": "W33 2026", "period_label": "P8 2026", "metric": "Distribution %", "value": 0.91, "source": "test", "chart_group": "distribution_brand", "tier": None, "sku": None, "region": None, "wow_delta": None, "wow_delta_label": None},
        {"product": "Energy", "fascia": "Convenience", "period": "W34 2026", "period_label": "P8 2026", "metric": "Distribution %", "value": 0.93, "source": "test", "chart_group": "distribution_brand", "tier": None, "sku": None, "region": None, "wow_delta": None, "wow_delta_label": None},
        {"product": "Energy", "fascia": "Convenience", "period": "W35 2026", "period_label": "P9 2026", "metric": "Distribution %", "value": 0.92, "source": "test", "chart_group": "distribution_brand", "tier": None, "sku": None, "region": None, "wow_delta": None, "wow_delta_label": None},
        {"product": "Energy", "fascia": "Convenience", "period": "W36 2026", "period_label": "P9 2026", "metric": "Distribution %", "value": 0.94, "source": "test", "chart_group": "distribution_brand", "tier": None, "sku": None, "region": None, "wow_delta": None, "wow_delta_label": None},
    ]
    pages = [
        {
            "page_id": "weekly-summary",
            "page_number": 1,
            "title": "Weekly Summary",
            "subtitle": "Coverage, Space, Tier distribution, and Cases Transferred",
            "rows": 1,
            "columns": 1,
            "charts": [
                {
                    "row": 0,
                    "col": 0,
                    "spec": {
                        "id": "weekly-summary-periodic",
                        "title": "Periodic Summary (W36)",
                        "chart_type": "periodic_summary",
                        "filters": {},
                    },
                }
            ],
        },
        {
            "page_id": "trend-regression",
            "page_number": 2,
            "title": "Energy Availability",
            "subtitle": "Visual regression trend",
            "rows": 1,
            "columns": 1,
            "charts": [
                {
                    "row": 0,
                    "col": 0,
                    "spec": {
                        "id": "energy-brand-trend-regression",
                        "title": "Energy - Average Availability",
                        "chart_type": "line",
                        "metric": "Distribution %",
                        "aggregation": "mean",
                        "tick_format": ".1%",
                        "x_col": "period",
                        "series_col": None,
                        "label_strategy": "first_last_min_max",
                        "y_axis_range": [0.0, 1.0],
                        "filters": {
                            "products": ["Energy"],
                            "metrics": ["Distribution %"],
                            "chart_groups": ["distribution_brand"],
                        },
                    },
                }
            ],
        },
    ]
    return pd.DataFrame(rows), pages


@lru_cache(maxsize=1)
def _render_pages() -> dict[str, bytes]:
    filtered_df, pages = _regression_fixture()
    rendered_pages = export_pdf._build_pdf_pages(
        filtered_df=filtered_df,
        pages=pages,
        theme=DEFAULT_THEME,
    )
    html = Template(export_pdf.PDF_TEMPLATE).render(
        pages=rendered_pages,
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
        browser = export_pdf._launch_playwright_browser(playwright)
        try:
            page = browser.new_page(viewport={"width": 1600, "height": 1000})
            export_pdf._set_export_page_content(
                page,
                html=html,
                expected_plotly_charts=export_pdf._expected_plotly_chart_count(pages=rendered_pages),
                expected_chartjs_charts=0,
            )
            page.wait_for_timeout(600)
            locators = page.locator(".pdf-page")
            assert locators.count() == 2
            return {
                "weekly-summary": locators.nth(0).screenshot(type="png"),
                "trend-page": locators.nth(1).screenshot(type="png"),
            }
        finally:
            browser.close()


def _difference_ratio(actual_bytes: bytes, expected_bytes: bytes) -> float:
    with Image.open(BytesIO(actual_bytes)).convert("RGB") as actual:
        with Image.open(BytesIO(expected_bytes)).convert("RGB") as expected:
            assert actual.size == expected.size
            difference = ImageChops.difference(actual, expected)
            channel_means = ImageStat.Stat(difference).mean
            return sum(channel_means) / (len(channel_means) * 255.0)


def _perceptual_hash(image_bytes: bytes, *, size: int = 16) -> tuple[bool, ...]:
    with Image.open(BytesIO(image_bytes)).convert("L") as image:
        pixels = list(
            image.resize((size + 1, size), Image.Resampling.LANCZOS).getdata()
        )
    return tuple(
        pixels[row * (size + 1) + column]
        > pixels[row * (size + 1) + column + 1]
        for row in range(size)
        for column in range(size)
    )


@pytest.mark.parametrize("page_name", ["weekly-summary", "trend-page"])
def test_export_page_visual_regression(page_name: str) -> None:
    rendered = _render_pages()
    actual_bytes = rendered[page_name]
    golden_path = GOLDEN_DIR / f"{page_name}.png"

    if os.getenv("UPDATE_VISUAL_GOLDENS") == "1":
        GOLDEN_DIR.mkdir(parents=True, exist_ok=True)
        golden_path.write_bytes(actual_bytes)

    assert golden_path.exists(), (
        f"Missing golden image {golden_path}. "
        "Run with UPDATE_VISUAL_GOLDENS=1 after visually approving the baseline."
    )
    expected_bytes = golden_path.read_bytes()
    difference_ratio = _difference_ratio(actual_bytes, expected_bytes)
    actual_hash = _perceptual_hash(actual_bytes)
    expected_hash = _perceptual_hash(expected_bytes)
    hash_distance = sum(actual != expected for actual, expected in zip(actual_hash, expected_hash))
    assert difference_ratio <= 0.01, (
        f"{page_name} visual difference ratio {difference_ratio:.6f} exceeds 0.01."
    )
    assert hash_distance <= 32, (
        f"{page_name} perceptual hash distance {hash_distance} exceeds 32/256."
    )
