from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import data_layer
import sql_source
from core_range_spec import infer_product_from_sku
from data_layer import DashboardFilters
from deck_contracts import audit_layout, get_reference_deck_contract
from export_pdf import _automatic_axis_range, _build_pdf_pages, _resolve_axis_range, render_report_html
from layout_engine import compute_layout, filter_dataframe_for_spec
from report_profiles import GROCERY_WEEKLY_W39, REPORT_PROFILES, uses_w37_style
from scorecard_theme import theme_for_profile


# --- Space: every correct capture taken in the week ----------------------------------------------------------

def _captures() -> pd.DataFrame:
    rows = [
        ("v1", "A", date(2026, 9, 22), 20.0, 100.0),
        ("v2", "A", date(2026, 9, 29), 4485.0, 268.0),   # faulty: Client above total
        ("v3", "B", date(2026, 9, 23), 30.0, 100.0),
        ("v4", "C", date(2026, 9, 30), 154.0, 154.0),    # faulty: Client equals total
        ("v5", "D", date(2026, 9, 30), 0.0, 0.0),        # faulty: no total
    ]
    return pd.DataFrame([
        {"visit_id": visit, "store_id": store, "store": store, "badge": "BANNERJ", "lr_code": store,
         "start_datetime": pd.Timestamp(day), "visit_date": day, "client_facings": client, "total_facings": total}
        for visit, store, day, client, total in rows
    ])


def test_share_counts_the_correct_captures_taken_in_the_week_like_the_dashboard() -> None:
    w39 = sql_source.share_snapshot(_captures(), date(2026, 9, 27))
    assert (w39.numerator, w39.denominator, w39.stores, w39.faulty_captures) == (50.0, 200.0, 2, 0)
    # Every W40 capture is faulty, and A's W39 capture does not stand in for its faulty W40 one.
    w40 = sql_source.share_snapshot(_captures(), date(2026, 10, 4))
    assert (w40.value, w40.stores, w40.captures, w40.faulty_captures) == (None, 0, 0, 3)
    assert set(sql_source.correct_share_captures(_captures())["visit_id"]) == {"v1", "v3"}


def test_legacy_share_queries_use_the_capture_check_on_the_captures_taken_in_the_week() -> None:
    tables = data_layer._share_filter_tables(filters=DashboardFilters(), channel_name="Convenience", channel_badges=[])
    assert "TREATAS({\"Correct\"}, 'fact_Facings'[Capture Check])" in tables
    assert not any("Total Facings]" in table for table in tables)
    block = data_layer._share_define_block()
    # Plain measures in the week (or period) in context: no store's latest capture from earlier weeks.
    assert f"MEASURE '_Measures'[{data_layer.SHARE_MEASURE}] = [Facings %]" in block
    assert "REMOVEFILTERS" not in block and "_asOfDate" not in block


def test_share_counts_large_totals_like_the_dashboard() -> None:
    # Agreed 8 October 2026: no 1,500-facing typo rule, as the dashboard (Bannero Glenvale's 71 / 2,360 counts in W40).
    captures = pd.concat([_captures(), _captures().iloc[[0]].assign(
        visit_id="v6", start_datetime=pd.Timestamp(2026, 10, 1), visit_date=date(2026, 10, 1),
        client_facings=106.0, total_facings=4123.0,
    ), _captures().iloc[[2]].assign(
        visit_id="v7", start_datetime=pd.Timestamp(2026, 10, 1), visit_date=date(2026, 10, 1),
        client_facings=300.0, total_facings=1500.0,
    )], ignore_index=True)
    assert set(sql_source.correct_share_captures(captures)["visit_id"]) == {"v1", "v3", "v6", "v7"}
    snapshot = sql_source.share_snapshot(captures, date(2026, 10, 4))
    assert (snapshot.numerator, snapshot.denominator, snapshot.stores) == (406.0, 5623.0, 2)


def test_summary_footnote_names_the_field_system_coverage_basis() -> None:
    from export_pdf import _coverage_note

    frame = pd.DataFrame([
        {"metric": "Coverage %", "period": "W40 2026", "period_label": "P10 2026", "source": data_layer.SQL_COVERAGE_SOURCE},
        {"metric": "Coverage %", "period": "W38 2026", "period_label": "P9 2026", "source": "legacy:coverage"},
    ])
    assert _coverage_note(frame, "W40 2026") == "Coverage = completed / scheduled calls, P10 period to date"
    assert _coverage_note(frame, "W38 2026") == ""
    assert _coverage_note(frame, None) == ""


# --- Grocery W39 layout ---------------------------------------------------------------------------------------

def _grocery_rows() -> pd.DataFrame:
    rows = []
    for fascia, base in (("RETAILER_A", .84), ("RETAILER_E", .82)):
        for number in range(19, 41):
            week = f"W{number} 2026"
            for tier, offset in (("Tier 1", 0), ("Tier 2", -.4)):
                rows.append({"metric": "Distribution %", "chart_group": "distribution_tier_trend", "tier": tier,
                             "value": base + offset + number / 1000, "fascia": fascia, "period": week})
            for page in GROCERY_WEEKLY_W39.pages:
                if page.retailer == fascia:
                    for sku in page.skus:
                        rows.append({"metric": "Distribution %", "chart_group": "distribution_sku", "tier": "Tier 1",
                                     "value": .9, "fascia": fascia, "period": week, "sku": sku,
                                     "product": infer_product_from_sku(sku)})
    return pd.DataFrame([{"product": None, "sku": None, "region": None, "wow_delta": None, "period_label": "P10 2026",
                          **row} for row in rows])


def _grocery_pages() -> list[dict]:
    return compute_layout(_grocery_rows(), selected_channel="Grocery", active_filters={"week": ["W40 2026"]},
                          reference_profile="grocery-w39")


def test_grocery_w39_is_the_sent_deck_page_for_page() -> None:
    pages = _grocery_pages()
    assert len(pages) == 22
    assert [page["title"] for page in pages][:4] == [
        "Cover", "RetailerA Stores", "Availability Trend by Tier", "Energy \u2013 Availability Trend",
    ]
    assert [page["page_id"] for page in pages if page["kind"] == "divider"] == ["retailer_a-divider", "retailer_e-divider"]
    assert audit_layout(pages, GROCERY_WEEKLY_W39).matches
    assert get_reference_deck_contract(channel="grocery", cadence="weekly", reference_profile="grocery-w39") \
        is GROCERY_WEEKLY_W39
    assert REPORT_PROFILES["grocery-w39"].implemented and uses_w37_style("grocery-w39")
    tier = next(page for page in pages if page["page_id"] == "retailer_e-tier-trend")
    specs = [slot["spec"] for slot in tier["charts"]]
    assert [spec["title"] for spec in specs] == ["Tier 1", "Tier 2"]
    assert all(spec["filters"]["fascia"] == ["RETAILER_E"] and spec["history_weeks"] == 21 for spec in specs)
    assert specs[1]["y_axis_range"] == [.28, .64] and specs[0]["y_axis_range"] == "auto"
    rows = filter_dataframe_for_spec(_grocery_rows(), specs[0])
    assert set(rows["fascia"]) == {"RETAILER_E"} and rows["period"].tolist()[0] == "W20 2026" and len(rows) == 21


def test_grocery_w39_renders_dividers_and_retailer_charts_in_the_deck_style() -> None:
    frame = _grocery_rows()
    frame.attrs["source_issues"] = [
        "Coverage %: not on the Grocery deck [x]", "Distribution SKU: shown on the Grocery deck [y]",
    ]
    pages = _grocery_pages()
    theme = theme_for_profile("grocery-w39")
    payloads = _build_pdf_pages(frame, pages, theme)
    divider = payloads[1]
    assert divider["is_branded_page"] and not divider["show_header"] and divider["w37_style"]
    assert divider["charts"][0]["divider_title"] == "RetailerA Stores"
    assert divider["charts"][0]["divider_image_data_uri"].startswith("data:image/png;base64,")
    assert divider["issues"] == ["Distribution SKU: shown on the Grocery deck [y]"]
    sku_page = payloads[3]
    assert [chart["sku_name"] for chart in sku_page["charts"]] == list(GROCERY_WEEKLY_W39.pages[3].skus)
    html = render_report_html(pages=payloads[:4], theme=theme, generated_at="fixed")
    assert 'class="divider-title">RetailerA Stores<' in html and "profile-w37 page--divider" in html


def test_automatic_axis_follows_powerpoint_rules() -> None:
    assert _automatic_axis_range([.873, .986]) == pytest.approx([.80, 1.0])     # spread under a sixth: not zero-based
    assert _automatic_axis_range([.10, .60]) == pytest.approx([0.0, .70])       # wide spread: zero-based
    resolved = _resolve_axis_range({"y_axis_range": [.17, .63], "axis_headroom": True}, [.43, .45])
    assert resolved == pytest.approx([.17 - .46 * .04, .63 + .46 * .22])
