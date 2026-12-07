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
from data_layer import DashboardFilters, PowerBIConfig

CONFIG = PowerBIConfig(workspace_id="workspace", core_dataset_id="distribution", reference_profile="impulse-w37")
EXCLUDED_850 = "BRANDB PINEAPPLE & PASSIONFRUIT NAS CONC 850ML"
PRODUCTS = pd.DataFrame([
    {"Product": "P1", "Brand": "Energy", "Section": "Drink Now", "Tier": "Tier 1"},
    {"Product": "P2", "Brand": "Energy", "Section": "Drink Now", "Tier": "Tier 2"},
    {"Product": EXCLUDED_850, "Brand": "Brandb", "Section": "Drink Now", "Tier": "Tier 3"},
])


def _plan_rows() -> pd.DataFrame:
    rows = [
        ("S1", "IMPULSE", "Shay Ferris", "Casey Moore", "RetailerC"),
        ("s2 ", "IMPULSE", "Dale Mercer", "Riley Vale", "Bannerj"),
        ("S3", "IMPULSE", "Dale Mercer", "Casey Moore", "Bannerj"),
        ("S4", "IMPULSE", "Dale Mercer", "Casey Moore", "Bannerl"),     # no audit in either system
        ("S5", "IMPULSE", "Bootcamp", "Sasha Quinn", "Bannerj"),      # Bootcamp RBM: left out
        ("S6", "GROCERY", "Max Holt", "Sasha Quinn", "RetailerA"),  # another team
        ("S1", "IMPULSE", "Shay Ferris", "Casey Moore", "RetailerC"),  # duplicate row
        (None, "IMPULSE", "Dale Mercer", "Riley Vale", "Bannerj"),      # no PFS ref
    ]
    return pd.DataFrame([
        {"Freq": "WEEKLY", "Code": f"LR{number}", "Name": f"Store {number}", "Badge": badge, "SM": "Rep",
         "RTM": "Manager", "RSM": rsm, "RBM": rbm, "PFS REF": pfs, "TEAM": team}
        for number, (pfs, team, rbm, rsm, badge) in enumerate(rows, 1)
    ])


def _universe() -> journey_plan.StoreUniverse:
    return journey_plan.universe_from_frame(_plan_rows(), channel="Convenience", label="P10 2026 journey plan",
                                            source="test")


def test_universe_is_the_journey_plan_team_without_the_bootcamp_rbm() -> None:
    universe = _universe()
    assert universe.pfs_refs == ["S1", "S2", "S3", "S4"]
    assert universe.excluded == {"Bootcamp RBM": 1, "blank PFS ref": 1, "duplicate rows": 1}
    assert universe.summary() == ("P10 2026 journey plan: 4 Convenience stores "
                                  "(1 Bootcamp RBM, 1 blank PFS ref, 1 duplicate rows left out)")
    with pytest.raises(journey_plan.JourneyPlanError, match="TEAM"):
        journey_plan.universe_from_frame(_plan_rows().drop(columns=["TEAM"]), channel="Convenience", label="x", source="x")


def test_latest_period_workbook_is_found_and_read(tmp_path, monkeypatch) -> None:
    root = tmp_path / "journey-plans"
    for period in ("P9 2026", "P10 2026"):
        (root / period).mkdir(parents=True)
    _plan_rows().to_excel(root / "P10 2026" / "P10 Provisional Journey Plan.xlsx", sheet_name="Uniques", index=False)
    (root / "P9 2026" / "P9 Provisional Journey Plan.xlsx").write_bytes(b"not read")
    monkeypatch.setattr(journey_plan, "JOURNEY_PLAN_DIR", root)
    universe = journey_plan.load_universe("Convenience")
    assert universe.label == "P10 2026 journey plan" and universe.pfs_refs == ["S1", "S2", "S3", "S4"]
    # Grocery's journey-plan stores are the Coverage denominator (7 October 2026); Distribution stays Impulse-only.
    assert journey_plan.load_universe("Grocery").pfs_refs == ["S6"]
    assert journey_plan.load_universe("Retail") is None
    monkeypatch.setattr(journey_plan, "JOURNEY_PLAN_DIR", tmp_path / "missing")
    with pytest.raises(journey_plan.JourneyPlanError, match="No journey plan workbook"):
        journey_plan.load_universe("Convenience")


def _snapshot() -> pd.DataFrame:
    rows = [
        ("S1", "P1", 1, 1), ("S1", "P2", 1, 1),
        ("S2", "P1", 0, 1), ("S2", "P2", 1, 1),
        ("S3", "P1", 1, 1), ("S3", "P2", 1, 1), ("S3", EXCLUDED_850, 1, 1),
        ("S9", "P1", 1, 1),  # PFS store outside the universe
    ]
    frame = pd.DataFrame(rows, columns=["Pfs", "Product", "Available", "Possible"])
    return frame.merge(PRODUCTS, on="Product")[carry_forward.SNAPSHOT_COLUMNS]


def test_legacy_snapshot_is_keyed_by_pfs_ref_on_the_new_product_list() -> None:
    legacy = pd.DataFrame([
        {"Store Ref No": "s1", "Products": "P1", "Brand": "BRANDA", "Available": 1, "Possible": 1},
        {"Store Ref No": "S2 ", "Products": "P1", "Brand": "BRANDA", "Available": 0, "Possible": 1},
        {"Store Ref No": "S1", "Products": "OLD ONLY PRODUCT", "Brand": "OTHER", "Available": 1, "Possible": 1},
    ])
    snapshot, stats = carry_forward.map_legacy_snapshot(legacy, PRODUCTS)
    # Stores need no Field System record; the legacy brand is replaced by the new product list's.
    assert snapshot[["Pfs", "Product", "Brand", "Available", "Possible"]].values.tolist() == [
        ["S1", "P1", "Energy", 1, 1], ["S2", "P1", "Energy", 0, 1],
    ]
    assert stats == {"legacy_stores": 2, "unmapped_products": ["OLD ONLY PRODUCT"]}


def test_complement_counts_cover_universe_stores_without_a_field_system_audit() -> None:
    population = _universe().stores
    every = {"P1", "P2", EXCLUDED_850}
    audited = {202639: {"S1": every}, 202640: {"S1": every, "s2": every}}
    eligible = {2: ["S1", "S3"], 3: []}
    brand, carried = carry_forward.complement_counts(_snapshot(), population, audited, group_by="brand", eligible=eligible)
    counts = {(row.YearWeek, row.Brand): (row.Available, row.Possible) for row in brand.itertuples()}
    # W39: S2 and S3 carry (S2 is not a Tier 2 store; the 850ml stays everywhere; S9 is not in the universe).
    assert counts == {(202639, "Energy"): (2, 3), (202639, "Brandb"): (1, 1),
                      (202640, "Energy"): (2, 2), (202640, "Brandb"): (1, 1)}
    assert carried == {202639: {"S2", "S3"}, 202640: {"S3"}}
    tiers, _ = carry_forward.complement_counts(
        _snapshot(), population, audited, group_by="tier", sections=["Drink Now"], tier_scoped=True, eligible=eligible,
    )
    assert {(row.YearWeek, row.Tier): (row.Available, row.Possible) for row in tiers.itertuples()} == {
        (202639, "Tier 1"): (1, 2), (202639, "Tier 2"): (1, 1), (202640, "Tier 1"): (1, 1), (202640, "Tier 2"): (1, 1),
    }
    regions, _ = carry_forward.complement_counts(
        _snapshot(), population, audited, group_by="rsm", tiers=["Tier 1"], store_filters={"rsm": ["Casey Moore"]},
    )
    assert regions[["YearWeek", "RSM", "Available", "Possible"]].values.tolist() == [
        [202639, "Casey Moore", 1, 1], [202640, "Casey Moore", 1, 1],
    ]
    bannerj, _ = carry_forward.complement_counts(_snapshot(), population, audited, group_by="brand",
                                             store_filters={"badges": ["BANNERJ"]})
    assert set(bannerj["YearWeek"]) == {202639, 202640}


def test_a_partial_field_system_visit_keeps_pfs_results_for_the_products_it_did_not_check() -> None:
    # Regression: a store whose only Field System call was a BrandX-project visit lost every other PFS result.
    sku, carried = carry_forward.complement_counts(
        _snapshot(), _universe().stores, {202640: {"S3": {"p1"}}}, group_by="sku",
    )
    # S3's P1 comes from its Field System visit; its P2 and 850ml stay on PFS alongside S1 and S2.
    assert dict(zip(sku["Product"], sku["Possible"])) == {"P1": 2, "P2": 3, EXCLUDED_850: 1}
    assert carried == {202640: {"S1", "S2", "S3"}}
    energy, _ = carry_forward.complement_counts(_snapshot(), _universe().stores, {202640: {"S3": {"P1"}}},
                                                group_by="brand")
    # Energy: S1 2/2 and S2 1/2 on PFS, S3's P2 1/1 on PFS (its P1 is on Field System).
    assert energy.set_index("Brand").loc["Energy", ["Available", "Possible"]].tolist() == [4, 5]


def test_new_brand_x_multipacks_stay_out_of_the_brand_figure_only() -> None:
    multipack = "BRAND_X MANGO AND LEMON ENERGY DRINK 4 X 335ML"
    assert multipack in availability_source.BRAND_EXCLUDED_PRODUCTS
    brand = availability_source.filter_tables(channel_name="Convenience", weeks=["W40 2026"], brand_scoped=True)
    sku = availability_source.filter_tables(channel_name="Convenience", weeks=["W40 2026"])
    assert any(multipack in table and "NOT ('d_Products'[Product] IN" in table for table in brand)
    assert not any(multipack in table for table in sku)
    snapshot = pd.concat([_snapshot(), pd.DataFrame([
        {"Pfs": "S3", "Product": multipack, "Brand": "BrandX", "Section": "Drink Later", "Tier": "Tier 2",
         "Available": 0, "Possible": 1},
    ])], ignore_index=True)
    population = _universe().stores
    brand_rows, _ = carry_forward.complement_counts(snapshot, population, {202640: {}}, group_by="brand")
    sku_rows, _ = carry_forward.complement_counts(snapshot, population, {202640: {}}, group_by="sku")
    assert "BrandX" not in set(brand_rows["Brand"]) and multipack in set(sku_rows["Product"])


def test_legacy_carry_query_reads_each_stores_full_history() -> None:
    # Regression: the weekly legacy as-of only sees stores audited in that week (663 of 1,481 in W38).
    query = data_layer._legacy_carry_query(
        brand_filter="TREATAS({\"Energy\"}, 'dim_Products'[Brand])", cutoff=date(2026, 9, 20), channel_name="Convenience",
    )
    assert "FILTER(ALL('dim_Calendar'[Date]), 'dim_Calendar'[Date] <= DATE(2026, 9, 20))" in query
    assert "TREATAS({\"CONVENIENCE\"}, 'dim_Visits'[Group])" in query and "Week & Year" not in query


def _model_counts(query: str) -> pd.DataFrame:
    rows = [
        (202639, "ENERGY", 1, 2),   # S1 only (the model's labels are upper case since 9 October 2026)
        (202640, "ENERGY", 1, 4),   # S1 and S2 (S2's first Field System audit is lower)
    ]
    return pd.DataFrame([
        {"YearWeek": week, "PeriodLabel": "P10 2026", "Brand": brand, "Available": available, "Possible": possible,
         "DistributionPct": available / possible}
        for week, brand, available, possible in rows
    ])


def test_new_model_weeks_measure_every_universe_store(monkeypatch, real_carry_forward, real_store_universe) -> None:
    monkeypatch.setattr(data_layer, "_current_week_label", lambda: "W41 2026")
    monkeypatch.setattr(journey_plan, "load_universe", lambda channel, path=None: _universe())
    monkeypatch.setattr(data_layer, "_legacy_carry_snapshot", lambda **kwargs: (_snapshot(), date(2026, 9, 20), {}))
    survey_products = pd.DataFrame([
        {"Survey_ID": "AUDIT", "Product": product, "Possible": 1} for product in ("P1", "P2", EXCLUDED_850)
    ] + [{"Survey_ID": "BRAND_X", "Product": "P1", "Possible": 1}])
    # The model keys stores by LR code (its store list was rebuilt from Field System on 9 October 2026): S1 is LR1,
    # S2 LR2 and S3 LR3 on the journey plan.
    audited = pd.DataFrame([
        {"Vendor Code": code, "Survey_ID": survey, "YearWeek": week, "PeriodLabel": "P10 2026", "Possible": 2}
        for week, stores in ((202639, (("LR1", "AUDIT"),)), (202640, (("LR1", "AUDIT"), (" lr2", "AUDIT"), ("LR3", "BRAND_X"))))
        for code, survey in stores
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
    # W39: model S1 1/2 + PFS S2 (P1 0/1, P2 1/1) and S3 (2/2) -> 4/6. W40: model 1/4 + PFS S3 P2 only (its BrandX
    # visit checked P1) 1/1 -> 2/5.
    assert values[("W39 2026", "Energy")] == pytest.approx(4 / 6)
    assert values[("W40 2026", "Energy")] == pytest.approx(2 / 5)
    universe_filter = "TREATAS({\"LR1\", \"LR2\", \"LR3\", \"LR4\"}, 'd_Stores'[Vendor Code])"
    # Every model query stays inside the universe; the like-for-like restatement re-reads only the stores first
    # audited in Field System in W40 (S2, and S3 through its BrandX visit).
    assert all("'d_Stores'[Vendor Code])" in query for query in model) and any(universe_filter in query for query in model)
    assert any("TREATAS({\"LR2\", \"LR3\"}, 'd_Stores'[Vendor Code])" in query for query in model)
    assert any(universe_filter in query and "'f_Availability'[Survey_ID], 'd_Calendar'[YearWeek]" in query
               for query in metadata)
    notes = frame.attrs["source_diagnostics"]
    assert [item["code"] for item in notes] == ["legacy-carry-forward", "distribution-like-for-like"]
    message = notes[0]["message"]
    assert "P10 2026 journey plan: 4 Convenience stores" in message and "to 20 Sep 2026" in message
    assert ("W39 1 Field System + 2 PFS (1 never audited); "
            "W40 3 Field System (1 also keep PFS results for products not yet checked) + 0 PFS (1 never audited)") in message


def test_legacy_weeks_take_every_universe_stores_latest_audit(monkeypatch, real_store_universe) -> None:
    # Regression: legacy weeks listed only the stores audited that week, so the store base changed week to week.
    monkeypatch.setattr(journey_plan, "load_universe", lambda channel, path=None: _universe())
    queries: list[str] = []

    def dax(**kwargs):
        queries.append(kwargs["dax_query"])
        return pd.DataFrame([{"Week & Year": "W38 2026", "Period Name": "P10", "Tier": "Tier 1", "DistributionPct": .9}])

    monkeypatch.setattr(data_layer, "execute_dax_query", dax)
    data_layer._distribution_tier_rows(
        access_token="t", config=CONFIG, dataset_id="distribution", channel_name="Convenience",
        filters=DashboardFilters(week=("W38 2026",)), tier_blocks=None,
    )
    query = queries[0]
    assert "TREATAS({\"S1\", \"S2\", \"S3\", \"S4\"}, 'dim_Visits'[Store Ref No])" in query
    assert ("CALCULATETABLE ( SUMMARIZE ( 'dim_Visits', 'dim_Visits'[Store ID] ), REMOVEFILTERS ( 'dim_Calendar' ) )"
            in query)
    queries.clear()
    data_layer._distribution_tier_rows(
        access_token="t", config=CONFIG, dataset_id="distribution", channel_name="Grocery",
        filters=DashboardFilters(week=("W38 2026",)), tier_blocks=None,
    )
    assert "Store Ref No" not in queries[0] and "REMOVEFILTERS ( 'dim_Calendar' ) )" not in queries[0]
    diagnostics = data_layer._store_universe_diagnostics(CONFIG, "Convenience")
    assert [item["code"] for item in diagnostics] == ["store-universe"]


def test_missing_journey_plan_falls_back_with_a_warning(monkeypatch, real_store_universe) -> None:
    assert data_layer._store_universe(CONFIG, "Convenience") is None
    diagnostics = data_layer._store_universe_diagnostics(CONFIG, "Convenience")
    assert [(item["code"], item["status"]) for item in diagnostics] == [("store-universe-unavailable", "warning")]
    assert data_layer._legacy_store_scope(CONFIG, "Convenience") == ([], "context")
    variant = data_layer._distribution_lock_source_variant(CONFIG, DashboardFilters(week=("W40 2026",)), "Convenience")
    monkeypatch.setattr(journey_plan, "load_universe", lambda channel, path=None: _universe())
    assert data_layer._distribution_lock_source_variant(
        CONFIG, DashboardFilters(week=("W40 2026",)), "Convenience",
    ) == variant.replace(f"rules:{data_layer.DISTRIBUTION_RULES_VERSION}",
                         f"rules:{data_layer.DISTRIBUTION_RULES_VERSION}:universe:{_universe().digest}")


def test_carry_forward_failure_keeps_the_model_weeks_with_a_warning(monkeypatch, real_carry_forward) -> None:
    def broken(**kwargs):
        raise RuntimeError("legacy model offline")

    monkeypatch.setattr(data_layer, "_current_week_label", lambda: "W41 2026")
    monkeypatch.setattr(data_layer, "_legacy_carry_snapshot", broken)
    monkeypatch.setattr(data_layer, "execute_dax_query", lambda **kwargs: _model_counts(kwargs["dax_query"]))
    frame = data_layer._availability_frame(
        access_token="t", config=CONFIG, filters=DashboardFilters(), channel_name="Convenience",
        weeks=["W39 2026", "W40 2026"], group_by="brand",
    )
    assert {(row.period, row.Brand): row.value for row in frame.itertuples()} == {
        ("W39 2026", "Energy"): pytest.approx(.5), ("W40 2026", "Energy"): pytest.approx(.25),
    }
    assert [item["code"] for item in frame.attrs["source_diagnostics"]] == ["legacy-carry-forward-unavailable"]
    assert data_layer._carry_forward_context(
        access_token="t", config=CONFIG, channel_name="Grocery", weeks=["W40 2026"],
    ) == (None, [])
    assert data_layer._carry_forward_context(
        access_token="t", config=CONFIG, channel_name="Convenience", weeks=["W38 2026"],
    ) == (None, [])
