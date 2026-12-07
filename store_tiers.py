"""Store tiers from main cooler size (audit Q0000000117), confirmed 5 October 2026.

4ft, 6ft and 8ft coolers are Tier 1 stores, 12ft is Tier 2 and 16ft, 20ft and 24ft+ are Tier 3. The core range
is cumulative: Tier 1 SKUs count in every store, Tier 2 SKUs only in Tier 2 and 3 stores and Tier 3 SKUs only in
Tier 3 stores. The rule covers the Drink Now (cooler) range; other sections and Tier 1 are measured in every store.

One mapping is used per report run, as of the anchor week's end, for every week in the window. A store takes its
latest answer on or before that date; a store first audited later takes its first answer, because the question
only exists from 20 September 2026 and cooler size is a fixed fitting. Stores with no answer are kept out of
Tiers 2 and 3 (they still count for Tier 1).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any

import pandas as pd

STORE_TIER_BY_COOLER_SIZE = {"4ft": 1, "6ft": 1, "8ft": 1, "12ft": 2, "16ft": 3, "20ft": 3, "24ft+": 3}
COOLER_SIZE_BY_TIER = {1: "8ft", 2: "12ft", 3: "16ft+"}
RESTRICTED_TIERS = (2, 3)
RULE_SECTION = "Drink Now"


def store_tier(size: Any) -> int:
    key = str(size).strip().lower()
    if key not in STORE_TIER_BY_COOLER_SIZE:
        raise ValueError(f"Unmapped main cooler size {size!r}; add it to STORE_TIER_BY_COOLER_SIZE.")
    return STORE_TIER_BY_COOLER_SIZE[key]


@dataclass(frozen=True)
class StoreTierBlocks:
    as_of: date
    tiers: dict[str, int]
    pfs_refs: dict[str, str]
    sizes: dict[str, str]
    backfilled: int = 0
    unmapped_sizes: tuple[str, ...] = ()
    lr_codes: dict[str, str] = field(default_factory=dict)

    def eligible_store_ids(self, product_tier: int) -> list[str]:
        return sorted(store for store, tier in self.tiers.items() if tier >= product_tier)

    def eligible_pfs_refs(self, product_tier: int) -> list[str]:
        refs = {self.pfs_refs[store] for store in self.eligible_store_ids(product_tier) if self.pfs_refs.get(store)}
        return sorted(refs)

    def eligible_lr_codes(self, product_tier: int) -> list[str]:
        """LR codes of the stores measured for a product tier: the Client Availability model's store key."""
        codes = {self.lr_codes[store] for store in self.eligible_store_ids(product_tier) if self.lr_codes.get(store)}
        return sorted(codes)

    def store_mix(self, store_ids: set[str] | None = None) -> dict[int, float]:
        tiers = [tier for store, tier in self.tiers.items() if store_ids is None or store in store_ids]
        if not tiers:
            return {}
        return {tier: tiers.count(tier) / len(tiers) for tier in sorted(set(tiers))}

    def summary(self) -> str:
        counts = {tier: list(self.tiers.values()).count(tier) for tier in (1, 2, 3)}
        text = (
            f"store tiers as of {self.as_of:%d %b %Y} from main cooler size: "
            + ", ".join(f"Tier {tier} {count:,}" for tier, count in counts.items())
            + f" stores; Tier 2 SKUs measured in {len(self.eligible_store_ids(2)):,} stores, "
            f"Tier 3 SKUs in {len(self.eligible_store_ids(3)):,}"
        )
        if self.backfilled:
            text += f"; {self.backfilled:,} stores first answered after that date and use their first answer"
        return text


def store_tiers_as_of(cooler_visits: pd.DataFrame, as_of: date, *, backfill: bool = True) -> StoreTierBlocks:
    """``cooler_visits`` is sql_source.load_cooler_sizes(): one row per answering visit."""
    if cooler_visits.empty:
        return StoreTierBlocks(as_of=as_of, tiers={}, pfs_refs={}, sizes={})
    ordered = cooler_visits.sort_values(["store_id", "start_datetime", "visit_id"], kind="stable")
    before = ordered[ordered["visit_date"] <= as_of].drop_duplicates("store_id", keep="last")
    chosen = before
    backfilled = 0
    if backfill:
        later = ordered[(ordered["visit_date"] > as_of) & ~ordered["store_id"].isin(set(before["store_id"]))]
        later = later.drop_duplicates("store_id", keep="first")
        backfilled = int(len(later))
        chosen = pd.concat([before, later], ignore_index=True)
    tiers: dict[str, int] = {}
    sizes: dict[str, str] = {}
    unmapped: set[str] = set()
    for store, size in zip(chosen["store_id"].astype(str).str.strip(), chosen["cooler_size"]):
        try:
            tiers[store] = store_tier(size)
            sizes[store] = str(size).strip()
        except ValueError:
            unmapped.add(str(size))
    pfs_refs: dict[str, str] = {}
    if "pfs_ref" in chosen:
        for store, ref in zip(chosen["store_id"].astype(str).str.strip(), chosen["pfs_ref"]):
            if store in tiers and isinstance(ref, str) and ref.strip() and ref.strip().upper() not in ("NA", "NONE"):
                pfs_refs[store] = ref.strip().upper()
    lr_codes: dict[str, str] = {}
    if "lr_code" in chosen:
        for store, code in zip(chosen["store_id"].astype(str).str.strip(), chosen["lr_code"]):
            text = "" if code is None or pd.isna(code) else " ".join(str(code).upper().split())
            if store in tiers and text and text not in ("NA", "NONE", "NAN", "<NA>"):
                lr_codes[store] = text
    return StoreTierBlocks(
        as_of=as_of, tiers=tiers, pfs_refs=pfs_refs, sizes=sizes, backfilled=backfilled,
        unmapped_sizes=tuple(sorted(unmapped)), lr_codes=lr_codes,
    )
