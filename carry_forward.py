"""Cross-system carry-forward for Distribution after the Field System cutover (agreed 6 October 2026).

Every store in the fixed store universe (journey_plan.py) keeps its latest result for every product. The Client
Availability model carries each store's latest Field System answer forward per survey; any store x product the model
has no Field System answer for by the week end keeps its last PFS (legacy) audit result from before the cutover. Stores
are keyed by PFS ref, so stores with no Field System record yet still count. Both sides are stocked / checked store x SKU
counts, so every grain stays total stocked / total checked, and the cooler-size tier blocks apply to the PFS results
exactly as to the model. Agreed 7 October 2026: a result counts only while its audit is within the last 4 weeks (one
journey-plan cycle), so a PFS result drops out 4 weeks after the store's last PFS audit. A store's first Field System
audit reads lower than its last PFS audit, so the summary footnotes give a like-for-like previous week
(restated_previous_counts).
"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Iterable, Mapping

import pandas as pd

import availability_source
import store_tiers

GROUP_KEYS = {"tier": ["Tier"], "brand": ["Brand"], "sku": ["Brand", "Product", "Tier"], "rsm": ["RSM"]}
# Store-filter fields -> journey-plan population columns.
POPULATION_FILTER_COLUMNS = {"rtm": "RTM", "rbm": "RBM", "rsm": "RSM", "sm": "SM", "badges": "Badge"}
SNAPSHOT_COLUMNS = ["Pfs", "Product", "Brand", "Section", "Tier", "Available", "Possible"]


def _key(value: Any) -> str:
    return "" if value is None or (isinstance(value, float) and pd.isna(value)) else " ".join(str(value).upper().split())


def map_legacy_snapshot(legacy: pd.DataFrame, products: pd.DataFrame) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Legacy store x product counts ("Store Ref No", "Products", "Available", "Possible") by PFS ref, on the new product
    list (one-to-one label match) with the new Brand, Section and Tier."""
    stats: dict[str, Any] = {"legacy_stores": 0, "unmapped_products": []}
    if legacy.empty:
        return pd.DataFrame(columns=SNAPSHOT_COLUMNS), stats
    frame = legacy.copy()
    frame["Available"] = pd.to_numeric(frame["Available"], errors="coerce")
    frame["Possible"] = pd.to_numeric(frame["Possible"], errors="coerce")
    frame["Pfs"] = frame["Store Ref No"].map(_key)
    frame = frame[frame["Pfs"] != ""]
    stats["legacy_stores"] = int(frame["Pfs"].nunique())
    new_names = products["Product"].dropna().astype(str).tolist()
    legacy_names = frame["Products"].dropna().astype(str).unique().tolist()
    inverse: dict[str, list[str]] = {}
    for new, old in availability_source.legacy_label_map(new_names, legacy_names).items():
        inverse.setdefault(old, []).append(new)
    one_to_one = {old: news[0] for old, news in inverse.items() if len(news) == 1}
    frame["Product"] = frame["Products"].map(one_to_one)
    stats["unmapped_products"] = sorted(
        str(name) for name in frame.loc[frame["Product"].isna(), "Products"].dropna().unique()
    )
    frame = frame.dropna(subset=["Product", "Possible"])
    attributes = products.dropna(subset=["Product"]).drop_duplicates("Product")[["Product", "Brand", "Section", "Tier"]]
    frame = frame.drop(columns=[column for column in ("Brand", "Section", "Tier") if column in frame]).merge(
        attributes, on="Product", how="inner",
    )
    grouped = frame.groupby(["Pfs", "Product", "Brand", "Section", "Tier"], dropna=False)[
        ["Available", "Possible"]
    ].sum().reset_index()
    return grouped[grouped["Possible"] > 0][SNAPSHOT_COLUMNS].reset_index(drop=True), stats


def group_text(value: Any) -> str:
    """Group-key text used to line up restated counts with the week's own counts."""
    return "" if value is None or pd.isna(value) else str(value).strip()


def switched_stores(
    covered: Mapping[int, Mapping[str, Iterable[str]]], week: int, previous: int, population: Iterable[str],
) -> list[str]:
    """Universe stores (PFS refs) with a Field System result in ``week`` and none in ``previous``: their first Field
    System audit replaced their PFS result that week."""
    stores = {_key(store) for store in population}
    now = {_key(store) for store in covered.get(week, {})}
    before = {_key(store) for store in covered.get(previous, {})}
    return sorted((now - before) & stores)


def restated_previous_counts(
    previous: pd.DataFrame | None, switched_before: pd.DataFrame | None, switched_now: pd.DataFrame | None,
    *, keys: list[str],
) -> pd.DataFrame:
    """Like-for-like previous week (agreed 6 October 2026): the previous week's stocked / checked counts with the
    stores first audited in Field System this week taken at this week's result instead of their PFS result, so the
    week-on-week change only reflects stores measured on the same system in both weeks.

    ``switched_before`` holds those stores' previous-week counts and ``switched_now`` their counts this week."""
    columns = [*keys, "Available", "Possible"]

    def totals(frame: pd.DataFrame | None) -> pd.DataFrame:
        if frame is None or frame.empty or not {"Available", "Possible", *keys} <= set(frame.columns):
            return pd.DataFrame(columns=columns).set_index(keys)
        out = frame[columns].copy()
        for key in keys:
            out[key] = out[key].map(group_text)
        out["Available"] = pd.to_numeric(out["Available"], errors="coerce").fillna(0.0)
        out["Possible"] = pd.to_numeric(out["Possible"], errors="coerce").fillna(0.0)
        return out.groupby(keys)[["Available", "Possible"]].sum()

    result = totals(previous).sub(totals(switched_before), fill_value=0).add(totals(switched_now), fill_value=0)
    result = result[result["Possible"] > 0].reset_index()
    return result[columns].reset_index(drop=True)


def filtered_population(population: pd.DataFrame, store_filters: Mapping[str, Iterable[str]] | None) -> pd.DataFrame:
    scoped = population
    for field, values in (store_filters or {}).items():
        wanted = {_key(value) for value in values if str(value).strip()}
        if not wanted:
            continue
        column = POPULATION_FILTER_COLUMNS.get(field)
        if column is None:
            raise ValueError(f"Unsupported store filter {field!r} for the carry-forward.")
        scoped = scoped[scoped[column].map(_key).isin(wanted)]
    return scoped


def complement_counts(
    snapshot: pd.DataFrame,
    population: pd.DataFrame,
    covered: Mapping[int, Mapping[str, Iterable[str]]],
    *,
    group_by: str,
    sections: Iterable[str] = (),
    tiers: Iterable[str] = (),
    products: Iterable[str] = (),
    store_filters: Mapping[str, Iterable[str]] | None = None,
    tier_scoped: bool = False,
    eligible: Mapping[int, Iterable[str]] | None = None,
    section: str = store_tiers.RULE_SECTION,
    last_audit: Mapping[str, date] | None = None,
    window_days: int | None = None,
) -> tuple[pd.DataFrame, dict[int, set[str]]]:
    """PFS counts for every population store x product the model has no Field System answer for in each week.

    ``population`` is the store universe (column "Pfs" plus the filter columns); ``covered`` maps each YearWeek to
    {PFS ref: products the model holds for that store}, so a store whose only Field System visit checked a few
    products (e.g. a BrandX-project call) keeps its PFS results for the rest. ``eligible`` maps each restricted tier
    number to its eligible PFS refs (None leaves every store eligible). With ``last_audit`` (PFS ref -> date of the
    PFS audit behind the snapshot) and ``window_days``, a store's PFS results count only in weeks whose last
    ``window_days`` days include that audit (agreed 7 October 2026: the 4-week journey-plan cycle). Returns counts per
    YearWeek and group key, and per YearWeek the PFS refs that kept at least one PFS result.
    """
    if group_by not in GROUP_KEYS:
        raise ValueError(f"Unsupported grouping {group_by!r}.")
    keys = GROUP_KEYS[group_by]
    columns = ["YearWeek", *keys, "Available", "Possible"]
    carried: dict[int, set[str]] = {int(week): set() for week in covered}
    if snapshot.empty or population.empty or not covered:
        return pd.DataFrame(columns=columns), carried
    rows = snapshot
    for values, column in ((sections, "Section"), (tiers, "Tier"), (products, "Product")):
        wanted = {_key(value) for value in values if str(value).strip()}
        if wanted:
            rows = rows[rows[column].map(_key).isin(wanted)]
    excluded = {_key(name) for name in availability_source.TIER_EXCLUDED_PRODUCTS}
    if tier_scoped or any(str(value).strip() for value in tiers):
        rows = rows[~rows["Product"].map(_key).isin(excluded)]
    if group_by == "brand":
        rows = rows[~rows["Product"].map(_key).isin({_key(name) for name in availability_source.BRAND_EXCLUDED_PRODUCTS})]
    if eligible is not None:
        restricted = {f"Tier {number}": {_key(store) for store in refs} for number, refs in eligible.items()}
        tier_key = rows["Tier"].astype(str).str.strip()
        is_restricted = (
            (rows["Section"].map(_key) == _key(section)) & tier_key.isin(list(restricted))
            & ~rows["Product"].map(_key).isin(excluded)
        )
        allowed = [
            not flagged or store in restricted[tier]
            for flagged, tier, store in zip(is_restricted, tier_key, rows["Pfs"].map(_key))
        ]
        rows = rows[allowed]
    scoped = filtered_population(population, store_filters).assign(Pfs=lambda frame: frame["Pfs"].map(_key))
    rows = rows[rows["Pfs"].map(_key).isin(set(scoped["Pfs"]))].assign(_pfs=lambda frame: frame["Pfs"].map(_key),
                                                                        _product=lambda frame: frame["Product"].map(_key))
    if group_by == "rsm":
        rows = rows.merge(scoped[["Pfs", "RSM"]].drop_duplicates("Pfs"), on="Pfs", how="inner")
    frames = []
    audit_dates = {_key(store): day for store, day in (last_audit or {}).items()}
    for week, stores in sorted(covered.items()):
        held = {_key(store): {_key(product) for product in held_products} for store, held_products in stores.items()}
        keep = [product not in held.get(pfs, ()) for pfs, product in zip(rows["_pfs"], rows["_product"])]
        if last_audit is not None and window_days:
            start = availability_source.week_end(week) - timedelta(days=int(window_days) - 1)
            keep = [
                kept and audit_dates.get(pfs) is not None and audit_dates[pfs] >= start
                for kept, pfs in zip(keep, rows["_pfs"])
            ]
        week_rows = rows[keep]
        carried[int(week)] = set(week_rows["_pfs"])
        if week_rows.empty:
            continue
        grouped = week_rows.groupby(keys, dropna=False)[["Available", "Possible"]].sum().reset_index()
        grouped.insert(0, "YearWeek", int(week))
        frames.append(grouped)
    if not frames:
        return pd.DataFrame(columns=columns), carried
    return pd.concat(frames, ignore_index=True)[columns], carried
