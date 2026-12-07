from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from deck_contracts import (
    GROCERY_PERIOD_P8,
    GROCERY_WEEKLY_W36,
    IMPULSE_PERIOD_P8,
    IMPULSE_WEEKLY_W36,
    DeckContract,
    DeckPageContract,
    audit_page_ids,
    get_reference_deck_contract,
)


def test_impulse_weekly_contract_has_31_pages_and_closes_last() -> None:
    assert len(IMPULSE_WEEKLY_W36.pages) == 31
    assert IMPULSE_WEEKLY_W36.pages[0].page_id == "cover-page"
    assert IMPULSE_WEEKLY_W36.pages[-1].page_id == "closing-page"
    assert IMPULSE_WEEKLY_W36.pages[-1].source_slide == 24


def test_impulse_weekly_contract_contains_required_late_sections() -> None:
    page_ids = {page.page_id for page in IMPULSE_WEEKLY_W36.pages}
    assert {
        "cases-top-20-wholesalerb",
        "activations-brand_x",
        "cases-rest-of-trade",
        "npd-mandarin",
        "npd-brand_x",
        "npd-brandb-summer-fruits",
        "npd-cool-mint",
    }.issubset(page_ids)


def test_grocery_weekly_contract_has_retailer_blocks_and_closes_last() -> None:
    assert len(GROCERY_WEEKLY_W36.pages) == 22
    assert GROCERY_WEEKLY_W36.pages[0].page_id == "cover-page"
    assert GROCERY_WEEKLY_W36.pages[-1].page_id == "closing-page"

    retailer_a_positions = [
        index for index, page in enumerate(GROCERY_WEEKLY_W36.pages) if page.retailer == "RETAILER_A"
    ]
    retailer_e_positions = [
        index for index, page in enumerate(GROCERY_WEEKLY_W36.pages) if page.retailer == "RETAILER_E"
    ]
    assert retailer_a_positions
    assert retailer_e_positions
    assert max(retailer_a_positions) < min(retailer_e_positions)
    assert all(
        page.skus
        for page in GROCERY_WEEKLY_W36.pages
        if page.kind == "sku_trend"
    )


def test_contract_validation_rejects_duplicate_page_ids() -> None:
    contract = DeckContract(
        channel="convenience",
        cadence="weekly",
        reference_file="duplicate.pptx",
        pages=(
            DeckPageContract("cover-page", "Cover", "cover", 1),
            DeckPageContract("cover-page", "Closing", "closing", 2),
        ),
    )

    with pytest.raises(ValueError, match="duplicate page IDs"):
        contract.validate()


def test_impulse_period_contract_matches_p8_reference_structure() -> None:
    contract = get_reference_deck_contract(channel="convenience", cadence="period")

    assert contract is IMPULSE_PERIOD_P8
    assert len(contract.pages) == 24
    assert contract.pages[0].kind == "cover"
    assert contract.pages[-1].kind == "closing"
    assert contract.pages[-2].page_id == "period-pos-activations"


def test_grocery_period_contract_matches_p8_retailer_order() -> None:
    contract = get_reference_deck_contract(channel="grocery", cadence="period")

    assert contract is GROCERY_PERIOD_P8
    assert len(contract.pages) == 24
    retailer_a_positions = [
        index for index, page in enumerate(contract.pages) if page.retailer == "RETAILER_A"
    ]
    retailer_e_positions = [
        index for index, page in enumerate(contract.pages) if page.retailer == "RETAILER_E"
    ]
    assert max(retailer_a_positions) < min(retailer_e_positions)
    assert contract.pages[-1].page_id == "closing-page"


def test_page_audit_reports_missing_unexpected_and_closing_order() -> None:
    actual_page_ids = [
        "cover-page",
        "weekly-summary",
        "unexpected-page",
        "closing-page",
        "retailer_a-weekly-summary",
    ]

    audit = audit_page_ids(actual_page_ids, GROCERY_WEEKLY_W36)

    assert audit.matches is False
    assert audit.actual_count == 5
    assert audit.expected_count == 22
    assert "retailer_a-tier-trend" in audit.missing_page_ids
    assert audit.unexpected_page_ids == ("weekly-summary", "unexpected-page")
    assert audit.common_pages_in_expected_order is False
    assert audit.closing_page_is_last is False


def test_page_audit_accepts_exact_contract_order() -> None:
    actual_page_ids = [page.page_id for page in IMPULSE_WEEKLY_W36.pages]

    audit = audit_page_ids(actual_page_ids, IMPULSE_WEEKLY_W36)

    assert audit.matches is True
    assert audit.missing_page_ids == ()
    assert audit.unexpected_page_ids == ()
    assert audit.common_pages_in_expected_order is True
    assert audit.closing_page_is_last is True
