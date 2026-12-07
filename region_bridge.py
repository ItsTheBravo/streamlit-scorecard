from __future__ import annotations

from dataclasses import dataclass

import pandas as pd


class RegionBridgeError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class RegionStoreSets:
    stores: dict[str, dict[str, tuple[str, ...]]]
    checks: list[dict[str, str | int]]


def validate_region_assignments(
    population: pd.DataFrame, assignments: pd.DataFrame, *, allow_unmapped: bool = False,
) -> RegionStoreSets:
    """Validate as-of regions; an explicit Unmapped bucket never guesses geography."""
    required = {"scope", "store_id"}
    if not required.issubset(population.columns) or not (required | {"region"}).issubset(assignments.columns):
        raise RegionBridgeError("regional-bridge-schema", "Regional bridge returned an invalid schema.")
    for frame in (population, assignments):
        invalid = frame["store_id"].map(lambda value: not isinstance(value, str) or not value.strip())
        if invalid.any():
            raise RegionBridgeError(
                "regional-bridge-identifier",
                f"Regional bridge contains {int(invalid.sum())} invalid text store identifiers.",
            )
    population = population.assign(store_id=population["store_id"].str.strip())
    assignments = assignments.assign(
        store_id=assignments["store_id"].str.strip(),
        region=assignments["region"].astype("string").str.strip().str.upper(),
    )
    valid_regions = ~assignments["region"].fillna("").isin({"", "NONE", "NAN", "<NA>", "NULL"})
    assignments = assignments[valid_regions]
    result: dict[str, dict[str, tuple[str, ...]]] = {}
    checks: list[dict[str, str | int]] = []
    for scope, rows in population.groupby("scope", sort=False):
        expected = set(rows["store_id"])
        scoped = assignments[assignments["scope"] == scope]
        extra = set(scoped["store_id"]) - expected
        regions_by_store = scoped.groupby("store_id")["region"].agg(lambda values: set(values))
        ambiguous = int(regions_by_store.map(len).gt(1).sum())
        unmatched = len(expected - set(regions_by_store.index))
        checks.append({
            "scope": str(scope), "share_stores": len(expected),
            "matched_stores": len(expected) - unmatched, "unmatched_stores": unmatched,
            "ambiguous_stores": ambiguous, "unexpected_stores": len(extra),
        })
        if ambiguous or extra:
            raise RegionBridgeError(
                "regional-bridge-ambiguous",
                f"{scope}: {ambiguous} ambiguous and {len(extra)} unexpected regional store assignments; no regional values emitted.",
            )
        if unmatched and not allow_unmapped:
            raise RegionBridgeError(
                "regional-bridge-unmatched",
                f"{scope}: {unmatched} of {len(expected)} contributing Share stores lack a unique nonblank as-of region; no regional values emitted.",
            )
        result[str(scope)] = {
            str(region): tuple(sorted(group["store_id"].unique()))
            for region, group in scoped.groupby("region", sort=True)
        }
        if unmatched:
            result[str(scope)]["UNMAPPED"] = tuple(sorted(expected - set(regions_by_store.index)))
    return RegionStoreSets(result, checks)
