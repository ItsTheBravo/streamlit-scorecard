from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import data_layer
from data_layer import DashboardFilters, PowerBIConfig


def _config() -> PowerBIConfig:
    return PowerBIConfig(
        workspace_id="workspace",
        core_dataset_id="distribution",
        convenience_dataset_id="distribution",
        grocery_dataset_id="grocery",
    )


def test_distribution_as_of_definition_matches_local_calculation_item_pattern() -> None:
    dax = data_layer._distribution_as_of_define_block()

    assert "MAX ( 'dim_Calendar'[Date] )" in dax
    assert "'dim_Visits'[Store Visit Date] <= _asOfDate" in dax
    assert "REMOVEFILTERS ( 'dim_Calendar' )" in dax
    assert "KEEPFILTERS ( 'dim_Visits'[Visit Type] = \"Audit\" )" in dax
    assert "'dim_Visits'[Latest Visit]" not in dax
    assert f"[{data_layer.DISTRIBUTION_AS_OF_MEASURE}]" in dax
    assert f"[{data_layer.DISTRIBUTION_ALL_PRODUCTS_AS_OF_MEASURE}]" in dax


def test_single_week_tier_query_retains_22_week_as_of_history(monkeypatch) -> None:
    captured_query: dict[str, str] = {}
    raw_rows: list[dict[str, object]] = []
    for week_number in range(12, 37):
        raw_rows.append(
            {
                "Week & Year": f"W{week_number} 2026",
                "Period Name": "P9",
                "Tier": "Tier 1",
                "DistributionPct": 0.8 + week_number / 1000,
            }
        )

    def fake_execute_dax_query(**kwargs):
        captured_query["value"] = str(kwargs["dax_query"])
        return pd.DataFrame(raw_rows)

    monkeypatch.setattr(data_layer, "execute_dax_query", fake_execute_dax_query)

    rows = data_layer._distribution_tier_rows(
        access_token="token",
        config=_config(),
        dataset_id="distribution",
        channel_name="Convenience",
        filters=DashboardFilters(channels=("Convenience",), week=("W36 2026",)),
    )

    trend_rows = rows[rows["chart_group"] == "distribution_tier_trend"]
    assert trend_rows["period"].tolist() == [
        f"W{week_number} 2026" for week_number in range(15, 37)
    ]
    latest_row = trend_rows[trend_rows["period"] == "W36 2026"].iloc[0]
    assert latest_row["wow_delta"] == pytest.approx(0.001)
    assert latest_row["target_delta"] != pytest.approx(latest_row["wow_delta"])
    query = captured_query["value"]
    assert "DEFINE" in query
    assert f'"DistributionPct", [{data_layer.DISTRIBUTION_AS_OF_MEASURE}]' in query
    assert 'TREATAS({"W36 2026"}, \'dim_Calendar\'[Week & Year])' not in query
    assert data_layer.DISTRIBUTION_LOCK_SIGNATURE_VERSION == 4


def test_region_query_uses_as_of_measures_for_current_and_previous_week(monkeypatch) -> None:
    captured_query: dict[str, str] = {}
    raw = pd.DataFrame(
        [
            {
                "Week & Year": "W35 2026",
                "Period Name": "P9",
                "REGION": "DUBLIN",
                "DistributionTier1Pct": 0.90,
                "SpacePct": 0.22,
            },
            {
                "Week & Year": "W36 2026",
                "Period Name": "P9",
                "REGION": "DUBLIN",
                "DistributionTier1Pct": 0.92,
                "SpacePct": 0.23,
            },
        ]
    )

    def fake_execute_dax_query(**kwargs):
        captured_query["value"] = str(kwargs["dax_query"])
        return raw

    monkeypatch.setattr(data_layer, "execute_dax_query", fake_execute_dax_query)

    rows = data_layer._distribution_region_snapshot_rows(
        access_token="token",
        config=_config(),
        dataset_id="distribution",
        channel_name="Convenience",
        filters=DashboardFilters(channels=("Convenience",), week=("W36 2026",)),
    )

    query = captured_query["value"]
    assert "W35 2026" in query
    assert "W36 2026" in query
    assert f"[{data_layer.DISTRIBUTION_AS_OF_MEASURE}]" in query
    assert f"[{data_layer.DISTRIBUTION_ALL_PRODUCTS_AS_OF_MEASURE}]" in query
    tier_row = rows[rows["metric"] == "Distribution Tier 1 %"].iloc[0]
    assert tier_row["wow_delta"] == pytest.approx(0.02)
    assert "Space %" not in set(rows["metric"])
    assert '"SpacePct"' not in query


def test_brand_query_uses_model_measure_instead_of_custom_store_ratio(monkeypatch) -> None:
    captured_query: dict[str, str] = {}
    raw = pd.DataFrame(
        [
            {
                "Week & Year": "W36 2026",
                "Period Name": "P9",
                "Brand": "Energy",
                "DistributionPct": 0.91,
            }
        ]
    )

    def fake_execute_dax_query(**kwargs):
        captured_query["value"] = str(kwargs["dax_query"])
        return raw

    monkeypatch.setattr(data_layer, "execute_dax_query", fake_execute_dax_query)

    data_layer._distribution_brand_rows(
        access_token="token",
        config=_config(),
        dataset_id="distribution",
        channel_name="Convenience",
        filters=DashboardFilters(channels=("Convenience",), week=("W36 2026",)),
    )

    query = captured_query["value"]
    assert f'"DistributionPct", [{data_layer.DISTRIBUTION_AS_OF_MEASURE}]' in query
    assert "fact_Availability'[Availability])) > 0" not in query
