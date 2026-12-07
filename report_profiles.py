from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import json
from pathlib import Path

from deck_contracts import (
    CadenceKey, ChannelKey, DeckContract, DeckPageContract,
    GROCERY_PERIOD_P8, GROCERY_WEEKLY_W36, IMPULSE_PERIOD_P8, IMPULSE_WEEKLY_W36,
)


def _sku_page(page_id: str, group: str, source_slide: int, *skus: str) -> DeckPageContract:
    return DeckPageContract(page_id, f"{group} \u2013 Availability Trend", "sku_trend", source_slide, skus=skus)


def _retailer_sku_page(page_id: str, group: str, source_slide: int, retailer: str, *skus: str) -> DeckPageContract:
    return DeckPageContract(
        page_id, f"{group} \u2013 Availability Trend", "sku_trend", source_slide, retailer=retailer, skus=skus,
    )


IMPULSE_WEEKLY_W37 = DeckContract(
    channel="convenience",
    cadence="weekly",
    reference_file="Client_Impulse_Scorecard_W37.pdf",
    pages=(
        DeckPageContract("cover-page", "Cover", "cover", 1),
        DeckPageContract("weekly-summary", "Weekly Summary", "summary", 2),
        DeckPageContract("by-region-summary", "By Region Summary", "region_summary", 3),
        DeckPageContract("roi-distribution-tier", "ROI Distribution", "tier_trend", 4),
        DeckPageContract("distribution-summary-table", "Distribution Summary", "distribution_summary", 5),
        _sku_page("category-energy-1", "Energy", 6,
            "BRANDA ENERGY ORANGE 500ML (PMP/NON FLASHED)",
            "BRANDA ENERGY ORANGE 380ML",
            "BRANDA ENERGY ORIGINAL 380ML"),
        _sku_page("category-energy-2", "Energy", 7,
            "BRANDA ENERGY ORIGINAL 500ML (PMP/NON FLASHED)",
            "BRANDA ENERGY ORIGINAL CAN 330ML (PMP/NON FLASHED)",
            "BRANDA ENERGY CHERRY 500ML"),
        _sku_page("category-sport-1", "Sport", 8,
            "BRANDA SPORT ORANGE 750ML PMP \u20ac2.50",
            "BRANDA SPORT RASPBERRY 750ML PMP \u20ac2.50",
            "BRANDA SPORT ORANGE 500ML (PMP/NON FLASHED)"),
        _sku_page("category-sport-2", "Sport", 9,
            "BRANDA SPORT RASPBERRY 500ML (PMP/NON FLASHED)",
            "BRANDA SPORT ORANGE CARBONATED SPARKLING 500ML"),
        _sku_page("category-sport-3", "Sport", 11,
            "BRANDA SPORT FRUIT PUNCH 750ML PMP \u20ac2.50",
            "BRANDA SPORT COOL MINT 500ML NON FLASHED"),
        _sku_page("category-zero-1", "Zero", 12,
            "BRANDA ZERO PINK 500ML (PMP/NON FLASHED)",
            "BRANDA ZERO MANDARIN 500ML",
            "BRANDA ZERO ORIGINAL 500ML (PMP/NON FLASHED)"),
        _sku_page("category-zero-2", "Zero", 13,
            "BRANDA ZERO ORIGINAL CAN PMP \u20ac1.50 330ML",
            "BRANDA ZERO ORIGINAL 380ML",
            "BRANDA ZERO PINK CAN PMP \u20ac1.50 330ML"),
        _sku_page("category-brandb-1", "Brandb", 14,
            "BRANDB BLACKCURRANT 500ML",
            "BRANDB BLACKCURRANT TETRA CARTON 250ML",
            "BRANDB STRAWBERRY 500ML"),
        _sku_page("category-brandb-2", "Brandb", 15,
            "BRANDB PINEAPPLE & PASSION FRUIT 500ML",
            "BRANDB SUMMER FRUITS 500ML"),
        _sku_page("category-brand_x-1", "BrandX", 16,
            "BRAND_X MANGO LEMONADE 355ML",
            "BRAND_X RASPBERRY PEACH 355ML"),
        _sku_page("category-brand_x-2", "BrandX", 17,
            "BRAND_X KIWI GUAVA 355ML",
            "BRAND_X STRAWBERRY WATERMELON 355ML"),
        _sku_page("category-alert-brandc-1", "Alert / Brandc", 18,
            "BRANDA ALERT ORIGINAL CAN 500ML",
            "BRANDA ALERT BLUE RUSH CAN 500ML",
            "BRANDC 420ML"),
        _sku_page("category-brandd-1", "BRANDD", 19,
            "BRANDD PEACH 330ML", "BRANDD LEMON 330ML", "BRANDD GRAPEFRUIT 330ML"),
        DeckPageContract("roi-core-range-2026", "ROI Core Range 2026", "core_range", 20),
        DeckPageContract("roi-share-of-shelf", "ROI Share of Shelf", "share", 21),
        DeckPageContract("secondary-coolers", "ROI \u2013 Secondary Coolers By Type YTD", "secondary_coolers", 22),
        DeckPageContract("activations", "Activations BRAND_X", "activations", 23),
        DeckPageContract("eposfeed-yoy", "ROI \u2013 Eposfeed", "eposfeed", 24),
        DeckPageContract("closing-page", "Closing", "closing", 25),
    ),
)

_ORANGE_500 = "BRANDA ENERGY ORANGE 500ML (PMP/NON FLASHED)"
_SPORT_750 = ("BRANDA SPORT ORANGE 750ML PMP \u20ac2.50", "BRANDA SPORT RASPBERRY 750ML PMP \u20ac2.50")
_SPORT_500 = ("BRANDA SPORT ORANGE 500ML (PMP/NON FLASHED)", "BRANDA SPORT ORANGE CARBONATED SPARKLING 500ML")
_ZERO_500 = ("BRANDA ZERO PINK 500ML (PMP/NON FLASHED)", "BRANDA ZERO ORIGINAL 500ML (PMP/NON FLASHED)")
_ZERO_CAN = ("BRANDA ZERO ORIGINAL CAN PMP \u20ac1.50 330ML", "BRANDA ZERO MANDRIN 500ML")

# The Grocery deck as sent for W39 2026 (Scorecards/W39/Client_Grocery_Scorecard_W39.pptx): a retailer divider, the
# Tier 1 / Tier 2 trend and the SKU pages for RetailerA, then for RetailerE. SKU names and order are the deck's.
GROCERY_WEEKLY_W39 = DeckContract(
    channel="grocery",
    cadence="weekly",
    reference_file="Client_Grocery_Scorecard_W39.pptx",
    pages=(
        DeckPageContract("cover-page", "Cover", "cover", 1),
        DeckPageContract("retailer_a-divider", "RetailerA Stores", "divider", 2, retailer="RETAILER_A"),
        DeckPageContract("retailer_a-tier-trend", "Availability Trend by Tier", "tier_trend", 3, retailer="RETAILER_A"),
        _retailer_sku_page("retailer_a-energy-1", "Energy", 4, "RETAILER_A",
                           _ORANGE_500, "BRANDA ENERGY ORANGE 380ML", "BRANDA ENERGY ORIGINAL 380ML"),
        _retailer_sku_page("retailer_a-energy-2", "Energy", 5, "RETAILER_A",
                           "BRANDA ENERGY ORIGINAL 500ML (PMP/NON FLASHED)",
                           "BRANDA ENERGY ORIGINAL CAN 330ML (PMP/NON FLASHED)"),
        _retailer_sku_page("retailer_a-sport-1", "Sport", 6, "RETAILER_A", *_SPORT_750),
        _retailer_sku_page("retailer_a-sport-2", "Sport", 7, "RETAILER_A", *_SPORT_500),
        _retailer_sku_page("retailer_a-zero-1", "Zero", 8, "RETAILER_A", *_ZERO_500),
        _retailer_sku_page("retailer_a-zero-2", "Zero", 9, "RETAILER_A", *_ZERO_CAN),
        _retailer_sku_page("retailer_a-brand_x", "BrandX", 10, "RETAILER_A",
                           "BRAND_X MANGO LEMONADE 355ML", "BRAND_X STRAWBERRY WATERMELON 355ML",
                           "BRAND_X RASPBERRY PEACH 355ML"),
        _retailer_sku_page("retailer_a-alert", "Alert", 11, "RETAILER_A",
                           "BRANDA ALERT ORIGINAL CAN 500ML", "BRANDA ALERT BLUE RUSH CAN 500ML"),
        _retailer_sku_page("retailer_a-brandb", "Brandb", 12, "RETAILER_A",
                           "BRANDB BLACKCURRANT TETRA CARTON 250ML", "BRANDB STRAWBERRY 500ML",
                           "BRANDB PINEAPPLE & PASSION FRUIT 500ML"),
        DeckPageContract("retailer_e-divider", "RetailerE", "divider", 13, retailer="RETAILER_E"),
        DeckPageContract("retailer_e-tier-trend", "Availability Trend by Tier", "tier_trend", 14, retailer="RETAILER_E"),
        _retailer_sku_page("retailer_e-energy", "Energy", 15, "RETAILER_E",
                           "BRANDA ENERGY ORIGINAL 380ML", "BRANDA ENERGY ORANGE 380ML", _ORANGE_500),
        _retailer_sku_page("retailer_e-sport-1", "Sport", 16, "RETAILER_E", *_SPORT_750),
        _retailer_sku_page("retailer_e-sport-2", "Sport", 17, "RETAILER_E", *_SPORT_500),
        _retailer_sku_page("retailer_e-zero-1", "Zero", 18, "RETAILER_E", *_ZERO_500),
        _retailer_sku_page("retailer_e-zero-2", "Zero", 19, "RETAILER_E", *_ZERO_CAN),
        _retailer_sku_page("retailer_e-brandb", "Brandb", 20, "RETAILER_E",
                           "BRANDB BLACKCURRANT 500ML", "BRANDB SUMMER FRUITS 500ML"),
        _retailer_sku_page("retailer_e-brand_x", "BrandX", 21, "RETAILER_E",
                           "BRAND_X MANGO LEMONADE 355ML", "BRAND_X RASPBERRY PEACH 355ML"),
        DeckPageContract("closing-page", "Closing", "closing", 22),
    ),
)
# Value-axis bounds the W39 Grocery deck fixes (slide, chart title) -> fraction range; every other chart uses an
# automatic axis, worked out from the data the way PowerPoint does (export_pdf._automatic_axis_range).
GROCERY_W39_FIXED_AXES: dict[tuple[int, str], tuple[float, float]] = {
    (3, "Tier 2"): (.17, .63), (14, "Tier 2"): (.28, .64),
    (5, "BRANDA ENERGY ORIGINAL CAN 330ML (PMP/NON FLASHED)"): (.25, 1.0),
    (6, "BRANDA SPORT RASPBERRY 750ML PMP \u20ac2.50"): (.35, 1.0),
    (7, "BRANDA SPORT ORANGE CARBONATED SPARKLING 500ML"): (.60, 1.0),
    (8, "BRANDA ZERO PINK 500ML (PMP/NON FLASHED)"): (.40, 1.0),
    (8, "BRANDA ZERO ORIGINAL 500ML (PMP/NON FLASHED)"): (.40, 1.0),
    (9, "BRANDA ZERO MANDRIN 500ML"): (.40, 1.0),
    (10, "BRAND_X RASPBERRY PEACH 355ML"): (0.0, .80),
    (11, "BRANDA ALERT ORIGINAL CAN 500ML"): (.15, 1.0),
    (12, "BRANDB BLACKCURRANT TETRA CARTON 250ML"): (.15, 1.0),
    (12, "BRANDB STRAWBERRY 500ML"): (.15, 1.0),
    (12, "BRANDB PINEAPPLE & PASSION FRUIT 500ML"): (0.0, 1.0),
    (15, "BRANDA ENERGY ORANGE 380ML"): (.90, 1.0),
    (15, _ORANGE_500): (.80, 1.0),
    (17, "BRANDA SPORT ORANGE CARBONATED SPARKLING 500ML"): (.30, 1.0),
    (19, "BRANDA ZERO MANDRIN 500ML"): (.50, 1.0),
    (20, "BRANDB SUMMER FRUITS 500ML"): (0.0, .70),
    (21, "BRAND_X MANGO LEMONADE 355ML"): (-.10, 1.0),
    (21, "BRAND_X RASPBERRY PEACH 355ML"): (-.10, 1.0),
}
AUTOMATIC_AXIS = "auto"
# Profiles drawn with the Agency deck renderer (dark Agency pages, packshot SKU cards, wk-on-wk callouts).
W37_STYLE_PROFILES = frozenset({"impulse-w37", "grocery-w39"})


def uses_w37_style(profile_id: str | None) -> bool:
    return str(profile_id or "") in W37_STYLE_PROFILES


def grocery_w39_chart_range(source_slide: int, title: str) -> list[float] | str:
    fixed = GROCERY_W39_FIXED_AXES.get((source_slide, title))
    return list(fixed) if fixed else AUTOMATIC_AXIS


@dataclass(frozen=True)
class ReportProfile:
    profile_id: str
    label: str
    contract: DeckContract
    implemented: bool = True
    deviations: tuple[str, ...] = ()


REPORT_PROFILES = {
    "impulse-w36": ReportProfile("impulse-w36", "Impulse W36 - 31 pages", IMPULSE_WEEKLY_W36),
    "impulse-w37": ReportProfile(
        "impulse-w37", "Impulse W37 - 24 pages", IMPULSE_WEEKLY_W37,
        deviations=(
            "Duplicate Sport source page 10 omitted; source page 9 retained (approved 2026-09-17).",
            "Eposfeed chart and YTD use the same last available week (approved 2026-09-17).",
        ),
    ),
    "grocery-w36": ReportProfile("grocery-w36", "Grocery W36 - retailer-led", GROCERY_WEEKLY_W36),
    "grocery-w39": ReportProfile("grocery-w39", "Grocery W39 - 22 pages", GROCERY_WEEKLY_W39),
    "impulse-p8": ReportProfile("impulse-p8", "Impulse P8 - layout pending", IMPULSE_PERIOD_P8, implemented=False),
    "grocery-p8": ReportProfile("grocery-p8", "Grocery P8 - layout pending", GROCERY_PERIOD_P8, implemented=False),
}

_GEOMETRY_PATH = Path(__file__).resolve().parent / "reference_data" / "w37_chart_geometry.json"


@lru_cache(maxsize=2)
def _chart_geometry(version: int) -> dict:
    del version
    return json.loads(_GEOMETRY_PATH.read_text(encoding="utf-8"))["charts"]


def w37_chart_range(source_slide: int, title: str) -> list[float] | None:
    key = f"{source_slide}|{title}"
    geometry = _chart_geometry(_GEOMETRY_PATH.stat().st_mtime_ns)
    if key not in geometry:
        raise ValueError(f"W37 chart geometry has no definition for {key!r}.")
    return geometry[key]["y_axis_range"]


def get_report_profile(
    profile_id: str, *, channel: ChannelKey | None = None, cadence: CadenceKey | None = None
) -> ReportProfile:
    try:
        profile = REPORT_PROFILES[profile_id]
    except KeyError as error:
        raise ValueError(f"Unknown scorecard reference profile: {profile_id!r}.") from error
    if channel is not None and profile.contract.channel != channel:
        raise ValueError(f"Profile {profile_id!r} does not support channel {channel!r}.")
    if cadence is not None and profile.contract.cadence != cadence:
        raise ValueError(f"Profile {profile_id!r} does not support {cadence!r} cadence.")
    return profile


for _profile in REPORT_PROFILES.values():
    _profile.contract.validate()
