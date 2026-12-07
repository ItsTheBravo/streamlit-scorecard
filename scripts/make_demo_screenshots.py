"""Render sample scorecard pages from SYNTHETIC data and save them as PNGs for the README.

    py scripts/make_demo_screenshots.py            # writes docs/img/scorecard-*.png

Every number is invented and drawn from a seeded random generator; nothing here comes from a client. The pages go through
the app's real layout and export code (`export_pdf`), then a real browser screenshots each page, so the pictures show what
the PDF export produces. Needs plotly, jinja2, pandas, pillow and playwright, and the vendored Chart.js in files/vendor/.
"""
from __future__ import annotations

import random
import sys
from pathlib import Path

import pandas as pd
from jinja2 import Template
from plotly.offline import get_plotlyjs

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import export_pdf  # noqa: E402
from chart_builder import DEFAULT_THEME  # noqa: E402
from export_shared_styles import (  # noqa: E402
    energy_availability_chartjs_bootstrap_js, energy_availability_chartjs_css, load_chart_js_source, periodic_summary_css,
    shared_chart_container_css)

OUT = ROOT / "docs" / "img"
WEEKS = [f"W{n} 2026" for n in range(29, 37)]


def row(period, metric, value, group, **extra):
    n = int(period[1:3])
    base = {"product": None, "fascia": "Convenience", "period": period, "period_label": f"P{min(13, (n - 1) // 4 + 1)} 2026",
            "metric": metric, "value": value, "source": "synthetic", "chart_group": group, "tier": None, "sku": None,
            "region": None, "wow_delta": None, "wow_delta_label": None}
    base.update(extra)
    return base


def synthetic_frame(seed: int = 11) -> pd.DataFrame:
    rng = random.Random(seed)
    rows = []
    for period in WEEKS[-2:]:
        rows += [row(period, "Coverage %", round(rng.uniform(0.90, 0.97), 3), "summary"),
                 row(period, "Share of Shelf %", round(rng.uniform(0.20, 0.26), 3), "summary"),
                 row(period, "Cases Transferred", float(rng.randint(20000, 26000)), "summary")]
        for tier, centre in (("Tier 1", 0.92), ("Tier 2", 0.74), ("Tier 3", 0.55)):
            rows.append(row(period, "Distribution %", round(min(0.99, centre + rng.uniform(-0.03, 0.03)), 3),
                            "distribution_tier_trend", tier=tier))
    level = 0.88
    for period in WEEKS:
        level = min(0.97, max(0.8, level + rng.uniform(-0.01, 0.025)))
        rows.append(row(period, "Distribution %", round(level, 3), "distribution_brand", product="Energy"))
    return pd.DataFrame(rows)


def pages():
    return [
        {"page_id": "weekly-summary", "page_number": 1, "title": "Weekly Summary (synthetic data)",
         "subtitle": "Coverage, space, tier distribution and cases transferred", "rows": 1, "columns": 1,
         "charts": [{"row": 0, "col": 0, "spec": {"id": "weekly-summary-periodic", "title": "Periodic Summary (W36)",
                                                  "chart_type": "periodic_summary", "filters": {}}}]},
        {"page_id": "trend", "page_number": 2, "title": "Energy Availability (synthetic data)",
         "subtitle": "Average availability by week", "rows": 1, "columns": 1,
         "charts": [{"row": 0, "col": 0, "spec": {
             "id": "energy-brand-trend", "title": "Energy: average availability", "chart_type": "line",
             "metric": "Distribution %", "aggregation": "mean", "tick_format": ".1%", "x_col": "period", "series_col": None,
             "label_strategy": "first_last_min_max", "y_axis_range": [0.0, 1.0],
             "filters": {"products": ["Energy"], "metrics": ["Distribution %"], "chart_groups": ["distribution_brand"]}}}]},
    ]


def main() -> int:
    from playwright.sync_api import sync_playwright

    spec_pages = pages()
    rendered = export_pdf._build_pdf_pages(filtered_df=synthetic_frame(), pages=spec_pages, theme=DEFAULT_THEME)
    html = Template(export_pdf.PDF_TEMPLATE).render(
        pages=rendered, generated_at="2026-11-30 00:00:00", theme=DEFAULT_THEME,
        periodic_summary_css=periodic_summary_css(theme=DEFAULT_THEME, kpi_min_height_px=70, call_value_font_size_px=22),
        shared_chart_container_css=shared_chart_container_css(theme=DEFAULT_THEME),
        energy_chartjs_css=energy_availability_chartjs_css(theme=DEFAULT_THEME),
        energy_chartjs_bootstrap_js=energy_availability_chartjs_bootstrap_js(),
        chart_js_source=load_chart_js_source(), plotly_js=get_plotlyjs())
    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        browser = export_pdf._launch_playwright_browser(playwright)
        try:
            page = browser.new_page(viewport={"width": 1600, "height": 1000})
            export_pdf._set_export_page_content(page, html=html, expected_plotly_charts=export_pdf._expected_plotly_chart_count(pages=rendered),
                                                expected_chartjs_charts=0)
            page.wait_for_timeout(800)
            for index, name in enumerate(("scorecard-weekly-summary.png", "scorecard-trend.png")):
                page.locator(".pdf-page").nth(index).screenshot(path=str(OUT / name))
                print("wrote", OUT / name)
        finally:
            browser.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
