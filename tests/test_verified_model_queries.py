from __future__ import annotations

import json
from dataclasses import replace

import pandas as pd
import pytest

import data_layer as d
from test_data_query_remediation import backend


def _activation_result():
    return pd.DataFrame([
        {"Feature": "FSDU", "ActivationCount": 51, "TargetCount": 175,
         "ModelCampaignActivations": 110, "WindowWeek": "2026-W37",
         "WindowStart": "2026-09-07", "WindowEnd": "2026-09-13",
         "ModelDateStart": "2026-01-01", "ModelDateEnd": "2026-12-31"},
        {"Feature": "LAMA", "ActivationCount": 39, "TargetCount": 217,
         "ModelCampaignActivations": 98, "WindowWeek": "2026-W37",
         "WindowStart": "2026-09-07", "WindowEnd": "2026-09-13",
         "ModelDateStart": "2026-01-01", "ModelDateEnd": "2026-12-31"},
    ])


def test_public_loader_uses_real_activation_model_counts_and_goals(backend, monkeypatch):
    config, _ = backend
    original = d.execute_dax_query
    captured = []

    def execute(**kwargs):
        if kwargs["dataset_id"] == "activations":
            captured.append(kwargs["dax_query"])
            return _activation_result()
        return original(**kwargs)

    monkeypatch.setattr(d, "execute_dax_query", execute)
    frame, sources = d.load_tidy_dataframe(config, d.DashboardFilters(week=("W37 2026",)))
    rows = frame[frame["metric"] == "Activations Count"].set_index("tier")
    assert rows.loc["FSDU", "value"] == 51
    assert rows.loc["FSDU", "target_value"] == 175
    assert rows.loc["FSDU", "model_campaign_target"] == 175
    query = next(text for text in captured if '"ActivationCount", [Activations]' in text)
    assert '"TargetCount", [Target]' in query
    assert "fact_Activations" not in query and "Target_Flag" not in query
    # Campaign to date: every week of the year up to the report week (the W37 deck's Bollard 85 = W36 42 + W37 43).
    assert "TREATAS({(2026, 1), (2026, 2), " in query
    assert "(2026, 37)}, 'd_Calendar'[Year], 'd_Calendar'[Week])" in query and "(2026, 38)" not in query
    assert 'TREATAS({"BRAND_X"}, \'d_Features\'[Type])' in query
    assert 'TREATAS({"2026"}, \'d_Features\'[Year])' in query
    diagnostics = json.loads(sources[d.DATA_DIAGNOSTICS_KEY])
    assert not any(entry["code"] == "activation-time-scope-unconfirmed" for entry in diagnostics)


def test_activation_period_query_does_not_sum_repeated_campaign_targets(monkeypatch):
    captured = []
    monkeypatch.setattr(d, "execute_dax_query", lambda **kwargs: captured.append(kwargs["dax_query"]) or _activation_result())
    config = d.PowerBIConfig(workspace_id="offline", core_dataset_id="offline", reference_profile="impulse-w37")
    rows = d._activations_rows(
        access_token="offline", config=config, filters=d.DashboardFilters(period=("P9 2026",)),
        channel_name="Convenience",
    )
    assert rows.loc[rows["tier"] == "FSDU", "target_value"].tolist() == [175]
    assert "TREATAS({(2026, 9)}, 'd_Calendar'[Year], 'd_Calendar'[Period])" in captured[0]
    assert "'d_Calendar'[Year Week]," not in captured[0]


def test_activation_badge_scope_withholds_unmapped_target_but_preserves_numerator(monkeypatch):
    captured = []
    monkeypatch.setattr(d, "execute_dax_query", lambda **kwargs: captured.append(kwargs["dax_query"]) or _activation_result())
    config = d.PowerBIConfig(workspace_id="offline", core_dataset_id="offline", reference_profile="impulse-w37")
    rows = d._activations_rows(
        access_token="offline", config=config,
        filters=d.DashboardFilters(week=("W37 2026",), badges=("RETAILERC",), store_names=("OFFLINE STORE",), rsm=("OFFLINE RSM",)),
        channel_name="Convenience",
    )
    assert rows["value"].tolist() == [51, 39]
    assert rows["target_value"].isna().all()
    assert rows["model_campaign_target"].tolist() == [175, 217]
    assert 'TREATAS({"RETAILERC"}, \'d_Stores\'[Badge])' in captured[0]
    assert 'TREATAS({"OFFLINE STORE"}, \'d_Stores\'[Store])' in captured[0]
    assert 'TREATAS({"OFFLINE RSM"}, \'d_Reps\'[RSM])' in captured[0]
    assert any(item["code"] == "activation-target-store-scope-unsupported" for item in rows.attrs["source_diagnostics"])


def test_eposfeed_uses_typed_year_and_padded_weeks_and_shared_data_cutoff(monkeypatch):
    captured = []
    raw = pd.DataFrame([
        {"Year": 2026, "Week #": "W01", "Quantity": 10},
        {"Year": 2026, "Week #": "W36", "Quantity": 20},
        {"Year": 2025, "Week #": "W01", "Quantity": 11},
        {"Year": 2025, "Week #": "W36", "Quantity": 22},
        {"Year": 2025, "Week #": "W37", "Quantity": 999},
    ])
    monkeypatch.setattr(d, "execute_dax_query", lambda **kwargs: captured.append(kwargs["dax_query"]) or raw)
    config = d.PowerBIConfig(workspace_id="offline", core_dataset_id="offline")
    rows = d._eposfeed_rows(access_token="offline", config=config, filters=d.DashboardFilters(week=("W37 2026",)))
    assert "TREATAS({2025, 2026}, 'Fact_Orders'[Year])" in captured[0]
    assert '"W01", "W02"' in captured[0] and '"W37"}' in captured[0]
    assert set(rows["as_of_week"]) == {"W36 2026"}
    assert rows.loc[rows["metric"] == "Eposfeed Qty Current", "value"].sum() == 30
    assert rows.loc[rows["metric"] == "Eposfeed Qty Prior", "value"].sum() == 33


def test_legacy_campaign_does_not_inherit_brand_x_filter(monkeypatch):
    captured = []
    monkeypatch.setattr(d, "execute_dax_query", lambda **kwargs: captured.append(kwargs["dax_query"]) or _activation_result())
    config = d.PowerBIConfig(workspace_id="offline", core_dataset_id="offline")
    d._activations_rows(access_token="offline", config=config, filters=d.DashboardFilters(week=("W36 2026",)), channel_name="Convenience")
    assert 'CONTAINSSTRING(UPPER(\'d_Features\'[Type]), "ENERGY")' in captured[0]
    assert '"BRAND_X"' not in captured[0]
