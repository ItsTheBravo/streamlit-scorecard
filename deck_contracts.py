from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any
from typing import Literal

ChannelKey = Literal["convenience", "grocery"]
CadenceKey = Literal["weekly", "period"]
PageKind = Literal[
    "cover",
    "summary",
    "region_summary",
    "tier_trend",
    "distribution_summary",
    "sku_trend",
    "core_range",
    "share",
    "secondary_coolers",
    "activations",
    "eposfeed",
    "cases",
    "activation_story",
    "npd_focus",
    "headlines",
    "period_summary",
    "space_trends",
    "pos_activations",
    "divider",
    "closing",
]


@dataclass(frozen=True)
class DeckPageContract:
    page_id: str
    title: str
    kind: PageKind
    source_slide: int
    retailer: str | None = None
    skus: tuple[str, ...] = ()


@dataclass(frozen=True)
class DeckContract:
    channel: ChannelKey
    cadence: CadenceKey
    reference_file: str
    pages: tuple[DeckPageContract, ...]

    def validate(self) -> None:
        if not self.pages:
            raise ValueError("A deck contract must contain at least one page.")
        page_ids = [page.page_id for page in self.pages]
        if len(page_ids) != len(set(page_ids)):
            raise ValueError(f"Deck contract contains duplicate page IDs: {self.reference_file}")
        if self.pages[0].kind != "cover":
            raise ValueError(f"Deck contract must begin with a cover page: {self.reference_file}")
        if self.pages[-1].kind != "closing":
            raise ValueError(f"Deck contract must end with a closing page: {self.reference_file}")


@dataclass(frozen=True)
class DeckContractAudit:
    expected_count: int
    actual_count: int
    missing_page_ids: tuple[str, ...]
    unexpected_page_ids: tuple[str, ...]
    common_pages_in_expected_order: bool
    closing_page_is_last: bool
    content_mismatches: tuple[str, ...] = ()

    @property
    def matches(self) -> bool:
        return (
            self.expected_count == self.actual_count
            and not self.missing_page_ids
            and not self.unexpected_page_ids
            and self.common_pages_in_expected_order
            and self.closing_page_is_last
            and not self.content_mismatches
        )


IMPULSE_WEEKLY_W36 = DeckContract(
    channel="convenience",
    cadence="weekly",
    reference_file="Client_Impulse_Scorecard_W36.pptx",
    pages=(
        DeckPageContract("cover-page", "Cover", "cover", 1),
        DeckPageContract("weekly-summary", "Weekly Summary", "summary", 2),
        DeckPageContract("by-region-summary", "By Region Summary", "region_summary", 3),
        DeckPageContract("roi-distribution-tier", "ROI Distribution", "tier_trend", 4),
        DeckPageContract("distribution-summary-table", "Distribution Summary", "distribution_summary", 5),
        DeckPageContract("category-energy-1", "Energy Availability", "sku_trend", 6),
        DeckPageContract("category-energy-2", "Energy Availability", "sku_trend", 7),
        DeckPageContract("category-sport-1", "Sport Availability", "sku_trend", 8),
        DeckPageContract("category-sport-2", "Sport Availability", "sku_trend", 9),
        DeckPageContract("category-sport-3", "Sport Availability", "sku_trend", 10),
        DeckPageContract("category-zero-1", "Zero Availability", "sku_trend", 11),
        DeckPageContract("category-zero-2", "Zero Availability", "sku_trend", 12),
        DeckPageContract("category-brandb-1", "Brandb Availability", "sku_trend", 13),
        DeckPageContract("category-brandb-2", "Brandb Availability", "sku_trend", 14),
        DeckPageContract("category-brand_x-1", "BrandX Availability", "sku_trend", 15),
        DeckPageContract("category-brand_x-2", "BrandX Availability", "sku_trend", 16),
        DeckPageContract("category-alert-brandc-1", "Alert / Brandc Availability", "sku_trend", 17),
        DeckPageContract("category-brandd-1", "BRANDD Availability", "sku_trend", 18),
        DeckPageContract("roi-core-range-2026", "ROI Core Range 2026", "core_range", 19),
        DeckPageContract("roi-share-of-shelf", "ROI Share of Shelf", "share", 20),
        DeckPageContract("secondary-coolers", "ROI - Secondary Coolers by Type YTD", "secondary_coolers", 21),
        DeckPageContract("activations", "Activations", "activations", 22),
        DeckPageContract("eposfeed-yoy", "ROI - Eposfeed", "eposfeed", 23),
        DeckPageContract("cases-top-20-wholesalerb", "ROI - Cases Transferred - Top 20 WholesalerB", "cases", 25),
        DeckPageContract("activations-brand_x", "Activations - BrandX", "activation_story", 26),
        DeckPageContract("cases-rest-of-trade", "ROI - Cases Transferred - Rest of Trade", "cases", 27),
        DeckPageContract("npd-mandarin", "ROI Mandarin Availability", "npd_focus", 28),
        DeckPageContract("npd-brand_x", "ROI BrandX Availability", "npd_focus", 29),
        DeckPageContract("npd-brandb-summer-fruits", "ROI Brandb Summer Fruits Availability", "npd_focus", 30),
        DeckPageContract("npd-cool-mint", "ROI Cool Mint Availability", "npd_focus", 31),
        DeckPageContract("closing-page", "Closing", "closing", 24),
    ),
)


GROCERY_WEEKLY_W36 = DeckContract(
    channel="grocery",
    cadence="weekly",
    reference_file="Client_Grocery_Scorecard_W36.pptx",
    pages=(
        DeckPageContract("cover-page", "Cover", "cover", 1),
        DeckPageContract("retailer_a-weekly-summary", "RetailerA Stores", "summary", 2, retailer="RETAILER_A"),
        DeckPageContract("retailer_a-tier-trend", "RetailerA Availability Trend by Tier", "tier_trend", 3, retailer="RETAILER_A"),
        DeckPageContract(
            "retailer_a-energy-1",
            "Energy Availability",
            "sku_trend",
            4,
            retailer="RETAILER_A",
            skus=(
                "BRANDA ENERGY ORANGE 500ML (PMP/NON FLASHED)",
                "BRANDA ENERGY ORANGE 380ML",
                "BRANDA ENERGY ORIGINAL 380ML",
            ),
        ),
        DeckPageContract(
            "retailer_a-energy-2",
            "Energy Availability",
            "sku_trend",
            5,
            retailer="RETAILER_A",
            skus=(
                "BRANDA ENERGY ORIGINAL 500ML (PMP/NON FLASHED)",
                "BRANDA ENERGY ORIGINAL CAN 330ML (PMP/NON FLASHED)",
            ),
        ),
        DeckPageContract(
            "retailer_a-sport-1",
            "Sport Availability",
            "sku_trend",
            6,
            retailer="RETAILER_A",
            skus=(
                "BRANDA SPORT ORANGE 750ML PMP €2.50",
                "BRANDA SPORT RASPBERRY 750ML PMP €2.50",
            ),
        ),
        DeckPageContract(
            "retailer_a-sport-2",
            "Sport Availability",
            "sku_trend",
            7,
            retailer="RETAILER_A",
            skus=(
                "BRANDA SPORT ORANGE 500ML (PMP/NON FLASHED)",
                "BRANDA SPORT ORANGE CARBONATED SPARKLING 500ML",
            ),
        ),
        DeckPageContract(
            "retailer_a-zero-1",
            "Zero Availability",
            "sku_trend",
            8,
            retailer="RETAILER_A",
            skus=(
                "BRANDA ZERO PINK 500ML (PMP/NON FLASHED)",
                "BRANDA ZERO ORIGINAL 500ML (PMP/NON FLASHED)",
            ),
        ),
        DeckPageContract(
            "retailer_a-zero-2",
            "Zero Availability",
            "sku_trend",
            9,
            retailer="RETAILER_A",
            skus=(
                "BRANDA ZERO ORIGINAL CAN PMP €1.50 330ML",
                "BRANDA ZERO MANDRIN 500ML",
            ),
        ),
        DeckPageContract(
            "retailer_a-brand_x-1",
            "BrandX Availability",
            "sku_trend",
            10,
            retailer="RETAILER_A",
            skus=(
                "BRAND_X MANGO LEMONADE 355ML",
                "BRAND_X STRAWBERRY WATERMELON 355ML",
                "BRAND_X RASPBERRY PEACH 355ML",
            ),
        ),
        DeckPageContract(
            "retailer_a-alert-1",
            "Alert Availability",
            "sku_trend",
            11,
            retailer="RETAILER_A",
            skus=(
                "BRANDA ALERT ORIGINAL CAN 500ML",
                "BRANDA ALERT BLUE RUSH CAN 500ML",
            ),
        ),
        DeckPageContract(
            "retailer_a-brandb-1",
            "Brandb Availability",
            "sku_trend",
            12,
            retailer="RETAILER_A",
            skus=(
                "BRANDB BLACKCURRANT TETRA CARTON 250ML",
                "BRANDB STRAWBERRY 500ML",
                "BRANDB PINEAPPLE & PASSION FRUIT 500ML",
            ),
        ),
        DeckPageContract("retailer_e-weekly-summary", "RetailerE", "summary", 13, retailer="RETAILER_E"),
        DeckPageContract("retailer_e-tier-trend", "RetailerE Availability Trend by Tier", "tier_trend", 14, retailer="RETAILER_E"),
        DeckPageContract(
            "retailer_e-energy-1",
            "Energy Availability",
            "sku_trend",
            15,
            retailer="RETAILER_E",
            skus=(
                "BRANDA ENERGY ORIGINAL 380ML",
                "BRANDA ENERGY ORANGE 380ML",
                "BRANDA ENERGY ORANGE 500ML (PMP/NON FLASHED)",
            ),
        ),
        DeckPageContract(
            "retailer_e-sport-1",
            "Sport Availability",
            "sku_trend",
            16,
            retailer="RETAILER_E",
            skus=(
                "BRANDA SPORT ORANGE 750ML PMP €2.50",
                "BRANDA SPORT RASPBERRY 750ML PMP €2.50",
            ),
        ),
        DeckPageContract(
            "retailer_e-sport-2",
            "Sport Availability",
            "sku_trend",
            17,
            retailer="RETAILER_E",
            skus=(
                "BRANDA SPORT ORANGE 500ML (PMP/NON FLASHED)",
                "BRANDA SPORT ORANGE CARBONATED SPARKLING 500ML",
            ),
        ),
        DeckPageContract(
            "retailer_e-zero-1",
            "Zero Availability",
            "sku_trend",
            18,
            retailer="RETAILER_E",
            skus=(
                "BRANDA ZERO PINK 500ML (PMP/NON FLASHED)",
                "BRANDA ZERO ORIGINAL 500ML (PMP/NON FLASHED)",
            ),
        ),
        DeckPageContract(
            "retailer_e-zero-2",
            "Zero Availability",
            "sku_trend",
            19,
            retailer="RETAILER_E",
            skus=(
                "BRANDA ZERO ORIGINAL CAN PMP €1.50 330ML",
                "BRANDA ZERO MANDRIN 500ML",
            ),
        ),
        DeckPageContract(
            "retailer_e-brandb-1",
            "Brandb Availability",
            "sku_trend",
            20,
            retailer="RETAILER_E",
            skus=(
                "BRANDB BLACKCURRANT 500ML",
                "BRANDB SUMMER FRUITS 500ML",
            ),
        ),
        DeckPageContract(
            "retailer_e-brand_x-1",
            "BrandX Availability",
            "sku_trend",
            21,
            retailer="RETAILER_E",
            skus=(
                "BRAND_X MANGO LEMONADE 355ML",
                "BRAND_X RASPBERRY PEACH 355ML",
            ),
        ),
        DeckPageContract("closing-page", "Closing", "closing", 22),
    ),
)


IMPULSE_PERIOD_P8 = DeckContract(
    channel="convenience",
    cadence="period",
    reference_file="Client-Impulse-P8.pptx",
    pages=(
        DeckPageContract("cover-page", "Convenience Period Scorecard - P8", "cover", 1),
        DeckPageContract("period-summary", "Periodic Summary", "period_summary", 2),
        DeckPageContract("period-headlines", "Headlines - Period 8 vs Period 7", "headlines", 3),
        DeckPageContract("retailerd-headlines", "RetailerD Headlines - P8 vs P7", "headlines", 4, retailer="RetailerD"),
        DeckPageContract("retailerb-headlines", "RetailerB Headlines - P8 vs P7", "headlines", 5, retailer="RETAILERB"),
        DeckPageContract("retailerc-headlines", "RetailerC Headlines - P8 vs P7", "headlines", 6, retailer="RETAILERC"),
        DeckPageContract("period-activity-summary", "Periodic Summary - Activity", "period_summary", 7),
        DeckPageContract("space-trends", "Space Trends", "space_trends", 8),
        DeckPageContract("distribution-by-period", "Distribution By Period", "tier_trend", 9),
        DeckPageContract("period-energy-1", "Energy Tier 1", "sku_trend", 10),
        DeckPageContract("period-energy-2", "Energy Tier 1 (cont.)", "sku_trend", 11),
        DeckPageContract("period-sport-1", "Sport", "sku_trend", 12),
        DeckPageContract("period-sport-2", "Sport (cont.)", "sku_trend", 13),
        DeckPageContract("period-brandb", "Brandb", "sku_trend", 14),
        DeckPageContract("period-alert", "Alert", "sku_trend", 15),
        DeckPageContract("period-zero-1", "Zero", "sku_trend", 16),
        DeckPageContract("period-zero-2", "Zero (cont.)", "sku_trend", 17),
        DeckPageContract("period-brand_x-1", "BrandX", "sku_trend", 18),
        DeckPageContract("period-brand_x-2", "BrandX (cont.)", "sku_trend", 19),
        DeckPageContract("period-sport-tier2-brandc", "Sport Tier 2 / Brandc", "sku_trend", 20),
        DeckPageContract("period-four-packs", "4 Packs", "sku_trend", 21),
        DeckPageContract("period-brandd", "BRANDD", "sku_trend", 22),
        DeckPageContract("period-pos-activations", "POS Activations", "pos_activations", 23),
        DeckPageContract("closing-page", "Closing", "closing", 24),
    ),
)


GROCERY_PERIOD_P8 = DeckContract(
    channel="grocery",
    cadence="period",
    reference_file="Client-Grocery-P8.pptx",
    pages=(
        DeckPageContract("cover-page", "Grocery Period Scorecard - P8 2026", "cover", 1),
        DeckPageContract("grocery-period-summary", "Periodic Summary", "period_summary", 2),
        DeckPageContract("grocery-distribution-space-trends", "Distribution & Space Trends", "space_trends", 3),
        DeckPageContract("retailer_a-period-summary", "RetailerA Stores", "period_summary", 4, retailer="RETAILER_A"),
        DeckPageContract("retailer_a-distribution-period", "Distribution By Period - RetailerA", "tier_trend", 5, retailer="RETAILER_A"),
        DeckPageContract("retailer_a-period-energy-1", "Energy - RetailerA", "sku_trend", 6, retailer="RETAILER_A"),
        DeckPageContract("retailer_a-period-energy-2", "Energy - RetailerA", "sku_trend", 7, retailer="RETAILER_A"),
        DeckPageContract("retailer_a-period-sport-1", "Sport - RetailerA", "sku_trend", 8, retailer="RETAILER_A"),
        DeckPageContract("retailer_a-period-sport-2", "Sport - RetailerA", "sku_trend", 9, retailer="RETAILER_A"),
        DeckPageContract("retailer_a-period-brandb-1", "Brandb - RetailerA", "sku_trend", 10, retailer="RETAILER_A"),
        DeckPageContract("retailer_a-period-brandb-2", "Brandb - RetailerA", "sku_trend", 11, retailer="RETAILER_A"),
        DeckPageContract("retailer_a-period-alert", "Alert - RetailerA", "sku_trend", 12, retailer="RETAILER_A"),
        DeckPageContract("retailer_a-period-brand_x", "BrandX - RetailerA", "sku_trend", 13, retailer="RETAILER_A"),
        DeckPageContract("retailer_a-period-brandd", "BRANDD - RetailerA", "sku_trend", 14, retailer="RETAILER_A"),
        DeckPageContract("retailer_e-period-summary", "RetailerE", "period_summary", 15, retailer="RETAILER_E"),
        DeckPageContract("retailer_e-distribution-period", "Distribution By Period - RetailerE", "tier_trend", 16, retailer="RETAILER_E"),
        DeckPageContract("retailer_e-period-energy-1", "Energy - RetailerE", "sku_trend", 17, retailer="RETAILER_E"),
        DeckPageContract("retailer_e-period-energy-2", "Energy - RetailerE", "sku_trend", 18, retailer="RETAILER_E"),
        DeckPageContract("retailer_e-period-sport-1", "Sport - RetailerE", "sku_trend", 19, retailer="RETAILER_E"),
        DeckPageContract("retailer_e-period-sport-2", "Sport - RetailerE", "sku_trend", 20, retailer="RETAILER_E"),
        DeckPageContract("retailer_e-period-brandb", "Brandb - RetailerE", "sku_trend", 21, retailer="RETAILER_E"),
        DeckPageContract("retailer_e-period-brand_x", "BrandX - RetailerE", "sku_trend", 22, retailer="RETAILER_E"),
        DeckPageContract("retailer_e-period-brandd", "BRANDD - RetailerE", "sku_trend", 23, retailer="RETAILER_E"),
        DeckPageContract("closing-page", "Closing", "closing", 24),
    ),
)


REFERENCE_DECK_CONTRACTS: dict[tuple[ChannelKey, CadenceKey], DeckContract] = {
    ("convenience", "weekly"): IMPULSE_WEEKLY_W36,
    ("grocery", "weekly"): GROCERY_WEEKLY_W36,
    ("convenience", "period"): IMPULSE_PERIOD_P8,
    ("grocery", "period"): GROCERY_PERIOD_P8,
}


def get_reference_deck_contract(
    *, channel: ChannelKey, cadence: CadenceKey, reference_profile: str | None = None
) -> DeckContract:
    if reference_profile is not None:
        from report_profiles import get_report_profile
        return get_report_profile(reference_profile, channel=channel, cadence=cadence).contract
    try:
        return REFERENCE_DECK_CONTRACTS[(channel, cadence)]
    except KeyError as error:
        raise ValueError(f"No reference deck contract exists for {channel}/{cadence}.") from error


def audit_page_ids(actual_page_ids: list[str], contract: DeckContract) -> DeckContractAudit:
    expected_page_ids = [page.page_id for page in contract.pages]
    expected_set = set(expected_page_ids)
    actual_set = set(actual_page_ids)
    common_actual = [page_id for page_id in actual_page_ids if page_id in expected_set]
    common_expected = [page_id for page_id in expected_page_ids if page_id in actual_set]
    return DeckContractAudit(
        expected_count=len(expected_page_ids),
        actual_count=len(actual_page_ids),
        missing_page_ids=tuple(page_id for page_id in expected_page_ids if page_id not in actual_set),
        unexpected_page_ids=tuple(page_id for page_id in actual_page_ids if page_id not in expected_set),
        common_pages_in_expected_order=common_actual == common_expected,
        closing_page_is_last=bool(actual_page_ids) and actual_page_ids[-1] == "closing-page",
    )


def audit_layout(pages: list[dict[str, Any]], contract: DeckContract) -> DeckContractAudit:
    from core_range_spec import normalize_sku_key

    audit = audit_page_ids([page["page_id"] for page in pages], contract)
    expected = {page.page_id: page for page in contract.pages}
    expected_types = {
        "cover": {"cover"}, "closing": {"closing"}, "summary": {"periodic_summary"},
        "region_summary": {"kpi_number"}, "tier_trend": {"line", "kpi_number", "table"},
        "distribution_summary": {"table"}, "sku_trend": {"line"},
        "core_range": {"core_range_grid"}, "share": {"line"}, "secondary_coolers": {"bar"},
        "activations": {"kpi_number"}, "eposfeed": {"line"}, "cases": {"line", "bar"},
        "activation_story": {"reference_slide"}, "npd_focus": {"reference_slide"}, "divider": {"divider"},
    }
    mismatches: list[str] = []
    for page in pages:
        definition = expected.get(page["page_id"])
        if definition is None:
            continue
        if page["title"] != definition.title:
            mismatches.append(f"{definition.page_id}: title differs from reference.")
        specs = [slot["spec"] for slot in page["charts"]]
        allowed = expected_types.get(definition.kind, set())
        if not specs or any(spec.get("chart_type") not in allowed for spec in specs):
            mismatches.append(f"{definition.page_id}: incorrect or missing visual type.")
        if definition.skus:
            actual_skus = tuple(normalize_sku_key(spec.get("sku_name", "")) for spec in specs)
            if actual_skus != tuple(normalize_sku_key(sku) for sku in definition.skus):
                mismatches.append(f"{definition.page_id}: SKU membership or order differs.")
    return replace(audit, content_mismatches=tuple(mismatches))


for _contract in REFERENCE_DECK_CONTRACTS.values():
    _contract.validate()
