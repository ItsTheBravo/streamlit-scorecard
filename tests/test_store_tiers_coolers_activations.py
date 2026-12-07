from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import availability_source
import data_layer
import sql_source
import store_tiers
from data_layer import DashboardFilters, PowerBIConfig

CONFIG = PowerBIConfig(workspace_id="workspace", core_dataset_id="distribution", reference_profile="impulse-w37")
WEEK_PERIODS = {f"W{week} 2026": ("P9 2026" if week <= 37 else "P10 2026") for week in range(30, 46)}
NEW_MODEL = availability_source.DEFAULT_AVAILABILITY_DATASET_ID


@pytest.fixture
def calendar(monkeypatch):
    monkeypatch.setattr(data_layer, "_current_week_label", lambda: "W41 2026")
    monkeypatch.setattr(data_layer, "_report_week_periods", lambda **kwargs: dict(WEEK_PERIODS))


def _cooler_visits() -> pd.DataFrame:
    rows = [
        ("v1", "A", date(2026, 9, 22), "8ft", "S1", "LR1"),
        ("v2", "A", date(2026, 9, 30), "12ft", "S1", "LR1"),   # latest answer on or before the anchor wins
        ("v3", "A", date(2026, 10, 6), "16ft", "S1", "LR1"),   # after the anchor: ignored
        ("v4", "B", date(2026, 9, 23), "20ft", "S2", " lr2"),
        ("v5", "C", date(2026, 10, 5), "12ft", "S3", "NA"),    # first audited after the anchor: uses that answer (no LR code)
        ("v6", "D", date(2026, 9, 24), "10ft", "S4", "LR4"),   # no tier for this size
        ("v7", "E", date(2026, 9, 25), "6ft", "S5", "LR5"),
    ]
    return pd.DataFrame([
        {"visit_id": visit, "store_id": store, "store": f"STORE {store}", "badge": "BANNERJ", "lr_code": code,
         "start_datetime": pd.Timestamp(day), "visit_date": day, "cooler_size": size, "pfs_ref": ref}
        for visit, store, day, size, ref, code in rows
    ])


def _blocks() -> store_tiers.StoreTierBlocks:
    return store_tiers.store_tiers_as_of(_cooler_visits(), date(2026, 10, 4))


# --- store tiers ------------------------------------------------------------------------------

def test_main_cooler_size_maps_to_store_tier_and_unknown_sizes_fail_loudly() -> None:
    sizes = ("4ft", "6ft", "8ft", "12ft", "16ft", "20ft", "24ft+")
    assert [store_tiers.store_tier(size) for size in sizes] == [1, 1, 1, 2, 3, 3, 3]
    with pytest.raises(ValueError, match="10ft"):
        store_tiers.store_tier("10ft")


def test_store_tiers_take_the_latest_answer_on_or_before_the_anchor() -> None:
    blocks = _blocks()
    assert blocks.tiers == {"A": 2, "B": 3, "C": 2, "E": 1}
    assert (blocks.backfilled, blocks.unmapped_sizes) == (1, ("10ft",))
    assert blocks.eligible_store_ids(2) == ["A", "B", "C"]
    assert blocks.eligible_store_ids(3) == ["B"]
    assert blocks.eligible_pfs_refs(2) == ["S1", "S2", "S3"]
    # The Client Availability model matches stores by LR code; C has none, so the model cannot measure it.
    assert blocks.eligible_lr_codes(2) == ["LR1", "LR2"]
    assert blocks.eligible_lr_codes(3) == ["LR2"]
    assert blocks.store_mix() == {1: .25, 2: .5, 3: .25}
    strict = store_tiers.store_tiers_as_of(_cooler_visits(), date(2026, 10, 4), backfill=False)
    assert strict.tiers == {"A": 2, "B": 3, "E": 1}


def test_new_model_tier_2_and_3_queries_are_limited_to_eligible_stores() -> None:
    partitions = availability_source.tier_block_partitions({2: ["LR1", "LR2", "LR3"], 3: ["LR2"]})
    assert len(partitions) == 3
    unrestricted = " ".join(partitions[0])
    assert "'d_Stores'[Vendor Code]" not in unrestricted
    assert ("NOT ('d_Products'[Section] = \"Drink Now\" && 'd_Products'[Tier] IN {\"Tier 2\", \"Tier 3\"})"
            in unrestricted)
    # The misfiled 850ml concentrate (model Tier 3, reported as Non Core) stays in every store.
    assert "BRANDB PINEAPPLE & PASSIONFRUIT NAS CONC 850ML" in unrestricted
    assert 'TREATAS({"Tier 2"}, \'d_Products\'[Tier])' in partitions[1]
    assert 'TREATAS({"LR1", "LR2", "LR3"}, \'d_Stores\'[Vendor Code])' in partitions[1]
    assert 'TREATAS({"LR2"}, \'d_Stores\'[Vendor Code])' in partitions[2]
    # Regression (12 October 2026): the model's Store_ID became the Field System store number, so a filter on the SQL
    # extract's store ids measured Tier 2 and 3 in no store.
    assert "'d_Stores'[Store_ID]" not in " ".join(table for partition in partitions for table in partition)
    assert data_layer._new_tier_block_partitions(_blocks())[1][-1] == 'TREATAS({"LR1", "LR2"}, \'d_Stores\'[Vendor Code])'
    # No eligible store: the tier is left unmeasured rather than measured everywhere.
    assert len(availability_source.tier_block_partitions({2: ["LR1"], 3: []})) == 2


def test_legacy_weeks_use_the_same_stores_through_their_pfs_refs() -> None:
    partitions = data_layer._legacy_tier_block_partitions(_blocks())
    assert "'dim_Visits'[Store Ref No]" not in " ".join(partitions[0])
    assert partitions[1][-1] == 'TREATAS({"S1", "S2", "S3"}, \'dim_Visits\'[Store Ref No])'
    assert partitions[2][-1] == 'TREATAS({"S2"}, \'dim_Visits\'[Store Ref No])'
    assert data_layer._legacy_tier_block_partitions(None) == [[]]


def test_brand_recombines_stocked_over_checked_across_store_blocks() -> None:
    raw = pd.DataFrame([
        {"YearWeek": 202640, "PeriodLabel": "P10 2026", "Brand": "BrandX", "Available": 90, "Possible": 100},
        {"YearWeek": 202640, "PeriodLabel": "P10 2026", "Brand": "BrandX", "Available": 10, "Possible": 50},
    ])
    combined = data_layer._combine_counts(raw, ["YearWeek", "PeriodLabel", "Brand"])
    assert combined.iloc[0]["DistributionPct"] == pytest.approx(100 / 150)  # not the mean of 90% and 20%


def test_tier_blocks_apply_to_impulse_only_and_degrade_with_a_warning(monkeypatch) -> None:
    filters = DashboardFilters(week=("W40 2026",))
    assert data_layer._store_tier_blocks(access_token="t", config=CONFIG, filters=filters, channel_name="Grocery") == (None, [])
    blocks, diagnostics = data_layer._store_tier_blocks(
        access_token="t", config=CONFIG, filters=filters, channel_name="Convenience",
    )  # SQL is unavailable in unit tests
    assert blocks is None and [item["code"] for item in diagnostics] == ["store-tier-blocks-unavailable"]
    monkeypatch.setattr(sql_source, "load_cooler_sizes", lambda *args, **kwargs: _cooler_visits())
    blocks, diagnostics = data_layer._store_tier_blocks(
        access_token="t", config=CONFIG, filters=filters, channel_name="Convenience",
    )
    assert blocks.as_of == date(2026, 10, 4)
    assert [item["code"] for item in diagnostics] == ["store-tier-blocks", "store-tier-size-unmapped"]


def _tier_from_query(query: str) -> str | None:
    for tier in ("Tier 2", "Tier 3"):
        if f'TREATAS({{"{tier}"}}' in query:
            return tier
    return None


def test_tier_trend_restates_legacy_and_new_weeks_with_one_store_mapping(monkeypatch, calendar) -> None:
    monkeypatch.setattr(sql_source, "load_cooler_sizes", lambda *args, **kwargs: _cooler_visits())
    queries: list[tuple[str, str]] = []
    legacy_values = {None: .94, "Tier 2": .80, "Tier 3": .70}
    new_values = {None: .91, "Tier 2": .733, "Tier 3": .622}

    def dax(**kwargs):
        dataset, query = kwargs["dataset_id"], kwargs["dax_query"]
        queries.append((dataset, query))
        tier = _tier_from_query(query)
        if dataset == NEW_MODEL:
            return pd.DataFrame([
                {"YearWeek": week, "PeriodLabel": "P10 2026", "Tier": tier or "Tier 1", "DistributionPct": new_values[tier]}
                for week in (202639, 202640)
            ])
        return pd.DataFrame([{"Week & Year": "W38 2026", "Period Name": "P10", "Tier": tier or "Tier 1",
                              "DistributionPct": legacy_values[tier]}])

    monkeypatch.setattr(data_layer, "execute_dax_query", dax)
    rows = data_layer._hybrid_distribution_tier_rows(
        access_token="t", config=CONFIG, dataset_id="distribution", channel_name="Convenience",
        filters=DashboardFilters(week=("W40 2026",)),
    )
    trend = rows[rows["chart_group"] == "distribution_tier_trend"].pivot_table(index="tier", columns="period", values="value")
    assert trend.loc["Tier 2", "W38 2026"] == pytest.approx(.80)
    assert trend.loc["Tier 2", "W40 2026"] == pytest.approx(.733)
    assert trend.loc["Tier 1", "W40 2026"] == pytest.approx(.91)
    legacy = {(_tier_from_query(query)): query for dataset, query in queries if dataset == "distribution"}
    new = {(_tier_from_query(query)): query for dataset, query in queries if dataset == NEW_MODEL}
    assert "Store Ref No" not in legacy[None] and "'d_Stores'[Vendor Code]" not in new[None]
    # S3 answered only after the report week (5 Oct), so it takes no tier in the W40 report (no W41 data).
    assert 'TREATAS({"S1", "S2"}, \'dim_Visits\'[Store Ref No])' in legacy["Tier 2"]
    assert 'TREATAS({"S2"}, \'dim_Visits\'[Store Ref No])' in legacy["Tier 3"]
    # The new model matches the same stores by LR code (A is LR1, B LR2).
    assert 'TREATAS({"LR1", "LR2"}, \'d_Stores\'[Vendor Code])' in new["Tier 2"]
    assert 'TREATAS({"LR2"}, \'d_Stores\'[Vendor Code])' in new["Tier 3"]
    assert not any("'d_Stores'[Store_ID]" in query for query in new.values())
    codes = [item["code"] for item in rows.attrs["source_diagnostics"]]
    assert codes.count("store-tier-blocks") == 1


def test_legacy_brand_rows_sum_counts_across_blocks(monkeypatch) -> None:
    queries: list[str] = []

    def dax(**kwargs):
        queries.append(kwargs["dax_query"])
        tier = _tier_from_query(kwargs["dax_query"])
        available, possible = {None: (90, 100), "Tier 2": (10, 50), "Tier 3": (0, 0)}[tier]
        return pd.DataFrame([{"Week & Year": "W38 2026", "Period Name": "P10", "Brand": "BrandX",
                              "Available": available, "Possible": possible}])

    monkeypatch.setattr(data_layer, "execute_dax_query", dax)
    rows = data_layer._distribution_brand_rows(
        access_token="t", config=CONFIG, dataset_id="distribution", channel_name="Convenience",
        filters=DashboardFilters(week=("W38 2026",)), tier_blocks=_blocks(),
    )
    assert rows.set_index("period").loc["W38 2026", "value"] == pytest.approx(100 / 150)
    assert all(data_layer.DISTRIBUTION_POSSIBLE_AS_OF_MEASURE in query for query in queries)
    assert rows["source"].str.endswith(":store-tier-blocks").all()


# --- core range labels and live store mix -------------------------------------------------------

def test_core_range_tiers_map_tier_1_to_8ft_and_follow_the_product_master() -> None:
    import chart_builder
    import core_range_spec as spec
    from w37_rendering import CORE_GROUPS

    assert spec.TIER_COOLER_SIZE == {"Tier 1": "8ft", "Tier 2": "12ft", "Tier 3": "16ft+"}
    assert spec.CORE_RANGE_TIER_TARGETS == {"8ft": .95, "12ft": .80, "16ft+": .75}
    sizes = {item.sku: item.cooler_tier for item in spec.CORE_RANGE_SPEC}
    assert {sizes[sku] for sku in spec.TIER_1_ORDERED_SKUS} == {"8ft"}
    assert {sizes[sku] for sku in spec.TIER_3_ORDERED_SKUS} == {"16ft+"}
    assert sizes["BRANDA WILD BERRY 500ML NON FLASHED"] == "16ft+"
    assert "BRANDA ENERGY CHERRY 500ML" in spec.TIER_2_ORDERED_SKUS
    assert {"BRANDA ALERT ORIGINAL CAN 500ML", "BRANDA ALERT BLUE RUSH CAN 500ML"} <= set(spec.TIER_3_ORDERED_SKUS)
    spec.validate_tier_assignments()
    assert [group["skus"] for group in CORE_GROUPS] == [
        spec.TIER_1_ORDERED_SKUS, spec.TIER_2_ORDERED_SKUS, spec.TIER_3_ORDERED_SKUS,
    ]
    frame = pd.DataFrame([
        {"chart_group": "distribution_sku", "metric": "Distribution %", "tier": tier, "sku": f"SKU {tier}",
         "period": "W40 2026", "value": .9, "product": "Energy"}
        for tier in ("Tier 1", "Tier 2", "Tier 3")
    ] + [
        {"chart_group": "distribution_tier_trend", "metric": "Distribution %", "tier": tier, "sku": None,
         "period": "W40 2026", "value": .9, "product": None}
        for tier in ("Tier 1", "Tier 2", "Tier 3")
    ])
    table = chart_builder._core_range_context_table(frame)
    assert dict(zip(table["Tier"], table["Cooler Size"])) == {"Tier 1": "8ft", "Tier 2": "12ft", "Tier 3": "16ft+"}


def _special(frame: pd.DataFrame, mode: str, chart_type: str = "kpi_number") -> dict:
    from w37_rendering import special_payload
    return special_payload(frame, {"render_mode": mode, "chart_type": chart_type, "as_of_label": "W40 2026"},
                           embed=lambda path, limit: "data:image/png;base64,")


def _mix_rows() -> pd.DataFrame:
    note = "Store mix: main cooler size audit, 974 stores as of 04 Oct 2026"
    return pd.DataFrame([
        {"metric": data_layer.STORE_TIER_MIX_METRIC, "chart_group": "store_tier_mix", "tier": tier, "value": share,
         "period": "W40 2026", "mix_note": note}
        for tier, share in (("Tier 1", .082), ("Tier 2", .494), ("Tier 3", .424))
    ])


def test_core_range_page_uses_the_live_store_mix_when_available() -> None:
    base = pd.DataFrame(columns=["metric", "chart_group", "tier", "value", "period"])
    reference = _special(base, "core_range_guide", "core_range_grid")
    assert [group["share"] for group in reference["groups"]] == ["13%", "56%", "30%"]
    assert reference["mix_note"] == "Reference range and store mix: W37 2026"
    live = _special(_mix_rows(), "core_range_guide", "core_range_grid")
    assert [group["share"] for group in live["groups"]] == ["8%", "49%", "42%"]
    assert live["mix_note"].startswith("Store mix: main cooler size audit") and live["reference_only"] is False


# --- secondary coolers in store (audit) --------------------------------------------------------

def _secondary_visits() -> pd.DataFrame:
    rows = [
        ("c1", "A", "BANNERJ", date(2026, 9, 22), "YES", "Max 450"),
        ("c2", "A", "BANNERJ", date(2026, 9, 29), "YES", "Energy - Slim 105;Store owned cooler"),
        ("c3", "B", "RETAILERC", date(2026, 9, 30), "YES", "Max 900;Mandarin  - Slim 105"),
        ("c4", "C", "BANNERL", date(2026, 9, 28), "NO", ""),
        ("c5", "D", "BANNERJ", date(2026, 10, 6), "YES", "Max 700"),
        ("c6", "E", "RETAILER_A", date(2026, 9, 29), "YES", "Max 1000"),
    ]
    return pd.DataFrame([
        {"visit_id": visit, "store_id": store, "store": f"STORE {store}", "badge": badge, "lr_code": "NA",
         "start_datetime": pd.Timestamp(day), "visit_date": day, "has_secondary": answer, "cooler_types": types}
        for visit, store, badge, day, answer, types in rows
    ])


def test_secondary_cooler_types_are_split_and_tidied() -> None:
    assert sql_source.secondary_cooler_types("Energy - Slim 105;Mandarin  - Slim 105;Energy - Slim 105") == [
        "Energy - Slim 105", "Mandarin - Slim 105",
    ]
    assert sql_source.secondary_cooler_types(None) == []


def test_coolers_in_store_count_each_stores_latest_audit_without_store_owned() -> None:
    impulse = sql_source.scope_visits(_secondary_visits(), channel_name="Convenience")
    snapshot = sql_source.secondary_coolers_snapshot(impulse, date(2026, 10, 4))
    assert snapshot.counts == {"Energy - Slim 105": 1, "Mandarin - Slim 105": 1, "Max 900": 1}
    assert (snapshot.stores_audited, snapshot.stores_with_secondary, snapshot.store_owned) == (3, 2, 1)


def test_coolers_page_reads_the_audit_from_the_cutover_and_legacy_before(monkeypatch, calendar) -> None:
    legacy = pd.DataFrame([{"tier": "Slim 105", "value": 118.0, "chart_group": "secondary_coolers_type"}])
    monkeypatch.setattr(data_layer, "_secondary_coolers_rows", lambda **kwargs: legacy)
    monkeypatch.setattr(sql_source, "load_secondary_coolers", lambda *args, **kwargs: _secondary_visits())
    rows = data_layer._hybrid_secondary_coolers_rows(
        access_token="t", config=CONFIG, filters=DashboardFilters(week=("W40 2026",)), channel_name="Convenience",
    )
    assert dict(zip(rows["tier"], rows["value"])) == {"Energy - Slim 105": 1.0, "Mandarin - Slim 105": 1.0, "Max 900": 1.0}
    assert rows["source"].eq(data_layer.SQL_COOLERS_SOURCE).all()
    assert "2 of 3 stores audited" in rows["estate_note"].iloc[0] and "1 store-owned" in rows["estate_note"].iloc[0]
    before = data_layer._hybrid_secondary_coolers_rows(
        access_token="t", config=CONFIG, filters=DashboardFilters(week=("W37 2026",)), channel_name="Convenience",
    )
    assert before is legacy


