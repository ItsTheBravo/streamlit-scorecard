from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Literal

CoolerTier = Literal["8ft", "12ft", "16ft+"]
_SKU_KEY_RE = re.compile(r"[^a-z0-9]+")
_SKU_ALIASES = {
    "branda zero mandrin 500ml": "branda zero mandarin 500ml",
    "branda zero original 380ml 380ml": "branda zero original 380ml",
    "branda sport rasberry 500ml pmp non flashed": "branda sport raspberry 500ml pmp non flashed",
}


@dataclass(frozen=True)
class CoreRangeSkuSpec:
    sku: str
    cooler_tier: CoolerTier | None = None
    tier_position: int | None = None  # 1-based left-to-right order within tier
    include_in_core_range: bool = True


# Extracted from W34 trend chart titles (pages 6-17), plus Alert/Brandc from page 17.
CORE_RANGE_ORDERED_SKUS: tuple[str, ...] = (
    "BRANDA ENERGY ORANGE 500ML (PMP/NON FLASHED)",
    "BRANDA ENERGY ORANGE 380ML",
    "BRANDA ENERGY ORIGINAL 380ML",
    "BRANDA ENERGY ORIGINAL 500ML (PMP/NON FLASHED)",
    "BRANDA ENERGY ORIGINAL CAN 330ML (PMP/NON FLASHED)",
    "BRANDA SPORT ORANGE 750ML PMP €2.50",
    "BRANDA SPORT RASPBERRY 750ML PMP €2.50",
    "BRANDA SPORT ORANGE 500ML (PMP/NON FLASHED)",
    "BRANDA SPORT RASPBERRY 500ML (PMP/NON FLASHED)",
    "BRANDA SPORT ORANGE CARBONATED SPARKLING 500ML",
    "BRANDA SPORT COOL MINT 500ML NON FLASHED",
    "BRANDA SPORT FRUIT PUNCH 750ML PMP €2.50",
    "BRANDA WILD BERRY 500ML NON FLASHED",
    "BRANDA ZERO PINK 500ML (PMP/NON FLASHED)",
    "BRANDA ZERO MANDARIN 500ML",
    "BRANDA ZERO ORIGINAL 500ML (PMP/NON FLASHED)",
    "BRANDA ZERO ORIGINAL CAN PMP €1.50 330ML",
    "BRANDA ZERO ORIGINAL 380ML",
    "BRANDA ZERO PINK CAN PMP €1.50 330ML",
    "BRANDB BLACKCURRANT 500ML",
    "BRANDB BLACKCURRANT TETRA CARTON 250ML",
    "BRANDB STRAWBERRY 500ML",
    "BRANDB PINEAPPLE & PASSION FRUIT 500ML",
    "BRANDB SUMMER FRUITS 500ML",
    "BRAND_X MANGO LEMONADE 355ML",
    "BRAND_X RASPBERRY PEACH 355ML",
    "BRAND_X KIWI GUAVA 355ML",
    "BRAND_X STRAWBERRY WATERMELON 355ML",
    "BRANDA ALERT ORIGINAL CAN 500ML",
    "BRANDA ALERT BLUE RUSH CAN 500ML",
    "BRANDC 420ML",
)

# Governed core range: the Drink Now tiers of the product master (Client Products.xlsx), in Core Range page order
# (left to right). Tier 1 is the 8ft range in every store; 12ft stores add Tier 2 and 16ft+ stores add Tier 3.
TIER_1_ORDERED_SKUS: tuple[str, ...] = (
    "BRANDA ENERGY ORIGINAL 500ML (PMP/NON FLASHED)",
    "BRANDA ENERGY ORIGINAL 380ML",
    "BRANDA SPORT ORANGE 500ML (PMP/NON FLASHED)",
    "BRANDA ENERGY ORANGE 500ML (PMP/NON FLASHED)",
    "BRANDA SPORT ORANGE 750ML PMP €2.50",
    "BRANDA ZERO ORIGINAL 500ML (PMP/NON FLASHED)",
    "BRANDA ZERO PINK 500ML (PMP/NON FLASHED)",
    "BRANDA ENERGY ORIGINAL CAN 330ML (PMP/NON FLASHED)",
    "BRANDA ENERGY ORANGE 380ML",
    "BRANDA SPORT ORANGE CARBONATED SPARKLING 500ML",
    "BRANDA ZERO ORIGINAL 380ML",
    "BRANDA SPORT RASPBERRY 750ML PMP €2.50",
    "BRANDA SPORT RASPBERRY 500ML (PMP/NON FLASHED)",
    "BRANDB BLACKCURRANT 500ML",
)

TIER_2_ORDERED_SKUS: tuple[str, ...] = (
    "BRANDA SPORT COOL MINT 500ML NON FLASHED",
    "BRANDA SPORT FRUIT PUNCH 750ML PMP €2.50",
    "BRANDA ZERO ORIGINAL CAN PMP €1.50 330ML",
    "BRANDB BLACKCURRANT TETRA CARTON 250ML",
    "BRAND_X RASPBERRY PEACH 355ML",
    "BRAND_X MANGO LEMONADE 355ML",
    "BRAND_X STRAWBERRY WATERMELON 355ML",
    "BRANDA ZERO MANDARIN 500ML",
    "BRANDB SUMMER FRUITS 500ML",
    "BRAND_X KIWI GUAVA 355ML",
    "BRANDA ENERGY CHERRY 500ML",
)

TIER_3_ORDERED_SKUS: tuple[str, ...] = (
    "BRANDA ZERO PINK CAN PMP €1.50 330ML",
    "BRANDA ALERT ORIGINAL CAN 500ML",
    "BRANDA ALERT BLUE RUSH CAN 500ML",
    "BRANDB STRAWBERRY 500ML",
    "BRANDC 420ML",
    "BRANDB PINEAPPLE & PASSION FRUIT 500ML",
)

# Product tier -> main cooler size it belongs to (confirmed 5 October 2026; earlier code had these reversed).
TIER_COOLER_SIZE: dict[str, CoolerTier] = {"Tier 1": "8ft", "Tier 2": "12ft", "Tier 3": "16ft+"}
CORE_RANGE_TIER_TARGETS: dict[CoolerTier, float] = {"8ft": 0.95, "12ft": 0.80, "16ft+": 0.75}

DELISTED_SKUS: tuple[str, ...] = ("BRANDA WILD BERRY 500ML NON FLASHED",)
DELISTED_TECHNICAL_TIER: dict[str, CoolerTier] = {"BRANDA WILD BERRY 500ML NON FLASHED": "16ft+"}
EXCLUDED_TREND_SKUS: tuple[str, ...] = (
    "BRANDD PEACH 330ML",
    "BRANDD LEMON 330ML",
    "BRANDD GRAPEFRUIT 330ML",
)


def normalize_sku_key(value: str) -> str:
    key = _SKU_KEY_RE.sub(" ", str(value).strip().lower())
    key = re.sub(r"\s+", " ", key).strip()
    return _SKU_ALIASES.get(key, key)


def infer_product_from_sku(sku_name: str) -> str:
    upper = str(sku_name).upper()
    if upper.startswith("BRANDB "):
        return "Brandb"
    if upper.startswith("BRAND_X "):
        return "BrandX"
    if upper.startswith("BRANDC "):
        return "Brandc"
    if "ALERT" in upper:
        return "Alert"
    if "SPORT" in upper or "WILD BERRY" in upper:
        return "Sport"
    if "ZERO" in upper:
        return "Zero"
    if upper.startswith("BRANDD "):
        return "BRANDD"
    return "Energy"


def _build_core_range_spec() -> tuple[CoreRangeSkuSpec, ...]:
    specs: list[CoreRangeSkuSpec] = []
    for tier_name, skus in (("Tier 1", TIER_1_ORDERED_SKUS), ("Tier 2", TIER_2_ORDERED_SKUS), ("Tier 3", TIER_3_ORDERED_SKUS)):
        for position, sku_name in enumerate(skus, start=1):
            specs.append(CoreRangeSkuSpec(sku=sku_name, cooler_tier=TIER_COOLER_SIZE[tier_name], tier_position=position))
    for sku_name in DELISTED_SKUS:
        specs.append(
            CoreRangeSkuSpec(
                sku=sku_name,
                cooler_tier=DELISTED_TECHNICAL_TIER.get(sku_name),
                tier_position=None,
                include_in_core_range=False,
            )
        )
    return tuple(specs)


CORE_RANGE_SPEC: tuple[CoreRangeSkuSpec, ...] = _build_core_range_spec()
ACTIVE_CORE_RANGE_SPEC: tuple[CoreRangeSkuSpec, ...] = tuple(spec for spec in CORE_RANGE_SPEC if spec.include_in_core_range)
ACTIVE_CORE_RANGE_ORDERED_SKUS: tuple[str, ...] = tuple(spec.sku for spec in ACTIVE_CORE_RANGE_SPEC)


def _ordered_product_skus(product_name: str) -> tuple[str, ...]:
    return tuple(
        sku_name for sku_name in CORE_RANGE_ORDERED_SKUS if infer_product_from_sku(sku_name) == product_name
    )


TREND_PAGE_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Energy", _ordered_product_skus("Energy")),
    ("Sport", _ordered_product_skus("Sport")),
    ("Zero", _ordered_product_skus("Zero")),
    ("Brandb", _ordered_product_skus("Brandb")),
    ("BrandX", _ordered_product_skus("BrandX")),
    ("Alert / Brandc", _ordered_product_skus("Alert") + _ordered_product_skus("Brandc")),
    ("BRANDD", EXCLUDED_TREND_SKUS),
)


def validate_core_range_membership(expected_count: int = 31) -> None:
    if len(CORE_RANGE_ORDERED_SKUS) != expected_count:
        raise ValueError(
            f"Core range membership count mismatch: expected {expected_count}, got {len(CORE_RANGE_ORDERED_SKUS)}."
        )
    if len(set(CORE_RANGE_ORDERED_SKUS)) != len(CORE_RANGE_ORDERED_SKUS):
        raise ValueError("Core range membership contains duplicate SKU names.")


def validate_tier_assignments() -> None:
    tiers = (TIER_1_ORDERED_SKUS, TIER_2_ORDERED_SKUS, TIER_3_ORDERED_SKUS)
    if tuple(len(skus) for skus in tiers) != (14, 11, 6):
        raise ValueError("The governed core range holds 14 / 11 / 6 Drink Now SKUs.")
    mapped = [sku for skus in tiers for sku in skus]
    if len(set(mapped)) != len(mapped):
        raise ValueError("A core range SKU appears in more than one tier.")
    if set(mapped) & set(DELISTED_SKUS):
        raise ValueError("A delisted SKU is still in the active core range.")
