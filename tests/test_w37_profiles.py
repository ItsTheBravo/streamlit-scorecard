from __future__ import annotations

from copy import deepcopy

import pandas as pd
import pytest

from deck_contracts import audit_layout, get_reference_deck_contract
from layout_engine import compute_layout, filter_dataframe_for_spec, normalize_sku_key
from report_profiles import IMPULSE_WEEKLY_W37
from w37_rendering import CORE_GROUPS


def _rows(fascia: str = "Convenience") -> pd.DataFrame:
    rows = [
        {"metric": "Coverage %", "chart_group": "summary", "value": .975},
        {"metric": "Share of Shelf %", "chart_group": "summary", "value": .232},
        {"metric": "Cases Transferred", "chart_group": "summary", "value": 30640},
        {"metric": "Distribution %", "chart_group": "distribution_sku", "value": .5, "product": "Zero", "sku": "Branda Zero Mandrin 500ML"},
        {"metric": "Distribution %", "chart_group": "distribution_sku", "value": .7, "product": "Zero", "sku": "Branda Zero Original 380ML 380ML"},
        # Live product-list spelling since the Field System switch (every week, legacy weeks relabelled too).
        {"metric": "Distribution %", "chart_group": "distribution_sku", "value": .9, "product": "Sport", "sku": "BRANDA SPORT RASBERRY 500ML (PMP/NON FLASHED)"},
    ]
    return pd.DataFrame([
        {"product": None, "sku": None, "tier": None, "region": None, "wow_delta": None,
         "fascia": fascia, "period": "W37 2026", "period_label": "P10 2026", **row}
        for row in rows
    ])


def _pages() -> list[dict]:
    return compute_layout(
        _rows(), selected_channel="Convenience", active_filters={"week": ["W37 2026"]},
        reference_profile="impulse-w37",
    )


def test_w37_is_a_distinct_24_page_profile_with_exact_source_sequence() -> None:
    pages = _pages()
    assert len(pages) == 24
    assert [page["source_slide"] for page in pages] == [number for number in range(1, 26) if number != 10]
    assert audit_layout(pages, IMPULSE_WEEKLY_W37).matches
    assert len(get_reference_deck_contract(channel="convenience", cadence="weekly").pages) == 31
    assert get_reference_deck_contract(
        channel="convenience", cadence="weekly", reference_profile="impulse-w37"
    ) is IMPULSE_WEEKLY_W37


def test_w37_sku_inventory_and_layout_are_not_inferred_from_available_data() -> None:
    pages = _pages()
    skus = [slot["spec"]["sku_name"] for page in pages for slot in page["charts"] if "sku_name" in slot["spec"]]
    assert len(skus) == len(set(skus)) == 34
    assert "BRANDA ENERGY CHERRY 500ML" in skus
    assert not any("WILD BERRY" in sku for sku in skus)
    assert [len(page["charts"]) for page in pages if page["page_id"].startswith("category-sport")] == [3, 2, 2]
    assert not any(page["page_id"].startswith("npd-") for page in pages)


def test_correct_chart_types_and_explicit_label_policies() -> None:
    pages = {page["page_id"]: page for page in _pages()}
    assert pages["by-region-summary"]["charts"][0]["spec"]["chart_type"] == "kpi_number"
    assert pages["activations"]["charts"][0]["spec"]["chart_type"] == "kpi_number"
    assert pages["distribution-summary-table"]["charts"][0]["spec"]["chart_type"] == "table"
    assert pages["secondary-coolers"]["charts"][0]["spec"]["chart_type"] == "bar"
    allowed_all = ("sku-trend::", "distribution-tier-trend-tier-", "w37-share-trend")
    for page in pages.values():
        for slot in page["charts"]:
            spec = slot["spec"]
            if spec.get("label_strategy") == "all":
                assert spec["id"].startswith(allowed_all)
    assert pages["eposfeed-yoy"]["charts"][0]["spec"]["label_strategy"] == "none"
    energy = [slot["spec"] for name, page in pages.items() if name.startswith("category-energy") for slot in page["charts"]]
    assert len(energy) == 6
    assert all(spec["render_mode"] == "chartjs_energy_pilot" and not spec["show_y_axis"] for spec in energy)


def test_aliases_join_real_source_names_without_flavor_or_pack_size_fallbacks() -> None:
    joined = set()
    for page in _pages():
        for slot in page["charts"]:
            spec = slot["spec"]
            if spec.get("sku_name") in (
                "BRANDA ZERO MANDARIN 500ML", "BRANDA ZERO ORIGINAL 380ML",
                "BRANDA SPORT RASPBERRY 500ML (PMP/NON FLASHED)",
            ):
                rows = filter_dataframe_for_spec(_rows(), spec)
                assert len(rows) == 1
                assert rows.attrs["report_anchor"] == "W37 2026"
                joined.add(spec["sku_name"])
                if "MANDARIN" in spec["sku_name"]:
                    assert rows.attrs["expected_weeks"][0] == "W23 2026"
    assert len(joined) == 3
    # Spelling aliases only: the 750ml and 4-pack Raspberry lines stay distinct SKUs.
    assert normalize_sku_key("BRANDA SPORT RASPBERRY 750ML PMP \u20ac2.50") != normalize_sku_key(
        "BRANDA SPORT RASBERRY 500ML (PMP/NON FLASHED)")


def test_structure_audit_rejects_wrong_title_sku_and_chart_type() -> None:
    pages = deepcopy(_pages())
    pages[1]["title"] = "Wrong title"
    pages[2]["charts"][0]["spec"]["chart_type"] = "bar"
    pages[5]["charts"][0]["spec"]["sku_name"] = "Wrong SKU"
    audit = audit_layout(pages, IMPULSE_WEEKLY_W37)
    assert not audit.matches
    assert len(audit.content_mismatches) == 3


def test_single_retailer_does_not_change_grocery_into_impulse() -> None:
    pages = compute_layout(_rows("RETAILER_A"), selected_channel="Grocery")
    ids = [page["page_id"] for page in pages]
    assert len(pages) == 22
    assert "retailer_a-weekly-summary" in ids and "retailer_e-weekly-summary" in ids
    assert "weekly-summary" not in ids and "cases-top-20-wholesalerb" not in ids
    filtered = compute_layout(
        _rows("RETAILER_A"), selected_channel="Grocery", active_filters={"badges": ["RETAILER_A"]}
    )
    assert not any(page["page_id"].startswith("retailer_e-") for page in filtered)


def test_incompatible_or_unimplemented_profiles_do_not_silently_fall_back() -> None:
    with pytest.raises(ValueError, match="channel"):
        compute_layout(_rows("RETAILER_A"), selected_channel="Grocery", reference_profile="impulse-w37")
    with pytest.raises(NotImplementedError, match="layout"):
        compute_layout(
            _rows(), selected_channel="Convenience", reference_profile="impulse-p8",
            active_filters={"period": ["P8 2026"]},
        )


def test_core_range_is_cumulative_with_correct_membership_and_targets() -> None:
    assert [group["size"] for group in CORE_GROUPS] == ["8ft", "12ft", "16ft+"]
    assert [group["target"] for group in CORE_GROUPS] == ["95%", "75%", "75%"]
    assert [len(group["skus"]) for group in CORE_GROUPS] == [14, 11, 6]
    core = [sku for group in CORE_GROUPS for sku in group["skus"]]
    expected = {sku for page in IMPULSE_WEEKLY_W37.pages for sku in page.skus if not sku.startswith("BRANDD")}
    assert len(core) == len(set(core)) == 31
    assert set(core) == expected


def test_core_range_order_matches_the_reviewed_asset_manifest() -> None:
    import json
    from pathlib import Path
    path = Path(__file__).resolve().parents[1] / "files" / "scorecard_w37" / "manifest.json"
    reference = json.loads(path.read_text(encoding="utf-8"))["core_range_reference"]["rows"]
    for group in CORE_GROUPS:
        assert list(group["skus"]) == [sku for row in reference[group["size"]] for sku in row]
