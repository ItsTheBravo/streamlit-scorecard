from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import data_layer
from data_layer import DashboardFilters, PowerBIConfig
from streamlit_app import _space_provenance_frame


def test_share_rows_carries_facings_numerator_and_denominator(monkeypatch) -> None:
    captured_query: dict[str, str] = {}

    def fake_execute_dax_query(**kwargs):
        captured_query["value"] = str(kwargs["dax_query"])
        return pd.DataFrame(
            [
                {
                    "Week & Year": "W36 2026",
                    "Period Name": "P9",
                    "ShareValue": 0.22893000507543948,
                    "ShareNumerator": 49616.0,
                    "ShareDenominator": 216730.0,
                    "ShareAverage": 0.233572,
                    "ShareTarget": 0.235,
                }
            ]
        )

    monkeypatch.setattr(data_layer, "execute_dax_query", fake_execute_dax_query)
    config = PowerBIConfig(workspace_id="workspace", core_dataset_id="distribution")

    rows = data_layer._share_rows(
        access_token="token",
        config=config,
        filters=DashboardFilters(channels=("Convenience",), week=("W36 2026",)),
        channel_name="Convenience",
        channel_badges=[],
    )

    assert "[# Client Facings]" in captured_query["value"]
    assert "[# Total Facings]" in captured_query["value"]
    assert f"[{data_layer.SHARE_MEASURE}]" in captured_query["value"]
    # Agreed 8 October 2026: the captures taken in the week, not each store's latest capture to the week end.
    assert "REMOVEFILTERS ( 'dim_Calendar' )" not in captured_query["value"]
    assert "'dim_Visits'[Latest Visit]" not in captured_query["value"]
    assert "'dim_Visits'[Visit Type]" not in captured_query["value"]
    assert rows.loc[0, "numerator"] == 49616.0
    assert rows.loc[0, "denominator"] == 216730.0
    assert rows.loc[0, "value"] == pytest.approx(49616.0 / 216730.0)
    assert rows.loc[0, "model_average"] == pytest.approx(0.233572)
    assert rows.loc[0, "target_value"] == pytest.approx(0.235)


def test_share_single_week_retains_trailing_22_week_as_of_history(monkeypatch) -> None:
    raw = pd.DataFrame(
        [
            {
                "Week & Year": f"W{week_number} 2026",
                "Period Name": "P9",
                "ShareValue": 0.20 + week_number / 1000,
                "ShareNumerator": 1000 + week_number,
                "ShareDenominator": 5000,
                "ShareAverage": 0.20,
                "ShareTarget": 0.235,
            }
            for week_number in range(12, 37)
        ]
    )
    captured_query: dict[str, str] = {}

    def fake_execute_dax_query(**kwargs):
        captured_query["value"] = str(kwargs["dax_query"])
        return raw

    monkeypatch.setattr(data_layer, "execute_dax_query", fake_execute_dax_query)
    config = PowerBIConfig(workspace_id="workspace", core_dataset_id="distribution")

    rows = data_layer._share_rows(
        access_token="token",
        config=config,
        filters=DashboardFilters(channels=("Convenience",), week=("W36 2026",)),
        channel_name="Convenience",
        channel_badges=[],
    )

    assert rows["period"].tolist() == [
        f"W{week_number} 2026" for week_number in range(15, 37)
    ]
    assert 'TREATAS({"W36 2026"}, \'dim_Calendar\'[Week & Year])' not in captured_query["value"]


def test_share_rows_excludes_only_retailer_a_and_retailer_e_for_default_convenience_scope(monkeypatch) -> None:
    captured_query: dict[str, str] = {}

    def fake_execute_dax_query(**kwargs):
        captured_query["value"] = str(kwargs["dax_query"])
        return pd.DataFrame(
            [
                {
                    "Week & Year": "W36 2026",
                    "Period Name": "P9",
                    "ShareValue": 0.23,
                    "ShareNumerator": 50305.0,
                    "ShareDenominator": 219095.0,
                    "ShareAverage": 0.234,
                    "ShareTarget": 0.235,
                }
            ]
        )

    monkeypatch.setattr(data_layer, "execute_dax_query", fake_execute_dax_query)
    config = PowerBIConfig(workspace_id="workspace", core_dataset_id="distribution")

    data_layer._share_rows(
        access_token="token",
        config=config,
        filters=DashboardFilters(channels=("Convenience",), week=("W36 2026",)),
        channel_name="Convenience",
        channel_badges=["RETAILERC", "BANNERJ"],
    )

    query = captured_query["value"]
    assert "NOT UPPER(COALESCE('dim_Visits'[Badge], \"\"))" in query
    assert '{"RETAILER_A", "RETAILER_E"}' in query
    assert 'TREATAS({"RETAILERC", "BANNERJ"},' not in query


def test_share_rows_preserves_an_explicit_badge_selection(monkeypatch) -> None:
    captured_query: dict[str, str] = {}

    def fake_execute_dax_query(**kwargs):
        captured_query["value"] = str(kwargs["dax_query"])
        return pd.DataFrame(
            [
                {
                    "Week & Year": "W36 2026",
                    "Period Name": "P9",
                    "ShareValue": 0.21,
                    "ShareNumerator": 21.0,
                    "ShareDenominator": 100.0,
                    "ShareAverage": 0.21,
                    "ShareTarget": 0.235,
                }
            ]
        )

    monkeypatch.setattr(data_layer, "execute_dax_query", fake_execute_dax_query)
    config = PowerBIConfig(workspace_id="workspace", core_dataset_id="distribution")

    data_layer._share_rows(
        access_token="token",
        config=config,
        filters=DashboardFilters(
            channels=("Convenience",),
            week=("W36 2026",),
            badges=("RETAILERC",),
        ),
        channel_name="Convenience",
        channel_badges=["RETAILERC", "BANNERJ"],
    )

    query = captured_query["value"]
    assert 'TREATAS({"RETAILERC"}, \'dim_Visits\'[Badge])' in query
    assert "NOT UPPER(COALESCE" not in query


def test_space_provenance_frame_recalculates_returned_ratio() -> None:
    tidy_df = pd.DataFrame(
        [
            {
                "metric": "Share of Shelf %",
                "period": "W36 2026",
                "fascia": "Convenience",
                "value": 0.22893000507543948,
                "numerator": 49616.0,
                "denominator": 216730.0,
                "model_average": 0.233572,
                "target_value": 0.235,
            }
        ]
    )

    provenance = _space_provenance_frame(tidy_df)

    assert len(provenance.index) == 1
    assert provenance.loc[0, "calculated_ratio"] == pytest.approx(49616.0 / 216730.0)
    assert provenance.loc[0, "calculated_ratio"] == pytest.approx(provenance.loc[0, "value"])
