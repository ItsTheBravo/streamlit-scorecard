from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from data_layer import (
    DashboardFilters,
    _coverage_period_codes_for_comparison,
    _previous_week_label,
    _require_single_channel,
    _sort_secondary_coolers_rows,
    _summary_period_codes_for_comparison,
    _summary_week_values_for_comparison,
    validate_dashboard_filters,
)
from layout_engine import filter_dataframe_for_spec
from streamlit_app import _normalize_multi_selection


def test_multiselect_empty_and_all_selected_collapse_to_no_filter() -> None:
    available = ["A", "B", "C"]
    assert _normalize_multi_selection([], available) == ()
    assert _normalize_multi_selection(["A", "B", "C"], available) == ()
    assert _normalize_multi_selection(["A", "C"], available) == ("A", "C")


def test_secondary_coolers_rows_sorted_by_descending_tier_total() -> None:
    frame = pd.DataFrame(
        [
            {"period": "W2 2026", "tier": "Medium", "value": 8},
            {"period": "W2 2026", "tier": "Large", "value": 12},
            {"period": "W2 2026", "tier": "Small", "value": 5},
            {"period": "W1 2026", "tier": "Large", "value": 10},
            {"period": "W1 2026", "tier": "Small", "value": 1},
            {"period": "W1 2026", "tier": "Medium", "value": 2},
        ]
    )

    sorted_frame = _sort_secondary_coolers_rows(frame)
    tier_order: list[str] = []
    for tier_name in sorted_frame["tier"].tolist():
        if tier_name not in tier_order:
            tier_order.append(str(tier_name))

    assert tier_order == ["Large", "Medium", "Small"]
    large_periods = sorted_frame.loc[sorted_frame["tier"] == "Large", "period"].astype(str).tolist()
    assert large_periods == ["W1 2026", "W2 2026"]


def test_multiselect_spec_filters_keep_multiple_selected_values() -> None:
    frame = pd.DataFrame(
        [
            {"fascia": "RetailerD", "metric": "Distribution %", "chart_group": "distribution_brand", "value": 0.91},
            {"fascia": "RETAILERC", "metric": "Distribution %", "chart_group": "distribution_brand", "value": 0.88},
            {"fascia": "RETAILERB", "metric": "Distribution %", "chart_group": "distribution_brand", "value": 0.86},
            {"fascia": "RetailerD", "metric": "Coverage %", "chart_group": "summary", "value": 0.82},
        ]
    )
    spec = {
        "filters": {
            "fascia": ["RetailerD", "RETAILERC"],
            "metrics": ["Distribution %"],
            "chart_groups": ["distribution_brand"],
        }
    }
    scoped = filter_dataframe_for_spec(frame, spec)
    assert len(scoped.index) == 2
    assert set(scoped["fascia"].astype(str).tolist()) == {"RetailerD", "RETAILERC"}
    assert set(scoped["metric"].astype(str).tolist()) == {"Distribution %"}


def test_summary_week_comparison_adds_previous_week_for_single_selection() -> None:
    filters = DashboardFilters(week=("W36 2026",))
    assert _summary_week_values_for_comparison(filters) == ["W35 2026", "W36 2026"]


def test_summary_week_comparison_rolls_over_iso_year() -> None:
    filters = DashboardFilters(week=("W1 2026",))
    assert _previous_week_label("W1 2026") == "W52 2025"
    assert _summary_week_values_for_comparison(filters) == ["W52 2025", "W1 2026"]


def test_summary_week_comparison_keeps_multi_week_selection_as_is() -> None:
    filters = DashboardFilters(week=("W35 2026", "W36 2026"))
    assert _summary_week_values_for_comparison(filters) == ["W35 2026", "W36 2026"]


def test_summary_period_comparison_adds_previous_period_for_single_selection() -> None:
    filters = DashboardFilters(period=("P9 2026",))
    assert _summary_period_codes_for_comparison(filters) == ["P9", "P8"]


def test_summary_period_comparison_does_not_add_previous_for_p1() -> None:
    filters = DashboardFilters(period=("P1 2026",))
    assert _summary_period_codes_for_comparison(filters) == ["P1"]


def test_coverage_period_comparison_adds_previous_period_for_single_selection() -> None:
    filters = DashboardFilters(period=("P9 2026",))
    assert _coverage_period_codes_for_comparison(filters) == ["2026-P09", "2026-P08"]


def test_empty_channel_selection_is_rejected_instead_of_defaulting_to_convenience() -> None:
    try:
        _require_single_channel(())
    except RuntimeError as error:
        assert "exactly one channel" in str(error).lower()
    else:
        raise AssertionError("Expected an empty channel selection to be rejected.")


def test_week_and_period_cannot_be_selected_together() -> None:
    filters = DashboardFilters(week=("W36 2026",), period=("P9 2026",))

    try:
        validate_dashboard_filters(filters)
    except RuntimeError as error:
        assert str(error) == "Select either Week or Period, not both."
    else:
        raise AssertionError("Expected simultaneous Week and Period selections to be rejected.")
