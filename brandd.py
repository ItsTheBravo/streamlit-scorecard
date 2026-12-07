"""BRANDD distribution on the off-licence store universe (the Client_brandd_OffLicence report definition).

Agreed 5 October 2026: per flavour and week, the off-licence stores whose latest positive BRANDD capture (a visit
where at least one flavour was recorded in store, as of the week end) included the flavour, divided by every
off-licence store in the channel, not by every store asked. A visit that captured nothing (legacy: every flavour
unavailable; Field System: "Are you capturing BRANDD distribution?" = No) leaves the last capture in place, exactly
as the BRANDD report's "Last BRANDD Check" does; that rule reproduces the report's store statuses one for one.
Legacy captures come from the retired distribution model; from the cutover Field System captures are added and
the latest capture wins whichever system recorded it. Stores are matched across systems by LR code.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any, Iterable

import pandas as pd

DEFAULT_BRANDD_DATASET_ID = "00000000-0000-0000-0000-000000000000"
FLAVOURS = ("LEMON", "GRAPEFRUIT", "PEACH")
LEGACY_CHANNELS = {"Convenience": ("CONVENIENCE", "WHOLESALERB"), "Grocery": ("GROCERY",)}
GROCERY_BADGES = frozenset({"RETAILER_A", "RETAILER_E"})
LEGACY_STORES_QUERY = """
EVALUATE
SELECTCOLUMNS(
    'Stores',
    "Store ID", 'Stores'[Store ID],
    "Vendor Code", 'Stores'[Vendor Code],
    "Badge", 'Stores'[Badge],
    "Channel", 'Stores'[Channel],
    "Last Check", 'Stores'[Last BRANDD Check],
    "Lemon", 'Stores'[Lemon Status],
    "Grapefruit", 'Stores'[Grapefruit Status],
    "Peach", 'Stores'[Peach Status]
)
"""
# Every legacy BRANDD visit recorded all three flavours with Availability 1/0.
LEGACY_CHECKS_QUERY = """
EVALUATE
CALCULATETABLE(
    SELECTCOLUMNS(
        'fact_Availability',
        "Store ID", RELATED('dim_Visits'[Store ID]),
        "Visit Date", RELATED('dim_Visits'[Store Visit Date]),
        "Product", RELATED('dim_Products'[Products]),
        "Availability", 'fact_Availability'[Availability]
    ),
    'dim_Products'[Brand] = "BRANDD"
)
"""
_CAPTURE_COLUMNS = ["key", "visit_date", "start_datetime", "source", *FLAVOURS]


@dataclass(frozen=True)
class BranddSnapshot:
    as_of: date
    universe: int
    stocked: dict[str, int]
    rechecked: int

    def rate(self, flavour: str | None) -> float | None:
        if flavour not in self.stocked or not self.universe:
            return None
        return self.stocked[flavour] / self.universe

    @property
    def brand_rate(self) -> float | None:
        if not self.universe:
            return None
        return sum(self.stocked.values()) / (len(FLAVOURS) * self.universe)


def flavour_of(label: Any) -> str | None:
    text = str(label or "").upper()
    matches = [flavour for flavour in FLAVOURS if flavour in text]
    return matches[0] if len(matches) == 1 else None


def _clean(values: pd.Series) -> pd.Series:
    return values.astype("string").str.strip().str.upper()


def _key(lr_codes: pd.Series, fallback: pd.Series, prefix: str) -> pd.Series:
    lr = _clean(lr_codes)
    usable = lr.notna() & ~lr.isin(["", "NA", "NONE", "NAN"])
    return lr.where(usable, prefix + fallback.astype("string").str.strip())


def _columns(raw: pd.DataFrame) -> pd.DataFrame:
    frame = raw.copy()
    frame.columns = [str(column).split("[")[-1].rstrip("]") for column in frame.columns]
    return frame


def standardize_legacy_stores(raw: pd.DataFrame) -> pd.DataFrame:
    frame = _columns(raw)
    out = pd.DataFrame({
        "legacy_id": frame["Store ID"].astype("string").str.strip(),
        "key": _key(frame["Vendor Code"], frame["Store ID"], "legacy:"),
        "badge": _clean(frame["Badge"]),
        "channel": _clean(frame["Channel"]),
        "checked_on": pd.to_datetime(frame["Last Check"], errors="coerce").dt.date,
    })
    for flavour, column in zip(FLAVOURS, ("Lemon", "Grapefruit", "Peach")):
        out[flavour] = _clean(frame[column]).eq("STOCKED").fillna(False).astype(bool)
    return out.sort_values("checked_on", na_position="first").drop_duplicates("key", keep="last")


def _captures(frame: pd.DataFrame, source: str) -> pd.DataFrame:
    """Keep positive captures only: a visit where at least one flavour was recorded in store."""
    if frame.empty:
        return pd.DataFrame(columns=_CAPTURE_COLUMNS)
    out = frame.copy()
    out["source"] = source
    if "start_datetime" not in out:
        out["start_datetime"] = pd.to_datetime(out["visit_date"])
    out = out[out[list(FLAVOURS)].any(axis=1)]
    return out[_CAPTURE_COLUMNS].reset_index(drop=True)


def standardize_legacy_checks(raw: pd.DataFrame, legacy: pd.DataFrame) -> pd.DataFrame:
    frame = _columns(raw)
    if frame.empty:
        return pd.DataFrame(columns=_CAPTURE_COLUMNS)
    frame["flavour"] = frame["Product"].map(flavour_of)
    frame["available"] = pd.to_numeric(frame["Availability"], errors="coerce").fillna(0) > 0
    frame["visit_date"] = pd.to_datetime(frame["Visit Date"], errors="coerce").dt.date
    frame["legacy_id"] = frame["Store ID"].astype("string").str.strip()
    frame = frame.dropna(subset=["flavour", "visit_date", "legacy_id"])
    visits = (
        frame.groupby(["legacy_id", "visit_date", "flavour"])["available"].max()
        .unstack("flavour", fill_value=False).reindex(columns=list(FLAVOURS), fill_value=False)
        .astype(bool).reset_index()
    )
    key_by_id = dict(zip(legacy["legacy_id"], legacy["key"]))
    visits["key"] = [key_by_id.get(store, f"legacy:{store}") for store in visits["legacy_id"]]
    return _captures(visits, "legacy")


def report_checks(legacy: pd.DataFrame) -> pd.DataFrame:
    """The BRANDD report's own last captures; exact only for weeks ending on or after its last check date."""
    frame = legacy.dropna(subset=["checked_on"]).rename(columns={"checked_on": "visit_date"})
    return _captures(frame, "legacy")


def _field_system_captures(checks: pd.DataFrame) -> pd.DataFrame:
    if checks.empty:
        return pd.DataFrame(columns=_CAPTURE_COLUMNS)
    frame = checks[checks["capturing"] == "YES"].copy()
    frame["key"] = _key(frame["lr_code"], frame["store_id"], "id:")
    picked = frame["flavours"].astype("string").fillna("").str.upper()
    for flavour in FLAVOURS:
        frame[flavour] = picked.str.contains(flavour, regex=False).fillna(False).astype(bool)
    return _captures(frame, "field-system")


def _in_channel(badges: pd.Series, channel_name: str) -> pd.Series:
    grocery = _clean(badges).isin(GROCERY_BADGES).fillna(False)
    return grocery if channel_name == "Grocery" else ~grocery


def off_licence_snapshot(
    *, legacy: pd.DataFrame, legacy_checks: pd.DataFrame, checks: pd.DataFrame, stores: pd.DataFrame,
    channel_name: str, as_of: date, badges: Iterable[str] = (),
) -> BranddSnapshot:
    """``legacy``: standardize_legacy_stores (the universe); ``legacy_checks``: standardize_legacy_checks or
    report_checks; ``checks``: sql_source.load_brandd_checks (channel-scoped; empty before the cutover);
    ``stores``: sql_source.load_store_off_licence (empty before the cutover)."""
    if channel_name not in LEGACY_CHANNELS:
        raise ValueError(f"Unsupported channel {channel_name!r} for BRANDD.")
    wanted = {str(value).strip().upper() for value in badges if str(value).strip()}
    base = legacy[legacy["channel"].isin(LEGACY_CHANNELS[channel_name])]
    if wanted:
        base = base[base["badge"].isin(wanted)]

    new = checks[checks["visit_date"] <= as_of] if not checks.empty else checks
    if wanted and not new.empty:
        new = new[_clean(new["badge"]).isin(wanted)]
    new_captures = _field_system_captures(new)
    inferred = set(new_captures["key"])

    field = stores[_in_channel(stores["badge"], channel_name)] if not stores.empty else stores
    if wanted and not field.empty:
        field = field[field["badge"].isin(wanted)]
    if not field.empty:
        field = field.assign(key=_key(field["lr_code"], field["store_id"], "id:"))
        recorded_yes = set(field.loc[field["off_licence"] == "YES", "key"])
        recorded_no = set(field.loc[field["off_licence"] == "NO", "key"]) - inferred - recorded_yes
    else:
        recorded_yes, recorded_no = set(), set()
    universe = (set(base["key"]) | recorded_yes | inferred) - recorded_no

    old = legacy_checks[legacy_checks["visit_date"] <= as_of] if not legacy_checks.empty else legacy_checks
    frames = [frame for frame in (old, new_captures) if not frame.empty]
    stocked = dict.fromkeys(FLAVOURS, 0)
    rechecked = 0
    if frames:
        captures = pd.concat(frames, ignore_index=True)
        captures = captures[captures["key"].isin(universe)]
        latest = captures.sort_values(["visit_date", "start_datetime"], kind="stable").drop_duplicates("key", keep="last")
        stocked = {flavour: int(latest[flavour].astype(bool).sum()) for flavour in FLAVOURS}
        rechecked = int((latest["source"] == "field-system").sum())
    return BranddSnapshot(as_of=as_of, universe=len(universe), stocked=stocked, rechecked=rechecked)
