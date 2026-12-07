"""Agreed 7 October 2026 (until Field System stops incomplete submissions): a Field System visit whose Drink Now answers
have at most 1 in 20 products ticked was not completed. Its answers are set aside and the store keeps its previous
result: its last Field System visit, else its last PFS audit, within the 4-week window."""
from __future__ import annotations

import re
import sys
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import availability_source
import data_layer
import journey_plan
from data_layer import DashboardFilters
from test_store_universe_and_carry_forward import CONFIG, EXCLUDED_850, _snapshot, _universe

# Energy answers (P1, P2 stocked) and Drink Now products ticked (of 20) on each Field System visit. S1 and G1 are
# complete in W39 and blank in W40; S2's first Field System visit (W39) is blank and its W40 visit complete.
IMPULSE_VISITS = {
    "V39a": ("S1", 202639, 2, 18), "V40a": ("S1", 202640, 0, 0),
    "V39b": ("S2", 202639, 0, 1), "V40b": ("S2", 202640, 2, 15),
}
GROCERY_VISITS = {
    "G39a": ("G1", 202639, 2, 18), "G40a": ("G1", 202640, 0, 1),
    "G39b": ("G2", 202639, 1, 12), "G40b": ("G2", 202640, 1, 12),
}


def _weeks(query: str) -> list[int]:
    found = re.search(r"TREATAS\(\{([\d, ]+)\}, 'd_Calendar'\[YearWeek\]\)", query)
    return [int(value) for value in found.group(1).split(",")] if found else []


def _listed(query: str, pattern: str) -> set[str]:
    found = re.search(pattern, query)
    return {value.strip().strip('"') for value in found.group(1).split(",")} if found else set()


# The model keys stores by LR code since 9 October 2026; the journey plan's S1-S4 are LR1-LR4 (see _plan_rows). Grocery
# runs here have no journey plan, so their keys reach the model as they are.
LR_CODES = {"S1": "LR1", "S2": "LR2", "S3": "LR3", "S4": "LR4"}
_STORE_BY_CODE = {code: store for store, code in LR_CODES.items()}


def _stores(query: str) -> set[str]:
    codes = _listed(query, r"TREATAS\(\{([^}]*)\}, 'd_Stores'\[Vendor Code\]\)")
    return {_STORE_BY_CODE.get(code, code) for code in codes}


def _excluded(query: str) -> set[str]:
    return _listed(query, r"NOT \('f_Availability'\[Visit_Ref\] IN \{([^}]*)\}\)")


def _audited(query: str, visits: dict) -> pd.DataFrame:
    """The model's surveys in effect: each store's visit in that week (no store skips a week here)."""
    stores = _stores(query)
    return pd.DataFrame([
        {"Vendor Code": LR_CODES.get(store, store), "Survey_ID": "AUDIT", "YearWeek": week, "PeriodLabel": "P10 2026",
         "Visit_Ref": visit, "Visit_YearWeek": week, "Possible": 3, "Drink Now Available": ticked,
         "Drink Now Possible": 20}
        for visit, (store, week, _, ticked) in visits.items()
        if week in _weeks(query) and (not stores or store in stores)
    ])


def _counts(query: str, visits: dict) -> pd.DataFrame:
    stores, excluded = _stores(query), _excluded(query)
    rows = []
    for week in _weeks(query):
        stocked = [available for visit, (store, visit_week, available, _) in visits.items()
                   if visit_week == week and visit not in excluded and (not stores or store in stores)]
        if stocked:
            rows.append({"YearWeek": week, "PeriodLabel": "P10 2026", "Brand": "Energy", "Available": sum(stocked),
                         "Possible": 2 * len(stocked), "DistributionPct": sum(stocked) / (2 * len(stocked))})
    return pd.DataFrame(rows)


def test_queries_read_each_visit_and_can_set_visits_aside() -> None:
    query = availability_source.audited_surveys_query("Convenience", ["W40 2026"], ["S1"], window_weeks=4)
    assert "'f_Availability'[Visit_Ref], 'f_Availability'[Visit_YearWeek]," in query
    assert '"Drink Now Available", CALCULATE([# Available], \'d_Products\'[Section] = "Drink Now")' in query
    assert '"Drink Now Possible", CALCULATE([# Possible], \'d_Products\'[Section] = "Drink Now")' in query
    tables = availability_source.filter_tables(
        channel_name="Convenience", weeks=["W40 2026"], excluded_visits=["V2", " V1", ""], surveys=["AUDIT"],
    )
    assert "FILTER(ALL('f_Availability'[Visit_Ref]), NOT ('f_Availability'[Visit_Ref] IN {\"V1\", \"V2\"}))" in tables
    assert "TREATAS({\"AUDIT\"}, 'f_Availability'[Survey_ID])" in tables
    plain = availability_source.filter_tables(channel_name="Convenience", weeks=["W40 2026"])
    assert not any("Visit_Ref" in table or "Survey_ID" in table for table in plain)
    assert availability_source.previous_year_week(202640) == 202639
    assert availability_source.previous_year_week(202701) == 202653   # 2026 has 53 ISO weeks
    # W39 answers standing in for W40 keep W40's window (W37-W40): a 3-week window counted back from W39.
    assert availability_source.stand_in_window_weeks(202640, 202639, 4) == 3
    assert availability_source.window_start_week(202639, 3) == availability_source.window_start_week(202640, 4)
    assert availability_source.stand_in_window_weeks(202640, 202637, 4) == 1
    assert availability_source.stand_in_window_weeks(202640, 202636, 4) is None
    assert availability_source.stand_in_window_weeks(202640, 202640, 4) is None


def test_a_visit_with_at_most_one_in_twenty_drink_now_products_ticked_is_incomplete() -> None:
    rows = [
        ("V1", 202640, 1, 40),   # 1 of 40 ticked (W40: 1 of 40 at stores at 93-100% the week before)
        ("V1", 202640, 0, 0),    # the same visit's Drink Later survey
        ("V2", 202640, 2, 40),   # 2 of 40 = 5%
        ("V3", 202640, 3, 40),   # 3 of 40: a store that also read low on PFS, kept
        ("V4", 202640, 0, 5),    # too few products checked to judge
        ("V5", 202639, 1, 40),   # carried into the next week: still one visit
        ("V5", 202640, 1, 40),
    ]
    raw = pd.DataFrame([{"Visit_Ref": visit, "YearWeek": week, "Drink Now Available": ticked,
                         "Drink Now Possible": checked} for visit, week, ticked, checked in rows])
    assert data_layer._incomplete_visits(raw) == {"V1", "V2", "V5"}
    assert data_layer._incomplete_visits(raw.drop(columns=["Visit_Ref"])) == set()


def _impulse_frame(monkeypatch, model_queries: list[str]) -> pd.DataFrame:
    survey_products = pd.DataFrame([{"Survey_ID": "AUDIT", "Product": product, "Possible": 1}
                                    for product in ("P1", "P2", EXCLUDED_850)])
    monkeypatch.setattr(data_layer, "_execute_metadata_query", lambda **kwargs: (
        survey_products if "'f_Availability'[Survey_ID], 'd_Products'[Product]" in kwargs["dax_query"]
        else _audited(kwargs["dax_query"], IMPULSE_VISITS)
    ).copy())
    monkeypatch.setattr(data_layer, "execute_dax_query", lambda **kwargs: model_queries.append(kwargs["dax_query"])
                        or _counts(kwargs["dax_query"], IMPULSE_VISITS))
    return data_layer._availability_frame(
        access_token="t", config=CONFIG, filters=DashboardFilters(), channel_name="Convenience",
        weeks=["W39 2026", "W40 2026"], group_by="brand",
    )


def test_incomplete_visits_are_set_aside_and_each_store_keeps_its_previous_result(
    monkeypatch, real_carry_forward, real_store_universe,
) -> None:
    monkeypatch.setattr(data_layer, "_current_week_label", lambda: "W41 2026")
    monkeypatch.setattr(journey_plan, "load_universe", lambda channel, path=None: _universe())
    monkeypatch.setattr(data_layer, "_legacy_carry_snapshot", lambda **kwargs: (_snapshot(), date(2026, 9, 20), {}))
    monkeypatch.setattr(data_layer, "_legacy_carry_dates", lambda **kwargs: {store: date(2026, 9, 18)
                                                                             for store in ("S1", "S2", "S3")})
    queries: list[str] = []
    frame = _impulse_frame(monkeypatch, queries)
    values = {(row.period, row.Brand): row for row in frame.itertuples()}
    # W39: S1 2/2 on Field System; S2's blank first visit is set aside, so it keeps its PFS audit (1/2); S3 PFS 2/2.
    assert values[("W39 2026", "Energy")].value == pytest.approx(5 / 6)
    # W40: S1's blank visit is set aside and its W39 visit stands in (2/2); S2 2/2; S3 PFS 2/2.
    assert values[("W40 2026", "Energy")].value == pytest.approx(1.0)
    # Same stores: S2 is first audited in Field System in W40, so it counts at its W40 result in both weeks.
    assert values[("W40 2026", "Energy")].lfl_prev_value == pytest.approx(1.0)
    stand_in = [query for query in queries if _stores(query) == {"S1"}]
    assert len(stand_in) == 1 and _weeks(stand_in[0]) == [202639]
    assert "TREATAS({\"AUDIT\"}, 'f_Availability'[Survey_ID])" in stand_in[0]
    assert "SWITCH('f_Availability'[YearWeek], 202639, 202637)" in stand_in[0]
    assert all(_excluded(query) == {"V39b", "V40a"} for query in queries)
    notes = {item["code"]: item["message"] for item in frame.attrs["source_diagnostics"]}
    assert list(notes) == ["legacy-carry-forward", "distribution-like-for-like", "distribution-incomplete-audits"]
    assert ("W39 1 Field System + 2 PFS (1 with no audit in the last 4 weeks); "
            "W40 2 Field System + 1 PFS (1 with no audit in the last 4 weeks)") in notes["legacy-carry-forward"]
    assert "W39 1, W40 1" in notes["distribution-like-for-like"]
    assert notes["distribution-incomplete-audits"] == (
        "Incomplete Field System audits set aside (at most 1 in 20 Drink Now products ticked; agreed 7 October 2026): "
        "W39 1, W40 1. Each of those stores keeps its previous result (its last Field System visit in the window, else "
        "its last PFS audit; no result if it has neither)."
    )

    # Without the rule the blank visits count: W39 S1 2/2 + S2 0/2 + S3 2/2, W40 S1 0/2 + S2 2/2 + S3 2/2.
    monkeypatch.setattr(data_layer, "INCOMPLETE_AUDIT_MAX_SHARE", -1.0)
    queries.clear()
    counted = _impulse_frame(monkeypatch, queries)
    assert {row.period: row.value for row in counted.itertuples() if row.Brand == "Energy"} == {
        "W39 2026": pytest.approx(4 / 6), "W40 2026": pytest.approx(4 / 6),
    }
    assert not any(_excluded(query) for query in queries)
    assert "distribution-incomplete-audits" not in {item["code"] for item in counted.attrs["source_diagnostics"]}


def test_weeks_without_the_carry_forward_set_incomplete_visits_aside_too(monkeypatch, real_incomplete_audits) -> None:
    monkeypatch.setattr(data_layer, "_current_week_label", lambda: "W41 2026")
    queries: list[str] = []
    monkeypatch.setattr(data_layer, "_execute_metadata_query",
                        lambda **kwargs: _audited(kwargs["dax_query"], GROCERY_VISITS))
    monkeypatch.setattr(data_layer, "execute_dax_query", lambda **kwargs: queries.append(kwargs["dax_query"])
                        or _counts(kwargs["dax_query"], GROCERY_VISITS))
    frame = data_layer._availability_frame(
        access_token="t", config=CONFIG, filters=DashboardFilters(), channel_name="Grocery",
        weeks=["W39 2026", "W40 2026"], group_by="brand",
    )
    # W40: G1's blank visit is set aside and its W39 visit (2/2) stands in, next to G2's 1/2 (counted: 1/4).
    assert {row.period: row.value for row in frame.itertuples()} == {
        "W39 2026": pytest.approx(3 / 4), "W40 2026": pytest.approx(3 / 4),
    }
    assert _excluded(queries[0]) == {"G40a"}
    assert [(_stores(query), _weeks(query)) for query in queries[1:]] == [({"G1"}, [202639])]
    assert all('"Available", [# Available]' in query for query in queries)
    note = next(item for item in frame.attrs["source_diagnostics"] if item["code"] == "distribution-incomplete-audits")
    assert note["message"].endswith(
        "Each of those stores keeps its previous result (its last Field System visit in the window; no result if it has "
        "none)."
    )

    def offline(**kwargs):
        raise RuntimeError("model offline")

    monkeypatch.setattr(data_layer, "_execute_metadata_query", offline)
    queries.clear()
    counted = data_layer._availability_frame(
        access_token="t", config=CONFIG, filters=DashboardFilters(), channel_name="Grocery",
        weeks=["W40 2026"], group_by="brand",
    )
    assert {row.period: row.value for row in counted.itertuples()} == {"W40 2026": pytest.approx(1 / 4)}
    assert [item["code"] for item in counted.attrs["source_diagnostics"]] == ["distribution-incomplete-audits-unchecked"]
    assert not any(_excluded(query) for query in queries)
