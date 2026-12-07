from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from chart_builder import DEFAULT_THEME, build_figure_from_spec, build_grouped_bar_chart, build_trend_line_chart
from core_range_spec import TREND_PAGE_GROUPS, infer_product_from_sku
from data_layer import _concat_tidy_frames
from deck_contracts import IMPULSE_WEEKLY_W36, audit_page_ids
from layout_engine import compute_layout, filter_dataframe_for_spec


def _sample_dashboard_rows() -> pd.DataFrame:
    rows = [
        {"product": None, "fascia": "Convenience", "period": "W8 2026", "period_label": "P2 2026", "metric": "Coverage %", "value": 0.61, "source": "test", "chart_group": "summary", "tier": None, "sku": None, "region": None, "wow_delta": None, "wow_delta_label": None, "target_value": None},
        {"product": None, "fascia": "Convenience", "period": "W9 2026", "period_label": "P2 2026", "metric": "Coverage %", "value": 0.64, "source": "test", "chart_group": "summary", "tier": None, "sku": None, "region": None, "wow_delta": None, "wow_delta_label": None, "target_value": None},
        {"product": None, "fascia": "Convenience", "period": "W8 2026", "period_label": "P2 2026", "metric": "Cases Transferred", "value": 20.0, "source": "test", "chart_group": "summary", "tier": None, "sku": None, "region": None, "wow_delta": None, "wow_delta_label": None, "target_value": None},
        {"product": None, "fascia": "Convenience", "period": "W9 2026", "period_label": "P2 2026", "metric": "Cases Transferred", "value": 24.0, "source": "test", "chart_group": "summary", "tier": None, "sku": None, "region": None, "wow_delta": None, "wow_delta_label": None, "target_value": None},
        {"product": None, "fascia": "Convenience", "period": "W9 2026", "period_label": "P2 2026", "metric": "Share of Shelf %", "value": 0.2, "source": "test", "chart_group": "summary", "tier": None, "sku": None, "region": None, "wow_delta": None, "wow_delta_label": None, "target_value": None},
        {"product": None, "fascia": "Convenience", "period": "W8 2026", "period_label": "P2 2026", "metric": "Distribution %", "value": 0.90, "source": "test", "chart_group": "distribution_tier_trend", "tier": "Tier 1", "sku": None, "region": None, "wow_delta": 0.0, "wow_delta_label": "▬ 0.0%", "target_value": None},
        {"product": None, "fascia": "Convenience", "period": "W9 2026", "period_label": "P2 2026", "metric": "Distribution %", "value": 0.93, "source": "test", "chart_group": "distribution_tier_trend", "tier": "Tier 1", "sku": None, "region": None, "wow_delta": 0.03, "wow_delta_label": "▲ +3.0%", "target_value": None},
        {"product": None, "fascia": "Convenience", "period": "W8 2026", "period_label": "P2 2026", "metric": "Distribution %", "value": 0.74, "source": "test", "chart_group": "distribution_tier_trend", "tier": "Tier 2", "sku": None, "region": None, "wow_delta": 0.0, "wow_delta_label": "▬ 0.0%", "target_value": None},
        {"product": None, "fascia": "Convenience", "period": "W9 2026", "period_label": "P2 2026", "metric": "Distribution %", "value": 0.77, "source": "test", "chart_group": "distribution_tier_trend", "tier": "Tier 2", "sku": None, "region": None, "wow_delta": 0.03, "wow_delta_label": "▲ +3.0%", "target_value": None},
        {"product": None, "fascia": "Convenience", "period": "W8 2026", "period_label": "P2 2026", "metric": "Distribution %", "value": 0.68, "source": "test", "chart_group": "distribution_tier_trend", "tier": "Tier 3", "sku": None, "region": None, "wow_delta": 0.0, "wow_delta_label": "▬ 0.0%", "target_value": None},
        {"product": None, "fascia": "Convenience", "period": "W9 2026", "period_label": "P2 2026", "metric": "Distribution %", "value": 0.71, "source": "test", "chart_group": "distribution_tier_trend", "tier": "Tier 3", "sku": None, "region": None, "wow_delta": 0.03, "wow_delta_label": "▲ +3.0%", "target_value": None},
        {"product": None, "fascia": "Convenience", "period": "W9 2026", "period_label": "P2 2026", "metric": "Distribution Tier 1 %", "value": 0.86, "source": "test", "chart_group": "distribution_region_snapshot", "tier": "Tier 1", "sku": None, "region": "Dublin", "wow_delta": 0.01, "wow_delta_label": "▲ +1.0%", "target_value": None},
        {"product": None, "fascia": "Convenience", "period": "W9 2026", "period_label": "P2 2026", "metric": "Space %", "value": 0.74, "source": "test", "chart_group": "distribution_region_snapshot", "tier": None, "sku": None, "region": "Dublin", "wow_delta": 0.01, "wow_delta_label": "▲ +1.0%", "target_value": None},
        {"product": "Energy", "fascia": "Convenience", "period": "W5 2026", "period_label": "P1 2026", "metric": "Distribution %", "value": 0.70, "source": "test", "chart_group": "distribution_brand", "tier": None, "sku": None, "region": None, "wow_delta": None, "wow_delta_label": None, "target_value": None},
        {"product": "Energy", "fascia": "Convenience", "period": "W6 2026", "period_label": "P1 2026", "metric": "Distribution %", "value": 0.74, "source": "test", "chart_group": "distribution_brand", "tier": None, "sku": None, "region": None, "wow_delta": None, "wow_delta_label": None, "target_value": None},
        {"product": "Energy", "fascia": "Convenience", "period": "W7 2026", "period_label": "P1 2026", "metric": "Distribution %", "value": 0.76, "source": "test", "chart_group": "distribution_brand", "tier": None, "sku": None, "region": None, "wow_delta": None, "wow_delta_label": None, "target_value": None},
        {"product": "Energy", "fascia": "Convenience", "period": "W8 2026", "period_label": "P2 2026", "metric": "Distribution %", "value": 0.79, "source": "test", "chart_group": "distribution_brand", "tier": None, "sku": None, "region": None, "wow_delta": None, "wow_delta_label": None, "target_value": None},
        {"product": "Energy", "fascia": "Convenience", "period": "W9 2026", "period_label": "P2 2026", "metric": "Distribution %", "value": 0.82, "source": "test", "chart_group": "distribution_brand", "tier": None, "sku": None, "region": None, "wow_delta": None, "wow_delta_label": None, "target_value": None},
        {"product": "Energy", "fascia": "Convenience", "period": "W5 2026", "period_label": "P1 2026", "metric": "Distribution %", "value": 0.71, "source": "test", "chart_group": "distribution_sku", "tier": "Tier 1", "sku": "Branda Energy Orange 500ML (PMP/NON FLASHED)", "region": None, "wow_delta": None, "wow_delta_label": None, "target_value": None},
        {"product": "Energy", "fascia": "Convenience", "period": "W6 2026", "period_label": "P1 2026", "metric": "Distribution %", "value": 0.73, "source": "test", "chart_group": "distribution_sku", "tier": "Tier 1", "sku": "Branda Energy Orange 500ML (PMP/NON FLASHED)", "region": None, "wow_delta": None, "wow_delta_label": None, "target_value": None},
        {"product": "Energy", "fascia": "Convenience", "period": "W7 2026", "period_label": "P1 2026", "metric": "Distribution %", "value": 0.75, "source": "test", "chart_group": "distribution_sku", "tier": "Tier 1", "sku": "Branda Energy Orange 500ML (PMP/NON FLASHED)", "region": None, "wow_delta": None, "wow_delta_label": None, "target_value": None},
        {"product": "Energy", "fascia": "Convenience", "period": "W8 2026", "period_label": "P2 2026", "metric": "Distribution %", "value": 0.78, "source": "test", "chart_group": "distribution_sku", "tier": "Tier 1", "sku": "Branda Energy Orange 500ML (PMP/NON FLASHED)", "region": None, "wow_delta": None, "wow_delta_label": None, "target_value": None},
        {"product": "Energy", "fascia": "Convenience", "period": "W9 2026", "period_label": "P2 2026", "metric": "Distribution %", "value": 0.81, "source": "test", "chart_group": "distribution_sku", "tier": "Tier 1", "sku": "Branda Energy Orange 500ML (PMP/NON FLASHED)", "region": None, "wow_delta": None, "wow_delta_label": None, "target_value": None},
        {"product": None, "fascia": "Convenience", "period": "W9 2026", "period_label": "P2 2026", "metric": "Secondary Coolers", "value": 8.0, "source": "test", "chart_group": "secondary_coolers_type", "tier": "Bridge", "sku": None, "region": None, "wow_delta": None, "wow_delta_label": None, "target_value": None},
        {"product": None, "fascia": "Convenience", "period": "W9 2026", "period_label": "P2 2026", "metric": "Activations Count", "value": 74.0, "source": "test", "chart_group": "activations_type", "tier": "FSDU", "sku": None, "region": None, "wow_delta": None, "wow_delta_label": None, "target_value": 59.0},
        {"product": None, "fascia": "Convenience", "period": "W9 2026", "period_label": "P2 2026", "metric": "Activations Count", "value": 73.0, "source": "test", "chart_group": "activations_type", "tier": "LAMA", "sku": None, "region": None, "wow_delta": None, "wow_delta_label": None, "target_value": 54.0},
    ]
    return pd.DataFrame(rows)


def _find_spec(pages: list[dict], spec_id: str) -> dict:
    for page in pages:
        for slot in page["charts"]:
            if slot["spec"].get("id") == spec_id:
                return slot["spec"]
    raise AssertionError(f"Spec '{spec_id}' not found.")


def _trace_text_values(fig) -> list[str]:
    values: list[str] = []
    for trace in fig.data:
        trace_text = trace.text
        if trace_text is None:
            continue
        for text in list(trace_text):
            values.append("" if text is None else str(text))
    return values


def test_chart_type_parity_sections_match_expected_types() -> None:
    pages = compute_layout(_sample_dashboard_rows())
    assert _find_spec(pages, "distribution-region-snapshot")["chart_type"] == "kpi_number"
    assert _find_spec(pages, "distribution-tier-trend-tier-1")["chart_type"] == "line"
    assert _find_spec(pages, "distribution-tier-trend-tier-2")["chart_type"] == "line"
    assert _find_spec(pages, "distribution-tier-trend-tier-3")["chart_type"] == "line"
    assert _find_spec(pages, "core-range-grid")["chart_type"] == "core_range_grid"
    assert _find_spec(pages, "activations-counts")["chart_type"] == "kpi_number"


def test_cover_heading_uses_selected_channel_and_weekly_mode() -> None:
    pages = compute_layout(
        _sample_dashboard_rows(),
        selected_channel="Convenience",
        active_filters={"week": (), "period": ()},
    )
    cover_spec = _find_spec(pages, "cover")
    assert cover_spec["heading"] == "Impulse Weekly Scorecard"
    assert cover_spec["subheading"] == "WC 23/02/2026"


def test_cover_heading_switches_to_period_mode_when_only_period_selected() -> None:
    pages = compute_layout(
        _sample_dashboard_rows(),
        selected_channel="Grocery",
        active_filters={"week": (), "period": ("P2 2026",)},
    )
    cover_spec = _find_spec(pages, "cover")
    assert cover_spec["heading"] == "Grocery Period Scorecard"
    assert cover_spec["subheading"] == "WC 16/02/2026 - WC 23/02/2026"


def test_cover_period_mode_uses_selected_period_date_range() -> None:
    pages = compute_layout(
        _sample_dashboard_rows(),
        selected_channel="Convenience",
        active_filters={"week": (), "period": ("P1 2026", "P2 2026")},
    )
    cover_spec = _find_spec(pages, "cover")
    assert cover_spec["heading"] == "Impulse Period Scorecard"
    assert cover_spec["subheading"] == "WC 26/01/2026 - WC 23/02/2026"


def test_cover_heading_prefers_weekly_when_week_and_period_selected() -> None:
    pages = compute_layout(
        _sample_dashboard_rows(),
        selected_channel="Grocery",
        active_filters={"week": ("W9 2026",), "period": ("P2 2026",)},
    )
    cover_spec = _find_spec(pages, "cover")
    assert cover_spec["heading"] == "Grocery Weekly Scorecard"
    assert cover_spec["subheading"] == "WC 23/02/2026"


def test_default_line_label_strategy_is_none() -> None:
    trend_df = pd.DataFrame(
        [
            {"period": "W5 2026", "value": 0.71},
            {"period": "W6 2026", "value": 0.73},
            {"period": "W7 2026", "value": 0.75},
        ]
    )
    fig = build_trend_line_chart(trend_df, title="Trend", x_col="period", y_col="value")
    assert fig.data
    text_values = _trace_text_values(fig)
    assert text_values
    assert all((text is None) or (str(text).strip() == "") for text in text_values)


def test_no_line_spec_uses_label_strategy_all_unless_whitelisted() -> None:
    pages = compute_layout(_sample_dashboard_rows())
    allowed_all_prefixes = ("sku-trend::", "distribution-tier-trend-tier-")
    offenders: list[str] = []
    for page in pages:
        for slot in page["charts"]:
            spec = slot["spec"]
            if spec.get("chart_type") != "line":
                continue
            if str(spec.get("label_strategy", "none")).strip().lower() == "all":
                spec_id = str(spec.get("id", ""))
                if not any(spec_id.startswith(prefix) for prefix in allowed_all_prefixes):
                    offenders.append(spec_id)
    assert offenders == []


def test_weekly_summary_render_and_theme() -> None:
    df = _sample_dashboard_rows()
    pages = compute_layout(df)
    spec = _find_spec(pages, "weekly-summary-periodic")
    scoped = filter_dataframe_for_spec(df, spec)
    fig = build_figure_from_spec(scoped, spec)
    assert fig.layout.paper_bgcolor == DEFAULT_THEME["background"]
    assert fig.layout.annotations
    assert "Periodic Summary" in str(fig.layout.annotations[0].text)


def test_weekly_summary_subtitle_references_only_four_metrics() -> None:
    pages = compute_layout(_sample_dashboard_rows())
    weekly_page = next(page for page in pages if page["page_id"] == "weekly-summary")
    subtitle = str(weekly_page.get("subtitle", ""))
    assert "Coverage" in subtitle
    assert "Space" in subtitle
    assert "Tier distribution" in subtitle
    assert "Cases Transferred" in subtitle
    assert "call completion" not in subtitle.lower()
    assert "activations" not in subtitle.lower()


def test_sku_trend_chart_labels_render_all_points_when_opted_in() -> None:
    df = _sample_dashboard_rows()
    pages = compute_layout(df)
    trend_spec = next(
        slot["spec"]
        for page in pages
        for slot in page["charts"]
        if str(slot["spec"].get("id", "")).startswith("sku-trend::Energy::")
    )
    scoped = filter_dataframe_for_spec(df, trend_spec)
    fig = build_figure_from_spec(scoped, trend_spec)
    assert fig.layout.paper_bgcolor == DEFAULT_THEME["background"]
    text_values = _trace_text_values(fig)
    assert text_values
    assert all(value.strip() for value in text_values)


def test_tier_distribution_line_spec_adds_wow_callout_annotation() -> None:
    df = _sample_dashboard_rows()
    pages = compute_layout(df)
    tier_spec = _find_spec(pages, "distribution-tier-trend-tier-1")
    scoped = filter_dataframe_for_spec(df, tier_spec)
    fig = build_figure_from_spec(scoped, tier_spec)
    annotations = list(fig.layout.annotations or [])
    assert any("wk-on-wk" in str(annotation.text) for annotation in annotations)


def test_category_pages_use_core_range_sku_list_instead_of_full_catalogue() -> None:
    df = _sample_dashboard_rows()
    extra_rows = pd.DataFrame(
        [
            {
                "product": "Energy",
                "fascia": "Convenience",
                "period": "W9 2026",
                "period_label": "P2 2026",
                "metric": "Distribution %",
                "value": 0.67,
                "source": "test",
                "chart_group": "distribution_sku",
                "tier": "Tier 1",
                "sku": "Energy Not In Core 123ML",
                "region": None,
                "wow_delta": None,
                "wow_delta_label": None,
                "target_value": None,
            }
        ]
    )
    pages = compute_layout(_concat_tidy_frames([df, extra_rows]))
    energy_specs = [
        slot["spec"]
        for page in pages
        for slot in page["charts"]
        if str(slot["spec"].get("id", "")).startswith("sku-trend::Energy::")
    ]
    assert energy_specs
    sku_names = [str(spec.get("sku_name", "")) for spec in energy_specs]
    assert "Energy Not In Core 123ML" not in sku_names


def test_energy_pages_flag_only_five_skus_for_chartjs_pilot() -> None:
    pages = compute_layout(_sample_dashboard_rows())
    energy_specs = [
        slot["spec"]
        for page in pages
        for slot in page["charts"]
        if str(slot["spec"].get("id", "")).startswith("sku-trend::Energy::")
    ]
    assert len(energy_specs) == 5
    assert all(str(spec.get("render_mode", "")).strip() == "chartjs_energy_pilot" for spec in energy_specs)

    non_energy_specs = [
        slot["spec"]
        for page in pages
        for slot in page["charts"]
        if str(slot["spec"].get("id", "")).startswith("sku-trend::") and "Energy::" not in str(slot["spec"].get("id", ""))
    ]
    assert all(str(spec.get("render_mode", "")).strip() == "plotly" for spec in non_energy_specs)


def test_layout_groups_alert_brandc_and_includes_brandd_and_closing_page() -> None:
    df = _sample_dashboard_rows()
    extra_rows = pd.DataFrame(
        [
            {"product": "Alert", "fascia": "Convenience", "period": "W8 2026", "period_label": "P2 2026", "metric": "Distribution %", "value": 0.62, "source": "test", "chart_group": "distribution_brand", "tier": None, "sku": None, "region": None, "wow_delta": None, "wow_delta_label": None, "target_value": None},
            {"product": "Brandc", "fascia": "Convenience", "period": "W8 2026", "period_label": "P2 2026", "metric": "Distribution %", "value": 0.58, "source": "test", "chart_group": "distribution_brand", "tier": None, "sku": None, "region": None, "wow_delta": None, "wow_delta_label": None, "target_value": None},
            {"product": "BRANDD", "fascia": "Convenience", "period": "W8 2026", "period_label": "P2 2026", "metric": "Distribution %", "value": 0.24, "source": "test", "chart_group": "distribution_brand", "tier": None, "sku": None, "region": None, "wow_delta": None, "wow_delta_label": None, "target_value": None},
            {"product": "Alert", "fascia": "Convenience", "period": "W8 2026", "period_label": "P2 2026", "metric": "Distribution %", "value": 0.52, "source": "test", "chart_group": "distribution_sku", "tier": "Tier 2", "sku": "BRANDA ALERT ORIGINAL CAN 500ML", "region": None, "wow_delta": None, "wow_delta_label": None, "target_value": None},
            {"product": "Alert", "fascia": "Convenience", "period": "W9 2026", "period_label": "P2 2026", "metric": "Distribution %", "value": 0.54, "source": "test", "chart_group": "distribution_sku", "tier": "Tier 2", "sku": "BRANDA ALERT ORIGINAL CAN 500ML", "region": None, "wow_delta": None, "wow_delta_label": None, "target_value": None},
            {"product": "Alert", "fascia": "Convenience", "period": "W8 2026", "period_label": "P2 2026", "metric": "Distribution %", "value": 0.49, "source": "test", "chart_group": "distribution_sku", "tier": "Tier 2", "sku": "BRANDA ALERT BLUE RUSH CAN 500ML", "region": None, "wow_delta": None, "wow_delta_label": None, "target_value": None},
            {"product": "Alert", "fascia": "Convenience", "period": "W9 2026", "period_label": "P2 2026", "metric": "Distribution %", "value": 0.50, "source": "test", "chart_group": "distribution_sku", "tier": "Tier 2", "sku": "BRANDA ALERT BLUE RUSH CAN 500ML", "region": None, "wow_delta": None, "wow_delta_label": None, "target_value": None},
            {"product": "Brandc", "fascia": "Convenience", "period": "W8 2026", "period_label": "P2 2026", "metric": "Distribution %", "value": 0.45, "source": "test", "chart_group": "distribution_sku", "tier": "Tier 3", "sku": "BRANDC 420ML", "region": None, "wow_delta": None, "wow_delta_label": None, "target_value": None},
            {"product": "Brandc", "fascia": "Convenience", "period": "W9 2026", "period_label": "P2 2026", "metric": "Distribution %", "value": 0.47, "source": "test", "chart_group": "distribution_sku", "tier": "Tier 3", "sku": "BRANDC 420ML", "region": None, "wow_delta": None, "wow_delta_label": None, "target_value": None},
            {"product": "BRANDD", "fascia": "Convenience", "period": "W8 2026", "period_label": "P2 2026", "metric": "Distribution %", "value": 0.20, "source": "test", "chart_group": "distribution_sku", "tier": "Tier 1", "sku": "BRANDD PEACH 330ML", "region": None, "wow_delta": None, "wow_delta_label": None, "target_value": None},
            {"product": "BRANDD", "fascia": "Convenience", "period": "W9 2026", "period_label": "P2 2026", "metric": "Distribution %", "value": 0.22, "source": "test", "chart_group": "distribution_sku", "tier": "Tier 1", "sku": "BRANDD PEACH 330ML", "region": None, "wow_delta": None, "wow_delta_label": None, "target_value": None},
            {"product": "BRANDD", "fascia": "Convenience", "period": "W8 2026", "period_label": "P2 2026", "metric": "Distribution %", "value": 0.26, "source": "test", "chart_group": "distribution_sku", "tier": "Tier 1", "sku": "BRANDD LEMON 330ML", "region": None, "wow_delta": None, "wow_delta_label": None, "target_value": None},
            {"product": "BRANDD", "fascia": "Convenience", "period": "W9 2026", "period_label": "P2 2026", "metric": "Distribution %", "value": 0.25, "source": "test", "chart_group": "distribution_sku", "tier": "Tier 1", "sku": "BRANDD LEMON 330ML", "region": None, "wow_delta": None, "wow_delta_label": None, "target_value": None},
            {"product": "BRANDD", "fascia": "Convenience", "period": "W8 2026", "period_label": "P2 2026", "metric": "Distribution %", "value": 0.23, "source": "test", "chart_group": "distribution_sku", "tier": "Tier 1", "sku": "BRANDD GRAPEFRUIT 330ML", "region": None, "wow_delta": None, "wow_delta_label": None, "target_value": None},
            {"product": "BRANDD", "fascia": "Convenience", "period": "W9 2026", "period_label": "P2 2026", "metric": "Distribution %", "value": 0.21, "source": "test", "chart_group": "distribution_sku", "tier": "Tier 1", "sku": "BRANDD GRAPEFRUIT 330ML", "region": None, "wow_delta": None, "wow_delta_label": None, "target_value": None},
        ]
    )
    pages = compute_layout(_concat_tidy_frames([df, extra_rows]))
    page_ids = [str(page["page_id"]) for page in pages]

    assert "category-alert-brandc-1" in page_ids
    assert "category-brandd-1" in page_ids
    assert "category-alert-1" not in page_ids
    assert "category-brandc-1" not in page_ids
    assert pages[-1]["page_id"] == "closing-page"
    assert pages[-1]["charts"][0]["spec"]["chart_type"] == "closing"


def test_grocery_layout_keeps_retailer_pages_before_final_closing_page() -> None:
    base = _sample_dashboard_rows()
    retailer_a = base.copy()
    retailer_a["fascia"] = "RETAILER_A"
    retailer_e = base.copy()
    retailer_e["fascia"] = "RETAILER_E"

    pages = compute_layout(
        pd.concat([retailer_a, retailer_e], ignore_index=True),
        selected_channel="Grocery",
        active_filters={"week": ("W9 2026",), "period": ()},
    )
    page_ids = [str(page["page_id"]) for page in pages]

    assert "retailer_a-weekly-summary" in page_ids
    assert "retailer_e-weekly-summary" in page_ids
    assert page_ids[-1] == "closing-page"
    assert page_ids.index("retailer_a-weekly-summary") < page_ids.index("retailer_e-weekly-summary")


def test_grocery_layout_is_retailer_led_without_generic_impulse_sections() -> None:
    base = _sample_dashboard_rows()
    retailer_a = base.copy()
    retailer_a["fascia"] = "RETAILER_A"
    retailer_e = base.copy()
    retailer_e["fascia"] = "RETAILER_E"

    pages = compute_layout(
        pd.concat([retailer_a, retailer_e], ignore_index=True),
        selected_channel="Grocery",
        active_filters={"week": ("W9 2026",), "period": ()},
    )
    page_ids = [str(page["page_id"]) for page in pages]

    assert page_ids[:4] == [
        "cover-page",
        "retailer_a-weekly-summary",
        "retailer_a-tier-trend",
        "retailer_a-energy-1",
    ]
    assert "weekly-summary" not in page_ids
    assert "by-region-summary" not in page_ids
    assert "roi-core-range-2026" not in page_ids
    assert page_ids[-4:] == [
        "retailer_e-zero-2",
        "retailer_e-brandb-1",
        "retailer_e-brand_x-1",
        "closing-page",
    ]
    assert page_ids == [
        "cover-page",
        "retailer_a-weekly-summary",
        "retailer_a-tier-trend",
        "retailer_a-energy-1",
        "retailer_a-energy-2",
        "retailer_a-sport-1",
        "retailer_a-sport-2",
        "retailer_a-zero-1",
        "retailer_a-zero-2",
        "retailer_a-brand_x-1",
        "retailer_a-alert-1",
        "retailer_a-brandb-1",
        "retailer_e-weekly-summary",
        "retailer_e-tier-trend",
        "retailer_e-energy-1",
        "retailer_e-sport-1",
        "retailer_e-sport-2",
        "retailer_e-zero-1",
        "retailer_e-zero-2",
        "retailer_e-brandb-1",
        "retailer_e-brand_x-1",
        "closing-page",
    ]


def test_full_impulse_layout_matches_31_page_weekly_contract() -> None:
    catalogue_rows: list[dict[str, object]] = []
    products: set[str] = set()
    for _, skus in TREND_PAGE_GROUPS:
        for sku_name in skus:
            product_name = infer_product_from_sku(sku_name)
            products.add(product_name)
            catalogue_rows.append(
                {
                    "product": product_name,
                    "fascia": "Convenience",
                    "period": "W9 2026",
                    "period_label": "P2 2026",
                    "metric": "Distribution %",
                    "value": 0.75,
                    "source": "test",
                    "chart_group": "distribution_sku",
                    "tier": "Tier 1",
                    "sku": sku_name,
                    "region": None,
                    "supplier": None,
                    "wow_delta": None,
                    "wow_delta_label": None,
                    "target_value": None,
                }
            )
    for product_name in products:
        catalogue_rows.append(
            {
                "product": product_name,
                "fascia": "Convenience",
                "period": "W9 2026",
                "period_label": "P2 2026",
                "metric": "Distribution %",
                "value": 0.75,
                "source": "test",
                "chart_group": "distribution_brand",
                "tier": None,
                "sku": None,
                "region": None,
                "supplier": None,
                "wow_delta": None,
                "wow_delta_label": None,
                "target_value": None,
            }
        )

    pages = compute_layout(
        _concat_tidy_frames([_sample_dashboard_rows(), pd.DataFrame(catalogue_rows)]),
        selected_channel="Convenience",
        active_filters={"week": ("W9 2026",), "period": ()},
    )
    audit = audit_page_ids([str(page["page_id"]) for page in pages], IMPULSE_WEEKLY_W36)

    assert audit.matches is True
    assert len(pages) == 31
    assert pages[-1]["page_id"] == "closing-page"


def test_impulse_late_pages_use_dynamic_cases_and_approved_reference_snapshots() -> None:
    pages = compute_layout(_sample_dashboard_rows())
    specs_by_page = {
        str(page["page_id"]): [slot["spec"] for slot in page["charts"]]
        for page in pages
    }

    assert specs_by_page["cases-top-20-wholesalerb"][0]["filters"]["chart_groups"] == [
        "cases_top_suppliers"
    ]
    assert specs_by_page["cases-top-20-wholesalerb"][0]["abbreviate_x_labels"] is False
    assert specs_by_page["cases-top-20-wholesalerb"][0]["x_tick_angle"] == -45
    assert specs_by_page["cases-rest-of-trade"][0]["filters"]["chart_groups"] == [
        "cases_rest_of_trade_trend"
    ]
    assert {
        page_id: specs_by_page[page_id][0]["asset_key"]
        for page_id in (
            "activations-brand_x",
            "npd-mandarin",
            "npd-brand_x",
            "npd-brandb-summer-fruits",
            "npd-cool-mint",
        )
    } == {
        "activations-brand_x": "impulse-activation-brand_x",
        "npd-mandarin": "impulse-npd-mandarin",
        "npd-brand_x": "impulse-npd-brand_x",
        "npd-brandb-summer-fruits": "impulse-npd-brandb-summer-fruits",
        "npd-cool-mint": "impulse-npd-cool-mint",
    }


def test_cases_supplier_chart_keeps_full_rotated_labels() -> None:
    supplier_name = "RetailerD NDC BRAMBLEWOOD NORTH RD A&B"
    frame = pd.DataFrame(
        [
            {
                "metric": "Cases Transferred",
                "chart_group": "cases_top_suppliers",
                "supplier": supplier_name,
                "value": 3168,
            },
            {
                "metric": "Cases Transferred",
                "chart_group": "cases_top_suppliers",
                "supplier": "WHS HARBOUR RD CORK",
                "value": 2524,
            },
        ]
    )
    spec = {
        "title": "Cases Ordered by Supplier",
        "chart_type": "bar",
        "metric": "Cases Transferred",
        "aggregation": "none",
        "x_col": "supplier",
        "series_col": None,
        "text_col": "value",
        "abbreviate_x_labels": False,
        "x_tick_angle": -45,
    }

    figure = build_figure_from_spec(frame, spec)

    assert supplier_name in [str(value) for value in figure.layout.xaxis.ticktext]
    assert figure.layout.xaxis.tickangle == -45


def test_first_last_min_max_collapses_to_two_labels_when_extrema_are_edges() -> None:
    trend_df = pd.DataFrame(
        [
            {"period": "W1 2026", "value": 0.50},
            {"period": "W2 2026", "value": 0.60},
            {"period": "W3 2026", "value": 0.70},
            {"period": "W4 2026", "value": 0.80},
        ]
    )
    fig = build_trend_line_chart(
        trend_df,
        title="Tier Trend",
        x_col="period",
        y_col="value",
        series_col=None,
        label_strategy="first_last_min_max",
        tick_format=".1%",
    )
    trace = fig.data[0]
    periods = [str(value) for value in list(trace.x)]
    labels = ["" if value is None else str(value).strip() for value in list(trace.text)]
    labeled_periods = [period for period, label in zip(periods, labels) if label]
    assert labeled_periods == ["W1 2026", "W4 2026"]


def test_single_series_line_uses_theme_gradient_fill() -> None:
    trend_df = pd.DataFrame(
        [
            {"period": "W1 2026", "value": 0.70},
            {"period": "W2 2026", "value": 0.72},
            {"period": "W3 2026", "value": 0.74},
        ]
    )
    fig = build_trend_line_chart(trend_df, title="Gradient Check", x_col="period", y_col="value", series_col=None)
    trace = fig.data[0]
    assert trace.fill == "tozeroy"
    fillgradient = trace.fillgradient.to_plotly_json()
    assert fillgradient["type"] == "vertical"
    assert fillgradient["colorscale"][0][1] == DEFAULT_THEME["line_fill_gradient_end"]
    assert fillgradient["colorscale"][1][1] == DEFAULT_THEME["line_fill_gradient_start"]


def test_grouped_bar_compacts_long_category_labels_without_truncating_hover_key() -> None:
    df = pd.DataFrame(
        [
            {"tier": "New Easy Reach Secondary Cooler", "value": 10},
            {"tier": "Mandarin - Slimline Placement", "value": 8},
            {"tier": "Bridge", "value": 6},
            {"tier": "Secondary Cooler Tall Unit", "value": 4},
            {"tier": "Impulse Front Fridge Zone", "value": 3},
        ]
    )
    fig = build_grouped_bar_chart(df, title="Secondary Coolers", x_col="tier", y_col="value", series_col=None)
    assert fig.layout.xaxis.tickangle == -30
    ticktext = list(fig.layout.xaxis.ticktext or [])
    assert any("…" in str(label) for label in ticktext)
    assert "New Easy Reach Secondary Cooler" in [str(value) for value in list(fig.data[0].x)]
