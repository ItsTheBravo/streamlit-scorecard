from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import data_layer
from data_layer import DashboardFilters, PowerBIConfig


def _config() -> PowerBIConfig:
    return PowerBIConfig(
        workspace_id="workspace",
        core_dataset_id="distribution",
        cases_dataset_id="cases",
    )


def test_cases_as_of_definition_has_no_distribution_only_visit_type() -> None:
    dax = data_layer._cases_as_of_define_block()

    assert f"[{data_layer.CASES_AS_OF_MEASURE}]" in dax
    assert "[# Cases Ordered]" in dax
    assert "'dim_Visits'[Store Visit Date] <= _asOfDate" in dax
    assert "REMOVEFILTERS ( 'fact_Main'[Supplier] )" in dax
    assert "'dim_Visits'[Visit Type]" not in dax
    assert "'dim_Visits'[Latest Visit]" not in dax


def test_cases_summary_uses_latest_as_of_measure(monkeypatch) -> None:
    captured_query: dict[str, str] = {}
    raw = pd.DataFrame(
        [
            {"Week & Year": "W35 2026", "Period Name": "P9", "CasesValue": 23484},
            {"Week & Year": "W36 2026", "Period Name": "P9", "CasesValue": 23707},
        ]
    )

    def fake_execute_dax_query(**kwargs):
        captured_query["value"] = str(kwargs["dax_query"])
        return raw

    monkeypatch.setattr(data_layer, "execute_dax_query", fake_execute_dax_query)

    rows = data_layer._cases_rows(
        access_token="token",
        config=_config(),
        filters=DashboardFilters(channels=("Convenience",), week=("W36 2026",)),
        channel_name="Convenience",
        channel_badges=["RETAILERC"],
    )

    assert rows["value"].tolist() == [23484, 23707]
    assert all("latest-as-of" in source for source in rows["source"])
    query = captured_query["value"]
    assert f'"CasesValue", [{data_layer.CASES_AS_OF_MEASURE}]' in query
    assert "'dim_Visits'[Latest Visit]" not in query


def test_cases_detail_query_uses_latest_as_of_measure(monkeypatch) -> None:
    captured_query: dict[str, str] = {}
    raw = pd.DataFrame(
        [
            {
                "Year": 2026,
                "Week & Year": "W36 2026",
                "Period Name": "P9",
                "Supplier": "WHS KILCOCK CO KILDARE",
                "CasesValue": 100,
            },
            {
                "Year": 2026,
                "Week & Year": "W36 2026",
                "Period Name": "P9",
                "Supplier": "OTHER SUPPLIER",
                "CasesValue": 50,
            },
        ]
    )

    def fake_execute_dax_query(**kwargs):
        captured_query["value"] = str(kwargs["dax_query"])
        return raw

    monkeypatch.setattr(data_layer, "execute_dax_query", fake_execute_dax_query)

    rows = data_layer._cases_detail_rows(
        access_token="token",
        config=_config(),
        filters=DashboardFilters(channels=("Convenience",), week=("W36 2026",)),
        channel_name="Convenience",
        channel_badges=["RETAILERC"],
    )

    assert not rows.empty
    query = captured_query["value"]
    assert f'"CasesValue", [{data_layer.CASES_AS_OF_MEASURE}]' in query
    assert "'dim_Visits'[Latest Visit]" not in query
