"""Agreed 7 October 2026: Distribution on each journey-plan store's latest audit in the last 4 weeks, and Coverage as the
share of journey-plan stores visited in the last 4 weeks (never period to date). Agreed 8 October 2026: Space counts the
captures taken in the week, as the dashboard's [% Share of Space] (replacing the 7 October PFS carry)."""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import availability_source
import carry_forward
import data_layer
import journey_plan
import sql_source
from data_layer import DashboardFilters
from test_store_universe_and_carry_forward import CONFIG, EXCLUDED_850, _model_counts, _snapshot, _universe

WEEK_PERIODS = {f"W{week} 2026": ("P9 2026" if week <= 37 else "P10 2026") for week in range(30, 46)}
WINDOW_W39_W40 = ("FILTER(ALL('f_Availability'[YearWeek], 'f_Availability'[Visit_YearWeek]), "
                  "'f_Availability'[Visit_YearWeek] >= SWITCH('f_Availability'[YearWeek], 202639, 202636, 202640, 202637))")


@pytest.fixture
def calendar(monkeypatch):
    monkeypatch.setattr(data_layer, "_current_week_label", lambda: "W41 2026")
    monkeypatch.setattr(data_layer, "_report_week_periods", lambda **kwargs: dict(WEEK_PERIODS))


# --- Distribution: 4-week window ------------------------------------------------------------------------------------

def test_window_starts_three_iso_weeks_before_the_reported_week() -> None:
    assert availability_source.window_start_week(202640, 4) == 202637
    assert availability_source.window_start_week(202602, 4) == 202551   # across the year end
    assert availability_source.window_start_week(202701, 4) == 202651   # 2026 has 53 ISO weeks
    tables = availability_source.filter_tables(channel_name="Convenience", weeks=["W40 2026", "W39 2026"], window_weeks=4)
    assert WINDOW_W39_W40 in tables
    assert not any("Visit_YearWeek" in table
                   for table in availability_source.filter_tables(channel_name="Convenience", weeks=["W40 2026"]))
    surveys = availability_source.audited_surveys_query("Convenience", ["W40 2026"], ["S1"], window_weeks=4)
    assert "'f_Availability'[Visit_YearWeek] >= SWITCH('f_Availability'[YearWeek], 202640, 202637))," in surveys


def test_journey_plan_weeks_take_each_stores_latest_audit_in_the_last_four_weeks() -> None:
    window = "'dim_Visits'[Store Visit Date] > _asOfDate - 28,"
    assert data_layer._distribution_counts_define_block("history").count(window) == 2
    assert data_layer._distribution_as_of_define_block("history").count(window) == 2
    # The legacy weekly basis (no journey plan) and the PFS carry snapshot are unchanged.
    assert window not in data_layer._distribution_counts_define_block("context")
    assert window not in data_layer._legacy_carry_query(brand_filter="", cutoff=date(2026, 9, 20), channel_name="Convenience")


def test_pfs_results_drop_out_four_weeks_after_the_stores_last_pfs_audit() -> None:
    population = _universe().stores
    covered = {202639: {}, 202640: {}}
    last_audit = {"S1": date(2026, 9, 18), "S2": date(2026, 9, 1), "S3": date(2026, 8, 20)}
    counts, carried = carry_forward.complement_counts(
        _snapshot(), population, covered, group_by="brand", last_audit=last_audit, window_days=28,
    )
    # W39 = 31 Aug - 27 Sep keeps S1 and S2; W40 = 7 Sep - 4 Oct keeps S1. S3 (20 Aug) and S4 (no audit) never count.
    assert carried == {202639: {"S1", "S2"}, 202640: {"S1"}}
    values = {(row.YearWeek, row.Brand): (row.Available, row.Possible) for row in counts.itertuples()}
    assert values[(202639, "Energy")] == (3, 4) and values[(202640, "Energy")] == (2, 2)
    _, unlimited = carry_forward.complement_counts(_snapshot(), population, covered, group_by="brand")
    assert unlimited[202640] == {"S1", "S2", "S3"}


def test_field_system_weeks_apply_the_window_to_model_answers_and_pfs_results(
    monkeypatch, real_carry_forward, real_store_universe,
) -> None:
    monkeypatch.setattr(data_layer, "_current_week_label", lambda: "W41 2026")
    monkeypatch.setattr(journey_plan, "load_universe", lambda channel, path=None: _universe())
    monkeypatch.setattr(data_layer, "_legacy_carry_snapshot", lambda **kwargs: (_snapshot(), date(2026, 9, 20), {}))
    monkeypatch.setattr(data_layer, "_legacy_carry_dates",
                        lambda **kwargs: {"S2": date(2026, 9, 18), "S3": date(2026, 9, 1)})
    survey_products = pd.DataFrame([
        {"Survey_ID": "AUDIT", "Product": product, "Possible": 1} for product in ("P1", "P2", EXCLUDED_850)
    ] + [{"Survey_ID": "BRAND_X", "Product": "P1", "Possible": 1}])
    audited = pd.DataFrame([
        {"Pfs Ref": store, "Survey_ID": survey, "YearWeek": week, "PeriodLabel": "P10 2026", "Possible": 2}
        for week, stores in ((202639, (("S1", "AUDIT"),)), (202640, (("S1", "AUDIT"), ("s2", "AUDIT"), ("S3", "BRAND_X"))))
        for store, survey in stores
    ])
    metadata: list[str] = []
    model: list[str] = []

    def metadata_query(**kwargs):
        metadata.append(kwargs["dax_query"])
        return (survey_products if "'f_Availability'[Survey_ID], 'd_Products'[Product]" in kwargs["dax_query"]
                else audited).copy()

    monkeypatch.setattr(data_layer, "_execute_metadata_query", metadata_query)
    monkeypatch.setattr(data_layer, "execute_dax_query",
                        lambda **kwargs: model.append(kwargs["dax_query"]) or _model_counts(kwargs["dax_query"]))
    frame = data_layer._availability_frame(
        access_token="t", config=CONFIG, filters=DashboardFilters(), channel_name="Convenience",
        weeks=["W39 2026", "W40 2026"], group_by="brand",
    )
    values = {(row.period, row.Brand): row.value for row in frame.itertuples()}
    # W39 (31 Aug - 27 Sep): model S1 1/2 + PFS S2 1/2 + S3 2/2 = 4/6. W40 (7 Sep - 4 Oct): S3's PFS audit (1 Sep)
    # is too old, so only the model's 1/4 counts.
    assert values[("W39 2026", "Energy")] == pytest.approx(4 / 6)
    assert values[("W40 2026", "Energy")] == pytest.approx(1 / 4)
    assert all(WINDOW_W39_W40 in query for query in model if "TREATAS({202639, 202640}" in query)
    assert any("'f_Availability'[Visit_YearWeek] >= SWITCH" in query for query in metadata)
    note = next(item for item in frame.attrs["source_diagnostics"] if item["code"] == "legacy-carry-forward")
    assert "keeps its latest result in the last 4 weeks" in note["message"]
    assert "W40 3 Field System" in note["message"] and "(1 with no audit in the last 4 weeks)" in note["message"]


def test_missing_pfs_audit_dates_keep_the_carry_without_the_window(monkeypatch, real_carry_forward, real_store_universe) -> None:
    monkeypatch.setattr(data_layer, "_current_week_label", lambda: "W41 2026")
    monkeypatch.setattr(journey_plan, "load_universe", lambda channel, path=None: _universe())
    monkeypatch.setattr(data_layer, "_legacy_carry_snapshot", lambda **kwargs: (_snapshot(), date(2026, 9, 20), {}))

    def offline(**kwargs):
        raise RuntimeError("legacy model offline")

    monkeypatch.setattr(data_layer, "_legacy_carry_dates", offline)
    survey_products = pd.DataFrame([{"Survey_ID": "AUDIT", "Product": "P1", "Possible": 1}])
    audited = pd.DataFrame([{"Pfs Ref": "S1", "Survey_ID": "AUDIT", "YearWeek": 202640, "PeriodLabel": "P10 2026",
                             "Possible": 1}])
    monkeypatch.setattr(data_layer, "_execute_metadata_query", lambda **kwargs: (
        survey_products if "'f_Availability'[Survey_ID], 'd_Products'[Product]" in kwargs["dax_query"] else audited
    ).copy())
    context, notes = data_layer._carry_forward_context(
        access_token="t", config=CONFIG, channel_name="Convenience", weeks=["W40 2026"],
    )
    assert context is not None and context.last_audit is None
    assert [(item["code"], item["status"]) for item in notes] == [("legacy-carry-window-unavailable", "warning")]


# --- Space: the captures taken in the week ---------------------------------------------------------------------------

def _rm_captures() -> pd.DataFrame:
    rows = [
        ("v1", "A", "T1", date(2026, 9, 22), 20.0, 100.0),     # W39
        ("v2", "B", "T2", date(2026, 9, 30), 30.0, 100.0),     # W40
        ("v3", "C", "", date(2026, 9, 29), 5.0, 50.0),         # W40, a store with no PFS ref or region
        ("v4", "B", "T2", date(2026, 10, 2), 40.0, 100.0),     # W40 again: B counts twice, as the dashboard
        ("v5", "D", "T4", date(2026, 10, 1), 71.0, 2360.0),    # W40: a total above 1,500 counts (no typo rule)
        ("v6", "E", "T5", date(2026, 10, 3), 50.0, 50.0),      # W40: fails the Capture Check
        ("v7", "A", "T1", date(2026, 10, 5), 10.0, 100.0),     # W41: after the report week
    ]
    return pd.DataFrame([
        {"visit_id": visit, "store_id": store, "pfs_ref": pfs, "store": store, "badge": "BANNERJ",
         "lr_code": f"LR{store}" if pfs else "NA",
         "start_datetime": pd.Timestamp(day), "visit_date": day, "client_facings": client, "total_facings": total}
        for visit, store, pfs, day, client, total in rows
    ])


def test_space_counts_every_correct_capture_taken_in_the_week() -> None:
    # Agreed 8 October 2026 (the dashboard's 22.4% for W40): no carry of a store's earlier capture, every capture in the
    # week (a store captured twice counts twice), and no 1,500-facing rule.
    w39 = sql_source.share_snapshot(_rm_captures(), date(2026, 9, 27))
    assert (w39.numerator, w39.denominator, w39.stores, w39.captures, w39.faulty_captures) == (20.0, 100.0, 1, 1, 0)
    w40 = sql_source.share_snapshot(_rm_captures(), date(2026, 10, 4))
    assert (w40.numerator, w40.denominator, w40.stores, w40.captures, w40.faulty_captures) == (146.0, 2610.0, 3, 4, 1)
    assert set(sql_source.share_captures(_rm_captures(), date(2026, 10, 4))["visit_id"]) == {"v2", "v3", "v4", "v5"}
    assert sql_source.share_snapshot(_rm_captures(), date(2026, 10, 4), start=date(2026, 9, 21)).captures == 5


def test_space_summary_and_regions_count_the_captures_taken_in_the_week(monkeypatch, calendar) -> None:
    legacy = pd.DataFrame([{
        "product": pd.NA, "fascia": "Convenience", "period": "W38 2026", "period_label": "P10 2026",
        "metric": "Share of Shelf %", "value": 0.22, "numerator": 22.0, "denominator": 100.0, "source": "legacy",
        "chart_group": "summary", "tier": pd.NA, "sku": pd.NA, "region": pd.NA, "wow_delta": pd.NA,
        "wow_delta_label": pd.NA,
    }])
    monkeypatch.setattr(data_layer, "_share_rows", lambda **kwargs: legacy)
    monkeypatch.setattr(sql_source, "load_share_visits", lambda *args, **kwargs: _rm_captures())
    rows = data_layer._hybrid_share_rows(
        access_token="t", config=CONFIG, filters=DashboardFilters(week=("W40 2026",)),
        channel_name="Convenience", channel_badges=[],
    )
    values = dict(zip(rows["period"], rows["value"]))
    assert values == {"W38 2026": pytest.approx(.22), "W39 2026": pytest.approx(20 / 100),
                      "W40 2026": pytest.approx(146 / 2610)}
    codes = {item["code"]: item["message"] for item in rows.attrs["source_diagnostics"]}
    assert "share-pfs-carry" not in codes and "1 capture(s) taken in the week fail" in codes["share-capture-check"]

    # The model's store list gives each store's region by LR code (its Store_ID is not the SQL extract's store id).
    monkeypatch.setattr(data_layer, "_availability_store_regions",
                        lambda **kwargs: {"LRA": "WEST", "LRB": "SOUTH", "LRD": "SOUTH", "LRE": "DUBLIN"})
    diagnostics: list[dict] = []
    regions = data_layer._new_source_share_region_rows(
        access_token="t", config=CONFIG, filters=DashboardFilters(week=("W40 2026",)), channel_name="Convenience",
        anchor="W40 2026", cutover="W39 2026", diagnostics=diagnostics,
    )
    by_region = {(row.period, row.region): (row.numerator, row.denominator) for row in regions.itertuples()}
    # A's W39 capture does not carry into W40; the South counts B twice and D's 2,360-facing total.
    assert by_region == {("W39 2026", "WEST"): (20.0, 100.0), ("W40 2026", "SOUTH"): (141.0, 2560.0)}
    assert any(item["code"] == "region-store-unmapped" and "1 store(s) captured in the week" in item["message"]
               for item in diagnostics)


# --- Coverage: journey-plan stores visited in the last 4 weeks ------------------------------------------------------

def _scheduled_calls() -> pd.DataFrame:
    rows = [
        ("c1", "A", "s1", "LR1", "BANNERJ", date(2026, 9, 23), "Complete"),
        ("c2", "D", "", "LR4", "BANNERL", date(2026, 9, 30), "Complete"),       # no PFS ref: matched on LR code
        ("c3", "B", "S2", "LR2", "BANNERJ", date(2026, 10, 1), "Not Made"),     # not a visit
        ("c4", "E", "S9", "LR9", "BANNERJ", date(2026, 9, 30), "Complete"),     # not on the journey plan
        ("c5", "A", "S1", "LR1", "BANNERJ", date(2026, 10, 6), "Complete"),     # after the report week
    ]
    frame = pd.DataFrame([
        {"visit_id": visit, "store_id": store, "pfs_ref": pfs, "store": store, "badge": badge, "lr_code": lr,
         "start_datetime": pd.Timestamp(day), "visit_date": day, "status": status}
        for visit, store, pfs, lr, badge, day, status in rows
    ])
    frame["iso_week"] = frame["visit_date"].map(sql_source.iso_week_label)
    return frame


def _pfs_visits(**kwargs) -> pd.DataFrame:
    return pd.DataFrame({
        "pfs": ["S1", "S2", "S3", "S9"],
        "visit_date": [date(2026, 9, 1), date(2026, 9, 10), date(2026, 9, 15), date(2026, 9, 15)],
    })


def test_coverage_is_journey_plan_stores_visited_in_the_last_four_weeks(
    monkeypatch, calendar, real_coverage_universe,
) -> None:
    monkeypatch.setattr(journey_plan, "load_universe", lambda channel, path=None: _universe())
    since: list[date] = []
    monkeypatch.setattr(data_layer, "_legacy_coverage_visit_days",
                        lambda **kwargs: since.append(kwargs["since"]) or _pfs_visits())
    monkeypatch.setattr(sql_source, "load_scheduled_visits", lambda *args, **kwargs: _scheduled_calls())
    rows = data_layer._hybrid_coverage_rows(
        access_token="t", config=CONFIG, filters=DashboardFilters(week=("W40 2026",)),
        channel_name="Convenience", channel_badges=[],
    )
    coverage = rows[rows["metric"] == "Coverage %"].set_index("period")["value"].to_dict()
    # W39 (31 Aug - 27 Sep): S1, S2, S3 of 4. W40 (7 Sep - 4 Oct): S2, S3 (PFS) + S1, S4 (Field System) = 4 of 4.
    assert coverage == {"W39 2026": pytest.approx(.75), "W40 2026": pytest.approx(1.0)}
    w40 = rows[rows["period"] == "W40 2026"].set_index("metric")["value"].to_dict()
    assert {name: w40[name] for name in data_layer.COVERAGE_4WK_METRICS.values()} == {
        "Coverage Stores Visited": 4, "Coverage Total Stores": 4, "Coverage Visits": 4,
    }
    assert "Coverage Scheduled Visits" not in set(rows["metric"])
    assert set(rows["source"]) == {data_layer.COVERAGE_4WK_SOURCE} and since == [date(2026, 8, 31)]
    assert any(item["code"] == "coverage-4-weeks" for item in rows.attrs["source_diagnostics"])

    rsm = data_layer._hybrid_coverage_rows(
        access_token="t", config=CONFIG, filters=DashboardFilters(week=("W40 2026",), rsm=("Casey Moore",)),
        channel_name="Convenience", channel_badges=[],
    )
    assert rsm[rsm["metric"] == "Coverage %"].set_index("period")["value"].to_dict() == {
        "W39 2026": pytest.approx(2 / 3), "W40 2026": pytest.approx(1.0),
    }


def test_coverage_period_is_the_last_four_weeks_to_the_periods_last_complete_week(
    monkeypatch, calendar, real_coverage_universe,
) -> None:
    monkeypatch.setattr(journey_plan, "load_universe", lambda channel, path=None: _universe())
    monkeypatch.setattr(data_layer, "_legacy_coverage_visit_days", _pfs_visits)
    monkeypatch.setattr(sql_source, "load_scheduled_visits", lambda *args, **kwargs: _scheduled_calls())
    monkeypatch.setattr(data_layer, "latest_complete_week_label", lambda today=None: "W40 2026")
    rows = data_layer._hybrid_coverage_rows(
        access_token="t", config=CONFIG, filters=DashboardFilters(period=("P10 2026",)),
        channel_name="Convenience", channel_badges=[],
    )
    coverage = rows[rows["metric"] == "Coverage %"].set_index("period_label")
    # P10 runs to W45 but is in progress: its Coverage is the 4 weeks to W40, not period to date.
    assert coverage.loc["P10 2026", "value"] == pytest.approx(1.0) and coverage.loc["P10 2026", "period"] == "W45 2026"
    assert coverage.loc["P9 2026", "period"] == "W37 2026"


def test_coverage_leaves_out_weeks_whose_pfs_visits_are_unavailable(monkeypatch, calendar, real_coverage_universe) -> None:
    def offline(**kwargs):
        raise RuntimeError("legacy Coverage model offline")

    monkeypatch.setattr(journey_plan, "load_universe", lambda channel, path=None: _universe())
    monkeypatch.setattr(data_layer, "_legacy_coverage_visit_days", offline)
    monkeypatch.setattr(sql_source, "load_scheduled_visits", lambda *args, **kwargs: _scheduled_calls())
    rows = data_layer._hybrid_coverage_rows(
        access_token="t", config=CONFIG, filters=DashboardFilters(week=("W40 2026",)),
        channel_name="Convenience", channel_badges=[],
    )
    assert rows.empty
    assert any(item["code"] == "coverage-pfs-visits-unavailable" for item in rows.attrs["source_diagnostics"])


def test_summary_footnote_names_the_four_week_coverage() -> None:
    from export_pdf import _coverage_note

    frame = pd.DataFrame([{"metric": "Coverage %", "period": "W40 2026", "period_label": "P10 2026",
                           "source": data_layer.COVERAGE_4WK_SOURCE}])
    assert _coverage_note(frame, "W40 2026") == "Coverage = % of journey-plan stores visited in the last 4 weeks"
