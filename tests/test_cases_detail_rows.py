from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import data_layer
from data_layer import DashboardFilters, PowerBIConfig


def test_cases_detail_rows_builds_supplier_snapshot_and_rest_of_trade_trend(monkeypatch) -> None:
    raw = pd.DataFrame(
        [
            {"Year": 2026, "Week & Year": "W35 2026", "Period Name": "P9", "Supplier": "WHS KILCOCK CO KILDARE", "CasesValue": 100},
            {"Year": 2026, "Week & Year": "W36 2026", "Period Name": "P9", "Supplier": "WHS KILCOCK CO KILDARE", "CasesValue": 120},
            {"Year": 2026, "Week & Year": "W35 2026", "Period Name": "P9", "Supplier": "OTHER SUPPLIER", "CasesValue": 80},
            {"Year": 2026, "Week & Year": "W36 2026", "Period Name": "P9", "Supplier": "OTHER SUPPLIER", "CasesValue": 90},
            {"Year": 2025, "Week & Year": "W35 2025", "Period Name": "P9", "Supplier": "OTHER SUPPLIER", "CasesValue": 70},
            {"Year": 2025, "Week & Year": "W36 2025", "Period Name": "P9", "Supplier": "OTHER SUPPLIER", "CasesValue": 75},
        ]
    )
    monkeypatch.setattr(data_layer, "execute_dax_query", lambda **kwargs: raw)
    config = PowerBIConfig(workspace_id="workspace", core_dataset_id="distribution")

    rows = data_layer._cases_detail_rows(
        access_token="token",
        config=config,
        filters=DashboardFilters(channels=("Convenience",), week=("W36 2026",)),
        channel_name="Convenience",
        channel_badges=["RETAILERC"],
    )

    snapshot = rows[rows["chart_group"] == "cases_top_suppliers"]
    assert len(snapshot.index) == 1
    assert snapshot.iloc[0]["supplier"] == "WHS KILCOCK CO KILDARE"
    assert snapshot.iloc[0]["value"] == 120

    trend = rows[rows["chart_group"] == "cases_rest_of_trade_trend"]
    assert set(trend["tier"]) == {"2025", "2026"}
    assert set(trend["value"]) == {70, 75, 80, 90}


def test_cases_detail_rows_sorts_suppliers_and_limits_trend_to_15_weeks(monkeypatch) -> None:
    raw_rows: list[dict[str, object]] = []
    for week_number in range(1, 21):
        raw_rows.extend(
            [
                {
                    "Year": 2026,
                    "Week & Year": f"W{week_number} 2026",
                    "Period Name": "P1",
                    "Supplier": "WHS KILCOCK CO KILDARE",
                    "CasesValue": week_number * 10,
                },
                {
                    "Year": 2026,
                    "Week & Year": f"W{week_number} 2026",
                    "Period Name": "P1",
                    "Supplier": "OTHER SUPPLIER",
                    "CasesValue": week_number,
                },
            ]
        )
    raw_rows.append(
        {
            "Year": 2026,
            "Week & Year": "W20 2026",
            "Period Name": "P1",
            "Supplier": "WHOLESALERB CORK",
            "CasesValue": 500,
        }
    )
    monkeypatch.setattr(
        data_layer,
        "execute_dax_query",
        lambda **kwargs: pd.DataFrame(raw_rows),
    )
    config = PowerBIConfig(workspace_id="workspace", core_dataset_id="distribution")

    rows = data_layer._cases_detail_rows(
        access_token="token",
        config=config,
        filters=DashboardFilters(channels=("Convenience",), week=("W20 2026",)),
        channel_name="Convenience",
        channel_badges=[],
    )

    snapshot = rows[rows["chart_group"] == "cases_top_suppliers"]
    assert snapshot["supplier"].tolist() == [
        "WHOLESALERB CORK",
        "WHS KILCOCK CO KILDARE",
    ]
    trend = rows[rows["chart_group"] == "cases_rest_of_trade_trend"]
    assert trend["period"].tolist() == [f"W{week_number}" for week_number in range(6, 21)]


def test_cases_detail_rows_is_not_loaded_for_grocery(monkeypatch) -> None:
    monkeypatch.setattr(
        data_layer,
        "execute_dax_query",
        lambda **kwargs: (_ for _ in ()).throw(AssertionError("query should not run")),
    )
    config = PowerBIConfig(workspace_id="workspace", core_dataset_id="distribution")

    rows = data_layer._cases_detail_rows(
        access_token="token",
        config=config,
        filters=DashboardFilters(channels=("Grocery",)),
        channel_name="Grocery",
        channel_badges=[],
    )

    assert rows.empty
