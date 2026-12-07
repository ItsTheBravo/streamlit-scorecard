from __future__ import annotations

import sys
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import availability_source
import data_layer
import sql_source
from data_layer import DashboardFilters, PowerBIConfig

CONFIG = PowerBIConfig(workspace_id="workspace", core_dataset_id="distribution", reference_profile="impulse-w37")
WEEK_PERIODS = {f"W{week} 2026": ("P9 2026" if week <= 37 else "P10 2026") for week in range(30, 46)}


def _share_visits() -> pd.DataFrame:
    rows = [
        ("v1", "A", "BANNERJ", date(2026, 9, 22), 100, 25),
        ("v2", "A", "BANNERJ", date(2026, 9, 29), 100, 30),
        ("v3", "B", "RETAILERC", date(2026, 9, 23), 50, 10),
        ("v4", "C", "RETAILER_A", date(2026, 9, 30), 80, 20),
    ]
    return pd.DataFrame([
        {"visit_id": visit, "store_id": store, "store": f"STORE {store}", "badge": badge, "lr_code": f"LR{store}",
         "start_datetime": pd.Timestamp(day), "visit_date": day, "total_facings": float(total),
         "client_facings": float(client)}
        for visit, store, badge, day, total, client in rows
    ])


def _order_visits() -> pd.DataFrame:
    rows = [
        ("o1", "A", "BANNERJ", date(2026, 9, 22), "Yes", 10.0, "WHOLESALERB CORK"),
        ("o2", "A", "BANNERJ", date(2026, 9, 29), "Yes", 7.0, "WholesalerB  Cork"),
        ("o3", "B", "RETAILERC", date(2026, 9, 23), "Yes", 5.0, "SYSCO"),
        ("o4", "C", "RETAILER_A", date(2026, 9, 30), "No", None, None),
    ]
    return pd.DataFrame([
        {"visit_id": visit, "survey_id": "s", "store_id": store, "store": f"STORE {store}", "badge": badge,
         "lr_code": "NA", "start_datetime": pd.Timestamp(day), "visit_date": day, "cases_ordered_flag": flag,
         "cases_ordered": cases, "supplier": supplier}
        for visit, store, badge, day, flag, cases, supplier in rows
    ])


@pytest.fixture
def new_sources(monkeypatch):
    monkeypatch.setattr(data_layer, "_current_week_label", lambda: "W41 2026")
    monkeypatch.setattr(data_layer, "_report_week_periods", lambda **kwargs: dict(WEEK_PERIODS))
    monkeypatch.setattr(sql_source, "load_share_visits", lambda *args, **kwargs: _share_visits())
    monkeypatch.setattr(sql_source, "load_order_visits", lambda *args, **kwargs: _order_visits())
    monkeypatch.setattr(data_layer, "_BRANDD_INPUTS", {})


def _legacy_summary(metric: str, weeks: list[str], value: float, **extra: object) -> pd.DataFrame:
    return pd.DataFrame([
        {"product": pd.NA, "fascia": "Convenience", "period": week, "period_label": WEEK_PERIODS[week],
         "metric": metric, "value": value, "source": "legacy", "chart_group": "summary", "tier": pd.NA,
         "sku": pd.NA, "region": pd.NA, "wow_delta": pd.NA, "wow_delta_label": pd.NA, **extra}
        for week in weeks
    ])


# --- sql_source -----------------------------------------------------------------------------

def test_latest_store_visits_carries_each_store_forward_to_its_next_visit() -> None:
    visits = _share_visits()
    w39 = sql_source.latest_store_visits(visits, date(2026, 9, 27))
    w40 = sql_source.latest_store_visits(visits, date(2026, 10, 4))
    assert set(w39["visit_id"]) == {"v1", "v3"}
    assert set(w40["visit_id"]) == {"v2", "v3", "v4"}


def test_share_snapshot_is_ratio_of_summed_facings_with_impulse_excluding_grocery_badges() -> None:
    impulse = sql_source.scope_visits(_share_visits(), channel_name="Convenience")
    snapshot = sql_source.share_snapshot(impulse, date(2026, 9, 27))
    assert (snapshot.numerator, snapshot.denominator, snapshot.stores) == (35.0, 150.0, 2)
    assert snapshot.value == pytest.approx(35 / 150)
    grocery = sql_source.scope_visits(_share_visits(), channel_name="Grocery")
    assert set(grocery["badge"]) == {"RETAILER_A"}
    assert sql_source.scope_visits(_share_visits(), channel_name="Convenience", badges=("bannerj",))["store_id"].unique().tolist() == ["A"]


def test_cases_snapshot_counts_orders_from_visits_in_the_week_with_canonical_supplier_names() -> None:
    impulse = sql_source.scope_visits(_order_visits(), channel_name="Convenience")
    w39 = sql_source.cases_snapshot(impulse, date(2026, 9, 27))
    w40 = sql_source.cases_snapshot(impulse, date(2026, 10, 4))
    assert (w39.total, w39.stores) == (15.0, 2)
    assert w39.by_supplier == {"WHOLESALERB CORK": 10.0, "SYSCO": 5.0}
    # Agreed 7 Oct: store B's W39 order is not carried into W40 (no visit that week).
    assert (w40.total, w40.stores) == (7.0, 1)
    assert w40.by_supplier == {"WHOLESALERB CORK": 7.0}
    assert sql_source.cases_snapshot(impulse, date(2026, 10, 11)).stores == 0


def test_cases_snapshot_counts_a_stores_latest_visit_once_per_week() -> None:
    visits = pd.concat([_order_visits(), _order_visits().iloc[[0]].assign(
        visit_id="o5", start_datetime=pd.Timestamp(2026, 9, 25), visit_date=date(2026, 9, 25), cases_ordered=4.0,
    )], ignore_index=True)
    impulse = sql_source.scope_visits(visits, channel_name="Convenience")
    w39 = sql_source.cases_snapshot(impulse, date(2026, 9, 27))
    assert (w39.total, w39.stores) == (9.0, 2)
    assert w39.by_supplier == {"WHOLESALERB CORK": 4.0, "SYSCO": 5.0}


def test_sql_matches_dataflow_scope_with_exact_id_joins_and_training_exclusion() -> None:
    sql = sql_source.share_of_space_sql()
    for project in sql_source.CLIENT_PROJECT_IDS:
        assert project in sql
    assert "u.[Email] LIKE '%@example.com'" in sql
    assert "ON ta.[Allocation_ID] = a.[OMNIISG1__Question_Allocation__c]" in sql
    assert "LEFT(qa.[Id], 15)" not in sql
    assert "TRAINING STORE" in sql
    assert ">= '20250101'" in sql and "?" not in sql
    dataflow = sql_source.dataflow_sql("f_Orders")
    assert "[dbFieldSystemReport_Snapshot].[dbo].[OMNIISG1__Answer__c]" in dataflow
    assert " [dbo]." not in dataflow.replace("[dbFieldSystemReport_Snapshot].[dbo].", "")


def test_extract_cache_falls_back_to_last_good_extract_when_sql_fails(monkeypatch, tmp_path) -> None:
    raw = pd.DataFrame([{
        "Visit_ID": "v1", "Store_ID": "A", "Store": "Bannerj", "Badge": "Bannerj", "LR_Code": "LR1",
        "Start_DateTime": datetime(2026, 9, 29, 10, 5), "Visit_Date": date(2026, 9, 29),
        "Total_Facings": Decimal("100.00"), "Client_Facings": Decimal("30.00"),
    }])
    monkeypatch.setattr(sql_source, "EXTRACT_CACHE_DIR", tmp_path)
    sql_source.clear_cache()
    monkeypatch.setattr(sql_source, "_query_frame", lambda sql, config: raw)
    live = sql_source.load_share_visits(sql_source.SqlSourceConfig())
    assert sql_source.extract_info(live)["mode"] == "live"

    def unavailable(sql, config):
        raise sql_source.SqlSourceError("VPN down")

    sql_source.clear_cache()
    monkeypatch.setattr(sql_source, "_query_frame", unavailable)
    monkeypatch.setattr(sql_source, "CACHE_TTL_SECONDS", 0)
    stale = sql_source.load_share_visits(sql_source.SqlSourceConfig())
    assert sql_source.extract_info(stale)["mode"] == "stale-extract"
    assert stale.loc[0, "client_facings"] == 30.0 and stale.loc[0, "visit_date"] == date(2026, 9, 29)

    sql_source.clear_cache()
    monkeypatch.setattr(sql_source, "STALE_EXTRACT_MAX_AGE_SECONDS", -1)
    with pytest.raises(sql_source.SqlSourceError):
        sql_source.load_share_visits(sql_source.SqlSourceConfig())
    sql_source.clear_cache()


# --- availability_source --------------------------------------------------------------------

def test_new_product_names_map_to_existing_legacy_labels() -> None:
    legacy = [
        "BRANDA SPORT RASBERRY 500ML (PMP/NON FLASHED)",
        "BRANDA ZERO ORIGINAL CAN PMP €1.50 330ML",
        "BRANDA SPORT COOL MINT 500ML NON FLASHED",
        "BRANDA SPORT COOL MINT 4PK 500ML",
        "BRANDB SUMMER FRUITS 500ML",
    ]
    mapping = availability_source.legacy_label_map(
        ["BRANDA SPORT RASPBERRY 500ML", "BRANDA ZERO ORIGINAL CAN 330ML", "BRANDA SPORT COOL MINT 500ML",
         "BRANDB SUMMER FRUITS 500ML", "BRANDB PINEAPPLE & PASSIONFRUIT NAS CONC 850ML"],
        legacy,
    )
    assert mapping == {
        "BRANDA SPORT RASPBERRY 500ML": "BRANDA SPORT RASBERRY 500ML (PMP/NON FLASHED)",
        "BRANDA ZERO ORIGINAL CAN 330ML": "BRANDA ZERO ORIGINAL CAN PMP €1.50 330ML",
        "BRANDA SPORT COOL MINT 500ML": "BRANDA SPORT COOL MINT 500ML NON FLASHED",
        "BRANDB SUMMER FRUITS 500ML": "BRANDB SUMMER FRUITS 500ML",
    }


def test_size_less_legacy_label_matches_only_when_unambiguous() -> None:
    legacy = ["BRANDB PINEAPPLE & PASSIONFRUIT NAS CONC", "BRANDA ENERGY CHERRY 380ML"]
    mapping = availability_source.legacy_label_map(
        ["BRANDB PINEAPPLE & PASSIONFRUIT NAS CONC 850ML", "BRANDA ENERGY CHERRY 500ML"], legacy,
    )
    assert mapping == {"BRANDB PINEAPPLE & PASSIONFRUIT NAS CONC 850ML": "BRANDB PINEAPPLE & PASSIONFRUIT NAS CONC"}
    ambiguous = availability_source.legacy_label_map(
        ["BRANDB BLACKCURRANT 500ML", "BRANDB BLACKCURRANT 850ML"], ["BRANDB BLACKCURRANT"],
    )
    assert ambiguous == {}


def test_legacy_spellings_differing_only_in_spacing_prefer_the_last_given() -> None:
    mapping = availability_source.legacy_label_map(
        ["BRANDA ENERGY CHERRY 900ML", "BRANDA SPORT ZERO ORANGE & PEACH 500ML"],
        ["BRANDA ENERGY CHERRY 900ML", "BRANDA SPORT ZERO ORANGE & PEACH 500ML NON FLASHED",
         "BRANDA ENERGY CHERRY  900ML", "BRANDA SPORT  ZERO ORANGE & PEACH 500ML NON FLASHED"],
    )
    assert mapping == {
        "BRANDA ENERGY CHERRY 900ML": "BRANDA ENERGY CHERRY  900ML",
        "BRANDA SPORT ZERO ORANGE & PEACH 500ML": "BRANDA SPORT  ZERO ORANGE & PEACH 500ML NON FLASHED",
    }


def test_availability_query_scopes_team_weeks_and_measure() -> None:
    tables = availability_source.filter_tables(
        channel_name="Convenience", weeks=["W40 2026", "W39 2026"], sections=["Drink Now"],
        store_filters={"badges": ["BANNERJ"], "rsm": []},
    )
    query = availability_source.distribution_query("tier", tables)
    assert 'TREATAS({"IMPULSE"}, \'d_Stores\'[Team])' in query
    assert "TREATAS({202639, 202640}, 'd_Calendar'[YearWeek])" in query
    assert 'TREATAS({"BANNERJ"}, \'d_Stores\'[Badge])' in query
    assert "[% Availability]" in query and "'d_Products'[Tier]" in query
    assert availability_source.week_label(availability_source.year_week("W1 2027")) == "W1 2027"


# --- data_layer hybrid routing -------------------------------------------------------------

def test_pre_cutover_weeks_stay_on_legacy_loader_without_touching_sql(monkeypatch) -> None:
    legacy = _legacy_summary("Share of Shelf %", ["W36 2026", "W37 2026"], 0.24, numerator=24.0, denominator=100.0)
    monkeypatch.setattr(data_layer, "_share_rows", lambda **kwargs: legacy)

    def forbidden(*args, **kwargs):
        raise AssertionError("SQL must not be queried for pre-cutover weeks")

    monkeypatch.setattr(sql_source, "load_share_visits", forbidden)
    rows = data_layer._hybrid_share_rows(
        access_token="t", config=CONFIG, filters=DashboardFilters(week=("W37 2026",)),
        channel_name="Convenience", channel_badges=[],
    )
    assert rows is legacy


def test_share_weeks_after_cutover_count_the_captures_taken_in_the_week(monkeypatch, new_sources) -> None:
    legacy = _legacy_summary("Share of Shelf %", ["W38 2026", "W39 2026", "W40 2026"], 0.24,
                             numerator=24.0, denominator=100.0)
    monkeypatch.setattr(data_layer, "_share_rows", lambda **kwargs: legacy)
    rows = data_layer._hybrid_share_rows(
        access_token="t", config=CONFIG, filters=DashboardFilters(week=("W40 2026",)),
        channel_name="Convenience", channel_badges=[],
    )
    values = dict(zip(rows["period"], rows["value"]))
    assert values["W38 2026"] == pytest.approx(0.24)
    assert values["W39 2026"] == pytest.approx(35 / 150)
    # Agreed 8 October 2026: only A was captured in W40; B's W39 capture does not carry into W40.
    assert values["W40 2026"] == pytest.approx(30 / 100)
    w40 = rows[rows["period"] == "W40 2026"].iloc[0]
    assert (w40["numerator"], w40["denominator"]) == (30.0, 100.0)
    assert w40["source"] == data_layer.SQL_SHARE_SOURCE and w40["period_label"] == "P10 2026"
    assert any(entry["code"] == "source-cutover" for entry in rows.attrs["source_diagnostics"])


def test_share_period_straddling_cutover_adds_its_legacy_weeks_to_the_field_system_captures(
    monkeypatch, new_sources,
) -> None:
    period_rows = pd.DataFrame([
        {"fascia": "Convenience", "period": "W41 2026", "period_label": "P10 2026", "metric": "Share of Shelf %",
         "value": 0.5, "numerator": 50.0, "denominator": 100.0, "comparison_role": "current",
         "comparison_for": "P10 2026", "chart_group": "summary", "source": "legacy"},
        {"fascia": "Convenience", "period": "W37 2026", "period_label": "P9 2026", "metric": "Share of Shelf %",
         "value": 0.25, "numerator": 25.0, "denominator": 100.0, "comparison_role": "previous",
         "comparison_for": "P10 2026", "chart_group": "summary", "source": "legacy"},
    ])
    weekly_rows = _legacy_summary("Share of Shelf %", ["W37 2026", "W38 2026"], 0.2, numerator=20.0, denominator=100.0)
    monkeypatch.setattr(data_layer, "_share_rows",
                        lambda **kwargs: period_rows if kwargs["filters"].period else weekly_rows)
    rows = data_layer._hybrid_share_rows(
        access_token="t", config=CONFIG, filters=DashboardFilters(period=("P10 2026",)),
        channel_name="Convenience", channel_badges=[],
    )
    current = rows[rows["comparison_role"] == "current"].iloc[0]
    # P10 = W38 on the legacy model (20 / 100) + the Field System captures from W39 (A 25 / 100 and 30 / 100, B 10 / 50).
    assert (current["numerator"], current["denominator"]) == (85.0, 350.0)
    assert current["value"] == pytest.approx(85 / 350)
    assert current["wow_delta"] == pytest.approx(85 / 350 - 0.25)
    assert rows[rows["comparison_role"] == "previous"].iloc[0]["value"] == 0.25


def test_sql_failure_keeps_legacy_weeks_and_reports_missing_new_weeks(monkeypatch, new_sources) -> None:
    legacy = _legacy_summary("Cases Transferred", ["W38 2026", "W39 2026"], 100.0)
    monkeypatch.setattr(data_layer, "_cases_rows", lambda **kwargs: legacy)

    def unavailable(*args, **kwargs):
        raise sql_source.SqlSourceError("Cannot reach Field System SQL")

    monkeypatch.setattr(sql_source, "load_order_visits", unavailable)
    rows = data_layer._hybrid_cases_rows(
        access_token="t", config=CONFIG, filters=DashboardFilters(week=("W39 2026",)),
        channel_name="Convenience", channel_badges=["BANNERJ"],
    )
    assert rows["period"].tolist() == ["W38 2026"]
    codes = {entry["code"] for entry in rows.attrs["source_diagnostics"]}
    assert "new-source-error" in codes


def test_cases_weekly_and_unsupported_rep_filter(monkeypatch, new_sources) -> None:
    legacy = _legacy_summary("Cases Transferred", ["W39 2026", "W40 2026"], 100.0)
    monkeypatch.setattr(data_layer, "_cases_rows", lambda **kwargs: legacy)
    rows = data_layer._hybrid_cases_rows(
        access_token="t", config=CONFIG, filters=DashboardFilters(week=("W40 2026",)),
        channel_name="Convenience", channel_badges=["BANNERJ"],
    )
    assert dict(zip(rows["period"], rows["value"])) == {"W39 2026": 15.0, "W40 2026": 7.0}

    rep_scoped = data_layer._hybrid_cases_rows(
        access_token="t", config=CONFIG, filters=DashboardFilters(week=("W40 2026",), rsm=("Casey",)),
        channel_name="Convenience", channel_badges=["BANNERJ"],
    )
    assert rep_scoped["period"].tolist() == []
    assert any(entry["code"] == "new-source-filter-unsupported" for entry in rep_scoped.attrs["source_diagnostics"])


def test_cases_detail_replaces_supplier_snapshot_and_current_year_trend(monkeypatch, new_sources) -> None:
    legacy = pd.DataFrame(
        [{"fascia": "Convenience", "period": "W40 2026", "period_label": "P10 2026", "metric": "Cases Transferred",
          "value": 999.0, "chart_group": "cases_top_suppliers", "supplier": "WHOLESALERB CORK", "source": "legacy"}]
        + [{"fascia": "Convenience", "period": f"W{week}", "period_label": "P10", "metric": "Cases Transferred",
            "value": float(week), "chart_group": "cases_rest_of_trade_trend", "tier": year, "source": "legacy"}
           for year in ("2025", "2026") for week in (38, 39, 40)]
    )
    monkeypatch.setattr(data_layer, "_cases_detail_rows", lambda **kwargs: legacy)
    rows = data_layer._hybrid_cases_detail_rows(
        access_token="t", config=CONFIG, filters=DashboardFilters(week=("W40 2026",)),
        channel_name="Convenience", channel_badges=["BANNERJ"],
    )
    top = rows[rows["chart_group"] == "cases_top_suppliers"]
    assert top[["supplier", "value"]].values.tolist() == [["WHOLESALERB CORK", 7.0]]
    trend = rows[rows["chart_group"] == "cases_rest_of_trade_trend"]
    current = dict(zip(trend.loc[trend["tier"] == "2026", "period"], trend.loc[trend["tier"] == "2026", "value"]))
    assert current == {"W38": 38.0, "W39": 5.0, "W40": 0.0}
    assert sorted(trend.loc[trend["tier"] == "2025", "value"]) == [38.0, 39.0, 40.0]


def test_distribution_tiers_splice_new_model_weeks_and_delta_across_cutover(monkeypatch, new_sources) -> None:
    legacy = pd.DataFrame([
        {"fascia": "Convenience", "period": week, "period_label": WEEK_PERIODS[week], "metric": "Distribution %",
         "value": value, "chart_group": "distribution_tier_trend", "tier": "Tier 1", "source": "legacy"}
        for week, value in (("W37 2026", 0.93), ("W38 2026", 0.94), ("W39 2026", 0.5))
    ])
    model = pd.DataFrame([
        {"YearWeek": 202639, "PeriodLabel": "P10 2026", "Tier": "Tier 1", "DistributionPct": 0.92},
        {"YearWeek": 202640, "PeriodLabel": "P10 2026", "Tier": "Tier 1", "DistributionPct": 0.912},
        {"YearWeek": 202640, "PeriodLabel": "P10 2026", "Tier": "Non Core", "DistributionPct": 0.15},
    ])
    monkeypatch.setattr(data_layer, "_distribution_tier_rows", lambda **kwargs: legacy)
    monkeypatch.setattr(data_layer, "execute_dax_query", lambda **kwargs: model)
    rows = data_layer._hybrid_distribution_tier_rows(
        access_token="t", config=CONFIG, dataset_id="distribution", channel_name="Convenience",
        filters=DashboardFilters(week=("W40 2026",)),
    )
    trend = rows[rows["chart_group"] == "distribution_tier_trend"].set_index("period")
    assert trend.loc["W39 2026", "value"] == pytest.approx(0.92)
    assert trend.loc["W39 2026", "wow_delta"] == pytest.approx(0.92 - 0.94)
    assert trend.loc["W40 2026", "wow_delta"] == pytest.approx(0.912 - 0.92)
    assert set(trend["tier"]) == {"Tier 1"}
    targets = rows[rows["chart_group"] == "distribution_tier_target"]
    assert set(targets["period"]) == {"W37 2026", "W38 2026", "W39 2026", "W40 2026"}
    assert set(targets["value"]) == {0.95}


def test_distribution_skus_after_cutover_keep_legacy_labels(monkeypatch, new_sources) -> None:
    legacy_label = "BRANDA SPORT RASBERRY 500ML (PMP/NON FLASHED)"
    legacy = pd.DataFrame([{
        "product": "Sport", "fascia": "Convenience", "period": "W38 2026", "period_label": "P10 2026",
        "metric": "Distribution %", "value": 0.9, "chart_group": "distribution_sku", "tier": "Tier 1",
        "sku": legacy_label, "source": "legacy",
    }])
    model = pd.DataFrame([{
        "YearWeek": 202640, "PeriodLabel": "P10 2026", "Brand": "Sport",
        "Product": "BRANDA SPORT RASPBERRY 500ML", "Tier": "Tier 1", "DistributionPct": 0.941,
    }])
    monkeypatch.setattr(data_layer, "_distribution_sku_rows", lambda **kwargs: legacy)
    monkeypatch.setattr(data_layer, "_distinct_values", lambda **kwargs: [legacy_label])
    monkeypatch.setattr(data_layer, "execute_dax_query", lambda **kwargs: model)
    rows = data_layer._hybrid_distribution_sku_rows(
        access_token="t", config=CONFIG, dataset_id="distribution", channel_name="Convenience",
        filters=DashboardFilters(week=("W40 2026",)),
    )
    assert rows["sku"].tolist() == [legacy_label, legacy_label]
    assert rows["period"].tolist() == ["W38 2026", "W40 2026"]


def test_mapped_sku_keeps_legacy_brand_so_each_label_is_one_series(monkeypatch, new_sources) -> None:
    legacy_label = "BRANDA SPORT  ZERO ORANGE & PEACH 500ML NON FLASHED"
    legacy = pd.DataFrame([{
        "product": "Sport", "fascia": "Convenience", "period": "W38 2026", "period_label": "P10 2026",
        "metric": "Distribution %", "value": 0.01, "chart_group": "distribution_sku", "tier": "Non Core",
        "sku": legacy_label, "source": "legacy",
    }])
    model = pd.DataFrame([{
        "YearWeek": 202640, "PeriodLabel": "P10 2026", "Brand": "Zero",
        "Product": "BRANDA SPORT ZERO ORANGE & PEACH 500ML", "Tier": "Non Core", "DistributionPct": 0.0098,
    }])
    monkeypatch.setattr(data_layer, "_distribution_sku_rows", lambda **kwargs: legacy)
    monkeypatch.setattr(data_layer, "_distinct_values", lambda **kwargs: [legacy_label])
    monkeypatch.setattr(data_layer, "execute_dax_query", lambda **kwargs: model)
    rows = data_layer._hybrid_distribution_sku_rows(
        access_token="t", config=CONFIG, dataset_id="distribution", channel_name="Convenience",
        filters=DashboardFilters(week=("W40 2026",)),
    )
    assert rows[["product", "sku"]].drop_duplicates().values.tolist() == [["Sport", legacy_label]]


def test_rsm_region_mapping_is_case_insensitive_and_one_to_one() -> None:
    assert availability_source.region_for_rsm("Casey Moore") == "DUBLIN"
    assert availability_source.region_for_rsm("Morgan Quinn") == "MIDLANDS"
    assert availability_source.region_for_rsm("Somebody Else") is None
    assert availability_source.rsms_for_regions(["west", "South"]) == ["Riley Vale", "Sasha Quinn"]


def test_tier1_by_region_after_cutover_comes_from_rsm_territories(monkeypatch, new_sources) -> None:
    model = pd.DataFrame([
        {"YearWeek": 202639, "PeriodLabel": "P10 2026", "RSM": "Casey Moore", "DistributionPct": 0.93},
        {"YearWeek": 202640, "PeriodLabel": "P10 2026", "RSM": "Casey Moore", "DistributionPct": 0.91},
        {"YearWeek": 202640, "PeriodLabel": "P10 2026", "RSM": "Sasha Quinn", "DistributionPct": 0.95},
        {"YearWeek": 202640, "PeriodLabel": "P10 2026", "RSM": "New Manager", "DistributionPct": 0.5},
    ])
    queries: list[str] = []

    def model_query(**kwargs):
        queries.append(kwargs["dax_query"])
        return model

    monkeypatch.setattr(data_layer, "execute_dax_query", model_query)
    rows = data_layer._hybrid_distribution_region_snapshot_rows(
        access_token="t", config=CONFIG, dataset_id="distribution", channel_name="Convenience",
        filters=DashboardFilters(week=("W40 2026",)),
    )
    by_region = rows.set_index("region")
    assert set(by_region.index) == {"DUBLIN", "WEST"}
    assert by_region.loc["DUBLIN", "value"] == pytest.approx(0.91)
    assert by_region.loc["DUBLIN", "wow_delta"] == pytest.approx(-0.02)
    assert pd.isna(by_region.loc["WEST", "wow_delta"])
    assert set(rows["period"]) == {"W40 2026"} and set(rows["metric"]) == {"Distribution Tier 1 %"}
    assert 'TREATAS({"Tier 1"}, \'d_Products\'[Tier])' in queries[0] and "'d_Stores'[RSM]" in queries[0]
    assert "TREATAS({202639, 202640}, 'd_Calendar'[YearWeek])" in queries[0]
    assert any(entry["code"] == "region-rsm-unmapped" for entry in rows.attrs["source_diagnostics"])

    monkeypatch.setattr(data_layer, "execute_dax_query", model_query)
    data_layer._hybrid_distribution_region_snapshot_rows(
        access_token="t", config=CONFIG, dataset_id="distribution", channel_name="Convenience",
        filters=DashboardFilters(week=("W40 2026",), region=("WEST",)),
    )
    assert 'TREATAS({"Sasha Quinn"}, \'d_Stores\'[RSM])' in queries[-1]


def _store_rsms(monkeypatch) -> None:
    # The model's store list, by LR code (its Store_ID is the Field System store number, not the SQL store id).
    stores = pd.DataFrame([
        {"Store_ID": "STO1", "Vendor Code": "LRA", "RSM": "Casey Moore"},
        {"Store_ID": "STO2", "Vendor Code": "lrb ", "RSM": "Riley Vale"},
        {"Store_ID": "STO3", "Vendor Code": "LRC", "RSM": "Casey Moore"},
    ])
    monkeypatch.setattr(data_layer, "_execute_metadata_query", lambda **kwargs: stores)


def test_space_by_region_after_cutover_sums_facings_of_the_captures_taken_in_the_week(monkeypatch, new_sources) -> None:
    _store_rsms(monkeypatch)
    rows = data_layer._hybrid_share_region_bridge_rows(
        access_token="t", config=CONFIG, filters=DashboardFilters(week=("W40 2026",)),
        channel_name="Convenience", channel_badges=[], controls=pd.DataFrame(),
    )
    w40 = rows[rows["period"] == "W40 2026"].set_index("region")
    assert set(rows["chart_group"]) == {"share_region_snapshot"}
    assert (w40.loc["DUBLIN", "numerator"], w40.loc["DUBLIN", "denominator"]) == (30.0, 100.0)
    assert w40.loc["DUBLIN", "wow_delta"] == pytest.approx(0.30 - 0.25)
    # B was captured in W39 only, so the South has no W40 figure (no carry).
    assert "SOUTH" not in w40.index
    assert set(rows["period"]) == {"W39 2026", "W40 2026"}


def test_region_filter_after_cutover_scopes_regions_and_space_summary(monkeypatch, new_sources) -> None:
    _store_rsms(monkeypatch)
    rows = data_layer._hybrid_share_region_bridge_rows(
        access_token="t", config=CONFIG, filters=DashboardFilters(week=("W40 2026",), region=("DUBLIN",)),
        channel_name="Convenience", channel_badges=[], controls=pd.DataFrame(),
    )
    assert set(rows.loc[rows["chart_group"] == "share_region_snapshot", "region"]) == {"DUBLIN"}
    summary = rows[rows["chart_group"] == "summary"].set_index("period")
    assert summary.loc["W39 2026", "value"] == pytest.approx(0.25)
    assert summary.loc["W40 2026", "value"] == pytest.approx(0.30)


def test_period_regional_views_after_cutover_stay_reported_unavailable() -> None:
    controls = pd.DataFrame([{"period": "W41 2026", "period_label": "P10 2026"}])
    rows = data_layer._hybrid_share_region_bridge_rows(
        access_token="t", config=CONFIG, filters=DashboardFilters(period=("P10 2026",)),
        channel_name="Convenience", channel_badges=[], controls=controls,
    )
    assert rows.empty
    assert rows.attrs["source_diagnostics"][0]["code"] == "new-source-region-unavailable"


def test_lock_signature_carries_the_distribution_rules_version() -> None:
    before = DashboardFilters(week=("W38 2026",))
    after = DashboardFilters(week=("W40 2026",))
    rules = f"rules:{data_layer.DISTRIBUTION_RULES_VERSION}"
    # Pre-cutover locks are rebuilt too: the BRANDD rule restates legacy weeks.
    assert data_layer._distribution_lock_source_variant(CONFIG, before) == rules
    assert data_layer._distribution_lock_source_variant(CONFIG, after).startswith("availability:")
    assert data_layer._distribution_lock_source_variant(CONFIG, after).endswith(rules)
    assert data_layer._distribution_lock_source_variant(CONFIG, DashboardFilters()) == ""
    unchanged = data_layer._distribution_week_lock_signature(channel_name="Convenience", dataset_id="d", filters=before)
    assert unchanged == data_layer._distribution_week_lock_signature(
        channel_name="Convenience", dataset_id="d", filters=before, source_variant="",
    )


def test_blank_cutover_disables_hybrid_routing(monkeypatch) -> None:
    legacy = _legacy_summary("Cases Transferred", ["W40 2026"], 100.0)
    monkeypatch.setattr(data_layer, "_cases_rows", lambda **kwargs: legacy)
    config = PowerBIConfig(workspace_id="w", core_dataset_id="d", new_source_cutover_week="")
    rows = data_layer._hybrid_cases_rows(
        access_token="t", config=config, filters=DashboardFilters(week=("W40 2026",)),
        channel_name="Convenience", channel_badges=["BANNERJ"],
    )
    assert rows is legacy


def test_no_week_selected_still_fills_post_cutover_distribution(monkeypatch, new_sources) -> None:
    # Regression: legacy Distribution stops at W38, so new-source weeks must come from the report
    # calendar; otherwise the default (no week) view showed n/a for every Distribution value.
    legacy = pd.DataFrame([
        {"fascia": "Convenience", "period": week, "period_label": WEEK_PERIODS[week], "metric": "Distribution %",
         "value": value, "chart_group": "distribution_tier_trend", "tier": "Tier 1", "source": "legacy"}
        for week, value in (("W37 2026", 0.93), ("W38 2026", 0.94))
    ])
    model = pd.DataFrame([
        {"YearWeek": 202639, "PeriodLabel": "P10 2026", "Tier": "Tier 1", "DistributionPct": 0.92},
        {"YearWeek": 202640, "PeriodLabel": "P10 2026", "Tier": "Tier 1", "DistributionPct": 0.912},
    ])
    queried: list[str] = []

    def model_query(**kwargs):
        queried.append(kwargs["dax_query"])
        return model

    monkeypatch.setattr(data_layer, "_distribution_tier_rows", lambda **kwargs: legacy)
    monkeypatch.setattr(data_layer, "execute_dax_query", model_query)
    rows = data_layer._hybrid_distribution_tier_rows(
        access_token="t", config=CONFIG, dataset_id="distribution", channel_name="Convenience",
        filters=DashboardFilters(),
    )
    trend = rows[rows["chart_group"] == "distribution_tier_trend"].set_index("period")
    assert trend.loc["W39 2026", "value"] == pytest.approx(0.92)
    assert trend.loc["W40 2026", "value"] == pytest.approx(0.912)
    assert "TREATAS({202639, 202640, 202641}, 'd_Calendar'[YearWeek])" in queried[0]


def test_no_week_selected_share_and_cases_cover_cutover_to_today(monkeypatch, new_sources) -> None:
    monkeypatch.setattr(data_layer, "_share_rows", lambda **kwargs: _legacy_summary(
        "Share of Shelf %", ["W37 2026"], 0.24, numerator=24.0, denominator=100.0))
    monkeypatch.setattr(data_layer, "_cases_rows", lambda **kwargs: _legacy_summary("Cases Transferred", ["W37 2026"], 100.0))
    share = data_layer._hybrid_share_rows(access_token="t", config=CONFIG, filters=DashboardFilters(),
                                          channel_name="Convenience", channel_badges=[])
    cases = data_layer._hybrid_cases_rows(access_token="t", config=CONFIG, filters=DashboardFilters(),
                                          channel_name="Convenience", channel_badges=["BANNERJ"])
    # Space has no W41 point: nothing was captured in W41 yet (no carry of earlier captures).
    assert share["period"].tolist() == ["W37 2026", "W39 2026", "W40 2026"]
    assert dict(zip(cases["period"], cases["value"])) == {
        "W37 2026": 100.0, "W39 2026": 15.0, "W40 2026": 7.0,
    }


def test_latest_complete_week_is_the_week_before_the_current_one() -> None:
    assert data_layer.latest_complete_week_label(date(2026, 10, 5)) == "W40 2026"
    assert data_layer.latest_complete_week_label(date(2026, 10, 11)) == "W40 2026"
    assert data_layer.latest_complete_week_label(date(2026, 10, 12)) == "W41 2026"
    assert data_layer.latest_complete_week_label(date(2027, 1, 4)) == "W53 2026"


def test_links_without_week_or_period_open_on_last_complete_week() -> None:
    import streamlit_app

    options = ["W39 2026", "W40 2026", "W41 2026"]
    assert streamlit_app._default_week_selection(options, [], [], "W40 2026") == ["W40 2026"]
    assert streamlit_app._default_week_selection(options, ["W39 2026"], [], "W40 2026") == ["W39 2026"]
    assert streamlit_app._default_week_selection(options, [], ["P10 2026"], "W40 2026") == []
    assert streamlit_app._default_week_selection(["W38 2026"], [], [], "W40 2026") == []


# --- Tier 3 product-list correction ---------------------------------------------------------

EXCLUDED_850ML = "NOT ('d_Products'[Product] IN {\"BRANDB PINEAPPLE & PASSIONFRUIT NAS CONC 850ML\"})"


def test_tier_queries_leave_out_the_misclassified_brandb_850ml_concentrate(monkeypatch, new_sources) -> None:
    tier_scoped = availability_source.filter_tables(
        channel_name="Convenience", weeks=["W40 2026"], sections=["Drink Now"], tier_scoped=True,
    )
    tier_filtered = availability_source.filter_tables(channel_name="Convenience", weeks=["W40 2026"], tiers=["Tier 3"])
    brand = availability_source.filter_tables(channel_name="Convenience", weeks=["W40 2026"])
    assert any(EXCLUDED_850ML in table for table in tier_scoped)
    assert any(EXCLUDED_850ML in table for table in tier_filtered)
    assert not any(EXCLUDED_850ML in table for table in brand)
    assert availability_source.corrected_tier("Brandb Pineapple & Passionfruit  NAS Conc 850ML", "Tier 3") == "Non Core"
    assert availability_source.corrected_tier("BRANDB PINEAPPLE & PASSIONFRUIT 500ML", "Tier 3") == "Tier 3"

    queried: list[str] = []

    def model_query(**kwargs):
        queried.append(kwargs["dax_query"])
        return pd.DataFrame([{"YearWeek": 202640, "PeriodLabel": "P10 2026", "Tier": "Tier 3", "DistributionPct": 0.558}])

    monkeypatch.setattr(data_layer, "_distribution_tier_rows",
                        lambda **kwargs: pd.DataFrame(columns=data_layer.TIDY_ROW_COLUMNS))
    monkeypatch.setattr(data_layer, "execute_dax_query", model_query)
    data_layer._hybrid_distribution_tier_rows(
        access_token="t", config=CONFIG, dataset_id="distribution", channel_name="Convenience",
        filters=DashboardFilters(week=("W40 2026",)),
    )
    assert EXCLUDED_850ML in queried[0]

    sku = data_layer._availability_sku_rows(pd.DataFrame([{
        "period": "W40 2026", "period_label": "P10 2026", "value": 0.2, "Brand": "Brandb",
        "Product": "BRANDB PINEAPPLE & PASSIONFRUIT NAS CONC 850ML", "Tier": "Tier 3",
    }]), channel_name="Convenience", legacy_labels=[])
    assert sku["tier"].tolist() == ["Non Core"]


# --- Coverage (completed / scheduled calls) -------------------------------------------------

def _scheduled_visits() -> pd.DataFrame:
    rows = [
        ("A", date(2026, 9, 22), "Complete"),
        ("A", date(2026, 9, 22), "Not Made"),
        ("B", date(2026, 9, 23), "Not Made"),
        ("C", date(2026, 9, 24), "Complete"),
        ("A", date(2026, 9, 29), "Complete"),
        ("B", date(2026, 9, 30), "Incomplete"),
        ("D", date(2026, 10, 1), "Complete"),
        ("B", date(2026, 9, 15), "Complete"),
    ]
    badges = {"A": "BANNERJ", "B": "RETAILERC", "C": "RETAILER_A", "D": "BANNERL"}
    frame = pd.DataFrame([
        {"visit_id": f"v{number}", "store_id": store, "store": f"STORE {store}", "badge": badges[store],
         "lr_code": "NA", "start_datetime": pd.Timestamp(day), "visit_date": day, "status": status}
        for number, (store, day, status) in enumerate(rows)
    ])
    frame["iso_week"] = frame["visit_date"].map(sql_source.iso_week_label)
    return frame


def test_coverage_snapshot_counts_each_store_day_once_within_the_selected_weeks() -> None:
    impulse = sql_source.scope_visits(_scheduled_visits(), channel_name="Convenience")
    w39 = sql_source.coverage_snapshot(impulse, ["W39 2026"])
    assert (w39.completed_visits, w39.scheduled_visits, w39.stores_visited, w39.stores_scheduled) == (1, 2, 1, 2)
    to_date = sql_source.coverage_snapshot(impulse, ["W39 2026", "W40 2026"])
    assert (to_date.completed_visits, to_date.scheduled_visits) == (3, 5)
    assert (to_date.stores_visited, to_date.stores_scheduled) == (2, 3)
    assert to_date.value == pytest.approx(0.6)
    assert sql_source.coverage_snapshot(impulse, ["W45 2026"]).value is None


def test_coverage_after_cutover_is_period_to_date_completed_over_scheduled(monkeypatch, new_sources) -> None:
    # Regression: post-cutover Coverage read the retired legacy model (42 visits in W39) and showed n/a.
    monkeypatch.setattr(sql_source, "load_scheduled_visits", lambda *args, **kwargs: _scheduled_visits())
    legacy = _legacy_summary("Coverage %", ["W38 2026", "W39 2026", "W40 2026"], 0.9)
    monkeypatch.setattr(data_layer, "_coverage_rows", lambda **kwargs: legacy)
    rows = data_layer._hybrid_coverage_rows(
        access_token="t", config=CONFIG, filters=DashboardFilters(week=("W40 2026",)),
        channel_name="Convenience", channel_badges=[],
    )
    coverage = rows[rows["metric"] == "Coverage %"].set_index("period")["value"]
    assert coverage.to_dict() == {"W38 2026": 0.9, "W39 2026": pytest.approx(0.5), "W40 2026": pytest.approx(0.6)}
    w40 = rows[rows["period"] == "W40 2026"].set_index("metric")["value"]
    assert [w40[name] for name in data_layer.COVERAGE_SUPPORT_METRICS.values()] == [3, 5, 2, 3]
    assert set(rows.loc[rows["period"] == "W40 2026", "chart_group"]) == {"summary"}

    rep_scoped = data_layer._hybrid_coverage_rows(
        access_token="t", config=CONFIG, filters=DashboardFilters(week=("W40 2026",), rsm=("Casey",)),
        channel_name="Convenience", channel_badges=[],
    )
    assert rep_scoped["period"].tolist() == ["W38 2026"]
    assert any(entry["code"] == "new-source-filter-unsupported" for entry in rep_scoped.attrs["source_diagnostics"])


def test_coverage_period_after_cutover_sits_on_the_period_end_week(monkeypatch, new_sources) -> None:
    monkeypatch.setattr(sql_source, "load_scheduled_visits", lambda *args, **kwargs: _scheduled_visits())
    legacy = pd.concat([
        _legacy_summary("Coverage %", ["W37 2026"], 0.95),
        _legacy_summary("Coverage %", ["W41 2026"], 0.04),
    ], ignore_index=True)
    monkeypatch.setattr(data_layer, "_coverage_rows", lambda **kwargs: legacy)
    rows = data_layer._hybrid_coverage_rows(
        access_token="t", config=CONFIG, filters=DashboardFilters(period=("P10 2026",)),
        channel_name="Convenience", channel_badges=[],
    )
    coverage = rows[rows["metric"] == "Coverage %"].set_index("period_label")
    assert coverage.loc["P9 2026", "value"] == 0.95
    assert coverage.loc["P10 2026", "value"] == pytest.approx(0.6)
    assert coverage.loc["P10 2026", "period"] == "W45 2026"


# --- BRANDD on the off-licence universe -------------------------------------------------------

def _legacy_brandd_raw() -> pd.DataFrame:
    return pd.DataFrame([
        ("a1", "LR1", "BANNERJ", "Convenience", "2026-09-01", "Stocked", "Not stocked", "Not stocked"),
        ("a2", "LR2", "RETAILERC", "WholesalerB", None, "Not stocked", "Not stocked", "Not stocked"),
        ("a3", "LR3", "BANNERJ", "Convenience", "2026-09-15", "Stocked", "Stocked", "Stocked"),
        ("a4", "LR4", "BANNERL", "Convenience", None, "Not stocked", "Not stocked", "Not stocked"),
        ("a5", "LR5", "BANNERJ", "Convenience", "2026-09-25", "Stocked", "Stocked", "Stocked"),
        ("g1", "LR9", "RETAILER_A", "Grocery", "2026-09-10", "Stocked", "Stocked", "Stocked"),
    ], columns=["Store ID", "Vendor Code", "Badge", "Channel", "Last Check", "Lemon", "Grapefruit", "Peach"])


def _legacy_brandd_facts() -> pd.DataFrame:
    visits = [
        ("a1", "2026-09-01", (1, 0, 0)),
        ("a1", "2026-09-10", (0, 0, 0)),  # nothing captured: the 1 Sep capture stands, as in the BRANDD report
        ("a3", "2026-09-15", (1, 1, 1)),
        ("a4", "2026-09-12", (0, 0, 0)),
        ("a5", "2026-09-25", (1, 1, 1)),
        ("g1", "2026-09-10", (1, 1, 1)),
    ]
    return pd.DataFrame([
        {"Store ID": store, "Visit Date": day, "Product": f"BRANDD {flavour} 330ML", "Availability": available}
        for store, day, flags in visits
        for flavour, available in zip(("LEMON", "GRAPEFRUIT", "PEACH"), flags)
    ])


def _brandd_checks() -> pd.DataFrame:
    rows = [
        ("c1", "s3", "LR3", "BANNERJ", date(2026, 9, 22), "NO", ""),
        ("c2", "s1", "LR1", "BANNERJ", date(2026, 9, 23), "YES", "BRANDD GRAPEFRUIT 330ML"),
        ("c3", "s7", "LR7", "BANNERM", date(2026, 9, 23), "YES", "BRANDD PEACH 330ML"),
    ]
    return pd.DataFrame([
        {"visit_id": visit, "store_id": store, "store": f"STORE {store}", "badge": badge, "lr_code": lr,
         "start_datetime": pd.Timestamp(day) + pd.Timedelta(hours=10), "visit_date": day,
         "capturing": capturing, "flavours": flavours}
        for visit, store, lr, badge, day, capturing, flavours in rows
    ])


def _store_off_licence() -> pd.DataFrame:
    return pd.DataFrame([
        {"store_id": "s4", "badge": "BANNERL", "lr_code": "LR4", "off_licence": "NO"},
        {"store_id": "s6", "badge": "BANNERJ", "lr_code": "LR6", "off_licence": "YES"},
        {"store_id": "s8", "badge": "RETAILER_A", "lr_code": "LR8", "off_licence": "YES"},
    ])


def test_brandd_is_latest_positive_capture_over_off_licence_stores() -> None:
    import brandd

    legacy = brandd.standardize_legacy_stores(_legacy_brandd_raw())
    legacy_checks = brandd.standardize_legacy_checks(_legacy_brandd_facts(), legacy)
    empty = pd.DataFrame()
    w38 = brandd.off_licence_snapshot(legacy=legacy, legacy_checks=legacy_checks, checks=empty, stores=empty,
                                        channel_name="Convenience", as_of=date(2026, 9, 20))
    # Legacy week: the report's five Impulse stores; LR5's capture (25 Sep) is not visible yet.
    assert w38.universe == 5
    assert (w38.rate("LEMON"), w38.rate("GRAPEFRUIT"), w38.rate("PEACH")) == (2 / 5, 1 / 5, 1 / 5)
    assert w38.brand_rate == pytest.approx(4 / 15)

    w39 = brandd.off_licence_snapshot(legacy=legacy, legacy_checks=legacy_checks, checks=_brandd_checks(),
                                        stores=_store_off_licence(), channel_name="Convenience",
                                        as_of=date(2026, 9, 27))
    # LR4 recorded "no off-licence", LR6 one; LR7 stocks Peach so it joins. LR3's "capturing = No" leaves its
    # 15 Sep capture in place; LR1's newer Field System capture (Grapefruit only) replaces its legacy Lemon.
    assert (w39.universe, w39.rechecked) == (6, 2)
    assert w39.stocked == {"LEMON": 2, "GRAPEFRUIT": 3, "PEACH": 3}

    retailerc = brandd.off_licence_snapshot(legacy=legacy, legacy_checks=legacy_checks, checks=_brandd_checks(),
                                           stores=_store_off_licence(), channel_name="Convenience",
                                           as_of=date(2026, 9, 27), badges=["RETAILERC"])
    assert (retailerc.universe, retailerc.brand_rate) == (1, 0.0)

    # The report's own statuses are the same captures, valid once every report check date has passed.
    late = date(2026, 9, 30)
    from_report = brandd.off_licence_snapshot(legacy=legacy, legacy_checks=brandd.report_checks(legacy),
                                                checks=empty, stores=empty, channel_name="Convenience", as_of=late)
    from_visits = brandd.off_licence_snapshot(legacy=legacy, legacy_checks=legacy_checks, checks=empty,
                                                stores=empty, channel_name="Convenience", as_of=late)
    assert from_report.stocked == from_visits.stocked == {"LEMON": 3, "GRAPEFRUIT": 2, "PEACH": 2}


def _brandd_backend(monkeypatch, legacy_rows: pd.DataFrame, model: pd.DataFrame) -> None:
    import brandd

    def dax(**kwargs):
        if kwargs["dax_query"] == brandd.LEGACY_CHECKS_QUERY:
            return _legacy_brandd_facts()
        if kwargs["dataset_id"] == CONFIG.brandd_dataset_id:
            return _legacy_brandd_raw()
        return model

    monkeypatch.setattr(data_layer, "_distribution_sku_rows", lambda **kwargs: legacy_rows)
    monkeypatch.setattr(data_layer, "_distribution_brand_rows",
                        lambda **kwargs: pd.DataFrame(columns=data_layer.TIDY_ROW_COLUMNS))
    monkeypatch.setattr(data_layer, "_distinct_values", lambda **kwargs: ["BRANDD Lemon 330ML"])
    monkeypatch.setattr(data_layer, "execute_dax_query", dax)
    monkeypatch.setattr(sql_source, "load_brandd_checks", lambda *args, **kwargs: _brandd_checks())
    monkeypatch.setattr(sql_source, "load_store_off_licence", lambda *args, **kwargs: _store_off_licence())


def test_brandd_every_week_uses_the_off_licence_basis(monkeypatch, new_sources) -> None:
    # Regression: legacy weeks read 49-64% (stockists only) and new weeks every store asked (17-27%).
    legacy = pd.DataFrame([{
        "product": "BRANDD", "fascia": "Convenience", "period": "W38 2026", "period_label": "P10 2026",
        "metric": "Distribution %", "value": 0.64, "chart_group": "distribution_sku", "tier": "BRANDD",
        "sku": "BRANDD Lemon 330ML", "source": "legacy",
    }])
    model = pd.DataFrame([
        {"YearWeek": 202639, "PeriodLabel": "P10 2026", "Brand": "BRANDD", "Product": "BRANDD LEMON 330ML",
         "Tier": "BRANDD", "DistributionPct": 0.27},
        {"YearWeek": 202639, "PeriodLabel": "P10 2026", "Brand": "Sport", "Product": "BRANDA SPORT ORANGE 500ML",
         "Tier": "Tier 1", "DistributionPct": 0.9},
    ])
    _brandd_backend(monkeypatch, legacy, model)
    filters = DashboardFilters(week=("W39 2026",))
    rows = data_layer._hybrid_distribution_sku_rows(
        access_token="t", config=CONFIG, dataset_id="distribution", channel_name="Convenience", filters=filters,
    )
    lemon = rows[rows["sku"] == "BRANDD Lemon 330ML"].set_index("period")
    assert lemon.loc["W38 2026", "value"] == pytest.approx(2 / 5)
    assert lemon.loc["W39 2026", "value"] == pytest.approx(2 / 6)
    assert set(lemon["source"]) == {data_layer.BRANDD_SOURCE}
    assert rows.loc[rows["product"] == "Sport", "value"].tolist() == [0.9]

    brand = data_layer._hybrid_distribution_brand_rows(
        access_token="t", config=CONFIG, dataset_id="distribution", channel_name="Convenience", filters=filters,
    )
    assert brand.set_index("product").loc["BRANDD", "value"] == pytest.approx(8 / 18)

    period = data_layer._hybrid_distribution_sku_rows(
        access_token="t", config=CONFIG, dataset_id="distribution", channel_name="Convenience",
        filters=DashboardFilters(period=("P10 2026",)),
    )
    assert period.set_index("sku").loc["BRANDD Lemon 330ML", "value"] == pytest.approx((2 / 5 + 2 / 6) / 2)

    rep_scoped = data_layer._hybrid_distribution_sku_rows(
        access_token="t", config=CONFIG, dataset_id="distribution", channel_name="Convenience",
        filters=DashboardFilters(week=("W39 2026",), rsm=("Casey Moore",)),
    )
    assert rep_scoped.loc[rep_scoped["product"] == "BRANDD"].empty
    assert any(entry["code"] == "brandd-filter-unsupported" for entry in rep_scoped.attrs["source_diagnostics"])
