from __future__ import annotations

import pandas as pd
import pytest

from scorecard_content import metric_snapshot, series_delta, summary_snapshots
from scorecard_time import latest_pair, previous_label, rows_for_label, trailing_weeks
from scorecard_theme import DEFAULT_THEME, theme_for_profile


@pytest.mark.parametrize(
    ("current", "previous"),
    [("W1 2021", "W53 2020"), ("W1 2026", "W52 2025"), ("P1 2026", "P13 2025"), ("P10 2026", "P9 2026")],
)
def test_exact_calendar_predecessor(current: str, previous: str) -> None:
    assert previous_label(current) == previous


def test_missing_week_is_not_replaced_by_previous_observation() -> None:
    frame = pd.DataFrame([
        {"period": "W35 2026", "metric": "Distribution %", "value": .8},
        {"period": "W37 2026", "metric": "Distribution %", "value": .9},
    ])
    assert latest_pair(frame["period"]) == ("W37 2026", "W36 2026")
    assert metric_snapshot(frame, metric="Distribution %").previous is None
    assert series_delta(frame) is None


def test_missing_selected_week_does_not_show_old_week_as_current() -> None:
    frame = pd.DataFrame([{"period": "W36 2026", "metric": "Share of Shelf %", "value": .227}])
    frame.attrs["report_anchor"] = "W37 2026"
    snapshot = metric_snapshot(frame, metric="Share of Shelf %")
    assert snapshot.current is None
    assert snapshot.previous == .227


def test_period_comparison_rows_are_scoped_to_the_requested_anchor() -> None:
    frame = pd.DataFrame([
        {"metric": "Share of Shelf %", "period": "W32 2026", "value": .8, "comparison_for": "P8 2026"},
        {"metric": "Share of Shelf %", "period": "W32 2026", "value": .2, "comparison_for": "P9 2026"},
        {"metric": "Share of Shelf %", "period": "W36 2026", "value": .3, "comparison_for": "P9 2026"},
    ])
    frame.attrs.update(report_anchor="P9 2026", period_end_weeks={"P9 2026": "W36 2026", "P8 2026": "W32 2026"})
    snapshot = metric_snapshot(frame, metric="Share of Shelf %")
    assert snapshot.current == .3
    assert snapshot.previous == .2


def test_period_snapshot_requires_exact_endpoint_when_weekly_rows_are_present() -> None:
    frame = pd.DataFrame([
        {"period": "W29 2026", "period_label": "P8 2026", "value": .9},
        {"period": "W31 2026", "period_label": "P8 2026", "value": .1},
    ])
    with pytest.raises(ValueError, match="Period-end calendar mapping"):
        rows_for_label(frame, "P8 2026")
    frame.attrs["period_end_weeks"] = {"P8 2026": "W32 2026"}
    assert rows_for_label(frame, "P8 2026").empty


def test_summary_space_never_uses_regional_availability() -> None:
    frame = pd.DataFrame([
        {"metric": "Share of Shelf %", "chart_group": "summary", "period": "W36 2026", "value": .227, "fascia": "Convenience", "tier": None},
        {"metric": "Share of Shelf %", "chart_group": "summary", "period": "W37 2026", "value": .234, "fascia": "Convenience", "tier": None},
        {"metric": "Space %", "chart_group": "distribution_region_snapshot", "period": "W37 2026", "value": .651, "fascia": "Convenience", "tier": None},
    ])
    result = summary_snapshots(frame)["Space"]
    assert result.current == .234
    assert result.previous == .227
    assert result.delta == pytest.approx(.007)
    from chart_builder import _build_periodic_summary_body
    from export_pdf import _build_periodic_summary_payload
    text = _build_periodic_summary_body(frame)
    cards = _build_periodic_summary_payload(frame)["summary_cards"]
    assert "Space: 23.4%" in text
    assert cards[1]["value"] == "23.4%"
    assert "22.7%" in cards[1]["delta_text"] and "22.7%" in text
    assert all(unwanted not in text for unwanted in ("65.1%", "Relays", "Call Completion", "POS Activations"))
    assert [card["title"] for card in cards] == ["Coverage", "Space", "Distribution", "Cases Transferred"]


def test_distribution_table_reports_percentage_point_change() -> None:
    from chart_builder import _distribution_summary_table
    frame = pd.DataFrame([
        {"period": "W36 2026", "metric": "Distribution %", "product": "BrandX", "value": .748},
        {"period": "W37 2026", "metric": "Distribution %", "product": "BrandX", "value": .787},
    ])
    assert _distribution_summary_table(frame).iloc[0]["WoW %"] == pytest.approx(.039)


def test_channel_scope_does_not_fall_back_to_the_wrong_channel() -> None:
    frame = pd.DataFrame([
        {"metric": "Share of Shelf %", "chart_group": "summary", "period": "W37 2026", "value": .8, "fascia": "RETAILER_E", "tier": None},
    ])
    assert summary_snapshots(frame, channel_key="convenience")["Space"].current is None


def test_trend_windows_are_explicit_and_year_safe() -> None:
    assert trailing_weeks("W37 2026", 20)[0] == "W18 2026"
    assert trailing_weeks("W37 2026", 23)[0] == "W15 2026"
    assert trailing_weeks("W37 2026", 20, earliest="W23 2026")[0] == "W23 2026"
    assert trailing_weeks("W1 2021", 2) == ("W53 2020", "W1 2021")


def test_profile_theme_does_not_mutate_legacy_or_other_reports() -> None:
    legacy = theme_for_profile("impulse-w36")
    modern = theme_for_profile("impulse-w37")
    assert legacy["background"] == DEFAULT_THEME["background"]
    assert modern["background"] == DEFAULT_THEME["report_profiles"]["impulse-w37"]["background"]
    modern["region_colors"]["West"] = "test"
    assert theme_for_profile("impulse-w37")["region_colors"]["West"] != "test"
