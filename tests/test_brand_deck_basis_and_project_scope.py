from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import availability_source
import data_layer

PROJECT_FILTER = 'TREATAS({"ROI Audit Project (Agency)"}, \'d_Projects\'[Project_Name])'
# The W31 client deck's brand pages (slides 6-7 and 11-12) and their W31 chart values; its Distribution Summary
# showed Energy 96.5% and Zero 80.4%.
W31_ENERGY = {
    "BRANDA ENERGY ORANGE 500ML (PMP/NON FLASHED)": .985,
    "BRANDA ENERGY ORANGE 380ML": .976,
    "BRANDA ENERGY ORIGINAL 380ML": .975,
    "BRANDA ENERGY ORIGINAL 500ML (PMP/NON FLASHED)": .982,
    "BRANDA ENERGY ORIGINAL CAN 330ML (PMP/NON FLASHED)": .909,
}
W31_ZERO = {
    "BRANDA ZERO PINK 500ML (PMP/NON FLASHED)": .924,
    "BRANDA ZERO MANDARIN 500ML": .899,
    "BRANDA ZERO ORIGINAL 500ML (PMP/NON FLASHED)": .945,
    "BRANDA ZERO ORIGINAL CAN PMP \u20ac1.50 330ML": .728,
    "BRANDA ZERO ORIGINAL 380ML": .756,
    "BRANDA ZERO PINK CAN PMP \u20ac1.50 330ML": .573,
}
# Source spellings that differ from the page names (as in the live product list).
SOURCE_NAMES = {"BRANDA ZERO MANDARIN 500ML": "BRANDA ZERO MANDRIN 500ML",
                "BRANDA ZERO ORIGINAL 380ML": "Branda Zero Original 380ML 380ML"}


def _row(product: str, sku: str | None, value: float, chart_group: str, period: str = "W31 2026") -> dict:
    return {"product": product, "fascia": "Convenience", "period": period, "period_label": "P8 2026",
            "metric": "Distribution %", "value": value, "source": "test", "chart_group": chart_group,
            "tier": None, "sku": sku, "region": None, "wow_delta": None, "wow_delta_label": None}


def _sku_rows() -> pd.DataFrame:
    rows = [_row("Energy", name, value, "distribution_sku") for name, value in W31_ENERGY.items()]
    rows += [_row("Zero", SOURCE_NAMES.get(name, name), value, "distribution_sku") for name, value in W31_ZERO.items()]
    rows += [
        _row("Energy", "BRANDA ENERGY CHERRY 900ML", .10, "distribution_sku"),        # not on a brand page
        _row("BrandX", "BRAND_X MANGO AND LEMON ENERGY DRINK 4 X 335ML", .11, "distribution_sku"),
        _row("Energy", "BRANDA ENERGY ORANGE 380ML", .976, "distribution_sku"),     # duplicate row: counted once
    ]
    return pd.DataFrame(rows)


def test_brand_is_the_simple_average_of_its_page_skus_and_reproduces_the_w31_deck() -> None:
    pooled = pd.DataFrame([
        _row("Energy", None, .453, "distribution_brand"), _row("Zero", None, .556, "distribution_brand"),
        _row("Brandc", None, .576, "distribution_brand"),
    ])
    pooled.attrs["source_diagnostics"] = [{"code": "store-universe", "status": "ok"}]
    brands = data_layer._deck_basis_brand_rows(
        _sku_rows(), pooled, page_skus=[*W31_ENERGY, *W31_ZERO], channel_name="Convenience",
    )
    values = brands.set_index("product")["value"]
    assert round(values["Energy"] * 100, 1) == 96.5
    assert round(values["Zero"] * 100, 1) == 80.4
    assert values["Brandc"] == .576                     # no page SKUs here: keeps the pooled figure
    assert "BrandX" not in values.index                  # SKUs off the brand pages never form a brand figure
    assert len(brands) == 3 and set(brands["chart_group"]) == {"distribution_brand"}
    assert brands.loc[brands["product"] == "Energy", "source"].iloc[0].startswith("deck-basis-brand-sku-page-average")
    assert brands.attrs["source_diagnostics"] == pooled.attrs["source_diagnostics"]


def test_a_brand_with_page_skus_never_mixes_in_pooled_weeks() -> None:
    sku = pd.DataFrame([_row("Energy", "BRANDA ENERGY ORANGE 380ML", .9, "distribution_sku", "W40 2026")])
    pooled = pd.DataFrame([
        _row("Energy", None, .45, "distribution_brand", "W39 2026"),
        _row("Energy", None, .46, "distribution_brand", "W40 2026"),
    ])
    brands = data_layer._deck_basis_brand_rows(sku, pooled, page_skus=["BRANDA ENERGY ORANGE 380ML"],
                                              channel_name="Convenience")
    assert brands[["period", "value"]].values.tolist() == [["W40 2026", .9]]


def test_w37_profile_supplies_its_brand_page_skus() -> None:
    skus = data_layer._brand_page_skus("impulse-w37")
    assert len(skus) == 34 and skus[0] == "BRANDA ENERGY ORANGE 500ML (PMP/NON FLASHED)"
    assert "BRANDA SPORT RASPBERRY 500ML (PMP/NON FLASHED)" in skus
    assert data_layer._brand_page_skus("no-such-profile") == ()


def test_availability_queries_count_the_roi_audit_project_only() -> None:
    tables = availability_source.filter_tables(channel_name="Convenience", weeks=["W40 2026"])
    assert PROJECT_FILTER in tables
    assert PROJECT_FILTER in availability_source.availability_counts_query("brand", tables)
    assert PROJECT_FILTER in availability_source.audited_surveys_query("Convenience", ["W40 2026"], ["T1"])
