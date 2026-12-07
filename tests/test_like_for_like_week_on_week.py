from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import carry_forward
import data_layer
import journey_plan
from data_layer import DashboardFilters
from export_pdf import _build_periodic_summary_payload
from scorecard_content import metric_snapshot, restate_previous_point, same_store_note, series_change, series_delta
from test_store_universe_and_carry_forward import CONFIG, EXCLUDED_850, _snapshot, _universe
from w37_rendering import comparison_rows

SWITCHER_FILTER = "TREATAS({\"LR2\"}, 'd_Stores'[Vendor Code])"   # S2 is LR2 on the journey plan


def test_switched_stores_are_universe_stores_first_audited_in_field_system_that_week() -> None:
    covered = {202639: {"S1": {"P1"}}, 202640: {"S1": {"P1"}, "s2": {"P1"}, "S9": {"P1"}}}
    assert carry_forward.switched_stores(covered, 202640, 202639, ["S1", "S2", "S3"]) == ["S2"]
    assert carry_forward.switched_stores(covered, 202639, 202638, ["S1", "S2"]) == ["S1"]


def test_restated_previous_week_swaps_the_switchers_pfs_result_for_their_field_system_result() -> None:
    previous = pd.DataFrame([{"Tier": "Tier 1", "Available": 90, "Possible": 100},
                             {"Tier": "Tier 2", "Available": 7, "Possible": 10}])
    switched_before = pd.DataFrame([{"Tier": "Tier 1", "Available": 19, "Possible": 20}])
    switched_now = pd.DataFrame([{"Tier": "Tier 1", "Available": 16, "Possible": 20},
                                 {"Tier": "Tier 3", "Available": 1, "Possible": 2}])
    restated = carry_forward.restated_previous_counts(previous, switched_before, switched_now, keys=["Tier"])
    assert restated.set_index("Tier")[["Available", "Possible"]].to_dict("index") == {
        "Tier 1": {"Available": 87.0, "Possible": 100.0},
        "Tier 2": {"Available": 7.0, "Possible": 10.0},
        "Tier 3": {"Available": 1.0, "Possible": 2.0},
    }


def test_like_for_like_previous_week_is_computed_for_the_footnote_only(
    monkeypatch, real_carry_forward, real_store_universe,
) -> None:
    monkeypatch.setattr(data_layer, "_current_week_label", lambda: "W41 2026")
    monkeypatch.setattr(journey_plan, "load_universe", lambda channel, path=None: _universe())
    monkeypatch.setattr(data_layer, "_legacy_carry_snapshot", lambda **kwargs: (_snapshot(), date(2026, 9, 20), {}))
    survey_products = pd.DataFrame([
        {"Survey_ID": "AUDIT", "Product": product, "Possible": 1} for product in ("P1", "P2", EXCLUDED_850)
    ])
    audited = pd.DataFrame([
        {"Vendor Code": code, "Survey_ID": "AUDIT", "YearWeek": week, "PeriodLabel": "P10 2026", "Possible": 3}
        for week, codes in ((202639, ("LR1",)), (202640, ("LR1", "lr2"))) for code in codes
    ])
    monkeypatch.setattr(data_layer, "_execute_metadata_query", lambda **kwargs: (
        survey_products if "'f_Availability'[Survey_ID], 'd_Products'[Product]" in kwargs["dax_query"] else audited
    ).copy())
    queries: list[str] = []

    def model(**kwargs):
        query = kwargs["dax_query"]
        queries.append(query)
        # S1 is on Field System both weeks at 1/2; S2's first Field System audit (W40) finds 0/2 where PFS had 1/2.
        rows = [(202640, 0, 2)] if SWITCHER_FILTER in query else [(202639, 1, 2), (202640, 1, 4)]
        return pd.DataFrame([
            {"YearWeek": week, "PeriodLabel": "P10 2026", "Brand": "Energy", "Available": available, "Possible": possible}
            for week, available, possible in rows
        ])

    monkeypatch.setattr(data_layer, "execute_dax_query", model)
    frame = data_layer._availability_frame(
        access_token="t", config=CONFIG, filters=DashboardFilters(), channel_name="Convenience",
        weeks=["W39 2026", "W40 2026"], group_by="brand",
    )
    rows = {(row.period, row.Brand): (row.value, row.lfl_prev_value) for row in frame.itertuples()}
    # W39 (cutover week): no store was on Field System the week before, so there is no like-for-like comparison.
    assert rows[("W39 2026", "Energy")][0] == pytest.approx(4 / 6) and pd.isna(rows[("W39 2026", "Energy")][1])
    # W40: model 1/4 + PFS S3 2/2 = 3/6, down from 4/6 only because S2 moved from PFS (1/2) to Field System (0/2):
    # like-for-like W39 = 4/6 - S2's PFS 1/2 + S2's Field System 0/2 = 3/6.
    assert rows[("W40 2026", "Energy")] == pytest.approx((3 / 6, 3 / 6))
    assert any(SWITCHER_FILTER in query and "TREATAS({202640}, 'd_Calendar'[YearWeek])" in query for query in queries)
    note = next(item for item in frame.attrs["source_diagnostics"] if item["code"] == "distribution-like-for-like")
    assert "Prev Wk is last week for the same stores on the same system" in note["message"]
    assert "W39 1, W40 1" in note["message"]


def _tier_frame(lfl_prev_value: float | None = .909) -> pd.DataFrame:
    frame = pd.DataFrame([
        {"metric": "Distribution %", "chart_group": "distribution_tier_trend", "tier": "Tier 1", "period": period,
         "value": value, "lfl_prev_value": restated, "product": None, "fascia": "Convenience", "sku": None,
         "region": None}
        for period, value, restated in (("W39 2026", .915, None), ("W40 2026", .908, lfl_prev_value))
    ])
    frame.attrs["report_anchor"] = "W40 2026"
    return frame


def test_prev_wk_is_the_same_store_figure_while_stores_move_to_field_system() -> None:
    # Agreed 7 October 2026: every product read down only because ~300 stores a week got their first Field System
    # audit, so Prev Wk compares the same stores on the same system and the published figure is footnoted.
    frame = _tier_frame()
    snapshot = metric_snapshot(frame, metric="Distribution %", chart_group="distribution_tier_trend")
    assert (snapshot.current, snapshot.previous, snapshot.published_previous, snapshot.same_stores) == (
        pytest.approx(.908), pytest.approx(.909), pytest.approx(.915), True,
    )
    assert snapshot.delta == pytest.approx(-.001) and series_change(frame) == (pytest.approx(-.001), True)
    assert series_delta(frame) == pytest.approx(-.001)
    payload = _build_periodic_summary_payload(frame)
    # The printed figures still add up (90.8% - 90.9% = -0.1%), with no label on the line.
    assert payload["summary_cards"][2]["tier_rows"][0]["delta_text"] == "\u25bc -0.1% (prev 90.9%)"
    assert payload["distribution_note"] == (
        "Prev Wk = W39 for the stores measured this week, on the same system (stores first audited in Field System "
        "this week count at their Field System result). W39 headline (all stores): Tier 1 91.5%"
    )
    # Weeks where no store changed hands carry no restatement: Prev Wk is the published figure, with no note.
    plain = metric_snapshot(_tier_frame(None), metric="Distribution %", chart_group="distribution_tier_trend")
    assert (plain.previous, plain.same_stores) == (pytest.approx(.915), False)
    assert series_change(_tier_frame(None)) == (pytest.approx(-.007), False)
    assert same_store_note(_tier_frame(None), chart_group="distribution_tier_trend", key="tier") == ""
    assert _build_periodic_summary_payload(_tier_frame(None))["summary_cards"][2]["tier_rows"][0]["delta_text"] == (
        "\u25bc -0.7% (prev 91.5%)"
    )


def test_trend_line_plots_last_week_on_the_same_basis_as_its_callout() -> None:
    # Agreed 7 October 2026: with no "(same stores)" label, a line reading 91.5% -> 90.8% under "-0.1% wk-on-wk"
    # contradicts itself, so the line's last-week point is the same-store figure too (90.9% -> 90.8%).
    frame = _tier_frame()
    line = restate_previous_point(frame)
    assert line.loc[line["period"] == "W39 2026", "value"].tolist() == [pytest.approx(.909)]
    assert line.loc[line["period"] == "W40 2026", "value"].tolist() == [pytest.approx(.908)]
    assert frame.loc[frame["period"] == "W39 2026", "value"].tolist() == [pytest.approx(.915)]
    assert line.attrs["report_anchor"] == "W40 2026"
    assert series_change(line) == series_change(frame) == (pytest.approx(-.001), True)
    # Weeks where no store changed hands keep the published point.
    plain = _tier_frame(None)
    assert restate_previous_point(plain) is plain


def test_every_printed_change_is_the_difference_of_the_printed_figures() -> None:
    # Regression: Sport 87.5% vs 87.5% showed +0.1% because the change came from unrounded values.
    frame = pd.DataFrame([
        {"metric": "Distribution %", "chart_group": "distribution_brand", "product": "Sport", "period": period,
         "value": value, "fascia": "Convenience", "tier": None, "sku": None, "region": None}
        for period, value in (("W39 2026", .87451), ("W40 2026", .87549))
    ])
    frame.attrs["report_anchor"] = "W40 2026"
    sport = next(row for row in comparison_rows(frame) if row["category"] == "Sport")
    assert (sport["current"], sport["previous"], sport["delta_text"]) == ("87.5%", "87.5%", "\u25ac +0.0%")
    assert series_delta(frame) == pytest.approx(0.0)
    cards = _build_periodic_summary_payload(pd.DataFrame([
        {"metric": "Share of Shelf %", "chart_group": "summary", "period": period, "value": value,
         "fascia": "Convenience", "product": None, "tier": None, "sku": None, "region": None}
        for period, value in (("W39 2026", .22549), ("W40 2026", .23751))
    ]))["summary_cards"]
    assert cards[1]["value"] == "23.8%" and cards[1]["delta_text"] == "\u25b2 +1.3% (prev 22.5%)"


def test_deck_basis_brand_is_restated_only_when_every_page_sku_is() -> None:
    def row(product: str, sku: str, value: float, restated: float | None) -> dict:
        return {"product": product, "fascia": "Convenience", "period": "W40 2026", "period_label": "P10 2026",
                "metric": "Distribution %", "value": value, "lfl_prev_value": restated,
                "chart_group": "distribution_sku", "sku": sku, "tier": "Tier 1", "source": "test"}

    skus = pd.DataFrame([
        row("Energy", "BRANDA ENERGY ORANGE 380ML", .90, .91),
        row("Energy", "BRANDA ENERGY ORIGINAL 380ML", .80, .79),
        row("Zero", "BRANDA ZERO PINK 500ML (PMP/NON FLASHED)", .70, .72),
        row("Zero", "BRANDA ZERO ORIGINAL 380ML", .60, None),
    ])
    brands = data_layer._deck_basis_brand_rows(
        skus, pd.DataFrame(), page_skus=skus["sku"].tolist(), channel_name="Convenience",
    ).set_index("product")
    assert brands.loc["Energy", ["value", "lfl_prev_value"]].tolist() == pytest.approx([.85, .85])
    assert brands.loc["Zero", "value"] == pytest.approx(.65) and pd.isna(brands.loc["Zero", "lfl_prev_value"])


def test_region_deltas_are_plain_and_week_locks_keep_the_like_for_like_value() -> None:
    rows = [
        {"fascia": "Convenience", "region": "DUBLIN", "period": "W39 2026", "value": .90, "lfl_prev_value": None},
        {"fascia": "Convenience", "region": "DUBLIN", "period": "W40 2026", "value": .88, "lfl_prev_value": .885},
    ]
    deltas = data_layer._with_region_deltas(rows, ["fascia", "region"]).set_index("period")
    assert deltas.loc["W40 2026", "wow_delta"] == pytest.approx(-.02)
    lock = pd.DataFrame([{"product": "Energy", "period": "W40 2026", "metric": "Distribution %", "value": .5,
                          "lfl_prev_value": .52, "chart_group": "distribution_brand"}])
    restored = data_layer._restore_distribution_rows(data_layer._serialize_distribution_rows(lock))
    assert restored.loc[0, "lfl_prev_value"] == pytest.approx(.52)


def test_last_week_drops_stores_whose_pfs_audit_left_the_four_week_window() -> None:
    # Same stores: a store measured last week on an old PFS audit that has now aged out of the window leaves last
    # week too, otherwise its exit alone would move the change.
    context = data_layer._CarryForwardContext(
        snapshot=_snapshot(), population=_universe().stores,
        covered={202639: {"S1": {"P1", "P2"}}, 202640: {"S1": {"P1", "P2"}}},
        period_labels={202639: "P10 2026", 202640: "P10 2026"}, cutoff=date(2026, 9, 20), universe=_universe(),
    )
    counts = pd.DataFrame([
        {"YearWeek": 202639, "PeriodLabel": "P10 2026", "Brand": "Energy", "Available": 4, "Possible": 6},
        {"YearWeek": 202640, "PeriodLabel": "P10 2026", "Brand": "Energy", "Available": 2, "Possible": 4},
    ])
    restated, switched = data_layer._like_for_like_previous(
        access_token="t", config=CONFIG, carry=context, counts=counts, weeks=["W39 2026", "W40 2026"],
        group_by="brand", partitions=[[]], table_kwargs={"channel_name": "Convenience"}, complement_kwargs={},
        carried={202639: {"S2", "S3"}, 202640: {"S2"}},
    )
    # S3 (PFS 2/2 last week) is no longer measured: last week becomes 4/6 - 2/2 = 2/4, so W40 (2/4) is flat.
    energy = restated.set_index("Brand").loc["Energy"]
    assert (energy["Available"], energy["Possible"], energy["YearWeek"]) == (2, 4, 202640)
    assert switched == {202639: 1, 202640: 0}
    # Nothing changed hands: no restatement, so the page compares with the published figure.
    unchanged, _ = data_layer._like_for_like_previous(
        access_token="t", config=CONFIG, carry=context, counts=counts, weeks=["W39 2026", "W40 2026"],
        group_by="brand", partitions=[[]], table_kwargs={"channel_name": "Convenience"}, complement_kwargs={},
        carried={202639: {"S2"}, 202640: {"S2"}},
    )
    assert unchanged.empty


def test_brand_table_and_region_mover_use_the_same_store_figures_without_a_label() -> None:
    from jinja2 import Template

    from scorecard_theme import theme_for_profile
    from w37_rendering import W37_MACROS, special_payload

    brands = pd.DataFrame([
        {"metric": "Distribution %", "chart_group": "distribution_brand", "product": product, "period": period,
         "value": value, "lfl_prev_value": restated, "fascia": "Convenience", "tier": None, "sku": None,
         "region": None}
        for product, rows in (("Energy", (("W39 2026", .908, None), ("W40 2026", .907, .903))),
                              ("Sport", (("W39 2026", .883, None), ("W40 2026", .879, .876))))
        for period, value, restated in rows
    ])
    brands.attrs["report_anchor"] = "W40 2026"
    payload = special_payload(brands, {"render_mode": "comparison_table", "chart_type": "table",
                                       "as_of_label": "W40 2026"}, embed=lambda path, limit: "data:image/png;base64,")
    energy = next(row for row in payload["rows"] if row["category"] == "Energy")
    assert (energy["current"], energy["previous"], energy["delta_text"]) == ("90.7%", "90.3%", "\u25b2 +0.4%")
    assert payload["winner"]["category"] == "Energy"
    assert payload["note"].endswith("W39 headline (all stores): Energy 90.8%, Sport 88.3%")
    html = Template(W37_MACROS + "{{ comparison_page(chart, theme) }}").render(
        chart=payload, theme=theme_for_profile("impulse-w37"),
    )
    assert "<th>Prev Wk (W39)</th>" in html and "same stores" not in html

    regions = pd.DataFrame([
        {"metric": "Distribution Tier 1 %", "chart_group": "distribution_region_snapshot", "region": "DUBLIN",
         "period": period, "value": value, "lfl_prev_value": restated, "fascia": "Convenience", "tier": "Tier 1",
         "product": None, "sku": None}
        for period, value, restated in (("W39 2026", .872, None), ("W40 2026", .880, .871))
    ])
    regions.attrs["report_anchor"] = "W40 2026"
    region = special_payload(regions, {"render_mode": "region_map", "chart_type": "kpi_number",
                                       "as_of_label": "W40 2026"}, embed=lambda path, limit: "data:image/png;base64,")
    assert region["mover"] == "Biggest mover this week: Dublin Distribution \u25b2 +0.9% vs last week"
