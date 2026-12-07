"""Regression (12 October 2026): on 9 October 2026 the Data Team rebuilt the Client Availability model's store list
from Field System. 'd_Stores'[Pfs Ref] and [SM Owner] were dropped and Store_ID became the Field System store number,
so every Distribution query failed (HTTP 400) and W39-W41 were left out of the W41 scorecard; Tier 2 / 3 eligibility
and regional Space would have matched no store by Store_ID. Stores are matched by LR code. The rebuild also upper-cased
the model's Brand / Section / Tier / RSM labels, which split each brand, tier and RSM into two groups."""
from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import availability_source
import data_layer
import journey_plan
from data_layer import DashboardFilters
from test_store_universe_and_carry_forward import CONFIG, _plan_rows, _universe

DROPPED_COLUMNS = ("'d_Stores'[Pfs Ref]", "'d_Stores'[SM Owner]")
UNIVERSE = 'TREATAS({"LR1", "LR2"}, \'d_Stores\'[Vendor Code])'


def test_no_model_query_reads_the_columns_the_rebuilt_store_list_dropped() -> None:
    tables = availability_source.filter_tables(
        channel_name="Convenience", weeks=["W40 2026", "W41 2026"], window_weeks=4, store_universe=["LR1", "LR2"],
        store_filters={"rtm": ["X"], "rbm": ["Y"], "rsm": ["Z"], "badges": ["BANNERJ"], "store_codes": ["LR1"]},
    )
    partitions = availability_source.tier_block_partitions({2: ["LR1"], 3: ["LR2"]})
    counts = [availability_source.availability_counts_query(group, tables + extra)
              for group in ("tier", "brand", "sku", "rsm") for extra in partitions]
    distribution = availability_source.distribution_query("brand", tables)
    surveys = availability_source.audited_surveys_query("Convenience", ["W41 2026"], ["LR1"], window_weeks=4)
    queries = [*counts, distribution, surveys, availability_source.STORE_RSM_QUERY]
    assert not [query for query in queries if any(column in query for column in DROPPED_COLUMNS)]
    assert all(UNIVERSE in query for query in [*counts, distribution])
    assert all('TREATAS({"LR1"}, \'d_Stores\'[Vendor Code])' in query for query in [*counts, distribution, surveys])
    assert "'d_Stores'[Vendor Code], 'f_Availability'[Survey_ID]" in surveys
    assert "'d_Stores'[Vendor Code], 'd_Stores'[RSM]" in availability_source.STORE_RSM_QUERY
    # The SM filter has no model column: data_layer translates it, never passes it through.
    with pytest.raises(ValueError, match="sm"):
        availability_source.filter_tables(channel_name="Convenience", weeks=["W41 2026"], store_filters={"sm": []})


def test_journey_plan_stores_translate_between_pfs_refs_and_lr_codes() -> None:
    universe = _universe()
    assert universe.lr_codes == ["LR1", "LR2", "LR3", "LR4"]
    assert data_layer._model_store_codes(universe.stores, ["s2 ", "S3", "S9"]) == ["LR2", "LR3"]
    # Without a journey plan the keys already are the model's LR codes.
    assert data_layer._model_store_codes(None, ["LR7", ""]) == ["LR7"]
    rows = pd.DataFrame({"Vendor Code": [" lr2", "LR9", "NA"], "Survey_ID": ["AUDIT"] * 3})
    assert data_layer._keyed_by_pfs(rows, universe.stores)["Pfs Ref"].tolist() == ["S2", "LR9", ""]
    # Rows already keyed by PFS ref pass through unchanged.
    old = pd.DataFrame({"Pfs Ref": ["S1"], "Survey_ID": ["AUDIT"]})
    assert data_layer._keyed_by_pfs(old, universe.stores).equals(old)
    assert journey_plan.normalize_code(pd.NA) == "" and journey_plan.normalize_code(" na ") == ""


def test_the_sm_filter_reaches_the_model_as_the_journey_plan_stores_lr_codes(monkeypatch, real_store_universe) -> None:
    plan = _plan_rows()
    plan.loc[plan["PFS REF"].eq("S3"), "SM"] = "Other Rep"
    universe = journey_plan.universe_from_frame(plan, channel="Convenience", label="P10 2026 journey plan",
                                                source="test")
    monkeypatch.setattr(journey_plan, "load_universe", lambda channel, path=None: universe)
    queries: list[str] = []
    monkeypatch.setattr(data_layer, "execute_dax_query",
                        lambda **kwargs: queries.append(kwargs["dax_query"]) or pd.DataFrame())
    data_layer._availability_frame(
        access_token="t", config=CONFIG, filters=DashboardFilters(sm=("other rep",)), channel_name="Convenience",
        weeks=["W41 2026"], group_by="brand",
    )
    assert queries and all('TREATAS({"LR3"}, \'d_Stores\'[Vendor Code])' in query for query in queries)
    assert all('TREATAS({"LR1", "LR2", "LR3", "LR4"}, \'d_Stores\'[Vendor Code])' in query for query in queries)
    assert not any("SM Owner" in query for query in queries)
    queries.clear()
    nobody = data_layer._availability_frame(
        access_token="t", config=CONFIG, filters=DashboardFilters(sm=("Nobody",)), channel_name="Convenience",
        weeks=["W41 2026"], group_by="brand",
    )
    assert nobody.empty and not queries


def test_model_labels_are_put_back_in_the_scorecards_casing(monkeypatch) -> None:
    # The rebuild also upper-cased the labels; "ENERGY" rows would not combine with PFS "Energy" rows or match the deck.
    label = availability_source.canonical_label
    assert [label(value) for value in ("DRINK NOW", "TIER 1", "NON CORE", "ENERGY", "BRANDC", "XGS", "BRANDD")] == [
        "Drink Now", "Tier 1", "Non Core", "Energy", "Brandc", "XGS", "BRANDD"]
    assert [label(value) for value in ("Casey Moore", "Morgan Quinn", " Sasha Quinn ", "")] == [
        "Casey Moore", "Morgan Quinn", "Sasha Quinn", ""]
    assert label("Drink Now") == "Drink Now" and label(None) is None
    model = pd.DataFrame([{"YearWeek": 202641, "Brand": "ENERGY", "Product": "BRANDA ENERGY ORANGE 500ML",
                           "Tier": "TIER 1", "Available": 1, "Possible": 2}])
    monkeypatch.setattr(data_layer, "execute_dax_query", lambda **kwargs: model.copy())
    labelled = data_layer._execute_partitioned_query(
        access_token="t", config=CONFIG, dataset_id=CONFIG.availability_dataset_id, queries=["q"])
    assert labelled[["Brand", "Tier", "Product"]].values.tolist() == [["Energy", "Tier 1", "BRANDA ENERGY ORANGE 500ML"]]
    legacy = data_layer._execute_partitioned_query(access_token="t", config=CONFIG, dataset_id="distribution",
                                                   queries=["q"])
    assert legacy["Brand"].tolist() == ["ENERGY"]
