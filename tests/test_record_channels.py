"""Agreed 8 October 2026 (the dashboard's channels): the BrandX rep's ROI BrandX Project records and every record at a
TDR-team store are their own channels (BrandX, TDR), so they never count in Impulse or Grocery."""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import data_layer
import journey_plan
import sql_source
from data_layer import DashboardFilters
from test_new_sources import CONFIG, WEEK_PERIODS, _legacy_summary

AUDIT = "a0OTu00000Som1LMAR"
BRAND_X = sql_source.BRAND_X_PROJECT_ID
TDR = journey_plan.TeamStores(team="TDR", label="P10 2026 journey plan", lr_codes=frozenset({"LR900"}),
                              pfs_refs=frozenset({"TRE9"}), stores=2)


def _records(rows) -> pd.DataFrame:
    return pd.DataFrame([
        {"visit_id": visit, "store_id": store, "store": store, "badge": badge, "lr_code": lr, "pfs_ref": pfs,
         "project_id": project, "start_datetime": pd.Timestamp(day), "visit_date": day, **values}
        for visit, store, badge, lr, pfs, project, day, values in rows
    ])


def test_brand_x_project_and_tdr_team_records_are_their_own_channels() -> None:
    frame = _records([
        ("r1", "A", "BANNERJ", "LR1", "T1", AUDIT, date(2026, 9, 29), {}),
        ("r2", "A", "BANNERJ", "LR1", "T1", BRAND_X, date(2026, 9, 30), {}),          # the BrandX rep at an Impulse store
        ("r3", "D", "RETAILER_A", "LR5", "T5", BRAND_X, date(2026, 9, 30), {}),        # ... and at a Grocery store
        ("r4", "F", "INDEPENDENT", " lr900 ", "", AUDIT, date(2026, 9, 30), {}),   # TDR store by LR code
        ("r5", "G", "BANNERJ", "LR7", "TRE9", AUDIT, date(2026, 9, 30), {}),          # TDR store by PFS ref
        ("r6", "H", "RETAILER_E", "LR6", "T6", AUDIT, date(2026, 9, 30), {}),
        ("r7", "F", "INDEPENDENT", "LR900", "", BRAND_X, date(2026, 10, 1), {}),   # BrandX before TDR
    ])
    assert sql_source.record_channels(frame, TDR).tolist() == [
        "Convenience", "BrandX", "BrandX", "TDR", "TDR", "Grocery", "BrandX",
    ]
    assert sql_source.scope_visits(frame, channel_name="Convenience", tdr_stores=TDR)["visit_id"].tolist() == ["r1"]
    assert sql_source.scope_visits(frame, channel_name="Grocery", tdr_stores=TDR)["visit_id"].tolist() == ["r6"]
    assert sql_source.scope_visits(frame, channel_name="TDR", tdr_stores=TDR)["visit_id"].tolist() == ["r4", "r5"]
    # Without a journey plan the TDR stores fall back to their badge's channel; the BrandX rep is still left out.
    assert sql_source.scope_visits(frame, channel_name="Convenience")["visit_id"].tolist() == ["r1", "r4", "r5"]


def test_tdr_team_stores_are_every_tdr_row_on_the_journey_plan() -> None:
    plan = pd.DataFrame([
        {"Code": "LR1", "PFS REF": "T1", "TEAM": "IMPULSE", "RBM": "Dale Mercer"},
        {"Code": "LR900", "PFS REF": "TRE9", "TEAM": "TDR", "RBM": "Dale Mercer"},
        {"Code": "lr901", "PFS REF": None, "TEAM": " tdr ", "RBM": "Bootcamp"},   # Bootcamp stays TDR
        {"Code": "LR5", "PFS REF": "T5", "TEAM": "GROCERY", "RBM": "Dale Mercer"},
    ])
    stores = journey_plan.team_stores_from_frame(plan, team="TDR", label="P10 2026 journey plan")
    assert (stores.lr_codes, stores.pfs_refs, stores.stores) == (frozenset({"LR900", "LR901"}), frozenset({"TRE9"}), 2)
    with pytest.raises(journey_plan.JourneyPlanError):
        journey_plan.load_team_stores("TDR")  # no workbook in unit tests


@pytest.fixture
def channels(monkeypatch, real_tdr_stores):
    teams: list[str] = []
    monkeypatch.setattr(journey_plan, "load_team_stores", lambda team, path=None: teams.append(team) or TDR)
    monkeypatch.setattr(data_layer, "_current_week_label", lambda: "W41 2026")
    monkeypatch.setattr(data_layer, "_report_week_periods", lambda **kwargs: dict(WEEK_PERIODS))
    return teams


def test_space_and_cases_leave_out_the_brand_x_rep_and_tdr_stores(monkeypatch, channels) -> None:
    captures = _records([
        ("s1", "A", "BANNERJ", "LR1", "T1", AUDIT, date(2026, 9, 29), {"client_facings": 30.0, "total_facings": 100.0}),
        ("s2", "A", "BANNERJ", "LR1", "T1", BRAND_X, date(2026, 10, 1), {"client_facings": 5.0, "total_facings": 100.0}),
        ("s3", "F", "INDEPENDENT", "LR900", "TRE9", AUDIT, date(2026, 9, 30),
         {"client_facings": 1.0, "total_facings": 20.0}),
        ("s4", "B", "RETAILERC", "LR2", "T2", AUDIT, date(2026, 9, 30), {"client_facings": 20.0, "total_facings": 100.0}),
    ])
    monkeypatch.setattr(sql_source, "load_share_visits", lambda *args, **kwargs: captures)
    monkeypatch.setattr(data_layer, "_share_rows", lambda **kwargs: _legacy_summary(
        "Share of Shelf %", ["W38 2026"], 0.24, numerator=24.0, denominator=100.0))
    share = data_layer._hybrid_share_rows(access_token="t", config=CONFIG, filters=DashboardFilters(week=("W40 2026",)),
                                          channel_name="Convenience", channel_badges=[])
    w40 = share[share["period"] == "W40 2026"].iloc[0]
    assert (w40["numerator"], w40["denominator"]) == (50.0, 200.0)   # was 56 / 320 with both reps in

    orders = _records([
        ("o1", "A", "BANNERJ", "LR1", "T1", AUDIT, date(2026, 9, 29),
         {"cases_ordered_flag": "Yes", "cases_ordered": 10.0, "supplier": "WHOLESALERB CORK", "survey_id": "s"}),
        # The BrandX rep's later call took no order: it no longer hides the Impulse rep's 10 cases.
        ("o2", "A", "BANNERJ", "LR1", "T1", BRAND_X, date(2026, 10, 1),
         {"cases_ordered_flag": "No", "cases_ordered": None, "supplier": None, "survey_id": "s"}),
        ("o3", "F", "INDEPENDENT", "LR900", "", AUDIT, date(2026, 9, 30),
         {"cases_ordered_flag": "Yes", "cases_ordered": 5.0, "supplier": "SYSCO", "survey_id": "s"}),
        ("o4", "B", "RETAILERC", "LR2", "T2", AUDIT, date(2026, 9, 30),
         {"cases_ordered_flag": "Yes", "cases_ordered": 7.0, "supplier": "SYSCO", "survey_id": "s"}),
    ])
    monkeypatch.setattr(sql_source, "load_order_visits", lambda *args, **kwargs: orders)
    monkeypatch.setattr(data_layer, "_cases_rows", lambda **kwargs: _legacy_summary("Cases Transferred", ["W38 2026"], 100.0))
    cases = data_layer._hybrid_cases_rows(access_token="t", config=CONFIG, filters=DashboardFilters(week=("W40 2026",)),
                                          channel_name="Convenience", channel_badges=["BANNERJ", "RETAILERC", "INDEPENDENT"])
    assert dict(zip(cases["period"], cases["value"]))["W40 2026"] == 17.0   # was 12 with both reps in
    assert set(channels) == {"TDR"}


def test_coverage_calls_leave_out_the_brand_x_rep(channels) -> None:
    calls = _records([
        ("c1", "A", "BANNERJ", "LR1", "T1", AUDIT, date(2026, 9, 29), {"status": "Complete"}),
        ("c2", "C", "BANNERJ", "LR3", "T3", BRAND_X, date(2026, 9, 30), {"status": "Complete"}),
    ])
    diagnostics: list[dict] = []
    visits = data_layer._sql_visits(lambda: calls, config=CONFIG, filters=DashboardFilters(),
                                    channel_name="Convenience", metric="Coverage %", diagnostics=diagnostics)
    assert visits["visit_id"].tolist() == ["c1"] and diagnostics == []


def test_store_facts_keep_every_reps_answers(monkeypatch, channels) -> None:
    # A store's main cooler size (its tier) and the coolers in it are the store's whoever recorded them: the dashboard's
    # store tiers take every rep's answer, so only the store decides the channel of a store fact.
    sizes = _records([
        ("k1", "A", "BANNERJ", "LR1", "T1", AUDIT, date(2026, 9, 22), {"cooler_size": "8ft"}),
        ("k2", "A", "BANNERJ", "LR1", "T1", BRAND_X, date(2026, 9, 30), {"cooler_size": "16ft"}),   # the BrandX rep, latest
        ("k3", "F", "INDEPENDENT", "LR900", "TRE9", AUDIT, date(2026, 9, 30), {"cooler_size": "16ft"}),  # TDR store
    ])
    assert sql_source.record_channels(sizes, TDR, by_store=True).tolist() == ["Convenience", "Convenience", "TDR"]
    monkeypatch.setattr(sql_source, "load_cooler_sizes", lambda *args, **kwargs: sizes)
    blocks, _ = data_layer._store_tier_blocks(access_token="t", config=CONFIG,
                                              filters=DashboardFilters(week=("W40 2026",)), channel_name="Convenience")
    assert blocks.tiers == {"A": 3}


def test_without_a_journey_plan_tdr_stores_are_flagged(real_tdr_stores) -> None:
    diagnostics: list[dict] = []
    assert data_layer._tdr_stores(CONFIG, diagnostics, "Share of Shelf %") is None
    assert [item["code"] for item in diagnostics] == ["tdr-stores-unavailable"]


def test_every_field_system_extract_carries_the_visit_project() -> None:
    # The project is what lets the channel rule see the BrandX rep's records (the visit CTE alone is not enough).
    for build in (sql_source.share_of_space_sql, sql_source.orders_sql, sql_source.cooler_size_sql,
                  sql_source.secondary_coolers_sql, sql_source.additional_features_sql,
                  sql_source.brandd_checks_sql, sql_source.pos_placements_sql):
        assert "fv.[Project_ID]" in build(), build.__name__
    assert "AS [Project_ID]" in sql_source.scheduled_visits_sql()
    raw = pd.DataFrame([{"Visit_ID": "v", "Store_ID": "s", "Project_ID": f" {BRAND_X} ", "Store": "x", "Badge": "bannerj",
                         "LR_Code": "lr1", "Start_DateTime": "2026-09-30T10:00:00", "Visit_Date": "2026-09-30"}])
    assert sql_source._standardize_visit_frame(raw, ()).loc[0, "project_id"] == BRAND_X
