from __future__ import annotations

import base64
import hashlib
import json
import math
import mimetypes
import re
from datetime import datetime
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from typing import Any, Iterable

import pandas as pd
import plotly.io as pio
from plotly.graph_objects import Figure
from jinja2 import Template
from plotly.offline import get_plotlyjs

try:
    from PIL import Image, UnidentifiedImageError
except ImportError:  # pragma: no cover - optional optimization path
    Image = None

    class UnidentifiedImageError(Exception):
        pass

from chart_builder import DEFAULT_THEME, build_figure_from_spec
from scorecard_content import (
    metric_snapshot, restate_previous_point, same_store_note, scope_share_rows, series_delta, shown_difference,
    summary_snapshots,
)
from scorecard_time import latest_pair
from scorecard_theme import theme_for_profile
from w37_rendering import (
    COVERAGE_SUPPORT_REQUIRED, W37_MACROS, coverage_support_lines, delta_fields, display_value, prepare_eposfeed,
    special_payload, w37_css,
)
from export_shared_styles import (
    energy_availability_chartjs_bootstrap_js,
    energy_availability_chartjs_css,
    load_chart_js_source,
    periodic_summary_css,
    report_render_bootstrap_js,
    shared_chart_container_css,
)
from layout_engine import filter_dataframe_for_spec
from report_profiles import AUTOMATIC_AXIS, uses_w37_style

PDF_TEMPLATE = W37_MACROS + """
<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>Client Dynamic Scorecard</title>
  <style>
    @page { size: 1600px 900px; margin: 0; }
    body {
      margin: 0;
      background: {{ theme.background }};
      color: {{ theme.text }};
      font-family: {{ theme.font_family }};
      padding: 0;
    }
    .pdf-page {
      page-break-after: always;
      break-after: page;
      background: {{ theme.background }};
      box-sizing: border-box;
      width: 1600px;
      height: 900px;
      padding: 24px 26px;
      display: flex;
      flex-direction: column;
      overflow: hidden;
    }
    .pdf-page.branded-page {
      padding: 0;
    }
    .pdf-page.branded-page .chart-grid {
      gap: 0;
    }
    .pdf-page:last-of-type, .pdf-page.chunk-last {
      page-break-after: auto;
      break-after: auto;
    }
    .page-header {
      display: flex;
      justify-content: space-between;
      align-items: baseline;
      margin-bottom: 8px;
      border-bottom: 1px solid {{ theme.grid }};
      padding-bottom: 4px;
      flex: 0 0 auto;
    }
    .page-title {
      font-size: 27px;
      line-height: 1.2;
      font-weight: 700;
      color: {{ theme.text }};
      letter-spacing: 0.2px;
    }
    .page-subtitle {
      font-size: 14px;
      color: {{ theme.muted_text }};
      line-height: 1.3;
      text-align: right;
      padding-left: 12px;
    }
    {{ shared_chart_container_css | safe }}
    .chart-grid {
      align-content: stretch;
    }
    .chart-card {
      break-inside: avoid;
      page-break-inside: avoid;
      box-sizing: border-box;
    }
    .sku-layout-card {
      padding: 8px 10px;
    }
    .sku-layout {
      display: flex;
      flex: 1;
      min-height: 0;
      gap: 10px;
      align-items: stretch;
    }
    .sku-product-zone {
      width: 130px;
      min-width: 130px;
      max-width: 130px;
      display: flex;
      align-items: center;
      justify-content: center;
      background: transparent;
      border-radius: 8px;
      overflow: hidden;
    }
    .sku-product-zone img {
      max-height: 220px;
      min-height: 90px;
      width: auto;
      max-width: 100%;
      object-fit: contain;
      object-position: center center;
    }
    .sku-chart-zone {
      flex: 1;
      min-width: 0;
      display: flex;
      flex-direction: column;
      background: {{ theme.surface }};
      border: 1px solid {{ theme.grid }};
      border-radius: 8px;
      padding: 4px 6px 6px 6px;
    }
    .sku-meta {
      display: flex;
      justify-content: space-between;
      gap: 8px;
      align-items: baseline;
      margin-bottom: 4px;
      min-height: 24px;
      flex: 0 0 auto;
    }
    .sku-name {
      font-size: 14px;
      font-weight: 700;
      color: {{ theme.text }};
      line-height: 1.2;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
      max-width: 72%;
    }
    .sku-tag {
      font-size: 11px;
      color: {{ theme.muted_text }};
      margin-left: 5px;
      letter-spacing: 0.2px;
    }
    .sku-wow {
      font-size: 13px;
      font-weight: 700;
      white-space: nowrap;
      text-align: right;
    }
    .cover-card {
      background: {{ theme.background }};
      border: 1px solid {{ theme.grid }};
      border-radius: 14px;
      padding: 44px 52px;
      justify-content: center;
      align-items: flex-start;
      gap: 16px;
    }
    .cover-logo {
      max-width: 320px;
      max-height: 120px;
      object-fit: contain;
      object-position: left center;
    }
    .cover-title {
      font-size: 54px;
      line-height: 1.08;
      font-weight: 800;
      color: {{ theme.text }};
      margin-top: 8px;
    }
    .cover-client {
      font-size: 30px;
      color: {{ theme.text }};
      font-weight: 600;
    }
    .cover-range {
      font-size: 20px;
      color: {{ theme.muted_text }};
      letter-spacing: 0.2px;
    }
    .closing-card {
      background: {{ theme.background }};
      border: 0;
      border-radius: 0;
      padding: 0;
      align-items: center;
      justify-content: center;
    }
    .closing-logo {
      max-width: 520px;
      max-height: 240px;
      width: auto;
      height: auto;
      object-fit: contain;
      object-position: center center;
    }
    .branded-slide-card {
      background: {{ theme.background }};
      border: 0;
      border-radius: 0;
      padding: 0;
      position: relative;
      align-items: center;
      justify-content: center;
      overflow: hidden;
    }
    .branded-slide-image {
      width: 100%;
      height: 100%;
      object-fit: cover;
      object-position: center center;
      display: block;
      background: {{ theme.background }};
    }
    .agency-cover-slide::after {
      content: "";
      position: absolute;
      left: 0;
      right: 0;
      top: 38%;
      bottom: 8%;
      background: #000000;
      z-index: 1;
    }
    .agency-cover-content {
      position: absolute;
      z-index: 2;
      left: 0;
      right: 0;
      top: 53%;
      transform: translateY(-50%);
      display: flex;
      flex-direction: column;
      align-items: center;
      text-align: center;
      gap: 16px;
    }
    .agency-cover-content .cover-title,
    .agency-cover-content .cover-client,
    .agency-cover-content .cover-range {
      margin: 0;
    }
    .agency-cover-content .cover-title {
      font-size: 68px;
      line-height: 1.05;
      font-weight: 800;
      letter-spacing: 0.2px;
    }
    .agency-cover-content .cover-client {
      font-size: 38px;
      line-height: 1.12;
      font-weight: 600;
    }
    .agency-cover-range-row {
      position: absolute;
      z-index: 2;
      left: 0;
      right: 0;
      bottom: 10%;
      display: flex;
      justify-content: center;
      text-align: center;
    }
    .agency-cover-range-row .cover-range {
      font-size: 24px;
      font-style: italic;
      color: {{ theme.muted_text }};
      opacity: 1;
      margin: 0;
    }
    {{ periodic_summary_css | safe }}
    {{ energy_chartjs_css | safe }}
    .summary-value-zone { display: contents; }
    {{ w37_styles | default("") | safe }}
    {% if font_regular %}
    @font-face { font-family: Mulish; src: url("{{ font_regular }}") format("truetype"); font-weight: 200 1000; font-style: normal; }
    @font-face { font-family: Mulish; src: url("{{ font_italic }}") format("truetype"); font-weight: 200 1000; font-style: italic; }
    {% endif %}
    {% if background_uri %}:root { --w37-background: url("{{ background_uri }}"); }{% endif %}
    {% if summary_background_uri %}:root { --w37-background-summary: url("{{ summary_background_uri }}"); }{% endif %}
  </style>
  <script type="text/javascript">{{ plotly_js | safe }}</script>
  <script id="chartjs-vendor" type="text/javascript">{{ chart_js_source | safe }}</script>
  {{ report_render_bootstrap | default("") | safe }}
</head>
<body>
{% for page in pages %}
  <section
    class="pdf-page{% if loop.last %} chunk-last{% endif %}{% if page.is_branded_page %} branded-page{% endif %}{% if page.w37_style %} profile-w37 page--{{ page.kind }}{% if page.is_dense %} is-dense{% endif %}{% endif %}"
    data-page-number="{{ page.page_number }}"
    data-page-title="{{ page.title }}"
    style="--page-rows: {{ page.rows }}; --page-columns: {{ page.columns }};"
  >
    {% if page.show_header %}
    <div class="page-header">
      <div class="page-title">{{ page.title }}</div>
      <div class="page-subtitle">{% if page.subtitle %}{{ page.subtitle }} · {% endif %}Generated {{ generated_at }}</div>
      {% if page.header_callout %}<div class="header-callout {{ page.header_callout.delta_class }}">{{ page.header_callout.text }}</div>{% endif %}
    </div>
    {% endif %}
    <div class="chart-grid{% if page.is_dense %} dense{% endif %}{% if page.table_centered %} table-centered{% endif %}">
      {% for chart in page.charts %}
        {% if chart.chart_type == "cover" %}
        <article class="chart-card cover-card{% if chart.cover_image_data_uri %} branded-slide-card agency-cover-slide{% endif %}">
          {% if chart.cover_image_data_uri %}
          <img class="branded-slide-image" src="{{ chart.cover_image_data_uri }}" alt="Agency cover slide" />
          <div class="agency-cover-content">
            <div class="cover-title">{{ chart.cover_title }}</div>
            <div class="cover-client">{{ chart.cover_client }}</div>
          </div>
          {% if chart.cover_range %}
          <div class="agency-cover-range-row">
            <div class="cover-range">{{ chart.cover_range }}</div>
          </div>
          {% endif %}
          {% else %}
            {% if chart.logo_data_uri %}
            <img class="cover-logo" src="{{ chart.logo_data_uri }}" alt="Agency logo" />
            {% endif %}
            <div class="cover-title">{{ chart.cover_title }}</div>
            <div class="cover-client">{{ chart.cover_client }}</div>
            <div class="cover-range">{{ chart.cover_range }}</div>
          {% endif %}
        </article>
        {% elif chart.chart_type == "closing" %}
        <article class="chart-card closing-card{% if chart.closing_image_data_uri %} branded-slide-card{% endif %}">
          {% if chart.closing_image_data_uri %}
          <img class="branded-slide-image" src="{{ chart.closing_image_data_uri }}" alt="Agency closing slide" />
          {% elif chart.logo_data_uri %}
          <img class="closing-logo" src="{{ chart.logo_data_uri }}" alt="Agency logo" />
          {% endif %}
        </article>
        {% elif chart.chart_type == "divider" %}
        <article class="chart-card divider-card branded-slide-card">
          {% if chart.divider_image_data_uri %}<img class="branded-slide-image" src="{{ chart.divider_image_data_uri }}" alt="" />{% endif %}
          <div class="divider-title">{{ chart.divider_title }}</div>
        </article>
        {% elif chart.chart_type == "reference_slide" %}
        <article class="chart-card branded-slide-card">
          <img
            class="branded-slide-image"
            src="{{ chart.reference_image_data_uri }}"
            alt="{{ chart.reference_title }}"
          />
        </article>
        {% elif chart.chart_type == "periodic_summary" %}
        <article class="chart-card periodic-summary-card">
          <div class="periodic-summary-layout">
            {% for card in chart.summary_cards %}
            <div class="summary-metric-card {{ card.metric_class }}">
              <div class="summary-icon">{% if card.icon_data_uri %}<img src="{{ card.icon_data_uri }}" alt="" />{% else %}{{ card.icon_svg | safe }}{% endif %}</div>
              <div class="summary-value-zone">
              {% if card.kind == "distribution" %}
              <div class="summary-distribution-values">
                {% for tier in card.tier_rows %}
                <div class="summary-distribution-value-row">{{ tier.label }}: {{ tier.value }}</div>
                {% endfor %}
              </div>
              {% else %}
              <div class="summary-value">{{ card.value }}</div>
              {% endif %}
              <div class="summary-support-text">{{ card.support_text }}</div>
              {% if card.support_lines %}<div class="coverage-counts">{% for line in card.support_lines %}<div>{{ line }}</div>{% endfor %}</div>{% endif %}
              </div>
              <div class="summary-title">{{ card.title }}</div>
              {% if card.kind == "distribution" %}
              <div class="summary-distribution-deltas">
                {% for tier in card.tier_rows %}
                <div class="summary-delta {{ tier.delta_class }}">{{ tier.label }}: {{ tier.delta_text }}</div>
                {% endfor %}
              </div>
              {% else %}
              <div class="summary-delta {{ card.delta_class }}">{{ card.delta_text }}</div>
              {% endif %}
            </div>
            {% endfor %}
          </div>
          <div class="summary-footnotes">
            <div class="summary-footnote">{{ chart.coverage_note or "Coverage based on 4-week rolling period" }}</div>
            {% if chart.distribution_note %}<div class="summary-footnote summary-footnote-lfl">{{ chart.distribution_note }}</div>{% endif %}
          </div>
        </article>
        {% elif chart.content_kind == "region_map" %}
          {{ region_page(chart, theme) }}
        {% elif chart.content_kind == "comparison_table" %}
          {{ comparison_page(chart, theme) }}
        {% elif chart.content_kind == "core_range_guide" %}
          {{ core_page(chart, theme) }}
        {% elif chart.content_kind == "activation_story" %}
          {{ activation_page(chart, theme) }}
        {% elif chart.is_sku_card %}
        <article class="chart-card sku-layout-card">
          <div class="sku-layout">
            <div class="sku-product-zone">
              {% if chart.packshot_data_uri %}
              <img src="{{ chart.packshot_data_uri }}" alt="{{ chart.sku_name }}" />
              {% elif page.w37_style %}
              <span class="missing-asset">Packshot unavailable</span>
              {% endif %}
            </div>
            <div class="sku-chart-zone">
              <div class="sku-meta">
                <div class="sku-name">{{ chart.sku_name }}{% if chart.sku_tag %}<span class="sku-tag">{{ chart.sku_tag }}</span>{% endif %}</div>
                <div class="sku-wow {{ chart.wow_delta_class }}">{{ chart.wow_delta_text }}</div>
              </div>
              {% if chart.chartjs_payload %}
              <div class="chart-plot-wrap chartjs-plot-wrap">
                <div
                  class="chartjs-energy-line"
                  data-chartjs-line="energy-availability"
                  data-chartjs-state="pending"
                  data-chartjs-payload='{{ chart.chartjs_payload | tojson }}'
                >
                  <canvas aria-label="{{ chart.sku_name }} availability trend"></canvas>
                </div>
              </div>
              {% else %}
              <div class="chart-plot-wrap"><div class="plot-embed">{{ chart.plot_html | safe }}</div></div>
              {% endif %}
            </div>
          </div>
        </article>
        {% else %}
        <article class="chart-card{% if chart.is_table %} table-card{% endif %}{% if page.columns == 1 and page.rows == 1 %} edge-to-edge{% endif %}">
          {% if chart.panel_title %}<div class="panel-meta"><span>{{ chart.panel_title }}</span><span class="panel-delta {{ chart.wow_delta_class }}">{{ chart.wow_delta_text }}</span></div>{% endif %}
          <div class="chart-plot-wrap">
            <div class="plot-embed">{{ chart.plot_html | safe }}</div>
            {% if chart.callout %}<div class="chart-callout"><small>{{ chart.callout.title }}</small><strong>{{ chart.callout.value }}</strong></div>{% endif %}
            {% if chart.cooler_total %}<div class="cooler-total">Total: {{ chart.cooler_total }}</div>{% endif %}
            {% if chart.cooler_note %}<div class="cooler-note">{{ chart.cooler_note }}</div>{% endif %}
          </div>
        </article>
        {% endif %}
      {% endfor %}
    </div>
  </section>
{% endfor %}
{{ energy_chartjs_bootstrap_js | safe }}
</body>
</html>
"""


@lru_cache(maxsize=1)
def _plotly_js_source() -> str:
    return get_plotlyjs()


def render_report_html(
    *, pages: list[dict[str, Any]], theme: dict[str, Any], generated_at: str,
    plotly_js: str | None = None, preview: bool = False,
) -> str:
    w37 = any(page.get("w37_style") for page in pages)
    pages = [{**page, "w37_style": bool(page.get("w37_style", uses_w37_style(page.get("reference_profile"))))}
             for page in pages]
    w37 = w37 or any(page["w37_style"] for page in pages)
    background_uri = None
    summary_background_uri = None
    font_regular = None
    font_italic = None
    if w37:
        from scorecard_assets import artwork_path
        background = artwork_path("background")
        if background is None:
            raise RuntimeError("The W37 Agency background asset is unavailable.")
        background_uri = _file_to_data_uri(str(background), max_dimension_px=1600)
        if any(page.get("kind") in ("summary", "secondary_coolers", "eposfeed") for page in pages):
            summary_background = artwork_path("background_summary")
            if summary_background is None:
                raise RuntimeError("The W37 summary background asset is unavailable.")
            summary_background_uri = _file_to_data_uri(str(summary_background), max_dimension_px=1600)
        fonts = Path(__file__).resolve().parent / "files" / "fonts"
        font_regular = _file_to_data_uri(str(fonts / "Mulish-Variable.ttf"), max_dimension_px=None)
        font_italic = _file_to_data_uri(str(fonts / "Mulish-Italic-Variable.ttf"), max_dimension_px=None)
        if not font_regular or not font_italic:
            raise RuntimeError("The locally vendored Mulish reference fonts are unavailable.")
    return Template(PDF_TEMPLATE, autoescape=True).render(
        pages=pages, generated_at=generated_at, theme=theme, preview_mode=preview,
        background_uri=background_uri, summary_background_uri=summary_background_uri,
        font_regular=font_regular, font_italic=font_italic,
        w37_styles=w37_css(theme) if w37 else "",
        periodic_summary_css=periodic_summary_css(theme=theme, kpi_min_height_px=70, call_value_font_size_px=22),
        shared_chart_container_css=shared_chart_container_css(theme=theme),
        energy_chartjs_css=energy_availability_chartjs_css(theme=theme),
        energy_chartjs_bootstrap_js=energy_availability_chartjs_bootstrap_js(),
        chart_js_source=load_chart_js_source(), plotly_js=_plotly_js_source() if plotly_js is None else plotly_js,
        report_render_bootstrap=report_render_bootstrap_js(preview=preview),
    )

PDF_CHART_AREA_WIDTH_PX = 1080
PDF_CHART_AREA_HEIGHT_PX = 650
PDF_GRID_GAP_PX = 8
PDF_CARD_CHROME_PX = 16
PDF_MIN_CHART_WIDTH_PX = 250
PDF_MIN_CHART_HEIGHT_PX = 180
SKU_PRODUCT_ZONE_WIDTH_PX = 130
EXPORT_RENDER_CHUNK_SIZE = 8
EXPORT_SET_CONTENT_TIMEOUT_MS = 90000
EXPORT_PLOTLY_READY_TIMEOUT_MS = 90000
EXPORT_RENDER_SETTLE_MS = 120
SPACE_TARGET_RATIO = 0.25
GROCERY_FASCIA_VALUES = {"RETAILER_A", "RETAILER_E"}

WEEK_LABEL_RE = re.compile(r"^W(\d{1,2})(?:\s+(\d{4}))?$", re.IGNORECASE)
DIGITAL_ASSETS_ROOT = Path(__file__).resolve().parent.parent / "Digital Assets"
LOGO_FOLDER = DIGITAL_ASSETS_ROOT / "Logos"
AGENCY_SLIDE_TEMPLATE_DIR = Path(__file__).resolve().parent / "files" / "agency_slide_templates"
REFERENCE_SLIDE_DIR = Path(__file__).resolve().parent / "files" / "reference_slides"
REFERENCE_SLIDE_FILES = {
    "impulse-activation-brand_x": "impulse-activation-brand_x.png",
    "impulse-npd-mandarin": "impulse-npd-mandarin.png",
    "impulse-npd-brand_x": "impulse-npd-brand_x.png",
    "impulse-npd-brandb-summer-fruits": "impulse-npd-brandb-summer-fruits.png",
    "impulse-npd-cool-mint": "impulse-npd-cool-mint.png",
}
Agency_TEMPLATE_COVER_FILE_BY_CHANNEL = {
    "convenience": "impulse-cover.png",
    "grocery": "grocery-cover.png",
}
Agency_TEMPLATE_CLOSING_FILE_BY_CHANNEL = {
    "convenience": "impulse-closing.png",
    "grocery": "grocery-closing.png",
}
# Retailer divider background from the W39 Grocery deck's divider layout (tiles, Client and Agency logos, Agency bar).
Agency_TEMPLATE_DIVIDER_FILE_BY_CHANNEL = {"grocery": "grocery-divider.png"}
# Grocery deck pages show Distribution only, so other metrics' source notes do not make it a draft.
PROFILE_ISSUE_METRICS = {"grocery-w39": ("Distribution",)}
PRODUCT_ASSET_FOLDERS: dict[str, str] = {
    "Energy": "Branda Energy",
    "Zero": "Branda Energy",
    "Sport": "Branda Sport",
    "Brandb": "Brandb",
    "BrandX": "BrandX",
    "Alert": "Alert",
    "Brandc": "Brandc",
    "BRANDD": "BRANDD",
}
MATCH_STOPWORDS = {
    "branda",
    "energy",
    "sport",
    "zero",
    "brandb",
    "brand_x",
    "alert",
    "brandc",
    "ml",
    "pmp",
    "non",
    "flashed",
    "can",
    "carton",
    "tetra",
    "pk",
    "pack",
    "std",
    "id",
    "nas",
    "sugar",
}
MATCH_ALIAS = {
    "mandrin": "mandarin",
    "raspberry": "rasberry",
}
PACKSHOT_SIZE_RE = re.compile(r"(?<!\d)(\d{2,4})\s*ml", re.IGNORECASE)
PACKSHOT_VARIANT_NOISE_TOKENS = {
    "and",
    "twin",
    "can",
    "cans",
    "non",
    "flashed",
    "carbonated",
    "sparkling",
}
FLAVOR_HINT_TOKENS = (
    "summerfruits",
    "blackcurrant",
    "strawberry",
    "pineapple",
    "grapefruit",
    "lemon",
    "peach",
    "orange",
    "rasberry",
    "kiwi",
    "guava",
    "mango",
    "watermelon",
    "cherry",
    "caribbean",
    "crush",
    "blue",
    "burst",
)
PACKSHOT_MANUAL_HINTS: dict[str, str] = {
    "BRANDD grapefruit": "grapefruit",
    "BRANDD lemon": "lemon",
    "BRANDD peach": "peach",
    "brandc 420": "brandc orange 420ml",
}
MAX_EMBEDDED_IMAGE_DIMENSION_PX = 420


def _figure_to_html_block(
    fig: Any,
) -> str:
    return pio.to_html(
        fig,
        include_plotlyjs=False,
        full_html=False,
        config={"displayModeBar": False, "responsive": True, "staticPlot": True},
        default_width="100%",
        default_height="100%",
    )


def _slot_pixel_size(*, rows: int, columns: int) -> tuple[int, int]:
    safe_rows = max(1, int(rows))
    safe_columns = max(1, int(columns))
    raw_width = (PDF_CHART_AREA_WIDTH_PX - PDF_GRID_GAP_PX * (safe_columns - 1)) / safe_columns
    raw_height = (PDF_CHART_AREA_HEIGHT_PX - PDF_GRID_GAP_PX * (safe_rows - 1)) / safe_rows
    width = max(PDF_MIN_CHART_WIDTH_PX, int(raw_width - PDF_CARD_CHROME_PX))
    height = max(PDF_MIN_CHART_HEIGHT_PX, int(raw_height - PDF_CARD_CHROME_PX))
    return (width, height)


def _apply_pdf_figure_layout(fig: Any, *, width: int, height: int) -> None:
    del width
    fig.update_layout(autosize=True)
    fig.layout.width = None
    fig.layout.height = None
    if height <= 210:
        fig.update_layout(margin={"l": 26, "r": 12, "t": 40, "b": 30}, title_font_size=12)
    elif height <= 300:
        fig.update_layout(margin={"l": 30, "r": 12, "t": 48, "b": 32}, title_font_size=13)
    else:
        fig.update_layout(margin={"l": 36, "r": 14, "t": 58, "b": 36}, title_font_size=14)


def _week_sort_key(value: Any) -> tuple[int, int, str]:
    text = str(value).strip()
    match = WEEK_LABEL_RE.fullmatch(text)
    if not match:
        return (0, 0, text)
    week_text, year_text = match.groups()
    return (int(year_text or "0"), int(week_text), text)


def _latest_previous_periods(period_values: pd.Series) -> tuple[str | None, str | None]:
    return latest_pair(period_values)


def _delta_payload(delta_value: float | None, *, is_percent_metric: bool) -> dict[str, str]:
    if delta_value is None or pd.isna(delta_value):
        return {"delta_text": "▬ n/a week-on-week", "delta_class": "delta-flat"}
    numeric = float(delta_value)
    # Direction follows the displayed figure, so a move that rounds to 0.0 never shows as a fall or rise.
    shown = round(numeric * 100, 1) if is_percent_metric else round(numeric)
    if shown == 0:
        return {
            "delta_text": "▬ 0.0% week-on-week" if is_percent_metric else "▬ 0 week-on-week",
            "delta_class": "delta-flat",
        }
    if numeric > 0:
        symbol = "▲"
        css_class = "delta-positive"
    else:
        symbol = "▼"
        css_class = "delta-negative"
    if is_percent_metric:
        value_text = f"{numeric * 100:+.1f}%"
    else:
        value_text = f"{numeric:+,.0f}"
    return {"delta_text": f"{symbol} {value_text} week-on-week", "delta_class": css_class}


def _latest_metric_snapshot(
    frame: pd.DataFrame,
    *,
    metric: str,
    chart_group: str | None = None,
    aggregation: str = "mean",
) -> tuple[float | None, float | None]:
    snapshot = metric_snapshot(
        frame, metric=metric, chart_group=chart_group,
        aggregation="sum" if aggregation == "sum" else "mean",
    )
    return (snapshot.current, snapshot.previous)


def _scope_space_summary_rows(frame: pd.DataFrame, *, channel_key: str) -> pd.DataFrame:
    return scope_share_rows(frame, channel_key=channel_key)


def _format_metric_value(value: float | None, *, as_percent: bool = False) -> str:
    if value is None or pd.isna(value):
        return "n/a"
    if as_percent:
        return f"{float(value):.1%}"
    return f"{float(value):,.0f}"


def _delta_with_previous_payload(
    *,
    current_value: float | None,
    previous_value: float | None,
    is_percent_metric: bool,
) -> dict[str, str]:
    previous_text = _format_metric_value(previous_value, as_percent=is_percent_metric)
    if (
        current_value is None
        or previous_value is None
        or pd.isna(current_value)
        or pd.isna(previous_value)
    ):
        return {"delta_text": f"▬ n/a (prev {previous_text})", "delta_class": "delta-flat"}

    # Difference of the two printed figures, so "value (prev x)" always adds up on the card.
    delta_numeric = shown_difference(float(current_value), float(previous_value), percent=is_percent_metric)
    if abs(delta_numeric) <= 1e-12:
        symbol = "▬"
        delta_class = "delta-flat"
    elif delta_numeric > 0:
        symbol = "▲"
        delta_class = "delta-positive"
    else:
        symbol = "▼"
        delta_class = "delta-negative"

    delta_text = f"{delta_numeric * 100:+.1f}%" if is_percent_metric else f"{delta_numeric:+,.0f}"
    return {"delta_text": f"{symbol} {delta_text} (prev {previous_text})", "delta_class": delta_class}


def _summary_icon_svg(icon_name: str) -> str:
    if icon_name == "coverage":
        return (
            '<svg viewBox="0 0 64 64" role="img" aria-hidden="true">'
            '<circle cx="18" cy="14" r="6" />'
            '<path d="M10 30 V49" /><path d="M26 30 V49" />'
            '<path d="M18 22 V40" /><path d="M10 31 H26" />'
            '<path d="M33 18 L54 18 L50 26 H37 Z" />'
            '<path d="M33 26 H50" /><path d="M41 26 V34" /><path d="M46 26 V34" />'
            '<path d="M31 34 H54" />'
            "</svg>"
        )
    if icon_name == "space":
        return (
            '<svg viewBox="0 0 64 64" role="img" aria-hidden="true">'
            '<path d="M8 26 H56" /><path d="M12 26 V50 H52 V26" />'
            '<path d="M10 26 L14 16 H50 L54 26" />'
            '<path d="M22 50 V34 H34 V50" /><path d="M38 34 H48 V44 H38 Z" />'
            '<path d="M18 16 H46" />'
            "</svg>"
        )
    if icon_name == "distribution":
        return (
            '<svg viewBox="0 0 64 64" role="img" aria-hidden="true">'
            '<path d="M10 50 H56" />'
            '<path d="M16 50 V34 H24 V50" />'
            '<path d="M30 50 V26 H38 V50" />'
            '<path d="M44 50 V18 H52 V50" />'
            "</svg>"
        )
    if icon_name == "cases":
        return (
            '<svg viewBox="0 0 64 64" role="img" aria-hidden="true">'
            '<path d="M10 16 H18 L24 40 H50 L54 24 H22" />'
            '<circle cx="28" cy="50" r="4" />'
            '<circle cx="44" cy="50" r="4" />'
            "</svg>"
        )
    return ""


def _build_periodic_summary_payload(frame: pd.DataFrame, *, channel_key: str = "convenience") -> dict[str, Any]:
    snapshots = summary_snapshots(frame, channel_key=channel_key)
    coverage_current, coverage_prev = snapshots["Coverage"].current, snapshots["Coverage"].previous
    space_current, space_prev = snapshots["Space"].current, snapshots["Space"].previous
    cases_current, cases_prev = snapshots["Cases Transferred"].current, snapshots["Cases Transferred"].previous
    coverage_delta = _delta_with_previous_payload(
        current_value=coverage_current,
        previous_value=coverage_prev,
        is_percent_metric=True,
    )
    space_delta = _delta_with_previous_payload(
        current_value=space_current,
        previous_value=space_prev,
        is_percent_metric=True,
    )
    cases_delta = _delta_with_previous_payload(
        current_value=cases_current,
        previous_value=cases_prev,
        is_percent_metric=False,
    )

    distribution_tier_rows: list[dict[str, str]] = []
    for tier_name in ("Tier 1", "Tier 2", "Tier 3"):
        snapshot = snapshots[tier_name]
        distribution_tier_rows.append({
            "label": tier_name,
            "value": _format_metric_value(snapshot.current, as_percent=True),
            **_delta_with_previous_payload(
                current_value=snapshot.current, previous_value=snapshot.previous, is_percent_metric=True,
            ),
        })

    summary_cards = [
        {
            "kind": "single",
            "metric_class": "metric-coverage",
            "icon_svg": _summary_icon_svg("coverage"),
            "title": "Coverage",
            "value": _format_metric_value(coverage_current, as_percent=True),
            "support_text": "",
            "delta_text": coverage_delta["delta_text"],
            "delta_class": coverage_delta["delta_class"],
        },
        {
            "kind": "single",
            "metric_class": "metric-space",
            "icon_svg": _summary_icon_svg("space"),
            "title": "Space",
            "value": _format_metric_value(space_current, as_percent=True),
            "support_text": f"vs Target: {SPACE_TARGET_RATIO:.0%}",
            "delta_text": space_delta["delta_text"],
            "delta_class": space_delta["delta_class"],
        },
        {
            "kind": "distribution",
            "metric_class": "metric-distribution",
            "icon_svg": _summary_icon_svg("distribution"),
            "title": "Distribution",
            "support_text": "",
            "tier_rows": distribution_tier_rows,
            "delta_text": "",
            "delta_class": "delta-flat",
        },
        {
            "kind": "single",
            "metric_class": "metric-cases",
            "icon_svg": _summary_icon_svg("cases"),
            "title": "Cases Transferred",
            "value": _format_metric_value(cases_current, as_percent=False),
            "support_text": "",
            "delta_text": cases_delta["delta_text"],
            "delta_class": cases_delta["delta_class"],
        },
    ]
    return {
        "summary_cards": summary_cards,
        "coverage_note": _coverage_note(frame, snapshots["Coverage"].current_label),
        "distribution_note": same_store_note(
            frame, chart_group="distribution_tier_trend", key="tier", order=("Tier 1", "Tier 2", "Tier 3"),
        ),
    }


def _coverage_note(frame: pd.DataFrame, week: str | None) -> str:
    """Footnote naming the Coverage basis of the week shown: journey-plan stores visited in the last 4 weeks (agreed
    7 October 2026); the completed / scheduled period-to-date fallback (no journey plan) says so."""
    if frame.empty or week is None or "source" not in frame:
        return ""
    rows = frame.loc[(frame["metric"] == "Coverage %") & (frame["period"] == week)]
    sources = rows["source"].astype(str) if not rows.empty else pd.Series(dtype=str)
    if sources.str.startswith("coverage-4-weeks").any():
        return "Coverage = % of journey-plan stores visited in the last 4 weeks"
    if not sources.str.startswith("field-system-sql").any():
        return ""
    period = next((str(label) for label in rows.get("period_label", ()) if pd.notna(label) and str(label).strip()), "")
    return f"Coverage = completed / scheduled calls, {period.split()[0] + ' ' if period else ''}period to date"


def _normalize_match_text(value: str) -> str:
    text = str(value).lower()
    text = text.replace("&", " and ")
    text = text.replace("-", " ")
    text = text.replace("summer fruits", "summerfruits")
    text = text.replace("raspberry", "rasberry")
    text = text.replace("mandrin", "mandarin")
    text = text.replace("passion fruit", "pssfruit")
    text = re.sub(r"[^a-z0-9]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _match_tokens(value: str) -> set[str]:
    normalized = _normalize_match_text(value)
    tokens: set[str] = set()
    for token in normalized.split():
        aliased = MATCH_ALIAS.get(token, token)
        for flavor_token in FLAVOR_HINT_TOKENS:
            if flavor_token in aliased:
                tokens.add(flavor_token)
        if aliased.endswith("ml") and aliased[:-2].isdigit():
            tokens.add(aliased[:-2])
            continue
        if aliased in MATCH_STOPWORDS:
            continue
        tokens.add(aliased)
    return tokens


def _size_and_variant_tokens(value: str) -> tuple[set[str], set[str]]:
    raw_text = str(value).lower()
    size_tokens = {match.group(1) for match in PACKSHOT_SIZE_RE.finditer(raw_text)}
    tokens = _match_tokens(value)
    variant_tokens: set[str] = set()
    for token in tokens:
        if token.isdigit():
            continue
        if re.fullmatch(r"\d+pk", token):
            continue
        if token in PACKSHOT_VARIANT_NOISE_TOKENS:
            continue
        variant_tokens.add(token)
    return size_tokens, variant_tokens


def _candidate_match_tokens(candidate: Path) -> set[str]:
    return _match_tokens(f"{candidate.parent.name} {candidate.stem}")


@lru_cache(maxsize=256)
def _product_packshot_candidates(product_name: str) -> tuple[Path, ...]:
    folder_name = PRODUCT_ASSET_FOLDERS.get(str(product_name).strip(), str(product_name).strip())
    product_folder = DIGITAL_ASSETS_ROOT / folder_name
    if not product_folder.exists():
        return tuple()
    candidates: list[Path] = []
    valid_suffixes = {".png", ".jpg", ".jpeg", ".webp"}
    for file_path in product_folder.iterdir():
        if file_path.is_file() and file_path.suffix.lower() in valid_suffixes:
            candidates.append(file_path)
    return tuple(sorted(candidates, key=lambda path: path.name.lower()))


def _best_packshot_path(product_name: str, sku_name: str) -> Path | None:
    candidates = _product_packshot_candidates(str(product_name))
    if not candidates:
        return None

    normalized_sku = _normalize_match_text(sku_name)
    size_tokens, variant_tokens = _size_and_variant_tokens(sku_name)
    for hint_key, hint_value in PACKSHOT_MANUAL_HINTS.items():
        normalized_hint_key = _normalize_match_text(hint_key)
        if normalized_hint_key and normalized_hint_key in normalized_sku:
            hint_size_tokens, hint_variant_tokens = _size_and_variant_tokens(hint_value)
            size_tokens.update(hint_size_tokens)
            variant_tokens.update(hint_variant_tokens)

    if not size_tokens or not variant_tokens:
        return None

    best_rank: tuple[int, int, int, str] | None = None
    best_path: Path | None = None
    for candidate in candidates:
        candidate_size_tokens, candidate_variant_tokens = _size_and_variant_tokens(
            f"{candidate.parent.name} {candidate.stem}"
        )
        if not size_tokens.issubset(candidate_size_tokens):
            continue
        variant_overlap = variant_tokens.intersection(candidate_variant_tokens)
        if not variant_overlap:
            continue
        rank = (
            -len(variant_overlap),
            len(candidate_variant_tokens - variant_tokens),
            len(candidate.stem),
            candidate.name.lower(),
        )
        if best_rank is None or rank < best_rank:
            best_rank = rank
            best_path = candidate
    return best_path


def _file_to_data_uri(
    file_path: str,
    max_dimension_px: int | None = MAX_EMBEDDED_IMAGE_DIMENSION_PX,
) -> str | None:
    path = Path(file_path)
    if not path.exists():
        return None
    stat = path.stat()
    return _cached_file_to_data_uri(str(path), max_dimension_px, stat.st_mtime_ns, stat.st_size)


@lru_cache(maxsize=256)
def _cached_file_to_data_uri(
    file_path: str, max_dimension_px: int | None, modified: int, size: int
) -> str:
    del modified, size
    path = Path(file_path)
    mime_type, _ = mimetypes.guess_type(path.name)
    resolved_mime_type = (mime_type or "application/octet-stream").lower()

    payload_bytes = path.read_bytes()
    payload_mime_type = resolved_mime_type
    if resolved_mime_type.startswith("image/") and Image is not None:
        try:
            with Image.open(path) as image:
                image.load()
                if max_dimension_px is not None and max(image.width, image.height) > int(max_dimension_px):
                    image.thumbnail(
                        (int(max_dimension_px), int(max_dimension_px)),
                        Image.Resampling.LANCZOS,
                    )

                optimized = BytesIO()
                if resolved_mime_type in {"image/jpeg", "image/jpg"}:
                    if image.mode not in {"RGB", "L"}:
                        image = image.convert("RGB")
                    image.save(optimized, format="JPEG", optimize=True, quality=82)
                    payload_mime_type = "image/jpeg"
                else:
                    image.save(optimized, format="PNG", optimize=True, compress_level=9)
                    payload_mime_type = "image/png"
                payload_bytes = optimized.getvalue()
        except (UnidentifiedImageError, OSError, ValueError):
            payload_bytes = path.read_bytes()

    encoded = base64.b64encode(payload_bytes).decode("ascii")
    return f"data:{payload_mime_type};base64,{encoded}"


def _cover_logo_data_uri() -> str | None:
    if not LOGO_FOLDER.exists():
        return None
    preferred = [
        path
        for path in LOGO_FOLDER.iterdir()
        if path.is_file() and path.suffix.lower() == ".png" and "masterbrand logo lockup" in path.name.lower()
    ]
    if preferred:
        return _file_to_data_uri(str(preferred[0]))
    fallback = [path for path in LOGO_FOLDER.iterdir() if path.is_file() and path.suffix.lower() == ".png"]
    if not fallback:
        return None
    return _file_to_data_uri(str(sorted(fallback, key=lambda path: path.name.lower())[0]))


def clear_image_cache() -> None:
    _cached_file_to_data_uri.cache_clear()
    _product_packshot_candidates.cache_clear()


def _channel_key_from_frame(filtered_df: pd.DataFrame) -> str:
    if "fascia" not in filtered_df.columns:
        return "convenience"
    fascia_values = {
        str(value).strip().upper()
        for value in filtered_df["fascia"].dropna().astype(str).tolist()
        if str(value).strip()
    }
    if {"RETAILER_A", "RETAILER_E", "GROCERY"}.intersection(fascia_values):
        return "grocery"
    return "convenience"


def _agency_template_image_path(*, channel_key: str, template_kind: str) -> Path | None:
    if template_kind == "cover":
        file_name = Agency_TEMPLATE_COVER_FILE_BY_CHANNEL.get(channel_key)
    elif template_kind == "closing":
        file_name = Agency_TEMPLATE_CLOSING_FILE_BY_CHANNEL.get(channel_key)
    elif template_kind == "divider":
        file_name = Agency_TEMPLATE_DIVIDER_FILE_BY_CHANNEL.get(channel_key)
    else:
        return None
    if not file_name:
        return None
    return AGENCY_SLIDE_TEMPLATE_DIR / file_name


def _agency_template_data_uri(*, channel_key: str, template_kind: str) -> str | None:
    image_path = _agency_template_image_path(channel_key=channel_key, template_kind=template_kind)
    if image_path is None or not image_path.exists():
        return None
    # Keep slide-template resolution intact for full-page cover/closing.
    return _file_to_data_uri(str(image_path), max_dimension_px=None)


def _reference_slide_data_uri(asset_key: str) -> str | None:
    file_name = REFERENCE_SLIDE_FILES.get(str(asset_key).strip())
    if not file_name:
        return None
    image_path = REFERENCE_SLIDE_DIR / file_name
    if not image_path.exists():
        return None
    return _file_to_data_uri(str(image_path), max_dimension_px=None)


def _is_sku_availability_spec(spec: dict[str, Any]) -> bool:
    if spec.get("chart_type") != "line":
        return False
    filters = spec.get("filters", {})
    chart_groups = filters.get("chart_groups") or []
    skus = filters.get("skus") or []
    return "distribution_sku" in chart_groups and len(skus) == 1


def _is_chartjs_energy_pilot_spec(*, page_id: str, spec: dict[str, Any]) -> bool:
    if str(spec.get("chart_type", "")).strip().lower() != "line":
        return False
    if str(spec.get("render_mode", "")).strip().lower() != "chartjs_energy_pilot":
        return False
    if not str(page_id).strip().lower().startswith("category-energy-"):
        return False
    filters = spec.get("filters", {})
    product = spec.get("product_name") or (filters.get("products") or [""])[0]
    if product != "Energy":
        return False
    chart_groups = filters.get("chart_groups") or []
    skus = filters.get("skus") or []
    return "distribution_sku" in chart_groups and len(skus) == 1


def _week_tick_label(value: Any, *, include_year: bool) -> str:
    text = str(value).strip()
    match = WEEK_LABEL_RE.fullmatch(text)
    if not match:
        return text
    week_text, year_text = match.groups()
    week_label = f"W{int(week_text)}"
    if include_year and year_text:
        return f"{week_label} {year_text}"
    return week_label


def _build_chartjs_energy_payload(
    chart_df: pd.DataFrame,
    *,
    spec: dict[str, Any],
    theme: dict[str, Any],
) -> dict[str, Any] | None:
    x_col = str(spec.get("x_col", "period"))
    if chart_df.empty or x_col not in chart_df.columns or "value" not in chart_df.columns:
        return None
    scoped = chart_df[[x_col, "value"]].copy()
    scoped["value"] = pd.to_numeric(scoped["value"], errors="coerce")
    scoped = scoped.dropna(subset=["value"])
    if scoped.empty:
        return None
    grouped = scoped.groupby(x_col, dropna=False)["value"].mean().reset_index()
    grouped["__sort_key"] = grouped[x_col].map(_week_sort_key)
    grouped = grouped.sort_values("__sort_key")
    if grouped.empty:
        return None
    expected_weeks = chart_df.attrs.get("expected_weeks")
    if expected_weeks:
        grouped = grouped.set_index(x_col).reindex(expected_weeks).reset_index()

    week_matches = grouped[x_col].astype(str).str.strip().map(WEEK_LABEL_RE.fullmatch)
    year_values = {match.group(2) for match in week_matches if match and match.group(2)}
    include_year = len(year_values) > 1
    labels = [_week_tick_label(value, include_year=include_year) for value in grouped[x_col].tolist()]
    values = [float(value) if pd.notna(value) else None for value in grouped["value"].tolist()]
    w37 = uses_w37_style(spec.get("reference_profile"))
    numeric = [value for value in values if value is not None]
    axis_range = _resolve_axis_range(spec, numeric) if w37 else [0, 1]
    if axis_range and numeric:
        axis_range = [min(axis_range[0], min(numeric)), max(axis_range[1], max(numeric) + .001) if w37 else axis_range[1]]
    return {
        "labels": labels,
        "values": values,
        "lineColor": str(theme.get("accent", DEFAULT_THEME["accent"])),
        "pointColor": str(theme.get("accent_alt", DEFAULT_THEME["accent_alt"])),
        "axisColor": str(theme["text"] if w37 else theme.get("muted_text", DEFAULT_THEME["muted_text"])),
        "gridColor": str(theme.get("grid", DEFAULT_THEME["grid"])),
        "labelColor": str(theme.get("text", DEFAULT_THEME["text"])),
        "gradientTopColor": str(theme.get("surface", DEFAULT_THEME["surface"])),
        "gradientMidColor": str(theme.get("accent_subtle", DEFAULT_THEME["accent_subtle"])),
        "gradientBottomColor": str(theme.get("background", DEFAULT_THEME["background"])),
        "labelStrategy": spec.get("label_strategy", "none") if w37 else "first_last",
        "showYAxis": bool(spec.get("show_y_axis", True)) if w37 else True,
        "yMin": axis_range[0] if axis_range else None,
        "yMax": axis_range[1] if axis_range else None,
        "labelFont": f"700 {16 if w37 else 11}px {theme['font_family']}",
        "tickFontSize": 12 if w37 else 10,
        "fontFamily": theme["font_family"], "w37": w37,
        "fillStart": theme["line_fill_gradient_start"],
        "fillEnd": theme["line_fill_gradient_end"],
    }


def _sku_tag_from_label(sku_label: str) -> str:
    upper = sku_label.upper()
    if "PMP/NON FLASHED" in upper or ("PMP" in upper and "NON FLASHED" in upper):
        return "PMP / NON FLASHED"
    if "PMP" in upper:
        return "PMP"
    return "NON FLASHED"


def _sku_heading_from_label(sku_label: str) -> str:
    text = str(sku_label).strip()
    text = re.sub(r"\(PMP/NON FLASHED\)", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\bPMP\b", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\bNON FLASHED\b", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s+", " ", text).strip()
    return text or str(sku_label).strip()


def _line_chart_wow_delta(chart_df: pd.DataFrame, *, x_col: str) -> float | None:
    if chart_df.empty or x_col not in chart_df.columns:
        return None
    return series_delta(chart_df, time_column=x_col)


def collect_missing_sku_packshots(*, pages: list[dict[str, Any]]) -> list[str]:
    missing: set[str] = set()
    for page in pages:
        for chart_slot in page.get("charts", []):
            spec = chart_slot.get("spec", {})
            if not _is_sku_availability_spec(spec):
                continue
            filters = spec.get("filters", {})
            product_name = str(spec.get("product_name") or (filters.get("products") or [""])[0]).strip()
            sku_name = str(spec.get("sku_name") or (filters.get("skus") or [""])[0]).strip()
            if not product_name or not sku_name:
                continue
            if uses_w37_style(page.get("reference_profile")):
                from scorecard_assets import resolve_packshot_path
                path = resolve_packshot_path(sku_name)
            else:
                path = _best_packshot_path(product_name, sku_name)
            if path is None:
                missing.add(f"{product_name} | {sku_name}")
    return sorted(missing)


def _nice_axis_unit(span: float) -> float:
    """PowerPoint-style major unit (1, 2 or 5 x 10^n) giving about ten intervals over ``span`` points."""
    if span <= 0:
        return 1.0
    raw = span / 10
    magnitude = 10 ** math.floor(math.log10(raw))
    return next(step * magnitude for step in (1, 2, 5, 10) if step * magnitude >= raw)


def _automatic_axis_range(values: Iterable[Any]) -> list[float]:
    """PowerPoint's automatic value axis for percentages: zero-based unless the spread is under a sixth of the
    maximum, then a round number below the minimum; the maximum rounds up to the next major unit."""
    numbers = [float(value) * 100 for value in values if value is not None and not pd.isna(value)]
    if not numbers or max(numbers) <= 0:
        return [0.0, 1.0]
    low, high = min(numbers), max(numbers)
    if high - low < 1e-9:
        return [max(0.0, low - 5) / 100, (high + 5) / 100]
    minimum = 0.0
    if low > 0 and (high - low) / high < 1 / 6:
        unit = _nice_axis_unit(high - low)
        minimum = math.floor((low - (high - low) / 2) / unit) * unit
    unit = _nice_axis_unit(high - minimum)
    maximum = math.ceil((high + (high - minimum) * 0.05) / unit) * unit
    return [minimum / 100, max(maximum, minimum + unit) / 100]


def _resolve_axis_range(spec: dict[str, Any], values: Iterable[Any]) -> list[float] | None:
    """The chart's value range: reference geometry, the deck's fixed axis or an automatic one; decks drawn from
    PowerPoint axes (``axis_headroom``) keep room above the top point for its label, as PowerPoint draws it."""
    axis_range = spec.get("y_axis_range")
    if not axis_range:
        return None
    numbers = [float(value) for value in values if value is not None and not pd.isna(value)]
    resolved = _automatic_axis_range(numbers) if axis_range == AUTOMATIC_AXIS else [float(v) for v in axis_range]
    if spec.get("axis_headroom"):
        span = resolved[1] - resolved[0]
        resolved = [resolved[0] - span * .04, resolved[1] + span * .22]
    return resolved


def _style_w37_figure(fig: Figure, spec: dict[str, Any], frame: pd.DataFrame, theme: dict[str, Any]) -> None:
    fig.update_layout(
        title={"text": ""}, paper_bgcolor=theme["transparent"], plot_bgcolor=theme["transparent"],
        margin={"l": 32, "r": 34, "t": 28, "b": 28},
        font={"family": theme["font_family"], "color": theme["text"], "size": 16},
    )
    fig.update_xaxes(
        title=None, showgrid=False, zeroline=False, showline=True,
        linecolor=theme["grid"], tickfont={"size": 12, "color": theme["text"]}, automargin=False,
    )
    fig.update_yaxes(title=None, visible=False, showgrid=False, zeroline=False)
    fig.update_traces(
        line={"width": 3.2, "shape": "linear"},
        marker={"size": 7, "color": theme["text"], "line": {"color": theme["accent"], "width": 2}},
        textfont={"size": 16, "family": theme["font_family"], "color": theme["text"]},
        connectgaps=False, selector={"type": "scatter"},
    )
    fig.update_traces(
        fillgradient={
            "type": "vertical",
            "colorscale": [[0, theme["line_fill_gradient_end"]], [1, theme["line_fill_gradient_start"]]],
        },
        selector={"type": "scatter"},
    )
    values = pd.to_numeric(frame.get("value", pd.Series(dtype=float)), errors="coerce").dropna()
    axis_range = _resolve_axis_range(spec, values.tolist())
    if axis_range and not values.empty:
        lower = min(float(axis_range[0]), float(values.min()))
        upper = max(float(axis_range[1]), float(values.max()) + .001)
        fig.update_yaxes(range=[lower, upper])
    if spec.get("render_mode") == "eposfeed_ytd":
        year = str(spec["as_of_label"]).split()[-1]
        fig.data = tuple(sorted(fig.data, key=lambda trace: trace.name != "Eposfeed Qty Prior"))
        for trace in fig.data:
            prior = trace.name == "Eposfeed Qty Prior"
            color = theme["prior_series"] if prior else theme["accent"]
            trace.update(
                name=str(int(year) - 1) if prior else year, line={"color": color},
                marker={"color": theme["text"], "line": {"color": color}}, fill="none",
                mode="lines+markers",
            )
        fig.update_layout(legend={"orientation": "h", "x": .01, "y": .98, "font": {"size": 16}}, showlegend=True)
        fig.update_layout(margin={"l": 32, "r": 34, "t": 74, "b": 32})
    if spec.get("render_mode") == "coolers_ytd":
        fig.update_layout(margin={"l": 30, "r": 30, "t": 74, "b": 158})
        fig.update_traces(
            texttemplate="%{y:,.0f}", textposition="outside",
            marker_color=theme["accent"], textfont={"color": theme["text"], "size": 16},
            selector={"type": "bar"},
        )
        fig.update_xaxes(tickangle=-45, tickfont={"size": 14})


def _build_pdf_pages(
    filtered_df: pd.DataFrame,
    pages: list[dict[str, Any]],
    theme: dict[str, Any],
) -> list[dict[str, Any]]:
    output_pages: list[dict[str, Any]] = []
    fingerprint = _payload_fingerprint(filtered_df, pages, theme)
    channel_key = _channel_key_from_frame(filtered_df)
    for page in pages:
        profile = page.get("reference_profile", "")
        is_w37 = uses_w37_style(profile)
        if is_w37:
            from scorecard_assets import artwork_path, resolve_packshot_path
        chart_items: list[dict[str, Any]] = []
        missing_packshots: list[str] = []
        issues = list(filtered_df.attrs.get("source_issues", ()))
        if PROFILE_ISSUE_METRICS.get(profile):
            issues = [issue for issue in issues if issue.startswith(PROFILE_ISSUE_METRICS[profile])]
        header_callout: dict[str, str] | None = None
        channel_key = page.get("channel_key", channel_key)
        chart_slots = sorted(page["charts"], key=lambda item: (item["row"], item["col"]))
        page_rows = max(1, int(page.get("rows", 1)))
        page_columns = max(1, int(page.get("columns", 1)))
        page_id = str(page.get("page_id", ""))
        image_width, image_height = _slot_pixel_size(rows=page_rows, columns=page_columns)

        for chart_slot in chart_slots:
            spec = chart_slot["spec"]
            chart_type = str(spec.get("chart_type", "line"))
            chart_df = filter_dataframe_for_spec(filtered_df, spec)

            if chart_type == "cover":
                cover_image_data_uri = _agency_template_data_uri(channel_key=channel_key, template_kind="cover")
                chart_items.append(
                    {
                        "chart_type": "cover",
                        "cover_title": str(spec.get("heading", "Impulse Weekly Scorecard")),
                        "cover_client": str(spec.get("client", "Client")),
                        "cover_range": str(spec.get("subheading", "")),
                        "cover_image_data_uri": cover_image_data_uri,
                        "logo_data_uri": _cover_logo_data_uri(),
                        "is_table": False,
                        "is_sku_card": False,
                    }
                )
                continue

            if chart_type == "closing":
                closing_image_data_uri = _agency_template_data_uri(channel_key=channel_key, template_kind="closing")
                chart_items.append(
                    {
                        "chart_type": "closing",
                        "closing_image_data_uri": closing_image_data_uri,
                        "logo_data_uri": _cover_logo_data_uri(),
                        "is_table": False,
                        "is_sku_card": False,
                    }
                )
                continue

            if chart_type == "divider":
                divider_image_data_uri = _agency_template_data_uri(channel_key=channel_key, template_kind="divider")
                if divider_image_data_uri is None:
                    issues.append("Retailer divider background unavailable.")
                chart_items.append({
                    "chart_type": "divider", "divider_image_data_uri": divider_image_data_uri,
                    "divider_title": str(spec.get("heading", page.get("title", ""))),
                    "is_table": False, "is_sku_card": False,
                })
                continue

            if chart_type == "reference_slide":
                asset_key = str(spec.get("asset_key", "")).strip()
                reference_image_data_uri = _reference_slide_data_uri(asset_key)
                if reference_image_data_uri is None:
                    raise RuntimeError(
                        f"Reference slide asset '{asset_key}' is missing from {REFERENCE_SLIDE_DIR}."
                    )
                chart_items.append(
                    {
                        "chart_type": "reference_slide",
                        "reference_image_data_uri": reference_image_data_uri,
                        "reference_title": str(spec.get("title", "Reference slide")),
                        "is_table": False,
                        "is_sku_card": False,
                    }
                )
                continue

            if chart_type == "periodic_summary":
                summary_payload = _build_periodic_summary_payload(chart_df, channel_key=channel_key)
                if is_w37:
                    icons = ("coverage", "space", "distribution", "cases")
                    for card, name in zip(summary_payload["summary_cards"], icons):
                        path = artwork_path(f"icon_{name}")
                        card["icon_data_uri"] = _file_to_data_uri(str(path)) if path else None
                        if path is None:
                            issues.append(f"Reference {name} icon unavailable.")
                    supports = {
                        name: metric_snapshot(chart_df, metric=name, chart_group="summary").current
                        for name in (*COVERAGE_SUPPORT_REQUIRED, "Coverage Scheduled Visits")
                    }
                    summary_payload["summary_cards"][0]["support_lines"] = coverage_support_lines(supports)
                    for name in COVERAGE_SUPPORT_REQUIRED:
                        if supports[name] is None:
                            issues.append(f"{name} unavailable.")
                    for name, snapshot in summary_snapshots(chart_df, channel_key=channel_key).items():
                        if snapshot.current is None:
                            issues.append(f"{name}: current reporting result unavailable.")
                summary_payload.update({"chart_type": "periodic_summary", "is_table": False, "is_sku_card": False})
                chart_items.append(summary_payload)
                continue

            if is_w37:
                content = special_payload(
                    chart_df, spec, embed=lambda path, limit: _file_to_data_uri(path, max_dimension_px=limit)
                )
                if content is not None:
                    issues.extend(content["issues"])
                    missing_packshots.extend(content["missing_packshots"])
                    chart_items.append(content)
                    continue

            is_sku_card = _is_sku_availability_spec(spec)
            if chart_type == "line" and not spec.get("series_col"):
                chart_df = restate_previous_point(chart_df, time_column=str(spec.get("x_col", "period")))
            callout = None
            if is_w37 and spec.get("render_mode") == "eposfeed_ytd":
                chart_df, callout = prepare_eposfeed(chart_df, anchor=spec["as_of_label"])
                header_callout = {"text": callout["header"], "delta_class": callout.get("delta_class", "delta-flat")}
                if callout["value"] == "n/a":
                    issues.append("Eposfeed YTD result unavailable.")
            use_chartjs_energy_pilot = _is_chartjs_energy_pilot_spec(page_id=page_id, spec=spec)
            chartjs_payload = (
                _build_chartjs_energy_payload(chart_df, spec=spec, theme=theme)
                if use_chartjs_energy_pilot and is_sku_card
                else None
            )

            chart_payload: dict[str, Any] = {
                "chart_type": chart_type,
                "is_table": chart_type == "table",
                "is_sku_card": is_sku_card,
            }
            if chartjs_payload is not None:
                chart_payload["plot_html"] = ""
                chart_payload["chartjs_payload"] = chartjs_payload
            else:
                fig = build_figure_from_spec(chart_df, spec, theme=theme)
                figure_width = image_width
                if is_sku_card:
                    figure_width = max(PDF_MIN_CHART_WIDTH_PX, image_width - SKU_PRODUCT_ZONE_WIDTH_PX - 30)
                _apply_pdf_figure_layout(fig, width=figure_width, height=image_height)
                if is_sku_card:
                    fig.update_layout(title={"text": ""}, margin={"l": 34, "r": 12, "t": 16, "b": 34})
                if is_w37:
                    _style_w37_figure(fig, spec, chart_df, theme)
                chart_payload["plot_html"] = _figure_to_html_block(fig)
            if is_sku_card:
                filters = spec.get("filters", {})
                product_name = str(spec.get("product_name") or (filters.get("products") or [""])[0]).strip()
                sku_label = str(spec.get("sku_name") or (filters.get("skus") or [""])[0]).strip()
                wow_payload = _delta_payload(
                    _line_chart_wow_delta(chart_df, x_col=str(spec.get("x_col", "period"))),
                    is_percent_metric=True,
                )
                wow_text = wow_payload["delta_text"].replace("week-on-week", "wk-on-wk") if is_w37 else wow_payload["delta_text"]
                if is_w37:
                    packshot_path = resolve_packshot_path(sku_label)
                else:
                    packshot_path = _best_packshot_path(product_name, sku_label) if product_name and sku_label else None
                packshot_data_uri = _file_to_data_uri(str(packshot_path)) if packshot_path is not None else None
                if packshot_data_uri is None and product_name and sku_label:
                    missing_packshots.append(f"{product_name} | {sku_label}")
                chart_payload.update(
                    {
                        "sku_name": sku_label if is_w37 else _sku_heading_from_label(sku_label),
                        "sku_tag": "" if is_w37 else _sku_tag_from_label(sku_label),
                        "wow_delta_text": wow_text,
                        "wow_delta_class": wow_payload["delta_class"],
                        "packshot_data_uri": packshot_data_uri,
                    }
                )
            if is_w37:
                if spec.get("metric") and chart_type == "line":
                    snapshot = metric_snapshot(chart_df, metric=spec["metric"])
                    if snapshot.current is None:
                        issues.append(f"{spec['title']}: no result for {spec['as_of_label']}.")
                if not is_sku_card and page.get("kind") == "tier_trend":
                    movement = delta_fields(_line_chart_wow_delta(chart_df, x_col="period"))
                    chart_payload.update(
                        panel_title=spec["title"], wow_delta_text=movement["delta_text"] + " wk-on-wk",
                        wow_delta_class=movement["delta_class"],
                    )
                if spec.get("render_mode") == "share_trend":
                    snapshot = metric_snapshot(chart_df, metric="Share of Shelf %", chart_group="summary")
                    movement = delta_fields(snapshot.delta)
                    header_callout = {"text": movement["delta_text"] + " wk-on-wk", "delta_class": movement["delta_class"]}
                    callout = {"title": f"LATEST TOTAL ({spec['as_of_label'].split()[0]})", "value": display_value(snapshot.current, percent=True)}
                if spec.get("render_mode") == "coolers_ytd":
                    values = pd.to_numeric(chart_df["value"], errors="coerce").dropna()
                    chart_payload["cooler_total"] = display_value(float(values.sum()) if not values.empty else None)
                    notes = chart_df["estate_note"].dropna().astype(str) if "estate_note" in chart_df else pd.Series(dtype=str)
                    chart_payload["cooler_note"] = notes.iloc[0] if not notes.empty else ""
                    if values.empty:
                        issues.append("Secondary Coolers YTD unavailable.")
                if callout is not None:
                    chart_payload["callout"] = callout
            chart_items.append(chart_payload)

        show_header = not (
            len(chart_items) == 1
            and str(chart_items[0].get("chart_type", "")).strip().lower()
            in {"cover", "closing", "reference_slide", "divider"}
        )
        table_centered = len(chart_items) == 1 and bool(chart_items[0].get("is_table"))
        if is_w37 and page.get("kind") == "core_range":
            show_header = False
        issues.extend(f"Packshot missing: {sku}" for sku in missing_packshots)
        output_pages.append(
            {
                "reference_profile": profile, "w37_style": is_w37, "kind": page.get("kind", ""),
                "page_id": page_id, "issues": sorted(set(issues)), "header_callout": header_callout,
                "input_fingerprint": fingerprint,
                "page_number": page["page_number"],
                "title": page.get("title", f"Client Weekly Scorecard — Page {page['page_number']}"),
                "subtitle": page.get("subtitle", ""),
                "rows": page_rows,
                "columns": page_columns,
                "is_dense": page_rows >= 3 or page_columns >= 3,
                "show_header": show_header,
                "is_branded_page": len(chart_items) == 1
                and str(chart_items[0].get("chart_type", "")).strip().lower()
                in {"cover", "closing", "reference_slide", "divider"},
                "table_centered": table_centered,
                "missing_packshots": sorted(set(missing_packshots)),
                "charts": chart_items,
            }
        )
    return output_pages


def _payload_fingerprint(frame: pd.DataFrame, pages: list[dict[str, Any]], theme: dict[str, Any]) -> str:
    digest = hashlib.sha256(pd.util.hash_pandas_object(frame, index=True).values.tobytes())
    digest.update(json.dumps(
        {"columns": list(frame.columns), "attrs": frame.attrs, "pages": pages, "theme": theme},
        sort_keys=True, default=str,
    ).encode("utf-8"))
    return digest.hexdigest()


def _validate_prepared_pages(
    frame: pd.DataFrame, pages: list[dict[str, Any]], prepared: list[dict[str, Any]], theme: dict[str, Any]
) -> None:
    expected = _payload_fingerprint(frame, pages, theme)
    if len(prepared) != len(pages) or any(page.get("input_fingerprint") != expected for page in prepared):
        raise ValueError("Prepared export pages do not match the current data, filters, layout or theme.")


def _chunk_pages(items: list[Any], *, chunk_size: int) -> list[list[Any]]:
    safe_chunk_size = max(1, int(chunk_size))
    return [items[idx : idx + safe_chunk_size] for idx in range(0, len(items), safe_chunk_size)]


def _expected_plotly_chart_count(*, pages: list[dict[str, Any]]) -> int:
    expected = 0
    for page in pages:
        for chart in page.get("charts", []):
            plot_html = str(chart.get("plot_html", chart.get("chart_html", "")))
            if "plotly-graph-div" in plot_html:
                expected += 1
    return expected


def _expected_chartjs_chart_count(*, pages: list[dict[str, Any]]) -> int:
    expected = 0
    for page in pages:
        for chart in page.get("charts", []):
            payload = chart.get("chartjs_payload")
            if isinstance(payload, dict):
                expected += 1
    return expected


def _launch_playwright_browser(playwright: Any) -> Any:
    browser_errors: list[str] = []
    browser = None
    try:
        browser = playwright.chromium.launch(headless=True)
    except Exception as error:  # noqa: BLE001
        browser_errors.append(f"bundled-chromium: {error}")

    if browser is None:
        for channel in ("msedge", "chrome"):
            try:
                browser = playwright.chromium.launch(channel=channel, headless=True)
                break
            except Exception as error:  # noqa: BLE001
                browser_errors.append(f"{channel}-channel: {error}")

    if browser is None:
        raise RuntimeError("Playwright browser launch failed. " + " | ".join(browser_errors))
    return browser


def _set_export_page_content(
    page: Any,
    *,
    html: str,
    expected_plotly_charts: int,
    expected_chartjs_charts: int,
) -> None:
    page.set_content(html, wait_until="domcontentloaded", timeout=EXPORT_SET_CONTENT_TIMEOUT_MS)
    page.evaluate(
        """async (timeout) => {
          let timer;
          const ready = async () => {
            await document.fonts.ready;
            await Promise.all(Array.from(document.images).map(async image => {
                try { await image.decode(); }
                catch (error) { throw new Error(`Image failed to decode (${image.alt || "unnamed asset"}): ${error}`); }
            }));
            if (window.__forceReportRender) window.__forceReportRender();
            if (window.__reportRenderPromises) await Promise.all(window.__reportRenderPromises);
            if (window.__reportRenderErrors && window.__reportRenderErrors.length)
                throw new Error(window.__reportRenderErrors.join("; "));
          };
          try {
            await Promise.race([ready(), new Promise((_resolve, reject) => {
              timer = setTimeout(() => reject(new Error("Timed out waiting for fonts, images or report charts.")), timeout);
            })]);
          } finally { clearTimeout(timer); }
        }""",
        EXPORT_PLOTLY_READY_TIMEOUT_MS,
    )
    if expected_plotly_charts > 0:
        page.wait_for_function(
            """(expected) => {
                const plots = Array.from(document.querySelectorAll('.plotly-graph-div'));
                if (plots.length < expected) return false;
                return plots.every((plot) => !!plot.querySelector('.main-svg, canvas'));
            }""",
            arg=expected_plotly_charts,
            timeout=EXPORT_PLOTLY_READY_TIMEOUT_MS,
        )
        page.evaluate(
            """async () => {
                const plots = Array.from(document.querySelectorAll('.plotly-graph-div'));
                await Promise.all(plots.map(plot => {
                    if (window.Plotly && window.Plotly.Plots) {
                        return window.Plotly.Plots.resize(plot);
                    }
                }));
                window.dispatchEvent(new Event('resize'));
            }"""
        )
        page.wait_for_timeout(EXPORT_RENDER_SETTLE_MS)
        invalid = page.evaluate(
            """() => Array.from(document.querySelectorAll('.plotly-graph-div')).filter(plot => {
                const rect = plot.getBoundingClientRect();
                return rect.width <= 0 || rect.height <= 0;
            }).map(plot => plot.id)"""
        )
        if invalid:
            raise RuntimeError(f"Chart containers have zero drawable area: {', '.join(invalid)}")
    if expected_chartjs_charts > 0:
        page.wait_for_function(
            """(expected) => {
                if (window.__chartjs_error) return true;
                if (window.__chartjs_ready !== true) return false;
                return Number(window.__chartjs_rendered || 0) === expected;
            }""",
            arg=expected_chartjs_charts,
            timeout=EXPORT_PLOTLY_READY_TIMEOUT_MS,
        )
        chartjs_state = page.evaluate(
            """() => ({
                expected: Number(window.__chartjs_expected || 0),
                rendered: Number(window.__chartjs_rendered || 0),
                ready: window.__chartjs_ready === true,
                error: String(window.__chartjs_error || "")
            })"""
        )
        if chartjs_state["error"]:
            raise RuntimeError(f"Chart.js render failed: {chartjs_state['error']}")
        if not chartjs_state["ready"] or chartjs_state["rendered"] != int(expected_chartjs_charts):
            raise RuntimeError(
                "Chart.js render incomplete: "
                f"expected {expected_chartjs_charts}, rendered {chartjs_state['rendered']} (ready={chartjs_state['ready']})."
            )
    page.wait_for_timeout(EXPORT_RENDER_SETTLE_MS)


def export_filtered_view_pdf(
    *,
    filtered_df: pd.DataFrame,
    pages: list[dict[str, Any]],
    theme: dict[str, Any] | None = None,
    rendered_pages: list[dict[str, Any]] | None = None,
    generated_at: str | None = None,
) -> bytes:
    if filtered_df.empty:
        raise RuntimeError("Cannot export PDF because the filtered view is empty.")
    if not pages:
        raise RuntimeError("Cannot export PDF because no layout pages were produced.")

    render_theme = theme_for_profile(pages[0].get("reference_profile")) if theme is None else theme
    if rendered_pages is not None:
        _validate_prepared_pages(filtered_df, pages, rendered_pages, render_theme)
    pdf_pages = rendered_pages if rendered_pages is not None else _build_pdf_pages(filtered_df=filtered_df, pages=pages, theme=render_theme)
    try:
        from playwright.sync_api import Error as PlaywrightError, sync_playwright
    except ImportError as error:
        raise RuntimeError("Playwright is not installed. Run 'py -m pip install --user playwright'.") from error

    generated_at = generated_at or datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    from pypdf import PdfReader
    page_chunks = _chunk_pages(pdf_pages, chunk_size=EXPORT_RENDER_CHUNK_SIZE)
    rendered_chunks: list[bytes] = []
    render_error: Exception | None = None

    for _ in range(2):
        try:
            with sync_playwright() as playwright:
                browser = _launch_playwright_browser(playwright)
                try:
                    page = browser.new_page(viewport={"width": 1600, "height": 1000})
                    rendered_chunks = []
                    for chunk in page_chunks:
                        html = render_report_html(
                            pages=chunk,
                            generated_at=generated_at,
                            theme=render_theme,
                        )
                        _set_export_page_content(
                            page,
                            html=html,
                            expected_plotly_charts=_expected_plotly_chart_count(pages=chunk),
                            expected_chartjs_charts=_expected_chartjs_chart_count(pages=chunk),
                        )
                        chunk_pdf = page.pdf(
                                print_background=True,
                                margin={"top": "0mm", "right": "0mm", "bottom": "0mm", "left": "0mm"},
                                prefer_css_page_size=True,
                            )
                        physical_count = len(PdfReader(BytesIO(chunk_pdf)).pages)
                        if physical_count != len(chunk):
                            raise RuntimeError(
                                f"PDF pagination mismatch: {len(chunk)} logical pages produced {physical_count} physical pages."
                            )
                        rendered_chunks.append(chunk_pdf)
                finally:
                    browser.close()
            break
        except PlaywrightError as error:
            render_error = error
            rendered_chunks = []

    if not rendered_chunks:
        raise RuntimeError(f"PDF export failed while rendering chart pages: {render_error}") from render_error

    if len(rendered_chunks) == 1:
        return rendered_chunks[0]

    try:
        from pypdf import PdfReader, PdfWriter
    except ImportError as error:
        raise RuntimeError(
            "PDF export needs 'pypdf' to merge rendered page chunks. Run 'py -m pip install --user pypdf'."
        ) from error

    writer = PdfWriter()
    try:
        for chunk_bytes in rendered_chunks:
            reader = PdfReader(BytesIO(chunk_bytes))
            for reader_page in reader.pages:
                writer.add_page(reader_page)
        out = BytesIO()
        writer.write(out)
        return out.getvalue()
    except Exception as error:  # noqa: BLE001
        raise RuntimeError("PDF export failed while merging rendered page chunks.") from error
