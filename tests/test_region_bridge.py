from __future__ import annotations

import json
import pandas as pd
import pytest

import data_layer as d
from region_bridge import RegionBridgeError, validate_region_assignments
from test_data_query_remediation import backend


def test_public_loader_regional_facings_reconcile_to_summary(backend):
    config, _ = backend
    frame, sources = d.load_tidy_dataframe(config, d.DashboardFilters(week=("W37 2026",)))
    regional = frame[frame["chart_group"] == "share_region_snapshot"]
    summary = frame[(frame["chart_group"] == "summary") & (frame["metric"] == "Share of Shelf %")]
    assert set(regional["region"]) == {"Dublin", "South"}
    assert set(regional["period"]) == {"W36 2026", "W37 2026"}
    for week, rows in regional.groupby("period"):
        control = summary[summary["period"] == week].iloc[0]
        assert rows["numerator"].sum() == control["numerator"]
        assert rows["denominator"].sum() == control["denominator"]
        assert (rows["value"] - rows["numerator"] / rows["denominator"]).abs().max() < 1e-10
    checks = json.loads(sources["Regional Share Bridge"])
    assert all(check["unmatched_stores"] == 0 and check["share_stores"] == 2 for check in checks)
    assert "store_id" not in frame.columns
    assert "store-a" not in json.dumps(sources)


def test_unmapped_stores_are_not_dropped_from_unfiltered_region_totals(backend):
    config, state = backend
    state["region_unmapped"] = True
    frame, sources = d.load_tidy_dataframe(config, d.DashboardFilters(week=("W37 2026",)))
    regional = frame[frame["chart_group"] == "share_region_snapshot"]
    current = regional[regional["period"] == "W37 2026"]
    assert set(current["region"]) == {"Dublin", "Unmapped"}
    assert current["numerator"].sum() == 47
    assert current["denominator"].sum() == 100
    assert any(
        record["code"] == "regional-bridge-unmapped" and record["status"] == "missing"
        for record in json.loads(sources[d.DATA_DIAGNOSTICS_KEY])
    )


def test_unknown_assignment_blocks_region_filter_without_leaking_unscoped_summary(backend):
    config, state = backend
    state["region_unmapped"] = True
    frame, sources = d.load_tidy_dataframe(
        config, d.DashboardFilters(week=("W37 2026",), region=("DUBLIN",)),
    )
    assert "Share of Shelf %" not in set(frame["metric"])
    assert any(record["code"] == "regional-bridge-unmatched" for record in json.loads(sources[d.DATA_DIAGNOSTICS_KEY]))


@pytest.mark.parametrize(
    ("flag", "code"),
    [("region_ambiguous", "regional-bridge-ambiguous"), ("region_nonadditive", "regional-bridge-not-additive")],
)
def test_ambiguous_or_nonadditive_bridge_is_not_reported_as_success(backend, flag, code):
    config, state = backend
    state[flag] = True
    frame, sources = d.load_tidy_dataframe(config, d.DashboardFilters(week=("W37 2026",)))
    assert "share_region_snapshot" not in set(frame["chart_group"])
    assert any(record["code"] == code for record in json.loads(sources[d.DATA_DIAGNOSTICS_KEY]))


def test_period_regions_use_period_end_context_and_comparison(backend):
    config, state = backend
    frame, _ = d.load_tidy_dataframe(config, d.DashboardFilters(period=("P9 2026",)))
    regional = frame[frame["chart_group"] == "share_region_snapshot"]
    current = regional[regional["period_label"] == "P9 2026"]
    assert set(current["period"]) == {"W37 2026"}
    assert current["wow_delta"].tolist() == pytest.approx([0.8, 0.8])
    assert current["numerator"].sum() == 9
    assert current["denominator"].sum() == 10
    query = next(query for dataset, query in state["queries"] if dataset == "share" and 'ROW("scope"' in query)
    assert "'dim_Calendar'[Period Name]" in query
    assert 'RIGHT(\'dim_Calendar\'[Week & Year], 4) = "2026"' in query


def test_bridge_preserves_external_share_filters_in_population_and_result(backend):
    config, state = backend
    d.load_tidy_dataframe(
        config, d.DashboardFilters(week=("W37 2026",), badges=("RETAILERC",), rsm=("OFFLINE_RSM",)),
    )
    for dataset, query in state["queries"]:
        if dataset == "share" and ('"EligibleVisits"' in query or 'ROW("scope"' in query):
            assert 'TREATAS({"RETAILERC"}, \'dim_Visits\'[Badge])' in query
            assert 'TREATAS({"OFFLINE_RSM"}, \'dim_Visits\'[RSM])' in query


def test_lookup_uses_endpoint_dates_and_does_not_skip_blank_latest_regions():
    population = pd.DataFrame([
        {"scope": "W36 2026", "store_id": "offline-a", "AsOfDate": "2026-09-06"},
        {"scope": "W37 2026", "store_id": "offline-a", "AsOfDate": "2026-09-13"},
    ])
    query = d._latest_region_query(population)
    assert "DATE(2026, 9, 6)" in query and "DATE(2026, 9, 13)" in query
    assert "'dim_Visits'[Store Visit Date] <= _cutoff" in query
    assert "NOT ISBLANK('dim_Visits'[REGION])" not in query


def test_identifier_type_errors_are_reported_without_record_values():
    population = pd.DataFrame([{"scope": "W37 2026", "store_id": 123456789}])
    assignments = pd.DataFrame(columns=["scope", "store_id", "region"])
    with pytest.raises(RegionBridgeError) as error:
        validate_region_assignments(population, assignments)
    assert error.value.code == "regional-bridge-identifier"
    assert "123456789" not in str(error.value)


def test_private_store_ids_are_redacted_from_bridge_query_errors(monkeypatch):
    def fail(**kwargs):
        raise RuntimeError('Invalid filter value "private-store".')

    monkeypatch.setattr(d, "execute_dax_query", fail)
    with pytest.raises(RegionBridgeError) as error:
        d._execute_bridge_lookup(private_store_ids=["private-store"], dax_query="offline")
    assert error.value.code == "regional-bridge-query-error"
    assert "private-store" not in str(error.value)
    assert "<store-id>" in str(error.value)
