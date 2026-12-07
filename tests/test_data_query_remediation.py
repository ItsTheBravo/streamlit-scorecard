from __future__ import annotations

import json
import re
import sys
from dataclasses import replace
from datetime import date
from pathlib import Path

import pandas as pd
import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import data_layer as d


@pytest.fixture
def backend(monkeypatch, tmp_path):
    config = d.PowerBIConfig(
        workspace_id="offline", core_dataset_id="distribution", convenience_dataset_id="distribution",
        grocery_dataset_id="grocery", coverage_dataset_id="coverage", journey_plan_dataset_id="plan",
        cases_dataset_id="cases", share_dataset_id="share", cooler_dataset_id="coolers",
        activations_dataset_id="activations", eposfeed_dataset_id="eposfeed",
        reference_profile="impulse-w37", distribution_week_lock_enabled=False,
    )
    state = {
        "max_week": 38, "brand_value": 0.2, "gap_tier1": False, "queries": [],
        "region_unmapped": False, "region_ambiguous": False, "region_nonadditive": False,
    }
    calendar = [(f"W{week} {year}", "P9") for year in (2025, 2026) for week in range(34, 38)]
    calendar += [(f"W33 {year}", "P8") for year in (2025, 2026)]
    monkeypatch.setattr(d, "get_cached_access_token", lambda config: "offline")
    monkeypatch.setattr(d, "_channel_badges", lambda **kwargs: ["RETAILERC"])
    monkeypatch.setattr(d, "_distribution_calendar_pairs", lambda **kwargs: calendar)
    monkeypatch.setattr(d, "DISTRIBUTION_LOCK_DIR", tmp_path / "locks")
    monkeypatch.setattr(requests.sessions.Session, "request", lambda *a, **k: pytest.fail("Network forbidden"))
    d.clear_query_metadata_cache()
    original_execute = d.execute_dax_query
    error_response = requests.Response()
    error_response.status_code = 400
    error_response._content = json.dumps({
        "error": {"code": "DatasetExecuteQueriesError", "pbi.error": {"details": [
            {"code": "DetailsMessage", "detail": {
                "type": 1, "value": "Query (11, 32) Cannot find table '<oii>fact_Activations</oii>'.",
            }},
        ]}},
    }).encode()
    monkeypatch.setattr(d.requests, "post", lambda *args, **kwargs: error_response)

    def components(scope):
        if scope == "P9 2026":
            return 9, 10
        if scope == "P8 2026":
            return 90, 900
        return 10 + int(re.search(r"W(\d+)", scope).group(1)), 100

    def execute(**kwargs):
        dataset, query = kwargs["dataset_id"], kwargs["dax_query"]
        state["queries"].append((dataset, query))
        weeks = range(14, state["max_week"] + 1)
        if dataset == "distribution":
            if "VAR _region" in query:
                rows = []
                for scope in re.findall(r'"scope", "([^"]+)"', query):
                    rows.extend([
                        {"scope": scope, "store_id": "store-a", "region": "DUBLIN"},
                        {"scope": scope, "store_id": "store-b", "region": None if state["region_unmapped"] else "SOUTH"},
                    ])
                    if state["region_ambiguous"]:
                        rows.append({"scope": scope, "store_id": "store-a", "region": "WEST"})
                return pd.DataFrame(rows)
            if '"DistributionTier1Pct"' in query:
                return pd.DataFrame([
                    {"Week & Year": f"W{week} 2026", "Period Name": "P9", "REGION": region,
                     "DistributionTier1Pct": 0.7 + week / 1000}
                    for week in weeks for region in ("DUBLIN", "MIDLANDS", "SOUTH", "WEST")
                ])
            if "'dim_Products'[Products]" in query:
                return pd.DataFrame([
                    {"Week & Year": f"W{week} 2026", "Period Name": "P9", "Brand": "Brand A",
                     "Products": sku, "Tier": "Tier 1", "DistributionPct": value}
                    for week in weeks for sku, value in (("SKU A", 0.1), ("SKU B", 1.0))
                ] + [{"Week & Year": "W37 2027", "Period Name": "P9", "Brand": "Brand A",
                      "Products": "SKU A", "Tier": "Tier 1", "DistributionPct": 0.8}])
            if "'dim_Products'[Brand]" in query:
                return pd.DataFrame([
                    {"Week & Year": f"W{week} 2026", "Period Name": "P9", "Brand": "Brand A",
                     "DistributionPct": state["brand_value"]} for week in weeks
                ] + [{"Week & Year": "W37 2027", "Period Name": "P9", "Brand": "Brand A",
                      "DistributionPct": 0.8}])
            return pd.DataFrame([
                {"Week & Year": f"W{week} 2026", "Period Name": "P9", "Tier": f"Tier {tier}",
                 "DistributionPct": 0.7 + week / 1000 - tier / 100}
                for week in weeks for tier in (1, 2, 3)
                if not (state["gap_tier1"] and tier == 1 and week == 36)
            ])
        if dataset == "coverage":
            return pd.DataFrame([
                {"Year Week": f"{year}-W{week}", "ISO Year Period": f"{year}-P09",
                 "Visits": 50 if year == 2025 else 80, "ModelDistinctStores": 60,
                 "ModelStores": 100, "ModelCoverage": 0.6}
                for year in (2025, 2026) for week in range(34, 38)
            ])
        if dataset == "plan":
            return pd.DataFrame([{"Week": week, "PlannedVisits": 100} for week in range(1, 5)])
        if dataset == "cases":
            if "'dim_Calendar'[Year]," in query:
                return pd.DataFrame([
                    {"Year": year, "Week & Year": f"W{week} {year}", "Period Name": "P9",
                     "Supplier": supplier, "CasesValue": value}
                    for year in (2025, 2026) for week in weeks
                    for supplier, value in (("WHS KILCOCK CO KILDARE", 100 + week), ("OTHER", 50))
                ])
            return pd.DataFrame([
                {"Week & Year": f"W{week} 2026", "Period Name": "P9", "CasesValue": 150 + week}
                for week in weeks
            ] + [{"Week & Year": "W37 2027", "Period Name": "P9", "CasesValue": 10000}])
        if dataset == "share":
            if 'ROW("scope"' in query:
                matches = list(re.finditer(r'ROW\("scope", "([^"]+)", "chart_group", "([^"]+)",\s*"region", "([^"]*)"', query))
                rows = []
                for index, match in enumerate(matches):
                    scope, group, region = match.groups()
                    segment = query[match.start():matches[index + 1].start() if index + 1 < len(matches) else len(query)]
                    stores = re.search(r'TREATAS\(\{([^}]+)\}, \'dim_Visits\'\[Store ID\]\)', segment)
                    count = len(re.findall(r'"store-[ab]"', stores.group(1)))
                    numerator, denominator = components(scope)
                    numerator, denominator = numerator * count / 2, denominator * count / 2
                    if state["region_nonadditive"]:
                        numerator += 1
                    rows.append({
                        "scope": scope, "chart_group": group, "region": region,
                        "value": numerator / denominator, "numerator": numerator, "denominator": denominator,
                        "model_average": numerator / denominator, "target_value": 0.235,
                    })
                return pd.DataFrame(rows)
            if '"EligibleVisits"' in query:
                rows = []
                if '"SnapshotRole"' in query:
                    points = [("P9 2026", "W37 2026", "current"), ("P8 2026", "W33 2026", "previous")]
                else:
                    match = re.search(r'TREATAS\(\{([^}]+)\}, \'dim_Calendar\'\[Week & Year\]\)', query)
                    points = [(week, week, None) for week in re.findall(r'"(W\d+ \d{4})"', match.group(1))]
                for scope, week, role in points:
                    numerator, denominator = components(scope)
                    number = int(re.search(r"W(\d+)", week).group(1))
                    for store in ("store-a", "store-b"):
                        rows.append({
                            "Store ID": store, "Week & Year": week, "Period Name": scope.split()[0] if role else "P9",
                            "EligibleVisits": 1, "ShareNumerator": numerator / 2, "ShareDenominator": denominator / 2,
                            "AsOfDate": date.fromisocalendar(2026, number, 7).isoformat(),
                            "SnapshotRole": role, "ComparisonFor": "P9 2026" if role else None,
                        })
                return pd.DataFrame(rows)
            if '"SnapshotRole"' in query:
                return pd.DataFrame([
                    {"Week & Year": "W37 2026", "Period Name": "P9", "SnapshotRole": "current",
                     "ComparisonFor": "P9 2026", "AsOfDate": "2026-09-13",
                     "ShareValue": 0.9, "ShareNumerator": 9, "ShareDenominator": 10},
                    {"Week & Year": "W33 2026", "Period Name": "P8", "SnapshotRole": "previous",
                     "ComparisonFor": "P9 2026", "AsOfDate": "2026-08-16",
                     "ShareValue": 0.1, "ShareNumerator": 90, "ShareDenominator": 900},
                ])
            return pd.DataFrame([
                {"Week & Year": f"W{week} 2026", "Period Name": "P9", "ShareValue": (10 + week) / 100,
                 "ShareNumerator": 10 + week, "ShareDenominator": 100} for week in weeks
            ])
        if dataset == "coolers":
            return pd.DataFrame([
                {"Week & Year": "W1 2026", "Period Name": "P1", "Answer": "PLACED", "CoolerCount": 5},
                {"Week & Year": "W36 2026", "Period Name": "P9", "Answer": "PLACED", "CoolerCount": 768},
                {"Week & Year": "W38 2026", "Period Name": "P10", "Answer": "PLACED", "CoolerCount": 100},
            ])
        if dataset == "eposfeed":
            return pd.DataFrame([
                {"Year": year, "Week #": week, "Quantity": quantity}
                for year, week, quantity in (
                    (2025, 1, 10), (2025, 35, 30), (2025, 36, 20), (2025, 37, 99),
                    (2026, 1, 20), (2026, 36, 40),
                )
            ])
        if dataset == "activations":
            return original_execute(**kwargs)
        raise AssertionError(f"Unexpected offline dataset: {dataset}")

    monkeypatch.setattr(d, "execute_dax_query", execute)
    return config, state


def _weekly():
    return d.DashboardFilters(week=("W37 2026",))


def test_public_loader_prefers_brand_measure_and_reports_real_schema_error(backend):
    config, state = backend
    frame, sources = d.load_tidy_dataframe(config, _weekly())
    brand = frame[(frame["chart_group"] == "distribution_brand") & (frame["period"] == "W37 2026")]
    assert brand["value"].tolist() == [0.2]
    assert "from-sku-avg" not in brand.iloc[0]["source"]
    diagnostics = json.loads(sources[d.DATA_DIAGNOSTICS_KEY])
    assert any("Cannot find table 'fact_Activations'" in entry["message"] for entry in diagnostics)
    assert sources[d.DATA_STATUS_KEY] == "error"
    assert "Space %" not in set(frame["metric"])
    assert not any(entry["code"] == "regional-share-schema-unverified" for entry in diagnostics)
    assert "share_region_snapshot" in set(frame["chart_group"])
    assert not any(entry["code"] == "whs-brandd-universe-unverified" for entry in diagnostics)
    assert sources["BRANDD Universe"].startswith("BRANDD = flavour at each off-licence store's latest positive BRANDD capture")
    assert all("WHS" not in query for dataset, query in state["queries"] if dataset == "distribution")
    activation_query = next(query for dataset, query in state["queries"] if dataset == "activations")
    assert '"BRAND_X"' in activation_query and '"ENERGY"' not in activation_query


def test_period_loader_keeps_year_and_share_endpoint_components(backend):
    config, state = backend
    frame, sources = d.load_tidy_dataframe(config, d.DashboardFilters(period=("P9 2026",)))
    brand = frame[frame["chart_group"] == "distribution_brand"]
    assert brand["value"].tolist() == pytest.approx([0.2])
    assert brand["period_label"].tolist() == ["P9 2026"]
    assert not frame["period"].astype(str).str.contains("2027").any()
    share = frame[(frame["metric"] == "Share of Shelf %") & (frame["chart_group"] == "summary")].set_index("period_label")
    assert share.loc["P9 2026", "value"] == pytest.approx(0.9)
    assert share.loc["P9 2026", "numerator"] == 9
    assert share.loc["P9 2026", "denominator"] == 10
    assert share.loc["P9 2026", "wow_delta"] == pytest.approx(0.8)
    assert share.loc["P8 2026", "value"] == pytest.approx(0.1)
    assert "period end" in sources["Share Period Policy"]
    query = next(query for dataset, query in state["queries"] if dataset == "share")
    assert "MAX('dim_Calendar'[Date])" in query
    assert "_previousEnd0" in query
    assert "RIGHT('dim_Calendar'[Week & Year], 4) = \"2026\"" in query


def test_report_anchor_and_calendar_endpoints_do_not_follow_last_observation(backend):
    config, state = backend
    state["max_week"] = 36
    frame, sources = d.load_tidy_dataframe(config, d.DashboardFilters(period=("P9 2026",)))
    brand = frame[frame["chart_group"] == "distribution_brand"]
    assert brand["period"].tolist() == ["W36 2026"]
    assert frame.attrs["report_anchor"] == "P9 2026"
    assert frame.attrs["period_end_weeks"]["P9 2026"] == "W37 2026"
    assert frame.attrs["period_end_weeks"]["P8 2026"] == "W33 2026"
    assert sources["Report Anchor"] == frame.attrs["report_anchor"]
    assert json.loads(sources["Period End Weeks"]) == frame.attrs["period_end_weeks"]


def test_missing_calendar_endpoint_stays_missing_instead_of_using_row_dates(backend, monkeypatch):
    config, _ = backend
    monkeypatch.setattr(d, "_distribution_calendar_pairs", lambda **kwargs: [])
    frame, sources = d.load_tidy_dataframe(config, d.DashboardFilters(period=("P9 2026",)))
    assert frame.attrs["report_anchor"] == "P9 2026"
    assert frame.attrs["period_end_weeks"] == {}
    assert any(entry["code"] == "period-end-calendar-missing" for entry in json.loads(sources[d.DATA_DIAGNOSTICS_KEY]))


def test_explicit_week_anchor_survives_empty_selected_week_and_normalizes_aliases(backend):
    config, state = backend
    state["max_week"] = 36
    frame, sources = d.load_tidy_dataframe(config, replace(_weekly(), week=("2026-W37", "W37 2026")))
    assert frame.attrs["report_anchor"] == "W37 2026"
    assert frame.attrs["report_anchors"] == ["W37 2026"]
    assert sources["Report Anchor"] == "W37 2026"
    assert frame.attrs["period_end_weeks"] == {}


def test_coverage_calendar_indices_reset_each_year_through_loader(backend):
    config, _ = backend
    frame, sources = d.load_tidy_dataframe(config, _weekly())
    coverage = frame[(frame["metric"] == "Coverage %") & (frame["period"] == "W37 2026")]
    assert coverage["value"].tolist() == pytest.approx([0.8])
    assert coverage["model_week_visits"].tolist() == [80]
    assert coverage["model_week_distinct_stores_visited"].tolist() == [60]
    assert coverage["model_store_universe"].tolist() == [100]
    assert coverage["model_week_coverage"].tolist() == [0.6]
    assert sources["Coverage Definition"].startswith("UNVERIFIED")


def test_missing_week_is_not_a_wow_comparison(backend):
    config, state = backend
    state["gap_tier1"] = True
    frame, _ = d.load_tidy_dataframe(config, _weekly())
    tier = frame[
        (frame["chart_group"] == "distribution_tier_trend")
        & (frame["tier"] == "Tier 1") & (frame["period"] == "W37 2026")
    ]
    assert pd.isna(tier.iloc[0]["wow_delta"])


def test_iso_year_rollover_uses_week_53_not_last_available_other_week():
    frame = pd.DataFrame({"period": ["W52 2026", "W53 2026", "W1 2027"], "tier": ["Tier 1"] * 3, "value": [0.5, 0.8, 0.9]})
    actual = d._attach_calendar_week_deltas(frame, keys=["tier"], value_column="value", delta_column="wow_delta")
    assert actual.iloc[-1]["wow_delta"] == pytest.approx(0.1)


def test_loader_exposes_duplicate_weekly_grain_instead_of_averaging(backend, monkeypatch):
    config, _ = backend
    original = d.execute_dax_query

    def duplicate(**kwargs):
        raw = original(**kwargs)
        if kwargs["dataset_id"] == "distribution" and set(raw.columns) == {"Week & Year", "Period Name", "Brand", "DistributionPct"}:
            return pd.concat([raw, raw[raw["Week & Year"] == "W37 2026"]], ignore_index=True)
        return raw

    monkeypatch.setattr(d, "execute_dax_query", duplicate)
    frame, sources = d.load_tidy_dataframe(config, _weekly())
    assert "distribution_brand" not in set(frame["chart_group"])
    assert any("ambiguous weekly grain" in entry["message"] for entry in json.loads(sources[d.DATA_DIAGNOSTICS_KEY]))


def test_missing_selected_week_cannot_be_locked_and_complete_lock_is_reused(backend):
    config, state = backend
    config = replace(config, distribution_week_lock_enabled=True)
    state["max_week"] = 36
    _, sources = d.load_tidy_dataframe(config, _weekly())
    assert "incomplete-not-saved" in sources["Distribution Week Lock"]
    assert not list(d.DISTRIBUTION_LOCK_DIR.glob("*.json"))
    state["max_week"] = 37
    _, sources = d.load_tidy_dataframe(config, _weekly())
    assert "saved" in sources["Distribution Week Lock"]
    saved = list(d.DISTRIBUTION_LOCK_DIR.glob("*.json"))
    assert len(saved) == 1
    payload = json.loads(saved[0].read_text())
    assert payload["selected_week"] == "W37 2026"
    assert payload["signature_version"] == d.DISTRIBUTION_LOCK_SIGNATURE_VERSION
    assert payload["series_manifest"]["distribution_sku"]
    before = len([dataset for dataset, query in state["queries"] if dataset == "distribution" and "VAR _region" not in query])
    state["brand_value"] = 0.4
    frame, sources = d.load_tidy_dataframe(config, _weekly())
    after = len([dataset for dataset, query in state["queries"] if dataset == "distribution" and "VAR _region" not in query])
    assert after == before
    assert "loaded" in sources["Distribution Week Lock"]
    assert set(frame.loc[frame["chart_group"] == "distribution_brand", "value"]) == {0.2}


def test_old_and_incomplete_series_locks_are_not_reused(backend):
    config, state = backend
    config = replace(config, distribution_week_lock_enabled=True)
    state["max_week"] = 37
    d.load_tidy_dataframe(config, _weekly())
    saved = next(d.DISTRIBUTION_LOCK_DIR.glob("*.json"))
    payload = json.loads(saved.read_text())
    payload["rows"] = [
        row for row in payload["rows"]
        if not (row["period"] == "W37 2026" and row["sku"] == "SKU B")
    ]
    saved.write_text(json.dumps(payload))
    _, sources = d.load_tidy_dataframe(config, _weekly())
    assert "loaded" not in sources["Distribution Week Lock"]
    payload = json.loads(saved.read_text())
    payload["version"] = 1
    saved.write_text(json.dumps(payload))
    _, sources = d.load_tidy_dataframe(config, _weekly())
    assert "loaded" not in sources["Distribution Week Lock"]


def test_unsupported_region_filters_omit_unscoped_metrics(backend):
    config, state = backend
    frame, sources = d.load_tidy_dataframe(config, replace(_weekly(), region=("DUBLIN",)))
    assert not set(frame["metric"]) & {"Coverage %", "Cases Transferred"}
    assert not {dataset for dataset, _ in state["queries"]} & {"cases", "coverage"}
    share = frame[(frame["metric"] == "Share of Shelf %") & (frame["chart_group"] == "summary")]
    assert share.loc[share["period"] == "W37 2026", "denominator"].tolist() == [50]
    diagnostics = json.loads(sources[d.DATA_DIAGNOSTICS_KEY])
    assert any(entry["status"] == "unsupported" and "region" in entry["filters"] for entry in diagnostics)
    assert sources[d.DATA_STATUS_KEY] == "unsupported"


def test_missing_badge_universe_does_not_query_whole_channel_cases(backend, monkeypatch):
    config, state = backend
    monkeypatch.setattr(d, "_channel_badges", lambda **kwargs: [])
    frame, sources = d.load_tidy_dataframe(config, _weekly())
    assert "Cases Transferred" not in set(frame["metric"])
    assert "cases" not in {dataset for dataset, _ in state["queries"]}
    assert any(entry["code"] == "missing-channel-scope" for entry in json.loads(sources[d.DATA_DIAGNOSTICS_KEY]))


def test_missing_activation_targets_are_not_coerced_to_zero(backend, monkeypatch):
    config, _ = backend
    original = d.execute_dax_query

    def execute(**kwargs):
        if kwargs["dataset_id"] == "activations":
            return pd.DataFrame([{
                "WindowWeek": "2026-W37", "Feature": "FSDU",
                "ActivationCount": 5, "TargetCount": None,
            }])
        return original(**kwargs)

    monkeypatch.setattr(d, "execute_dax_query", execute)
    frame, sources = d.load_tidy_dataframe(config, _weekly())
    activation = frame[frame["metric"] == "Activations Count"]
    assert activation["value"].tolist() == [5]
    assert activation["target_value"].isna().all()
    assert any(entry["code"] == "activation-target-missing" for entry in json.loads(sources[d.DATA_DIAGNOSTICS_KEY]))


def test_profile_history_is_bounded_and_preserves_explicit_predecessor(backend):
    config, state = backend
    frame, _ = d.load_tidy_dataframe(config, _weekly())
    tier = frame[(frame["chart_group"] == "distribution_tier_trend") & (frame["tier"] == "Tier 1")]
    assert tier["period"].tolist() == [f"W{week} 2026" for week in range(15, 38)]
    assert tier["wow_delta"].notna().all()
    for dataset, query in state["queries"]:
        if dataset in {"distribution", "share"} and '"DistributionTier1Pct"' not in query:
            if "VAR _region" in query or '"EligibleVisits"' in query or 'ROW("scope"' in query:
                continue
            assert 'TREATAS({"W14 2026"' in query
            assert '"W37 2026"' in query and '"W38 2026"' not in query
            # Distribution keeps each store's latest audit; Share counts the captures taken in each week.
            assert ("REMOVEFILTERS ( 'dim_Calendar' )" in query) == (dataset == "distribution")
    details = next(query for dataset, query in state["queries"] if dataset == "cases" and "'dim_Calendar'[Year]," in query)
    assert '"W23 2025"' in details and '"W37 2026"' in details
    assert '"W22 2026"' not in details
    legacy, legacy_sources = d.load_tidy_dataframe(replace(config, reference_profile="impulse-w36"), _weekly())
    assert len(legacy[(legacy["chart_group"] == "distribution_tier_trend") & (legacy["tier"] == "Tier 1")]) == 22
    assert "WHS BRANDD Universe" not in legacy_sources
    multi, _ = d.load_tidy_dataframe(config, replace(_weekly(), week=("W35 2026", "W37 2026")))
    query = next(
        query for dataset, query in reversed(state["queries"])
        if dataset == "share" and '"EligibleVisits"' not in query and 'ROW("scope"' not in query
    )
    assert all(f'"W{week} 2026"' in query for week in (34, 35, 36, 37))
    actual_weeks = set(multi.loc[
        (multi["chart_group"] == "summary") & (multi["metric"] == "Share of Shelf %"), "period"
    ])
    assert actual_weeks == {"W34 2026", "W35 2026", "W36 2026", "W37 2026"}


def test_ytd_coolers_and_eposfeed_use_their_declared_cutoffs(backend):
    config, state = backend
    frame, sources = d.load_tidy_dataframe(config, _weekly())
    coolers = frame[frame["metric"] == "Secondary Coolers"]
    assert coolers["value"].sum() == 773
    assert set(coolers["period"]) == {"W37 2026"}
    eposfeed = frame[frame["chart_group"] == "eposfeed_yoy"]
    assert sources["Eposfeed Cutoff"] == "W36 2026"
    assert set(eposfeed["as_of_week"]) == {"W36 2026"}
    assert eposfeed.loc[eposfeed["metric"] == "Eposfeed Qty Current", "value"].sum() == 60
    assert eposfeed.loc[eposfeed["metric"] == "Eposfeed Qty Prior", "value"].sum() == 60
    assert "W37 2026" not in set(eposfeed["period"])
    query = next(query for dataset, query in state["queries"] if dataset == "eposfeed")
    assert "TREATAS({2025, 2026}," in query
    assert '"W01", "W02", "W03"' in query and '"W37"}' in query
    assert "'Dim_Calendar'[Week Number]" not in query


def test_bounded_outer_spine_matches_unbounded_reference_rows(backend, monkeypatch):
    config, _ = backend
    original = d.execute_dax_query
    bounded = False

    def execute(**kwargs):
        raw = original(**kwargs)
        if bounded and "Week & Year" in raw:
            match = re.search(
                r'TREATAS\(\{([^}]+)\}, \'dim_Calendar\'\[Week & Year\]\)',
                kwargs["dax_query"],
            )
            if match:
                weeks = re.findall(r'"(W\d+ \d{4})"', match.group(1))
                raw = raw[raw["Week & Year"].isin(weeks)]
        return raw

    monkeypatch.setattr(d, "execute_dax_query", execute)
    reference, _ = d.load_tidy_dataframe(config, _weekly())
    bounded = True
    actual, _ = d.load_tidy_dataframe(config, _weekly())
    keys = ["chart_group", "metric", "fascia", "period", "tier", "sku", "region", "supplier"]
    pd.testing.assert_frame_equal(
        reference.sort_values(keys).reset_index(drop=True),
        actual.sort_values(keys).reset_index(drop=True),
    )
    cases = actual[(actual["metric"] == "Cases Transferred") & (actual["chart_group"] == "summary")]
    assert cases[cases["period"] == "W37 2026"]["value"].tolist() == [187]


def test_api_rejects_malformed_success_instead_of_empty_data(monkeypatch):
    response = requests.Response()
    response.status_code = 200
    response._content = b"not JSON"
    monkeypatch.setattr(d.requests, "post", lambda *args, **kwargs: response)
    with pytest.raises(RuntimeError, match="invalid response"):
        d.execute_dax_query("offline", "offline", "offline", "offline", True)


def test_metadata_reuse_is_scoped_to_identity_and_dataset(monkeypatch):
    d.clear_query_metadata_cache()
    calls = []
    monkeypatch.setattr(d, "execute_dax_query", lambda **kwargs: calls.append(kwargs) or pd.DataFrame({"Badge": ["RETAILERC"]}))
    config = d.PowerBIConfig(workspace_id="offline", core_dataset_id="distribution")
    kwargs = dict(config=config, dataset_id="distribution", table_name="dim_Visits", column_name="Badge")
    assert d._distinct_values(access_token="offline-a", **kwargs) == ["RETAILERC"]
    assert d._distinct_values(access_token="offline-a", **kwargs) == ["RETAILERC"]
    assert len(calls) == 1
    d._distinct_values(access_token="offline-b", **kwargs)
    d._distinct_values(access_token="offline-a", **{**kwargs, "dataset_id": "grocery"})
    assert len(calls) == 3
    d.clear_query_metadata_cache()


def test_period_window_handles_previous_year_without_assuming_period_count():
    query = d._share_period_query(["P1 2026"], [])
    assert "_previousEnd0" in query
    assert "MINX(_selectedPeriod0" in query
    assert ' = "P13"' not in query
    # The captures taken in the period (agreed 8 October 2026), not each store's latest capture to its end.
    assert f"MEASURE '_Measures'[{d.SHARE_MEASURE}] = [Facings %]" in query
    assert "_asOfDate" not in query


def test_zero_is_retained_but_missing_response_columns_are_errors(monkeypatch):
    config = d.PowerBIConfig(workspace_id="offline", core_dataset_id="distribution")
    kwargs = dict(access_token="offline", config=config, filters=_weekly(), channel_name="Convenience", channel_badges=[])
    monkeypatch.setattr(d, "execute_dax_query", lambda **kw: pd.DataFrame([
        {"Week & Year": "W36 2026", "Period Name": "P9", "CasesValue": None},
        {"Week & Year": "W37 2026", "Period Name": "P9", "CasesValue": 0},
    ]))
    assert d._cases_rows(**kwargs)["value"].tolist() == [0]
    monkeypatch.setattr(d, "execute_dax_query", lambda **kw: pd.DataFrame([{"WrongColumn": 1}]))
    with pytest.raises(RuntimeError, match="invalid schema"):
        d._cases_rows(**kwargs)
