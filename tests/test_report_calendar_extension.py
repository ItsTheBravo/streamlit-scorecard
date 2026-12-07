"""The report calendar after the legacy distribution models stopped refreshing (their dim_Calendar ends at W40 2026): later
weeks continue the calendar's own 4-week periods, so W41-W44 can be selected and P11 is W42-W45, as in the P11 2026
journey plan. Before this, the Week filter offered nothing after W40 and the scorecard could not open on W43."""
from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import data_layer as d


def legacy_2026_calendar(last_week: int = 40) -> list[tuple[str, str]]:
    """As the legacy model returns it: W1 in P0, then 4-week periods (P10 = W38-W41), up to its last week."""
    return [("W1 2026", "P0")] + [(f"W{week} 2026", f"P{(week + 2) // 4}") for week in range(2, last_week + 1)]


def test_weeks_after_the_legacy_calendar_continue_its_periods():
    pairs = d._extend_report_calendar(legacy_2026_calendar(), "W44 2026")
    assert pairs[:40] == legacy_2026_calendar()
    assert pairs[40:] == [("W41 2026", "P10"), ("W42 2026", "P11"), ("W43 2026", "P11"), ("W44 2026", "P11")]


def test_p11_is_the_journey_plan_period():
    pairs = d._extend_report_calendar(legacy_2026_calendar(), "W46 2026")
    p11 = [week for week, period in pairs if d._period_label_from_parts(period, week) == "P11 2026"]
    assert p11 == ["W42 2026", "W43 2026", "W44 2026", "W45 2026"]
    assert ("W46 2026", "P12") in pairs
    assert d._period_end_week_map(pairs)["P11 2026"] == "W45 2026"


def test_nothing_is_invented():
    calendar = legacy_2026_calendar()
    assert d._extend_report_calendar(calendar, "W38 2026") == calendar
    uneven = calendar[:-3] + [("W38 2026", "P10"), ("W39 2026", "P10")] + [("W40 2026", "P9")]
    assert d._extend_report_calendar(uneven, "W44 2026") == uneven
    next_year = d._extend_report_calendar(calendar, "W2 2027")
    assert next_year[-1] == ("W53 2026", "P13") and not any(week.endswith("2027") for week, _ in next_year)


def test_the_calendar_reaches_the_current_week(monkeypatch):
    weeks, periods = zip(*legacy_2026_calendar())
    monkeypatch.setattr(d, "_execute_metadata_query",
                        lambda **kwargs: pd.DataFrame({"Week & Year": list(weeks), "Period Name": list(periods)}))
    monkeypatch.setattr(d, "_current_week_label", lambda: "W44 2026")
    config = d.PowerBIConfig(workspace_id="offline", core_dataset_id="distribution")
    pairs = d._distribution_calendar_pairs(access_token="offline", config=config, dataset_id="distribution")
    assert ("W43 2026", "P11") in pairs and pairs[-1] == ("W44 2026", "P11")
