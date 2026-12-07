from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))


def _load_impulse_w36_summary() -> dict:
    path = PROJECT_ROOT / "reference_data" / "impulse_weekly_w36_summary.json"
    return json.loads(path.read_text(encoding="utf-8"))


def test_impulse_w36_summary_contract_matches_reference_deck_shape() -> None:
    contract = _load_impulse_w36_summary()

    assert contract["schema_version"] == 1
    assert contract["channel"] == "convenience"
    assert contract["cadence"] == "weekly"
    assert contract["week"] == "W36 2026"
    assert contract["page_count"] == 31
    assert set(contract["distribution"]) == {"Tier 1", "Tier 2", "Tier 3"}


def test_impulse_w36_coverage_contract_preserves_displayed_value_and_supporting_ratio() -> None:
    coverage = _load_impulse_w36_summary()["coverage"]

    assert coverage["stores_visited"] / coverage["store_universe"] == pytest.approx(
        coverage["computed_store_ratio"],
    )
    assert coverage["current"] - coverage["computed_store_ratio"] == pytest.approx(
        0.0008108108108109,
    )
    assert coverage["current"] - coverage["previous"] == pytest.approx(
        coverage["delta"],
        abs=0.0005,
    )


def test_impulse_w36_summary_deltas_are_internally_consistent() -> None:
    contract = _load_impulse_w36_summary()

    assert contract["space"]["current"] - contract["space"]["previous"] == pytest.approx(
        contract["space"]["delta"],
        abs=0.0005,
    )
    for tier_values in contract["distribution"].values():
        assert tier_values["current"] - tier_values["previous"] == pytest.approx(
            tier_values["delta"],
            abs=0.0005,
        )
    cases = contract["cases_transferred"]
    assert cases["current"] - cases["previous"] == cases["delta"]
