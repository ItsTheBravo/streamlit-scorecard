from __future__ import annotations

import hashlib
import json
import math
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import urlparse

import pandas as pd
import requests

import availability_source
import carry_forward
import journey_plan
import brandd
import sql_source
import store_tiers
from auth import PBI_SCOPE, get_token
from cases_spec import IMPULSE_TOP_CASES_SUPPLIER_KEYS, normalize_supplier_key
from core_range_spec import normalize_sku_key as normalize_page_sku_key
from file_persistence import atomic_write_text, file_lock
from region_bridge import RegionBridgeError, validate_region_assignments

PBI_API_BASE = "https://api.powerbi.com/v1.0/myorg"
DEFAULT_CLIENT_ID = "1950a258-227b-4e31-a9cf-717495945fc2"
DEFAULT_TENANT_ID = "organizations"

# Report-backed datasets confirmed by report -> datasetId lookup:
# - ROI Distribution Convenience
# - ROI Distribution Grocery
DEFAULT_CONVENIENCE_DATASET_ID = os.getenv("PBI_CONVENIENCE_DATASET_ID", "")
DEFAULT_GROCERY_DATASET_ID = os.getenv("PBI_GROCERY_DATASET_ID", "")
DEFAULT_COVERAGE_DATASET_ID = os.getenv("PBI_COVERAGE_DATASET_ID", "")
DEFAULT_CASES_DATASET_ID = os.getenv("PBI_CASES_DATASET_ID", "")
DEFAULT_SHARE_DATASET_ID = os.getenv("PBI_SHARE_DATASET_ID", "")
DEFAULT_KPI_DATASET_ID = os.getenv("PBI_KPI_DATASET_ID", "")
DEFAULT_JOURNEY_PLAN_DATASET_ID = os.getenv("PBI_JOURNEY_PLAN_DATASET_ID", "")
DEFAULT_COOLER_DATASET_ID = os.getenv("PBI_COOLER_DATASET_ID", "")
# "Client ROI Activations PFS": the legacy activations model (d_Reps, d_Features[Activation Code], f_Activations to
# 18 Sep 2026, campaign/rep [Target]) that the activation queries below are written for. On 20 Oct 2026 it moved here
# and the old id (b18de319-...) was republished as a Field System model with a different schema (d_SMs, f_Targets per
# SM), on which these queries fail and Activations would drop out of the deck.
DEFAULT_ACTIVATIONS_DATASET_ID = os.getenv("PBI_ACTIVATIONS_DATASET_ID", "")
DEFAULT_EPOS_DATASET_ID = os.getenv("PBI_EPOS_DATASET_ID", "")
DEFAULT_EPOSFEED_DATASET_ID = os.getenv("PBI_EPOSFEED_DATASET_ID", "")
# Field System cutover: from this ISO week Distribution comes from the SQL-backed
# "Client Availability" model and Share/Cases straight from Field System SQL.
DEFAULT_AVAILABILITY_DATASET_ID = availability_source.DEFAULT_AVAILABILITY_DATASET_ID
DEFAULT_NEW_SOURCE_CUTOVER_WEEK = "W39 2026"
# Client_brandd_OffLicence: off-licence store list and each store's last legacy BRANDD check.
DEFAULT_BRANDD_DATASET_ID = brandd.DEFAULT_BRANDD_DATASET_ID

CHANNEL_CONVENIENCE = "Convenience"
CHANNEL_GROCERY = "Grocery"
ALL_CHANNELS = (CHANNEL_CONVENIENCE, CHANNEL_GROCERY)
DEFAULT_ACTIVE_CHANNELS = (CHANNEL_CONVENIENCE,)

INVALID_DISTRIBUTION_PRODUCTS = {
    "",
    "NONE",
    "NAN",
    "ALL PRODUCTS",
    "NO DATA RECORDED",
    "XGS",
}
INVALID_GENERIC_OPTION_VALUES = {"", "NONE", "NAN", "<NA>", "NULL"}
VALID_TIER_RE = re.compile(r"^Tier\s+\d+$", re.IGNORECASE)
WEEK_LABEL_RE = re.compile(r"^W(\d{1,2})\s+(\d{4})$")
COVERAGE_WEEK_LABEL_RE = re.compile(r"^(\d{4})-W(\d{1,2})$")
PERIOD_LABEL_RE = re.compile(r"^P(\d{1,2})\s+(\d{4})$", re.IGNORECASE)
PERIOD_CODE_RE = re.compile(r"^P(\d{1,2})$", re.IGNORECASE)
SKU_TYPO_REPLACEMENTS: dict[str, str] = {
    "MANDRIN": "Mandrin",
    "RASBERRY": "Raspberry",
    "PSSFRUIT": "Passion Fruit",
}
SKU_ACRONYM_REPLACEMENTS: dict[str, str] = {
    "Pmp": "PMP",
    "Nas": "NAS",
    "Ml": "ML",
    "Pk": "PK",
    "Can": "CAN",
}
REGION_TITLE_CASE_MAP: dict[str, str] = {
    "DUBLIN": "Dublin",
    "MIDLANDS": "Midlands",
    "SOUTH": "South",
    "WEST": "West",
}

TIER_TARGETS: dict[str, float] = {
    "Tier 1": 0.95,
    "Tier 2": 0.80,
    "Tier 3": 0.75,
}
CHANNEL_ALLOWED_TIERS: dict[str, set[str]] = {
    CHANNEL_CONVENIENCE: {"Tier 1", "Tier 2", "Tier 3"},
    CHANNEL_GROCERY: {"Tier 1", "Tier 2"},
}
DISTRIBUTION_LOCK_DIR = Path(__file__).resolve().parent / "distribution-week-locks"
DISTRIBUTION_LOCK_PREFIX = "distribution-lock-"
DISTRIBUTION_LOCK_SIGNATURE_VERSION = 4
DISTRIBUTION_LOCK_FORMAT_VERSION = 2
AS_OF_TREND_WEEK_COUNT = 22
DATA_DIAGNOSTICS_KEY = "Data Diagnostics"
DATA_STATUS_KEY = "Data Status"
_METADATA_CACHE: dict[tuple[Any, ...], tuple[float, pd.DataFrame]] = {}
_METADATA_CACHE_LOCK = threading.Lock()
DISTRIBUTION_AS_OF_MEASURE = "Dashboard % Availability Latest As Of"
DISTRIBUTION_ALL_PRODUCTS_AS_OF_MEASURE = "Dashboard % Availability All Products Latest As Of"
# [% Availability] = SUM(Availability) / SUM(Max_Availability) at every grain (checked 5 Oct 2026), so brand values
# can be recombined across cooler-size store blocks as total stocked / total checked.
DISTRIBUTION_AVAILABLE_AS_OF_MEASURE = "Dashboard # Available Latest As Of"
DISTRIBUTION_POSSIBLE_AS_OF_MEASURE = "Dashboard # Possible Latest As Of"
STORE_TIER_CHANNELS = ("Convenience",)
STORE_UNIVERSE_CHANNELS = ("Convenience",)
# Agreed 7 October 2026: on the journey-plan store base each store counts at its latest audit in the last 4 weeks (one
# journey-plan cycle, the Coverage window); stores with no audit in that window drop out instead of keeping an old one.
DISTRIBUTION_WINDOW_WEEKS = 4
DISTRIBUTION_WINDOW_DAYS = 7 * DISTRIBUTION_WINDOW_WEEKS
_AUTO_TIER_BLOCKS: Any = object()
SHARE_MEASURE = "Dashboard Facings % Captured"
SHARE_NUMERATOR_MEASURE = "Dashboard Client Facings Captured"
SHARE_DENOMINATOR_MEASURE = "Dashboard Total Facings Captured"
SHARE_AVERAGE_MEASURE = "Dashboard Facings % Average Captured"
SHARE_TARGET_MEASURE = "Dashboard Facings Target Captured"
SHARE_VISITS_MEASURE = "Dashboard Share Visits"
SHARE_CORRECT_CAPTURE = "Correct"
CASES_AS_OF_MEASURE = "Dashboard Cases Ordered Latest As Of"
DISTRIBUTION_LOCK_CHART_GROUPS = {
    "distribution_brand",
    "distribution_sku",
    "distribution_tier_trend",
    "distribution_tier_target",
    "distribution_region_snapshot",
}
TIDY_ROW_COLUMNS = [
    "product",
    "fascia",
    "period",
    "period_label",
    "metric",
    "value",
    "source",
    "chart_group",
    "tier",
    "sku",
    "region",
    "supplier",
    "wow_delta",
    "wow_delta_label",
    "tier_target",
    "target_delta",
    # Like-for-like previous-week value on new-source Distribution rows (see _like_for_like_previous).
    "lfl_prev_value",
]


@dataclass(frozen=True)
class PowerBIConfig:
    workspace_id: str
    core_dataset_id: str
    tenant_id: str = DEFAULT_TENANT_ID
    client_id: str = DEFAULT_CLIENT_ID
    cooler_dataset_id: str = DEFAULT_COOLER_DATASET_ID
    activations_dataset_id: str = DEFAULT_ACTIVATIONS_DATASET_ID
    epos_dataset_id: str = DEFAULT_EPOS_DATASET_ID
    eposfeed_dataset_id: str = DEFAULT_EPOSFEED_DATASET_ID
    verify_ssl: bool = True
    convenience_dataset_id: str = DEFAULT_CONVENIENCE_DATASET_ID
    grocery_dataset_id: str = DEFAULT_GROCERY_DATASET_ID
    coverage_dataset_id: str = DEFAULT_COVERAGE_DATASET_ID
    cases_dataset_id: str = DEFAULT_CASES_DATASET_ID
    share_dataset_id: str = DEFAULT_SHARE_DATASET_ID
    kpi_dataset_id: str = DEFAULT_KPI_DATASET_ID
    journey_plan_dataset_id: str = DEFAULT_JOURNEY_PLAN_DATASET_ID
    distribution_week_lock_enabled: bool = True
    reference_profile: str = "impulse-w36"
    availability_dataset_id: str = DEFAULT_AVAILABILITY_DATASET_ID
    new_source_cutover_week: str = DEFAULT_NEW_SOURCE_CUTOVER_WEEK
    brandd_dataset_id: str = DEFAULT_BRANDD_DATASET_ID
    store_tier_rule_enabled: bool = True
    legacy_carry_forward_enabled: bool = True
    store_universe_enabled: bool = True
    journey_plan_path: str = ""


@dataclass(frozen=True)
class DashboardFilters:
    channels: tuple[str, ...] = DEFAULT_ACTIVE_CHANNELS
    rtm: tuple[str, ...] = ()
    rbm: tuple[str, ...] = ()
    region: tuple[str, ...] = ()
    rsm: tuple[str, ...] = ()
    sm: tuple[str, ...] = ()
    tier: tuple[str, ...] = ()
    section: tuple[str, ...] = ()
    products: tuple[str, ...] = ()
    badges: tuple[str, ...] = ()
    store_names: tuple[str, ...] = ()
    week: tuple[str, ...] = ()
    period: tuple[str, ...] = ()


def _headers(access_token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {access_token}", "Content-Type": "application/json"}


def _normalize_columns(df: pd.DataFrame) -> pd.DataFrame:
    rename_map: dict[str, str] = {}
    for col in df.columns:
        if "[" in col and "]" in col:
            rename_map[col] = col.split("[", 1)[1].rstrip("]")
        else:
            rename_map[col] = col
    return df.rename(columns=rename_map)


def _normalize_channel_list(channels: Iterable[str] | None) -> list[str]:
    if channels is None:
        return list(DEFAULT_ACTIVE_CHANNELS)
    normalized: list[str] = []
    for raw in channels:
        text = str(raw).strip().lower()
        if text in {"convenience", "impulse"} and CHANNEL_CONVENIENCE not in normalized:
            normalized.append(CHANNEL_CONVENIENCE)
        if text in {"grocery"} and CHANNEL_GROCERY not in normalized:
            normalized.append(CHANNEL_GROCERY)
    return normalized


def _require_single_channel(channels: Iterable[str] | None) -> str:
    normalized = _normalize_channel_list(channels)
    if len(normalized) != 1:
        raise RuntimeError("Select exactly one channel. Blended channel KPI calculations are not supported.")
    return normalized[0]


def _channel_group_value(channel_name: str) -> str:
    if channel_name == CHANNEL_CONVENIENCE:
        return "CONVENIENCE"
    if channel_name == CHANNEL_GROCERY:
        return "GROCERY"
    raise RuntimeError(f"Unsupported channel '{channel_name}'.")


def _coverage_team_value(channel_name: str) -> str:
    if channel_name == CHANNEL_CONVENIENCE:
        return "IMPULSE"
    if channel_name == CHANNEL_GROCERY:
        return "GROCERY"
    raise RuntimeError(f"Unsupported channel '{channel_name}'.")


def _distribution_dataset_id(config: PowerBIConfig, channel_name: str) -> str:
    if channel_name == CHANNEL_CONVENIENCE:
        return config.convenience_dataset_id or config.core_dataset_id
    if channel_name == CHANNEL_GROCERY:
        return config.grocery_dataset_id
    raise RuntimeError(f"Unsupported channel '{channel_name}'.")


def _normalize_week_label(value: str) -> str:
    text = str(value).strip()
    coverage_match = COVERAGE_WEEK_LABEL_RE.fullmatch(text)
    if coverage_match:
        year, week = coverage_match.groups()
        return f"W{int(week)} {year}"
    week_match = WEEK_LABEL_RE.fullmatch(text)
    if week_match:
        week, year = week_match.groups()
        return f"W{int(week)} {year}"
    return text


def _to_coverage_week_label(value: str) -> str | None:
    text = _normalize_week_label(value)
    match = WEEK_LABEL_RE.fullmatch(text)
    if not match:
        return None
    week, year = match.groups()
    return f"{year}-W{int(week):02d}"


def _period_label_from_parts(period_code: str, week_label: str) -> str:
    period_match = PERIOD_CODE_RE.fullmatch(str(period_code).strip())
    week_match = WEEK_LABEL_RE.fullmatch(_normalize_week_label(week_label))
    if not period_match or not week_match:
        return str(period_code).strip()
    period_num = int(period_match.group(1))
    year = int(week_match.group(2))
    return f"P{period_num} {year}"


def _to_distribution_period_code(period_label: str) -> str | None:
    text = str(period_label).strip()
    direct = PERIOD_CODE_RE.fullmatch(text)
    if direct:
        return f"P{int(direct.group(1))}"
    full = PERIOD_LABEL_RE.fullmatch(text)
    if full:
        return f"P{int(full.group(1))}"
    return None


def _to_coverage_period_code(period_label: str) -> str | None:
    full = PERIOD_LABEL_RE.fullmatch(str(period_label).strip())
    if not full:
        return None
    period_num, year = full.groups()
    return f"{year}-P{int(period_num):02d}"


def _week_sort_key(week_label: str) -> tuple[int, int, str]:
    normalized = _normalize_week_label(week_label)
    match = WEEK_LABEL_RE.fullmatch(normalized)
    if not match:
        return (0, 0, normalized)
    week, year = match.groups()
    return (int(year), int(week), normalized)


def _max_week_label(values: Iterable[Any]) -> str | None:
    normalized = [_normalize_week_label(str(value)) for value in values if str(value).strip() and str(value) != "<NA>"]
    if not normalized:
        return None
    return max(normalized, key=_week_sort_key)


def _filter_values(values: Iterable[str] | str | None) -> tuple[str, ...]:
    if values is None:
        return ()
    if isinstance(values, str):
        raw_values = [values]
    else:
        raw_values = list(values)

    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in raw_values:
        text = str(raw).strip()
        if not text:
            continue
        if text.upper() in INVALID_GENERIC_OPTION_VALUES:
            continue
        if text in seen:
            continue
        seen.add(text)
        cleaned.append(text)
    return tuple(cleaned)


def _first_filter_value(values: Iterable[str] | str | None) -> str | None:
    normalized = _filter_values(values)
    if not normalized:
        return None
    return normalized[0]


def _normalized_week_values(values: Iterable[str] | str | None) -> list[str]:
    return list(dict.fromkeys(_normalize_week_label(value) for value in _filter_values(values)))


def _distribution_period_codes(values: Iterable[str] | str | None) -> list[str]:
    codes: list[str] = []
    for value in _filter_values(values):
        code = _to_distribution_period_code(value)
        if code:
            codes.append(code)
    return codes


def _coverage_period_codes(values: Iterable[str] | str | None) -> list[str]:
    codes: list[str] = []
    for value in _filter_values(values):
        code = _to_coverage_period_code(value)
        if code:
            codes.append(code)
    return codes


def _coverage_week_values(values: Iterable[str] | str | None) -> list[str]:
    weeks: list[str] = []
    for value in _normalized_week_values(values):
        coverage_week = _to_coverage_week_label(value)
        if coverage_week:
            weeks.append(coverage_week)
    return weeks


def _filter_label(values: Iterable[str] | str | None) -> str | None:
    normalized = _filter_values(values)
    if not normalized:
        return None
    if len(normalized) == 1:
        return normalized[0]
    return ", ".join(normalized)


def validate_dashboard_filters(filters: DashboardFilters) -> None:
    if _filter_values(filters.week) and _filter_values(filters.period):
        raise RuntimeError("Select either Week or Period, not both.")
    for label in _filter_values(filters.period):
        if not PERIOD_LABEL_RE.fullmatch(label):
            raise RuntimeError("Periods must include their year, for example 'P9 2026'.")
    for label in _normalized_week_values(filters.week):
        match = WEEK_LABEL_RE.fullmatch(label)
        if not match:
            raise RuntimeError(f"Invalid week selection: {label}.")
        try:
            date.fromisocalendar(int(match.group(2)), int(match.group(1)), 1)
        except ValueError as error:
            raise RuntimeError(f"Invalid ISO calendar week: {label}.") from error


def _period_labels_for_comparison(filters: DashboardFilters) -> list[str]:
    labels = list(_filter_values(filters.period))
    if len(labels) == 1:
        match = PERIOD_LABEL_RE.fullmatch(labels[0])
        if match and int(match.group(1)) > 1:
            labels.append(f"P{int(match.group(1)) - 1} {match.group(2)}")
    return labels


def _period_predicate(
    labels: Iterable[str], *, table_name: str, period_column: str, week_column: str
) -> str:
    conditions = []
    for label in _filter_values(labels):
        match = PERIOD_LABEL_RE.fullmatch(label)
        if not match:
            raise RuntimeError(f"Period selection must include a year: {label}.")
        number, year = match.groups()
        conditions.append(
            f"('{table_name}'[{period_column}] = \"P{int(number)}\""
            f" && RIGHT('{table_name}'[{week_column}], 4) = \"{year}\")"
        )
    return " || ".join(conditions)


def _period_filter_table(
    labels: Iterable[str],
    *,
    table_name: str = "dim_Calendar",
    period_column: str = "Period Name",
    week_column: str = "Week & Year",
) -> str | None:
    predicate = _period_predicate(
        labels, table_name=table_name, period_column=period_column, week_column=week_column
    )
    if not predicate:
        return None
    return (
        f"FILTER(ALL('{table_name}'[{period_column}], '{table_name}'[{week_column}]), "
        f"{predicate})"
    )


def _retain_selected_periods(
    frame: pd.DataFrame, filters: DashboardFilters, *, comparison: bool = False
) -> pd.DataFrame:
    if frame.empty or not filters.period or filters.week:
        return frame
    labels = _period_labels_for_comparison(filters) if comparison else _filter_values(filters.period)
    return frame[frame["period_label"].isin(labels)].copy()


def _history_week_count(config: PowerBIConfig) -> int:
    return 23 if config.reference_profile == "impulse-w37" else AS_OF_TREND_WEEK_COUNT


def _calendar_week_window(week_label: str, count: int) -> list[str]:
    match = WEEK_LABEL_RE.fullmatch(_normalize_week_label(week_label))
    if not match:
        raise RuntimeError(f"Invalid week selection: {week_label}.")
    start = date.fromisocalendar(int(match.group(2)), int(match.group(1)), 1)
    weeks = []
    for offset in range(max(1, count) - 1, -1, -1):
        iso = (start - timedelta(weeks=offset)).isocalendar()
        weeks.append(f"W{iso.week} {iso.year}")
    return weeks


def _weeks_with_predecessors(weeks: Iterable[str]) -> list[str]:
    selected = set(_normalized_week_values(weeks))
    selected.update(previous for week in list(selected) if (previous := _previous_week_label(week)))
    return sorted(selected, key=_week_sort_key)


def _attach_calendar_week_deltas(
    frame: pd.DataFrame, *, keys: list[str], value_column: str, delta_column: str
) -> pd.DataFrame:
    out = frame.copy()
    if out.empty:
        out[delta_column] = pd.Series(dtype="float64")
        return out
    join_keys = [*keys, "period"]
    if out.duplicated(join_keys).any():
        raise RuntimeError(f"Ambiguous weekly grain for {value_column}: duplicate series/week rows.")
    previous = out[join_keys + [value_column]].rename(
        columns={"period": "_previous_week", value_column: "_previous_value"}
    )
    out["_previous_week"] = out["period"].map(_previous_week_label)
    out = out.merge(previous, on=[*keys, "_previous_week"], how="left", validate="many_to_one")
    out[delta_column] = out[value_column] - out["_previous_value"]
    return out.drop(columns=["_previous_week", "_previous_value"])


def _distribution_week_lock_active(*, config: PowerBIConfig, filters: DashboardFilters) -> bool:
    if not config.distribution_week_lock_enabled:
        return False
    selected_weeks = _normalized_week_values(filters.week)
    if len(selected_weeks) != 1:
        return False
    normalized_week = selected_weeks[0]
    return bool(WEEK_LABEL_RE.fullmatch(normalized_week))


def _distribution_week_lock_signature(
    *,
    channel_name: str,
    dataset_id: str,
    filters: DashboardFilters,
    reference_profile: str = "impulse-w36",
    workspace_id: str = "",
    source_variant: str = "",
) -> str:
    normalized_weeks = sorted(_normalized_week_values(filters.week), key=_week_sort_key)
    payload: dict[str, Any] = {
        "signature_version": DISTRIBUTION_LOCK_SIGNATURE_VERSION,
        "reference_profile": reference_profile,
        "workspace_id": workspace_id,
        "channel_name": channel_name,
        "dataset_id": dataset_id,
        "weeks": normalized_weeks,
        "periods": sorted(_filter_values(filters.period)),
        "rtm": sorted(_filter_values(filters.rtm)),
        "rbm": sorted(filters.rbm),
        "region": sorted(_filter_values(filters.region)),
        "rsm": sorted(_filter_values(filters.rsm)),
        "sm": sorted(_filter_values(filters.sm)),
        "tier": sorted(_filter_values(filters.tier)),
        "section": sorted(_filter_values(filters.section)),
        "products": sorted(_filter_values(filters.products)),
        "badges": sorted(filters.badges),
        "store_names": sorted(filters.store_names),
    }
    if source_variant:
        payload["source_variant"] = source_variant
    serialized = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha1(serialized.encode("utf-8")).hexdigest()


def _distribution_week_lock_path(lock_key: str) -> Path:
    return DISTRIBUTION_LOCK_DIR / f"{DISTRIBUTION_LOCK_PREFIX}{lock_key}.json"


def _ensure_distribution_week_lock_dir() -> None:
    DISTRIBUTION_LOCK_DIR.mkdir(parents=True, exist_ok=True)


def _serialize_distribution_rows(frame: pd.DataFrame) -> list[dict[str, Any]]:
    out = frame.copy()
    for column_name in TIDY_ROW_COLUMNS:
        if column_name not in out.columns:
            out[column_name] = pd.NA
    out = out[TIDY_ROW_COLUMNS]
    out = out.astype(object).where(pd.notna(out), None)
    return out.to_dict(orient="records")


def _restore_distribution_rows(records: list[dict[str, Any]]) -> pd.DataFrame:
    restored = pd.DataFrame(records)
    for column_name in TIDY_ROW_COLUMNS:
        if column_name not in restored.columns:
            restored[column_name] = pd.NA
    restored = restored[TIDY_ROW_COLUMNS]
    restored["value"] = pd.to_numeric(restored["value"], errors="coerce")
    restored["wow_delta"] = pd.to_numeric(restored["wow_delta"], errors="coerce")
    restored["lfl_prev_value"] = pd.to_numeric(restored["lfl_prev_value"], errors="coerce")
    if "target_delta" in restored.columns:
        restored["target_delta"] = pd.to_numeric(restored["target_delta"], errors="coerce")
    restored = restored.dropna(subset=["value"])
    return restored.reset_index(drop=True)


def _distribution_series_manifest(frame: pd.DataFrame) -> dict[str, list[list[str]]]:
    identities = {
        "distribution_brand": ["product"],
        "distribution_sku": ["product", "sku", "tier"],
        "distribution_tier_trend": ["tier"],
        "distribution_tier_target": ["tier"],
        "distribution_region_snapshot": ["region", "metric"],
    }
    manifest = {}
    for group, columns in identities.items():
        subset = frame[frame["chart_group"] == group]
        values = subset.reindex(columns=columns).fillna("").astype(str)
        manifest[group] = [list(value) for value in sorted(set(values.itertuples(index=False, name=None)))]
    return manifest


def _distribution_lock_missing(
    rows: pd.DataFrame, *, filters: DashboardFilters, channel_name: str,
    expected_manifest: dict[str, list[list[str]]] | None = None,
) -> list[str]:
    weeks = _normalized_week_values(filters.week)
    if len(weeks) != 1:
        return ["a single selected week is required"]
    expected = expected_manifest or _distribution_series_manifest(rows)
    current = rows[rows["period"] == weeks[0]].dropna(subset=["value"])
    observed = _distribution_series_manifest(current)
    missing = []
    for group in DISTRIBUTION_LOCK_CHART_GROUPS:
        if not observed.get(group):
            missing.append(f"{group}: no {weeks[0]} values")
        expected_keys = {tuple(value) for value in expected.get(group, [])}
        current_keys = {tuple(value) for value in observed.get(group, [])}
        for identity in sorted(expected_keys - current_keys):
            missing.append(f"{group}: {' / '.join(identity)}")
    expected_tiers = set(_filter_values(filters.tier))
    if not expected_tiers and not _filter_values(filters.products):
        expected_tiers = CHANNEL_ALLOWED_TIERS[channel_name]
    current_tiers = {value[0] for value in observed.get("distribution_tier_trend", [])}
    missing.extend(f"distribution_tier_trend: {tier}" for tier in sorted(expected_tiers - current_tiers))
    current_skus = {value[1] for value in observed.get("distribution_sku", [])}
    missing.extend(
        f"distribution_sku: {sku}" for sku in sorted(set(_filter_values(filters.products)) - current_skus)
    )
    current_regions = {value[0].upper() for value in observed.get("distribution_region_snapshot", [])}
    missing.extend(
        f"distribution_region_snapshot: {region}"
        for region in _filter_values(filters.region) if region.upper() not in current_regions
    )
    for group in ("distribution_tier_trend", "distribution_region_snapshot"):
        subset = current[current["chart_group"] == group]
        if not subset.empty and ("wow_delta" not in subset or subset["wow_delta"].isna().any()):
            missing.append(f"{group}: incomplete calendar-week comparison")
    return sorted(set(missing))


def _save_distribution_week_lock(
    *, lock_key: str, rows: pd.DataFrame, selected_week: str | None = None,
    reference_profile: str = "impulse-w36",
) -> None:
    _ensure_distribution_week_lock_dir()
    payload = {
        "version": DISTRIBUTION_LOCK_FORMAT_VERSION,
        "signature_version": DISTRIBUTION_LOCK_SIGNATURE_VERSION,
        "lock_key": lock_key,
        "selected_week": selected_week,
        "reference_profile": reference_profile,
        "series_manifest": _distribution_series_manifest(rows),
        "rows": _serialize_distribution_rows(rows),
    }
    path = _distribution_week_lock_path(lock_key)
    with file_lock(path.with_suffix(".lock")):
        atomic_write_text(path, json.dumps(payload, separators=(",", ":"), allow_nan=False))


def _load_distribution_week_lock(*, lock_key: str) -> pd.DataFrame | None:
    path = _distribution_week_lock_path(lock_key)
    if not path.exists():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except json.JSONDecodeError as error:
        raise RuntimeError(
            f"Distribution week lock file is corrupt ({path.name}). "
            "Use the lock-clear control to rebuild it."
        ) from error
    if not isinstance(payload, dict):
        raise RuntimeError(f"Distribution week lock file has invalid format ({path.name}).")
    if (
        payload.get("version") != DISTRIBUTION_LOCK_FORMAT_VERSION
        or payload.get("signature_version") != DISTRIBUTION_LOCK_SIGNATURE_VERSION
        or payload.get("lock_key") != lock_key
        or not isinstance(payload.get("series_manifest"), dict)
    ):
        return None
    records = payload.get("rows")
    if not isinstance(records, list):
        raise RuntimeError(f"Distribution week lock file is missing rows ({path.name}).")
    restored = _restore_distribution_rows(records)
    if payload["series_manifest"] != _distribution_series_manifest(restored):
        return None
    restored.attrs["lock_metadata"] = {
        key: payload[key] for key in ("selected_week", "reference_profile", "series_manifest")
    }
    return restored


def clear_distribution_week_locks() -> int:
    if not DISTRIBUTION_LOCK_DIR.exists():
        return 0
    removed = 0
    for path in DISTRIBUTION_LOCK_DIR.glob(f"{DISTRIBUTION_LOCK_PREFIX}*.json"):
        with file_lock(path.with_suffix(".lock")):
            if path.exists():
                path.unlink()
                removed += 1
    return removed


def _determine_as_of_week(tidy_df: pd.DataFrame) -> str | None:
    summary = tidy_df[
        (tidy_df["chart_group"] == "summary")
        & (tidy_df["metric"].isin(["Coverage %", "Cases Transferred", "Share of Shelf %"]))
    ].copy()
    if summary.empty:
        return None

    weeks_by_metric: dict[str, set[str]] = {}
    for metric_name in ["Coverage %", "Cases Transferred", "Share of Shelf %"]:
        metric_weeks = set(
            summary.loc[summary["metric"] == metric_name, "period"]
            .dropna()
            .astype(str)
            .map(_normalize_week_label)
            .tolist()
        )
        if metric_weeks:
            weeks_by_metric[metric_name] = metric_weeks

    if len(weeks_by_metric) < 3:
        return _max_week_label(summary["period"].dropna().astype(str).tolist())

    common_weeks = set.intersection(*weeks_by_metric.values())
    if not common_weeks:
        return _max_week_label(summary["period"].dropna().astype(str).tolist())

    valid_common_weeks: list[str] = []
    for week_label in common_weeks:
        coverage_rows = summary[(summary["metric"] == "Coverage %") & (summary["period"] == week_label)]
        cases_rows = summary[(summary["metric"] == "Cases Transferred") & (summary["period"] == week_label)]
        share_rows = summary[(summary["metric"] == "Share of Shelf %") & (summary["period"] == week_label)]
        if coverage_rows.empty or cases_rows.empty or share_rows.empty:
            continue
        coverage_value = pd.to_numeric(coverage_rows["value"], errors="coerce").dropna()
        cases_value = pd.to_numeric(cases_rows["value"], errors="coerce").dropna()
        share_value = pd.to_numeric(share_rows["value"], errors="coerce").dropna()
        if coverage_value.empty or cases_value.empty or share_value.empty:
            continue
        coverage_number = float(coverage_value.iloc[0])
        if coverage_number < 0 or coverage_number > 1:
            continue
        valid_common_weeks.append(week_label)

    if valid_common_weeks:
        return max(valid_common_weeks, key=_week_sort_key)
    return max(common_weeks, key=_week_sort_key)


def _period_sort_key(period_label: str) -> tuple[int, int, str]:
    text = str(period_label).strip()
    full = PERIOD_LABEL_RE.fullmatch(text)
    if full:
        period_num, year = full.groups()
        return (int(year), int(period_num), text)
    code = PERIOD_CODE_RE.fullmatch(text)
    if code:
        return (0, int(code.group(1)), text)
    return (0, 0, text)


def _previous_week_label(week_label: str) -> str | None:
    match = WEEK_LABEL_RE.fullmatch(_normalize_week_label(week_label))
    if not match:
        return None
    week, year = match.groups()
    try:
        selected_week_start = date.fromisocalendar(int(year), int(week), 1)
    except ValueError:
        return None
    previous_week = (selected_week_start - timedelta(weeks=1)).isocalendar()
    return f"W{previous_week.week} {previous_week.year}"


def _previous_distribution_period_code(period_code: str) -> str | None:
    match = PERIOD_CODE_RE.fullmatch(str(period_code).strip())
    if not match:
        return None
    period_num = int(match.group(1))
    if period_num <= 1:
        return None
    return f"P{period_num - 1}"


def _summary_week_values_for_comparison(filters: DashboardFilters) -> list[str]:
    week_values = sorted(_normalized_week_values(filters.week), key=_week_sort_key)
    if len(week_values) != 1:
        return week_values
    selected_week = week_values[0]
    previous_week = _previous_week_label(selected_week)
    if not previous_week:
        return week_values
    return sorted({selected_week, previous_week}, key=_week_sort_key)


def _summary_period_codes_for_comparison(filters: DashboardFilters) -> list[str]:
    period_codes = _distribution_period_codes(filters.period)
    if len(period_codes) != 1:
        return period_codes
    selected_code = period_codes[0]
    previous_code = _previous_distribution_period_code(selected_code)
    if not previous_code:
        return period_codes
    return [selected_code, previous_code]


def _previous_coverage_period_code(period_code: str) -> str | None:
    match = re.fullmatch(r"(\d{4})-P(\d{1,2})", str(period_code).strip(), re.IGNORECASE)
    if not match:
        return None
    year_text, period_text = match.groups()
    period_num = int(period_text)
    if period_num <= 1:
        return None
    return f"{year_text}-P{period_num - 1:02d}"


def _coverage_period_codes_for_comparison(filters: DashboardFilters) -> list[str]:
    coverage_periods = _coverage_period_codes(filters.period)
    if len(coverage_periods) != 1:
        return coverage_periods
    selected_code = coverage_periods[0]
    previous_code = _previous_coverage_period_code(selected_code)
    if not previous_code:
        return coverage_periods
    return [selected_code, previous_code]


def _escape_dax_string(value: str) -> str:
    return str(value).replace('"', '""')


def _clean_values(values: Iterable[Any]) -> list[str]:
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in values:
        if raw is None:
            continue
        text = str(raw).strip()
        if not text:
            continue
        if text.upper() in INVALID_GENERIC_OPTION_VALUES:
            continue
        if text not in seen:
            seen.add(text)
            cleaned.append(text)
    return cleaned


def _treatas_filter(values: Iterable[str], table_name: str, column_name: str) -> str | None:
    cleaned = _clean_values(values)
    if not cleaned:
        return None
    value_set = ", ".join([f"\"{_escape_dax_string(value)}\"" for value in cleaned])
    return f"TREATAS({{{value_set}}}, '{table_name}'[{column_name}])"


def _resolve_badge_scope(*, selected_badges: Iterable[str], channel_badges: Iterable[str]) -> list[str]:
    explicit_badges = _clean_values(selected_badges)
    if explicit_badges:
        return explicit_badges
    return _clean_values(channel_badges)


def _distribution_filter_tables(
    *,
    filters: DashboardFilters,
    channel_name: str,
    week_values: Iterable[str] | None = None,
    include_region: bool = True,
    include_tier: bool = True,
    section_override: str | None = None,
) -> list[str]:
    tables: list[str] = []

    if channel_name == CHANNEL_CONVENIENCE:
        channel_group = _channel_group_value(channel_name)
        group_filter = _treatas_filter([channel_group], "dim_Visits", "Group")
        if group_filter:
            tables.append(group_filter)

    effective_week_values: list[str] = []
    if week_values is not None:
        effective_week_values = _normalized_week_values(week_values)
    else:
        effective_week_values = _normalized_week_values(filters.week)
    week_filter = _treatas_filter(effective_week_values, "dim_Calendar", "Week & Year")
    if week_filter:
        tables.append(week_filter)

    period_filter = _period_filter_table(filters.period)
    if period_filter:
        tables.append(period_filter)

    rtm_values = _filter_values(filters.rtm)
    if rtm_values:
        filter_table = _treatas_filter(rtm_values, "dim_Visits", "RTM")
        if filter_table:
            tables.append(filter_table)
    if filters.rbm:
        filter_table = _treatas_filter(filters.rbm, "dim_Visits", "RBM")
        if filter_table:
            tables.append(filter_table)
    region_values = _filter_values(filters.region)
    if include_region and region_values:
        filter_table = _treatas_filter(region_values, "dim_Visits", "REGION")
        if filter_table:
            tables.append(filter_table)
    rsm_values = _filter_values(filters.rsm)
    if rsm_values:
        filter_table = _treatas_filter(rsm_values, "dim_Visits", "RSM")
        if filter_table:
            tables.append(filter_table)
    sm_values = _filter_values(filters.sm)
    if sm_values:
        filter_table = _treatas_filter(sm_values, "dim_Visits", "SM")
        if filter_table:
            tables.append(filter_table)
    tier_values = _filter_values(filters.tier)
    if include_tier and tier_values:
        filter_table = _treatas_filter(tier_values, "dim_Products", "Tier")
        if filter_table:
            tables.append(filter_table)
    section_values = list(_filter_values(filters.section))
    if section_override and not section_values:
        section_values = [section_override]
    if section_values:
        filter_table = _treatas_filter(section_values, "dim_Products", "Section")
        if filter_table:
            tables.append(filter_table)
    product_values = _filter_values(filters.products)
    if product_values:
        filter_table = _treatas_filter(product_values, "dim_Products", "Products")
        if filter_table:
            tables.append(filter_table)
    if filters.badges:
        filter_table = _treatas_filter(filters.badges, "dim_Visits", "Badge")
        if filter_table:
            tables.append(filter_table)
    if filters.store_names:
        filter_table = _treatas_filter(filters.store_names, "dim_Visits", "Store Name")
        if filter_table:
            tables.append(filter_table)

    return tables


def _distribution_week_values_for_query(
    filters: DashboardFilters, *, max_weeks: int = AS_OF_TREND_WEEK_COUNT
) -> list[str]:
    selected_weeks = sorted(_normalized_week_values(filters.week), key=_week_sort_key)
    if len(selected_weeks) == 1:
        return _calendar_week_window(selected_weeks[0], max_weeks + 1)
    return _weeks_with_predecessors(selected_weeks)


def _scope_as_of_history(
    frame: pd.DataFrame,
    *,
    filters: DashboardFilters,
    max_weeks: int = AS_OF_TREND_WEEK_COUNT,
) -> pd.DataFrame:
    selected_weeks = sorted(_normalized_week_values(filters.week), key=_week_sort_key)
    if frame.empty or "period" not in frame.columns or not selected_weeks:
        return frame.reset_index(drop=True)
    visible_weeks = set(
        _calendar_week_window(selected_weeks[0], max(2, int(max_weeks)))
        if len(selected_weeks) == 1 else selected_weeks
    )
    return frame[frame["period"].astype(str).isin(visible_weeks)].reset_index(drop=True)


def _summary_filter_tables_for_visits(
    *,
    filters: DashboardFilters,
    badge_column: str,
    channel_badges: Iterable[str],
    use_channel_badge_fallback: bool = True,
) -> list[str]:
    tables: list[str] = []

    week_values = _weeks_with_predecessors(filters.week)
    if week_values:
        week_filter = _treatas_filter(week_values, "dim_Calendar", "Week & Year")
        if week_filter:
            tables.append(week_filter)
    period_filter = _period_filter_table(_period_labels_for_comparison(filters))
    if period_filter:
        tables.append(period_filter)

    rtm_values = _filter_values(filters.rtm)
    if rtm_values:
        filter_table = _treatas_filter(rtm_values, "dim_Visits", "RTM")
        if filter_table:
            tables.append(filter_table)
    if filters.rbm:
        filter_table = _treatas_filter(filters.rbm, "dim_Visits", "RBM")
        if filter_table:
            tables.append(filter_table)
    rsm_values = _filter_values(filters.rsm)
    if rsm_values:
        filter_table = _treatas_filter(rsm_values, "dim_Visits", "RSM")
        if filter_table:
            tables.append(filter_table)
    sm_values = _filter_values(filters.sm)
    if sm_values:
        filter_table = _treatas_filter(sm_values, "dim_Visits", "SM")
        if filter_table:
            tables.append(filter_table)

    badge_scope = _clean_values(filters.badges)
    if not badge_scope and use_channel_badge_fallback:
        badge_scope = _clean_values(channel_badges)
    if badge_scope:
        filter_table = _treatas_filter(badge_scope, "dim_Visits", badge_column)
        if filter_table:
            tables.append(filter_table)
    if filters.store_names:
        filter_table = _treatas_filter(filters.store_names, "dim_Visits", "Store Name")
        if filter_table:
            tables.append(filter_table)

    return tables


def _coverage_filter_tables(
    *,
    filters: DashboardFilters,
    channel_name: str,
    channel_badges: Iterable[str],
    include_week: bool = True,
) -> list[str]:
    tables: list[str] = []
    team_filter = _treatas_filter([_coverage_team_value(channel_name)], "dim_Stores", "TEAM")
    if team_filter:
        tables.append(team_filter)
    if include_week:
        coverage_weeks = _coverage_week_values(filters.week)
        if coverage_weeks:
            filter_table = _treatas_filter(coverage_weeks, "dim_Calendar", "Year Week")
            if filter_table:
                tables.append(filter_table)
    coverage_periods = _coverage_period_codes_for_comparison(filters) if not include_week else _coverage_period_codes(filters.period)
    if coverage_periods:
        filter_table = _treatas_filter(coverage_periods, "dim_Calendar", "ISO Year Period")
        if filter_table:
            tables.append(filter_table)

    rtm_values = _filter_values(filters.rtm)
    if rtm_values:
        filter_table = _treatas_filter(rtm_values, "dim_Stores", "RTM")
        if filter_table:
            tables.append(filter_table)
    if filters.rbm:
        filter_table = _treatas_filter(filters.rbm, "dim_Stores", "RBM")
        if filter_table:
            tables.append(filter_table)
    rsm_values = _filter_values(filters.rsm)
    if rsm_values:
        filter_table = _treatas_filter(rsm_values, "dim_Stores", "RSM")
        if filter_table:
            tables.append(filter_table)
    sm_values = _filter_values(filters.sm)
    if sm_values:
        filter_table = _treatas_filter(sm_values, "dim_Stores", "SM")
        if filter_table:
            tables.append(filter_table)

    badge_scope = _resolve_badge_scope(selected_badges=filters.badges, channel_badges=channel_badges)
    if badge_scope:
        filter_table = _treatas_filter(badge_scope, "dim_Stores", "BADGE")
        if filter_table:
            tables.append(filter_table)
    if filters.store_names:
        filter_table = _treatas_filter(filters.store_names, "dim_Stores", "STORE")
        if filter_table:
            tables.append(filter_table)
    return tables


def _format_filter_clause(filter_tables: list[str]) -> str:
    if not filter_tables:
        return ""
    return ",\n            " + ",\n            ".join(filter_tables)


def _with_fascia(frame: pd.DataFrame, fascia_name: str) -> pd.DataFrame:
    if frame.empty:
        return frame
    out = frame.copy()
    out["fascia"] = fascia_name
    return out


def _concat_tidy_frames(frames: Iterable[pd.DataFrame]) -> pd.DataFrame:
    frames = list(frames)
    columns = list(dict.fromkeys([
        *TIDY_ROW_COLUMNS,
        *(column for frame in frames for column in frame.columns),
    ]))
    prepared = [
        frame.dropna(axis=1, how="all")
        for frame in frames
        if not frame.empty
    ]
    if not prepared:
        return pd.DataFrame(columns=columns)
    combined = pd.concat(prepared, ignore_index=True, sort=False)
    for column_name in columns:
        if column_name not in combined.columns:
            combined[column_name] = pd.NA
    return combined


def get_cached_access_token(config: PowerBIConfig) -> str:
    try:
        token_result = get_token(
            scopes=[PBI_SCOPE],
            client_id=config.client_id,
            tenant_id=config.tenant_id,
            allow_interactive=False,
        )
    except RuntimeError as error:
        raise RuntimeError(
            f"Silent Power BI authentication failed: {error} "
            "Run 'py auth.py' when interactive sign-in is required, then retry the dashboard."
        ) from error
    return token_result["access_token"]


def _api_error_detail(payload: Any) -> str:
    messages: list[str] = []

    def collect(value: Any) -> None:
        if isinstance(value, dict):
            if value.get("code") == "DetailsMessage":
                detail = value.get("detail", {})
                if isinstance(detail, dict) and detail.get("value"):
                    messages.append(str(detail["value"]))
            if isinstance(value.get("message"), str):
                messages.append(value["message"])
            for key, child in value.items():
                if key != "message" and isinstance(child, (dict, list)):
                    collect(child)
        elif isinstance(value, list):
            for child in value:
                collect(child)

    collect(payload)
    if messages:
        return "; ".join(dict.fromkeys(re.sub(r"</?oii>", "", text) for text in messages))
    if isinstance(payload, dict):
        return str(payload.get("code") or payload)
    return str(payload)


def _query_columns_present(raw: pd.DataFrame, required: set[str], *, metric: str) -> bool:
    if raw.empty:
        return False
    missing = required - set(raw.columns)
    if missing:
        raise RuntimeError(f"{metric} query returned an invalid schema; missing: {', '.join(sorted(missing))}.")
    return True


def _require_weekly_grain(frame: pd.DataFrame, keys: list[str], *, metric: str) -> None:
    if frame.duplicated([*keys, "period"]).any():
        raise RuntimeError(f"{metric} has ambiguous weekly grain; duplicate snapshot rows require model validation.")


EXECUTE_QUERIES_RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
EXECUTE_QUERIES_RETRY_DELAYS = (2.0, 5.0)


def _retry_delay(response: requests.Response, default: float) -> float:
    """Seconds to wait before retrying: the service's Retry-After when it gives one (capped at 30s)."""
    value = str(response.headers.get("Retry-After", "")).strip()
    return min(float(value), 30.0) if value.isdigit() else default


def execute_dax_query(
    access_token: str,
    workspace_id: str,
    dataset_id: str,
    dax_query: str,
    verify_ssl: bool,
) -> pd.DataFrame:
    if not isinstance(access_token, str):
        raise TypeError(
            "access_token must be a string; pass auth.get_token(...)[\"access_token\"], "
            "not the token-result dictionary."
        )
    if not access_token.strip():
        raise ValueError("access_token must be a non-empty string.")
    if not dataset_id:
        raise RuntimeError("Dataset ID is empty for a required query attempt.")

    url = f"{PBI_API_BASE}/groups/{workspace_id}/datasets/{dataset_id}/executeQueries"
    payload = {
        "queries": [{"query": dax_query}],
        "serializerSettings": {"includeNulls": True},
    }
    # A transient service error (seen 7 October 2026: one HTTP 500 left a deck's SKU pages blank) is retried twice.
    for attempt in range(len(EXECUTE_QUERIES_RETRY_DELAYS) + 1):
        try:
            response = requests.post(
                url,
                headers=_headers(access_token),
                json=payload,
                timeout=120,
                verify=verify_ssl,
            )
        except requests.RequestException as error:
            raise RuntimeError(
                f"Power BI executeQueries request failed for dataset {dataset_id}: {error}"
            ) from error
        if response.status_code not in EXECUTE_QUERIES_RETRY_STATUSES or attempt == len(EXECUTE_QUERIES_RETRY_DELAYS):
            break
        time.sleep(_retry_delay(response, EXECUTE_QUERIES_RETRY_DELAYS[attempt]))
    invalid_json = False
    try:
        body = response.json()
    except requests.exceptions.JSONDecodeError:
        body = {}
        invalid_json = True
    if not response.ok:
        error_payload = body.get("error") if isinstance(body, dict) else None
        if isinstance(error_payload, dict):
            error_detail = _api_error_detail(error_payload)
        elif error_payload:
            error_detail = str(error_payload)
        else:
            error_detail = response.text.strip() or response.reason
        try:
            response.raise_for_status()
        except requests.HTTPError as error:
            raise RuntimeError(
                f"Power BI executeQueries failed for dataset {dataset_id} "
                f"(HTTP {response.status_code}): {error_detail}"
            ) from error
        raise RuntimeError(
            f"Power BI executeQueries failed for dataset {dataset_id} "
            f"(HTTP {response.status_code}): {error_detail}"
        )

    if invalid_json or not isinstance(body, dict) or "results" not in body and not body.get("error"):
        raise RuntimeError(f"Power BI executeQueries returned an invalid response for dataset {dataset_id}.")
    if body.get("error"):
        raise RuntimeError(_api_error_detail(body["error"]))

    results = body.get("results")
    if not isinstance(results, list) or len(results) != 1 or not isinstance(results[0], dict):
        raise RuntimeError(f"Power BI executeQueries returned invalid results for dataset {dataset_id}.")

    result = results[0]
    result_error = result.get("error")
    if result_error:
        raise RuntimeError(_api_error_detail(result_error))

    tables = result.get("tables")
    if not isinstance(tables, list) or len(tables) != 1 or not isinstance(tables[0], dict):
        raise RuntimeError(f"Power BI executeQueries returned invalid tables for dataset {dataset_id}.")
    if tables[0].get("error"):
        raise RuntimeError(_api_error_detail(tables[0]["error"]))
    rows = tables[0].get("rows") or []
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise RuntimeError(f"Power BI executeQueries returned invalid rows for dataset {dataset_id}.")
    if not rows:
        return pd.DataFrame()
    return _normalize_columns(pd.DataFrame(rows))


def clear_query_metadata_cache() -> None:
    """Invalidate the identity-scoped, 60-second calendar/options cache for a forced refresh."""
    with _METADATA_CACHE_LOCK:
        _METADATA_CACHE.clear()
    sql_source.clear_cache()
    with _BRANDD_INPUTS_LOCK:
        _BRANDD_INPUTS.clear()
    with _LEGACY_CARRY_LOCK:
        _LEGACY_CARRY.clear()


def _execute_metadata_query(**kwargs: Any) -> pd.DataFrame:
    key = (
        kwargs["workspace_id"], kwargs["dataset_id"], kwargs["dax_query"],
        kwargs["verify_ssl"], hashlib.sha256(kwargs["access_token"].encode()).hexdigest(),
        execute_dax_query,
    )
    with _METADATA_CACHE_LOCK:
        cached = _METADATA_CACHE.get(key)
        if cached is not None and time.monotonic() - cached[0] < 60:
            return cached[1].copy()
    frame = execute_dax_query(**kwargs)
    with _METADATA_CACHE_LOCK:
        if len(_METADATA_CACHE) >= 128:
            _METADATA_CACHE.clear()
        _METADATA_CACHE[key] = (time.monotonic(), frame.copy())
    return frame


def _distinct_values(
    *,
    access_token: str,
    config: PowerBIConfig,
    dataset_id: str,
    table_name: str,
    column_name: str,
    filter_tables: list[str] | None = None,
) -> list[str]:
    filter_clause = ""
    if filter_tables:
        filter_clause = ",\n        " + ",\n        ".join(filter_tables)

    query = f"""
EVALUATE
CALCULATETABLE(
    VALUES('{table_name}'[{column_name}])
    {filter_clause}
)
"""
    raw = _execute_metadata_query(
        access_token=access_token,
        workspace_id=config.workspace_id,
        dataset_id=dataset_id,
        dax_query=query,
        verify_ssl=config.verify_ssl,
    )
    if raw.empty:
        return []
    first_column = raw.columns[0]
    return _clean_values(raw[first_column].tolist())


def _extend_report_calendar(pairs: list[tuple[str, str]], through_week: str) -> list[tuple[str, str]]:
    """The report calendar continued past the legacy distribution model's last week, up to ``through_week``.

    The legacy models stopped refreshing at the Field System cutover, so their dim_Calendar ends at W40 2026 and later
    weeks could not be selected, linked to or mapped to a period. Later weeks of the same year are added with the
    calendar's own period length (every complete 2026 period has 4 weeks, so P10 = W38-W41 and P11 = W42-W45, as in
    the P11 journey plan). Nothing is added if complete periods differ in length; a new year needs a real calendar."""
    by_week: dict[int, int] = {}
    year = None
    for week_label, period_code in pairs:
        week_match = WEEK_LABEL_RE.fullmatch(_normalize_week_label(week_label))
        period_match = PERIOD_CODE_RE.fullmatch(str(period_code).strip())
        if not week_match or not period_match:
            continue
        week_year = int(week_match.group(2))
        if year is None or week_year > year:
            year, by_week = week_year, {}
        if week_year == year:
            by_week[int(week_match.group(1))] = int(period_match.group(1))
    target = WEEK_LABEL_RE.fullmatch(_normalize_week_label(through_week))
    if year is None or not by_week or not target or int(target.group(2)) < year:
        return pairs
    weeks_in_year = date(year, 12, 28).isocalendar()[1]
    end = int(target.group(1)) if int(target.group(2)) == year else weeks_in_year
    last_week = max(by_week)
    if end <= last_week:
        return pairs
    counts: dict[int, int] = {}
    for period in by_week.values():
        counts[period] = counts.get(period, 0) + 1
    last_period = by_week[last_week]
    complete = {count for period, count in counts.items() if period not in (min(counts), last_period)}
    if len(complete) != 1:
        return pairs
    length = complete.pop()
    period, filled = last_period, counts[last_period]
    added: list[tuple[str, str]] = []
    for week in range(last_week + 1, end + 1):
        if filled >= length:
            period, filled = period + 1, 0
        filled += 1
        added.append((f"W{week} {year}", f"P{period}"))
    return [*pairs, *added]


def _distribution_calendar_pairs(
    *,
    access_token: str,
    config: PowerBIConfig,
    dataset_id: str,
) -> list[tuple[str, str]]:
    query = """
EVALUATE
SUMMARIZECOLUMNS(
    'dim_Calendar'[Week & Year],
    'dim_Calendar'[Period Name]
)
"""
    raw = _execute_metadata_query(
        access_token=access_token,
        workspace_id=config.workspace_id,
        dataset_id=dataset_id,
        dax_query=query,
        verify_ssl=config.verify_ssl,
    )
    if not _query_columns_present(raw, {"Week & Year", "Period Name"}, metric="Reporting calendar"):
        return []
    pairs: list[tuple[str, str]] = []
    for _, row in raw.iterrows():
        week_text = _normalize_week_label(str(row["Week & Year"]))
        period_text = str(row["Period Name"]).strip()
        if not week_text or not period_text:
            continue
        if period_text.upper() in INVALID_GENERIC_OPTION_VALUES:
            continue
        pairs.append((week_text, period_text))
    return _extend_report_calendar(pairs, _current_week_label())


def load_filter_options(
    config: PowerBIConfig,
    *,
    channels: Iterable[str] | None = None,
) -> dict[str, list[str]]:
    access_token = get_cached_access_token(config)
    selected_channel = _require_single_channel(channels)
    selected_channels = [selected_channel]

    options = {
        "channels": list(selected_channels),
        "rtm": set(),
        "rbm": set(),
        "region": set(),
        "rsm": set(),
        "sm": set(),
        "tier": set(),
        "section": set(),
        "products": set(),
        "badge": set(),
        "store_name": set(),
        "week": set(),
        "period": set(),
    }

    for channel_name in selected_channels:
        dataset_id = _distribution_dataset_id(config, channel_name)
        if not dataset_id:
            continue

        channel_scope = []
        if channel_name == CHANNEL_CONVENIENCE:
            channel_scope_filter = _treatas_filter([_channel_group_value(channel_name)], "dim_Visits", "Group")
            if channel_scope_filter:
                channel_scope.append(channel_scope_filter)

        options["rtm"].update(
            _distinct_values(
                access_token=access_token,
                config=config,
                dataset_id=dataset_id,
                table_name="dim_Visits",
                column_name="RTM",
                filter_tables=channel_scope,
            )
        )
        options["rbm"].update(
            _distinct_values(
                access_token=access_token,
                config=config,
                dataset_id=dataset_id,
                table_name="dim_Visits",
                column_name="RBM",
                filter_tables=channel_scope,
            )
        )
        options["rsm"].update(
            _distinct_values(
                access_token=access_token,
                config=config,
                dataset_id=dataset_id,
                table_name="dim_Visits",
                column_name="RSM",
                filter_tables=channel_scope,
            )
        )
        options["sm"].update(
            _distinct_values(
                access_token=access_token,
                config=config,
                dataset_id=dataset_id,
                table_name="dim_Visits",
                column_name="SM",
                filter_tables=channel_scope,
            )
        )
        options["tier"].update(
            _distinct_values(
                access_token=access_token,
                config=config,
                dataset_id=dataset_id,
                table_name="dim_Products",
                column_name="Tier",
                filter_tables=channel_scope,
            )
        )
        options["section"].update(
            _distinct_values(
                access_token=access_token,
                config=config,
                dataset_id=dataset_id,
                table_name="dim_Products",
                column_name="Section",
                filter_tables=channel_scope,
            )
        )
        options["products"].update(
            _distinct_values(
                access_token=access_token,
                config=config,
                dataset_id=dataset_id,
                table_name="dim_Products",
                column_name="Products",
                filter_tables=channel_scope,
            )
        )
        options["badge"].update(
            _distinct_values(
                access_token=access_token,
                config=config,
                dataset_id=dataset_id,
                table_name="dim_Visits",
                column_name="Badge",
                filter_tables=channel_scope,
            )
        )
        options["store_name"].update(
            _distinct_values(
                access_token=access_token,
                config=config,
                dataset_id=dataset_id,
                table_name="dim_Visits",
                column_name="Store Name",
                filter_tables=channel_scope,
            )
        )
        options["region"].update(
            _distinct_values(
                access_token=access_token,
                config=config,
                dataset_id=dataset_id,
                table_name="dim_Visits",
                column_name="REGION",
                filter_tables=channel_scope,
            )
        )

        calendar_pairs = _distribution_calendar_pairs(access_token=access_token, config=config, dataset_id=dataset_id)
        for week_label, period_code in calendar_pairs:
            options["week"].add(week_label)
            options["period"].add(_period_label_from_parts(period_code, week_label))

    allowed_tiers: set[str] = set()
    for channel_name in selected_channels:
        allowed_tiers.update(CHANNEL_ALLOWED_TIERS.get(channel_name, set()))
    if not allowed_tiers:
        allowed_tiers = set(TIER_TARGETS.keys())

    cleaned_tier_options = [
        value
        for value in options["tier"]
        if VALID_TIER_RE.fullmatch(value.strip()) and value in allowed_tiers
    ]
    cleaned_product_options = [value for value in options["products"] if value.strip().upper() not in INVALID_DISTRIBUTION_PRODUCTS]

    return {
        "channels": list(selected_channels),
        "rtm": sorted(options["rtm"]),
        "rbm": sorted(options["rbm"]),
        "region": sorted(options["region"]),
        "rsm": sorted(options["rsm"]),
        "sm": sorted(options["sm"]),
        "tier": sorted(cleaned_tier_options, key=lambda value: int(re.sub(r"\D+", "", value) or "0")),
        "section": sorted(options["section"]),
        "products": sorted(cleaned_product_options),
        "badge": sorted(options["badge"]),
        "store_name": sorted(options["store_name"]),
        "week": sorted(options["week"], key=_week_sort_key),
        "period": sorted(options["period"], key=_period_sort_key),
    }


def _visit_as_of_measure_definition(
    *,
    measure_name: str,
    expression: str,
    require_audit_visit: bool,
    store_scope: str = "context",
    window_days: int | None = None,
) -> str:
    """Each store's latest visit on or before the last date in context. ``store_scope="context"`` takes the stores
    visited in the filtered dates (the legacy weekly basis); "history" takes every store in the other filters, so a
    fixed store universe keeps each store's latest audit from any earlier week. ``window_days`` limits that latest
    visit to the last N days to the as-of date (stores with none drop out)."""
    if store_scope not in ("context", "history"):
        raise ValueError(f"Unsupported store scope {store_scope!r}.")
    stores = (
        "SUMMARIZE ( 'dim_Visits', 'dim_Visits'[Store ID] )" if store_scope == "context"
        else "CALCULATETABLE ( SUMMARIZE ( 'dim_Visits', 'dim_Visits'[Store ID] ), REMOVEFILTERS ( 'dim_Calendar' ) )"
    )
    audit_latest_filter = (
        "\n                        'dim_Visits'[Visit Type] = \"Audit\","
        if require_audit_visit
        else ""
    )
    window_filter = (
        f"\n                        'dim_Visits'[Store Visit Date] > _asOfDate - {int(window_days)},"
        if window_days
        else ""
    )
    audit_result_filter = (
        "\n                KEEPFILTERS ( 'dim_Visits'[Visit Type] = \"Audit\" ),"
        if require_audit_visit
        else ""
    )
    return f"""
    MEASURE '_Measures'[{measure_name}] =
        VAR _asOfDate = MAX ( 'dim_Calendar'[Date] )
        VAR _storeLatestAudits =
            ADDCOLUMNS (
                {stores},
                "@LatestDate",
                    CALCULATE (
                        MAX ( 'dim_Visits'[Store Visit Date] ),{audit_latest_filter}{window_filter}
                        'dim_Visits'[Store Visit Date] <= _asOfDate,
                        REMOVEFILTERS ( 'dim_Calendar' )
                    )
            )
        VAR _validAudits =
            FILTER ( _storeLatestAudits, NOT ISBLANK ( [@LatestDate] ) )
        VAR _targetVisits =
            TREATAS (
                _validAudits,
                'dim_Visits'[Store ID],
                'dim_Visits'[Store Visit Date]
            )
        RETURN
            CALCULATE (
                {expression},
                REMOVEFILTERS ( 'dim_Calendar' ),{audit_result_filter}
                KEEPFILTERS ( _targetVisits )
            )
"""


def _distribution_window_days(store_scope: str) -> int | None:
    """The 4-week window applies on the journey-plan store base ("history" scope), not the legacy weekly basis."""
    return DISTRIBUTION_WINDOW_DAYS if store_scope == "history" else None


def _distribution_window_weeks(universe: journey_plan.StoreUniverse | None) -> int | None:
    return DISTRIBUTION_WINDOW_WEEKS if universe is not None else None


def _distribution_as_of_define_block(store_scope: str = "context") -> str:
    availability = _visit_as_of_measure_definition(
        measure_name=DISTRIBUTION_AS_OF_MEASURE,
        expression="[% Availability]",
        require_audit_visit=True,
        store_scope=store_scope,
        window_days=_distribution_window_days(store_scope),
    )
    all_products = _visit_as_of_measure_definition(
        measure_name=DISTRIBUTION_ALL_PRODUCTS_AS_OF_MEASURE,
        expression="[% Availability All Products]",
        require_audit_visit=True,
        store_scope=store_scope,
        window_days=_distribution_window_days(store_scope),
    )
    return f"DEFINE\n{availability}\n{all_products}"


def _distribution_counts_define_block(store_scope: str = "context") -> str:
    definitions = [
        _visit_as_of_measure_definition(
            measure_name=name, expression=expression, require_audit_visit=True, store_scope=store_scope,
            window_days=_distribution_window_days(store_scope),
        )
        for name, expression in (
            (DISTRIBUTION_AVAILABLE_AS_OF_MEASURE, "SUM('fact_Availability'[Availability])"),
            (DISTRIBUTION_POSSIBLE_AS_OF_MEASURE, "SUM('fact_Availability'[Max_Availability])"),
        )
    ]
    return "DEFINE\n" + "\n".join(definitions)


def _store_universe(config: PowerBIConfig, channel_name: str) -> journey_plan.StoreUniverse | None:
    """The fixed store universe (journey plan) for the channel; None keeps the legacy weekly store basis."""
    if channel_name not in STORE_UNIVERSE_CHANNELS or not config.store_universe_enabled:
        return None
    try:
        return journey_plan.load_universe(channel_name, config.journey_plan_path or None)
    except journey_plan.JourneyPlanError:
        return None


def _store_universe_diagnostics(config: PowerBIConfig, channel_name: str) -> list[dict[str, Any]]:
    if channel_name not in STORE_UNIVERSE_CHANNELS or not config.store_universe_enabled:
        return []
    try:
        universe = journey_plan.load_universe(channel_name, config.journey_plan_path or None)
    except journey_plan.JourneyPlanError as error:
        return [_hybrid_diagnostic(
            "store-universe-unavailable", "warning", "Distribution %",
            f"{error} Distribution falls back to the stores audited each week, so the store base changes week on week.",
        )]
    return [_hybrid_diagnostic(
        "store-universe", "ok", "Distribution %",
        f"Every week uses the same stores, {universe.summary()}: each store and product keeps its latest Field "
        "System result, else its latest PFS result.",
    )]


def _legacy_store_scope(config: PowerBIConfig, channel_name: str) -> tuple[list[str], str]:
    """Legacy-model filter tables and store scope for the universe: its PFS refs, each store's latest audit."""
    universe = _store_universe(config, channel_name)
    if universe is None:
        return [], "context"
    return [_treatas_filter(universe.pfs_refs, "dim_Visits", "Store Ref No")], "history"


def _report_anchor_week(
    *, access_token: str, config: PowerBIConfig, filters: DashboardFilters, channel_name: str,
) -> str:
    """The report's snapshot week: the latest selected week, else the selected period's last week,
    else the last complete ISO week."""
    week = _max_week_label(_normalized_week_values(filters.week))
    if week:
        return week
    if filters.period:
        periods = _period_weeks(_report_week_periods(access_token=access_token, config=config, channel_name=channel_name))
        ends = [periods[label][-1] for label in _filter_values(filters.period) if periods.get(label)]
        if ends:
            return _max_week_label(ends)
    return latest_complete_week_label()


def _store_tier_anchor(
    *, access_token: str, config: PowerBIConfig, filters: DashboardFilters, channel_name: str,
) -> date:
    return sql_source.iso_week_end(_report_anchor_week(
        access_token=access_token, config=config, filters=filters, channel_name=channel_name,
    ))


def _store_tier_blocks(
    *, access_token: str, config: PowerBIConfig, filters: DashboardFilters, channel_name: str,
) -> tuple[store_tiers.StoreTierBlocks | None, list[dict[str, Any]]]:
    """Cooler-size store tiers for the report anchor (one mapping per run); None leaves every store eligible."""
    if channel_name not in STORE_TIER_CHANNELS or not config.store_tier_rule_enabled:
        return None, []
    tdr_notes: list[dict[str, Any]] = []
    try:
        as_of = _store_tier_anchor(access_token=access_token, config=config, filters=filters, channel_name=channel_name)
        visits = sql_source.scope_visits(
            sql_source.load_cooler_sizes(), channel_name=channel_name,
            tdr_stores=_tdr_stores(config, tdr_notes, "Distribution %"), by_store=True,
        )
    except (RuntimeError, requests.RequestException) as error:
        return None, [_hybrid_diagnostic(
            "store-tier-blocks-unavailable", "warning", "Distribution %",
            f"Cooler-size store tiers unavailable ({error}); Tier 2 and 3 SKUs are measured in every store.",
        )]
    # Nothing after the report week (7 October 2026): a store first asked its cooler size later counts for Tier 1 only.
    if not visits.empty:
        visits = visits[visits["visit_date"] <= as_of]
    blocks = store_tiers.store_tiers_as_of(visits, as_of)
    if not blocks.tiers:
        return None, [*tdr_notes, _hybrid_diagnostic(
            "store-tier-blocks-unavailable", "warning", "Distribution %",
            f"No main cooler size answers by {as_of:%d %b %Y}; Tier 2 and 3 SKUs are measured in every store.",
        )]
    diagnostics = [*tdr_notes, _hybrid_diagnostic(
        "store-tier-blocks", "ok", "Distribution %",
        "Tier 2 SKUs count only in Tier 2 and 3 stores, Tier 3 SKUs only in Tier 3 stores (Drink Now); "
        + blocks.summary() + ".",
    )]
    if blocks.unmapped_sizes:
        diagnostics.append(_hybrid_diagnostic(
            "store-tier-size-unmapped", "warning", "Distribution %",
            "Main cooler sizes with no tier (stores left out of Tiers 2 and 3): " + ", ".join(blocks.unmapped_sizes),
        ))
    return blocks, diagnostics


def _resolve_tier_blocks(
    tier_blocks: Any, *, access_token: str, config: PowerBIConfig, filters: DashboardFilters, channel_name: str,
) -> tuple[store_tiers.StoreTierBlocks | None, list[dict[str, Any]]]:
    if tier_blocks is _AUTO_TIER_BLOCKS:
        return _store_tier_blocks(access_token=access_token, config=config, filters=filters, channel_name=channel_name)
    return tier_blocks, []


def _legacy_tier_block_partitions(blocks: store_tiers.StoreTierBlocks | None) -> list[list[str]]:
    """Extra legacy-model filter tables: the unrestricted products in every store, then each restricted
    Drink Now tier in its eligible stores ('dim_Visits'[Store Ref No] is the PFS ref)."""
    if blocks is None:
        return [[]]
    section = store_tiers.RULE_SECTION
    restricted = ", ".join(f'"Tier {number}"' for number in store_tiers.RESTRICTED_TIERS)
    partitions = [[
        "FILTER(ALL('dim_Products'[Section], 'dim_Products'[Tier]), "
        f"NOT ('dim_Products'[Section] = \"{section}\" && 'dim_Products'[Tier] IN {{{restricted}}}))"
    ]]
    for number in store_tiers.RESTRICTED_TIERS:
        stores = _treatas_filter(blocks.eligible_pfs_refs(number), "dim_Visits", "Store Ref No")
        if stores:
            partitions.append([
                _treatas_filter([section], "dim_Products", "Section"),
                _treatas_filter([f"Tier {number}"], "dim_Products", "Tier"),
                stores,
            ])
    return partitions


def _new_tier_block_partitions(blocks: store_tiers.StoreTierBlocks | None) -> list[list[str]]:
    if blocks is None:
        return [[]]
    return availability_source.tier_block_partitions(
        {number: blocks.eligible_lr_codes(number) for number in store_tiers.RESTRICTED_TIERS},
        section=store_tiers.RULE_SECTION,
    )


def _execute_partitioned_query(
    *, access_token: str, config: PowerBIConfig, dataset_id: str, queries: list[str],
) -> pd.DataFrame:
    """Run one query per store-tier partition (in parallel) and stack the results (the Client Availability model's
    labels in the scorecard's casing)."""
    def run(query: str) -> pd.DataFrame:
        frame = execute_dax_query(
            access_token=access_token, workspace_id=config.workspace_id, dataset_id=dataset_id,
            dax_query=query, verify_ssl=config.verify_ssl,
        )
        return _canonical_model_labels(frame) if dataset_id == config.availability_dataset_id else frame

    if len(queries) == 1:
        return run(queries[0])
    with ThreadPoolExecutor(max_workers=min(4, len(queries))) as pool:
        frames = list(pool.map(run, queries))
    filled = [frame for frame in frames if not frame.empty]
    return pd.concat(filled, ignore_index=True) if filled else frames[0]


def _canonical_model_labels(frame: pd.DataFrame) -> pd.DataFrame:
    """Brand / Section / Tier / RSM labels from the Client Availability model in the scorecard's casing (upper-cased in
    the model since 9 October 2026), so they combine with PFS results and match the deck's names."""
    columns = [column for column in availability_source.MODEL_LABEL_COLUMNS if column in frame.columns]
    if frame.empty or not columns:
        return frame
    return frame.assign(**{column: frame[column].map(availability_source.canonical_label) for column in columns})


def _combine_counts(raw: pd.DataFrame, keys: list[str]) -> pd.DataFrame:
    """Sum stocked and checked counts across partitions; DistributionPct = stocked / checked."""
    if raw.empty or not {"Available", "Possible"} <= set(raw.columns):
        return raw
    frame = raw.copy()
    frame["Available"] = pd.to_numeric(frame["Available"], errors="coerce")
    frame["Possible"] = pd.to_numeric(frame["Possible"], errors="coerce")
    grouped = frame.groupby(keys, dropna=False)[["Available", "Possible"]].sum(min_count=1).reset_index()
    grouped = grouped[grouped["Possible"] > 0]
    grouped["DistributionPct"] = grouped["Available"] / grouped["Possible"]
    return grouped


def _share_define_block() -> str:
    """Share over the captures taken in the dates in context (agreed 8 October 2026, as the dashboard's
    [% Share of Space] for a week or period): every capture passing the Capture Check filter from
    `_share_filter_tables`, summed Client / summed total facings, so a store captured twice counts twice and earlier
    captures never count. ``SHARE_VISITS_MEASURE`` lists the stores visited in context for the region bridge."""
    definitions = [
        f"    MEASURE '_Measures'[{name}] = {expression}"
        for name, expression in (
            (SHARE_MEASURE, "[Facings %]"),
            (SHARE_NUMERATOR_MEASURE, "[# Client Facings]"),
            (SHARE_DENOMINATOR_MEASURE, "[# Total Facings]"),
            (SHARE_AVERAGE_MEASURE, "[Facings % Avg]"),
            (SHARE_TARGET_MEASURE, "[Facings Target]"),
            (SHARE_VISITS_MEASURE, "COUNTROWS ( 'dim_Visits' )"),
        )
    ]
    return "DEFINE\n" + "\n".join(definitions)


def _cases_as_of_define_block() -> str:
    return f"""
DEFINE
    MEASURE '_Measures'[{CASES_AS_OF_MEASURE}] =
        VAR _asOfDate = MAX ( 'dim_Calendar'[Date] )
        VAR _storeLatestVisits =
            CALCULATETABLE (
                ADDCOLUMNS (
                    SUMMARIZE ( 'dim_Visits', 'dim_Visits'[Store ID] ),
                    "@LatestDate",
                        CALCULATE (
                            MAX ( 'dim_Visits'[Store Visit Date] ),
                            'dim_Visits'[Store Visit Date] <= _asOfDate,
                            REMOVEFILTERS ( 'dim_Calendar' )
                        )
                ),
                REMOVEFILTERS ( 'fact_Main'[Supplier] )
            )
        VAR _validVisits =
            FILTER ( _storeLatestVisits, NOT ISBLANK ( [@LatestDate] ) )
        VAR _targetVisits =
            TREATAS (
                _validVisits,
                'dim_Visits'[Store ID],
                'dim_Visits'[Store Visit Date]
            )
        RETURN
            CALCULATE (
                [# Cases Ordered],
                REMOVEFILTERS ( 'dim_Calendar' ),
                KEEPFILTERS ( _targetVisits )
            )
"""


def _channel_allows_tier(*, channel_name: str, tier_value: Any) -> bool:
    tier_text = str(tier_value).strip()
    if not tier_text:
        return True
    allowed = CHANNEL_ALLOWED_TIERS.get(channel_name)
    if not allowed:
        return True
    return tier_text in allowed


def _sanitize_distribution_product(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if text.upper() in INVALID_DISTRIBUTION_PRODUCTS:
        return None
    return text


def _normalize_sku_label(value: Any) -> str | None:
    if value is None or pd.isna(value):
        return None
    text = str(value).strip()
    if not text:
        return None

    for wrong, correct in SKU_TYPO_REPLACEMENTS.items():
        text = re.sub(rf"\b{re.escape(wrong)}\b", correct, text, flags=re.IGNORECASE)
    text = text.replace("ï¿½", " ")
    text = re.sub(r"\s+", " ", text).strip()
    text = text.title()
    for wrong, correct in SKU_ACRONYM_REPLACEMENTS.items():
        text = re.sub(rf"\b{re.escape(wrong)}\b", correct, text)
    text = re.sub(r"\b(\d+)\s*Ml\b", r"\1ML", text)
    text = re.sub(r"\b(\d+)\s*Pk\b", r"\1PK", text)
    text = text.replace("Non Flashed", "NON FLASHED")
    text = text.replace("Pmp/Non Flashed", "PMP/NON FLASHED")
    text = text.replace("Pmp / Non Flashed", "PMP / NON FLASHED")
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _normalize_region_label(value: Any) -> str | None:
    if value is None or pd.isna(value):
        return None
    text = str(value).strip()
    if not text:
        return None
    mapped = REGION_TITLE_CASE_MAP.get(text.upper())
    if mapped:
        return mapped
    return text.title()


def _distribution_brand_rows(
    *,
    access_token: str,
    config: PowerBIConfig,
    dataset_id: str,
    channel_name: str,
    filters: DashboardFilters,
    tier_blocks: Any = _AUTO_TIER_BLOCKS,
) -> pd.DataFrame:
    blocks, block_diagnostics = _resolve_tier_blocks(
        tier_blocks, access_token=access_token, config=config, filters=filters, channel_name=channel_name,
    )
    universe_tables, store_scope = _legacy_store_scope(config, channel_name)
    filter_tables = _distribution_filter_tables(
        filters=filters,
        channel_name=channel_name,
        week_values=_distribution_week_values_for_query(filters, max_weeks=_history_week_count(config)),
    ) + universe_tables
    if blocks is None:
        filter_clause = _format_filter_clause(filter_tables)
        query = f"""
{_distribution_as_of_define_block(store_scope)}
EVALUATE
FILTER(
    SUMMARIZECOLUMNS(
        'dim_Calendar'[Week & Year],
        'dim_Calendar'[Period Name],
        'dim_Products'[Brand]
        {filter_clause},
        "DistributionPct", [{DISTRIBUTION_AS_OF_MEASURE}]
    ),
    NOT ISBLANK('dim_Products'[Brand])
)
ORDER BY
    'dim_Calendar'[Week & Year],
    'dim_Products'[Brand]
"""
        raw = execute_dax_query(
            access_token=access_token,
            workspace_id=config.workspace_id,
            dataset_id=dataset_id,
            dax_query=query,
            verify_ssl=config.verify_ssl,
        )
    else:
        queries = [
            f"""
{_distribution_counts_define_block(store_scope)}
EVALUATE
FILTER(
    SUMMARIZECOLUMNS(
        'dim_Calendar'[Week & Year],
        'dim_Calendar'[Period Name],
        'dim_Products'[Brand]
        {_format_filter_clause(filter_tables + extra)},
        "Available", [{DISTRIBUTION_AVAILABLE_AS_OF_MEASURE}],
        "Possible", [{DISTRIBUTION_POSSIBLE_AS_OF_MEASURE}]
    ),
    NOT ISBLANK('dim_Products'[Brand])
)
"""
            for extra in _legacy_tier_block_partitions(blocks)
        ]
        raw = _combine_counts(
            _execute_partitioned_query(access_token=access_token, config=config, dataset_id=dataset_id, queries=queries),
            ["Week & Year", "Period Name", "Brand"],
        )
    required = {"Week & Year", "Period Name", "Brand", "DistributionPct"}
    if not _query_columns_present(raw, required, metric="Distribution brand"):
        return pd.DataFrame(columns=["product", "fascia", "period", "period_label", "metric", "value", "source", "chart_group", "tier", "sku", "region", "wow_delta", "wow_delta_label"])

    tidy = pd.DataFrame(index=raw.index.copy())
    tidy["product"] = raw["Brand"].map(_sanitize_distribution_product)
    tidy["fascia"] = channel_name
    tidy["period"] = raw["Week & Year"].astype(str).map(_normalize_week_label)
    tidy["period_label"] = [
        _period_label_from_parts(period_code=period_code, week_label=week_label)
        for period_code, week_label in zip(raw["Period Name"].astype(str), tidy["period"].astype(str))
    ]
    tidy["metric"] = "Distribution %"
    tidy["value"] = pd.to_numeric(raw["DistributionPct"], errors="coerce")
    tidy["source"] = f"report-backed-distribution-brand-latest-as-of:{channel_name}:{dataset_id}"
    tidy["chart_group"] = "distribution_brand"
    tidy["tier"] = pd.NA
    tidy["sku"] = pd.NA
    tidy["region"] = pd.NA
    tidy["wow_delta"] = pd.NA
    tidy["wow_delta_label"] = pd.NA
    tidy = tidy.replace([float("inf"), float("-inf")], pd.NA)
    tidy = tidy.dropna(subset=["product", "value"])
    tidy = _scope_as_of_history(tidy, filters=filters, max_weeks=_history_week_count(config))
    tidy = _retain_selected_periods(tidy, filters)
    _require_weekly_grain(tidy, ["product", "fascia"], metric="Distribution brand")
    if filters.period and not filters.week and not tidy.empty:
        latest_week = _max_week_label(tidy["period"].dropna().astype(str).tolist())
        grouped = (
            tidy.groupby(["product", "fascia"], dropna=False)["value"]
            .mean()
            .reset_index()
        )
        grouped["period"] = latest_week
        grouped["period_label"] = _filter_label(filters.period)
        grouped["metric"] = "Distribution %"
        grouped["source"] = (
            f"report-backed-distribution-brand-latest-as-of:"
            f"period-aggregate:{channel_name}:{dataset_id}"
        )
        grouped["chart_group"] = "distribution_brand"
        grouped["tier"] = pd.NA
        grouped["sku"] = pd.NA
        grouped["region"] = pd.NA
        grouped["wow_delta"] = pd.NA
        grouped["wow_delta_label"] = pd.NA
        tidy = grouped
    return _with_tier_block_provenance(tidy, blocks, block_diagnostics, keep_summary=False)


def _with_tier_block_provenance(
    frame: pd.DataFrame, blocks: Any, diagnostics: list[dict[str, Any]], *, keep_summary: bool,
) -> pd.DataFrame:
    out = frame.reset_index(drop=True)
    if blocks is not None and not out.empty and "source" in out.columns:
        out["source"] = out["source"].astype(str) + ":store-tier-blocks"
    kept = [item for item in diagnostics if keep_summary or item.get("status") != "ok"]
    if kept:
        out.attrs["source_diagnostics"] = [*out.attrs.get("source_diagnostics", []), *kept]
    return out


def _distribution_sku_rows(
    *,
    access_token: str,
    config: PowerBIConfig,
    dataset_id: str,
    channel_name: str,
    filters: DashboardFilters,
    tier_blocks: Any = _AUTO_TIER_BLOCKS,
) -> pd.DataFrame:
    blocks, block_diagnostics = _resolve_tier_blocks(
        tier_blocks, access_token=access_token, config=config, filters=filters, channel_name=channel_name,
    )
    universe_tables, store_scope = _legacy_store_scope(config, channel_name)
    filter_tables = _distribution_filter_tables(
        filters=filters,
        channel_name=channel_name,
        week_values=_distribution_week_values_for_query(filters, max_weeks=_history_week_count(config)),
    ) + universe_tables

    def sku_query(tables: list[str]) -> str:
        return f"""
{_distribution_as_of_define_block(store_scope)}
EVALUATE
FILTER(
    SUMMARIZECOLUMNS(
        'dim_Calendar'[Week & Year],
        'dim_Calendar'[Period Name],
        'dim_Products'[Brand],
        'dim_Products'[Products],
        'dim_Products'[Tier]
        {_format_filter_clause(tables)},
        "DistributionPct", [{DISTRIBUTION_AS_OF_MEASURE}]
    ),
    NOT ISBLANK('dim_Products'[Brand])
)
ORDER BY
    'dim_Calendar'[Week & Year],
    'dim_Products'[Brand],
    'dim_Products'[Products]
"""

    raw = _execute_partitioned_query(
        access_token=access_token, config=config, dataset_id=dataset_id,
        queries=[sku_query(filter_tables + extra) for extra in _legacy_tier_block_partitions(blocks)],
    )
    required = {"Week & Year", "Period Name", "Brand", "Products", "Tier", "DistributionPct"}
    if not _query_columns_present(raw, required, metric="Distribution SKU"):
        return pd.DataFrame(columns=["product", "fascia", "period", "period_label", "metric", "value", "source", "chart_group", "tier", "sku", "region", "wow_delta", "wow_delta_label"])

    tidy = pd.DataFrame(index=raw.index.copy())
    tidy["product"] = raw["Brand"].map(_sanitize_distribution_product)
    tidy["fascia"] = channel_name
    tidy["period"] = raw["Week & Year"].astype(str).map(_normalize_week_label)
    tidy["period_label"] = [
        _period_label_from_parts(period_code=period_code, week_label=week_label)
        for period_code, week_label in zip(raw["Period Name"].astype(str), tidy["period"].astype(str))
    ]
    tidy["metric"] = "Distribution %"
    tidy["value"] = pd.to_numeric(raw["DistributionPct"], errors="coerce")
    tidy["source"] = f"report-backed-distribution-sku-latest-as-of:{channel_name}:{dataset_id}"
    tidy["chart_group"] = "distribution_sku"
    tidy["tier"] = raw["Tier"].astype("string").str.strip()
    tidy["sku"] = raw["Products"].astype("string").str.strip()
    tidy["region"] = pd.NA
    tidy["wow_delta"] = pd.NA
    tidy["wow_delta_label"] = pd.NA
    tidy = tidy.replace([float("inf"), float("-inf")], pd.NA)
    tidy = tidy.dropna(subset=["product", "sku", "value"])
    tidy = tidy[tidy["sku"].astype(str).str.upper() != "NONE"]
    tidy = _scope_as_of_history(tidy, filters=filters, max_weeks=_history_week_count(config))
    tidy = _retain_selected_periods(tidy, filters)
    _require_weekly_grain(tidy, ["product", "fascia", "sku", "tier"], metric="Distribution SKU")
    if filters.period and not filters.week and not tidy.empty:
        latest_week = _max_week_label(tidy["period"].dropna().astype(str).tolist())
        grouped = (
            tidy.groupby(["product", "fascia", "tier", "sku"], dropna=False)["value"]
            .mean()
            .reset_index()
        )
        grouped["period"] = latest_week
        grouped["period_label"] = _filter_label(filters.period)
        grouped["metric"] = "Distribution %"
        grouped["source"] = (
            f"report-backed-distribution-sku-latest-as-of:"
            f"period-aggregate:{channel_name}:{dataset_id}"
        )
        grouped["chart_group"] = "distribution_sku"
        grouped["region"] = pd.NA
        grouped["wow_delta"] = pd.NA
        grouped["wow_delta_label"] = pd.NA
        tidy = grouped
    return _with_tier_block_provenance(tidy, blocks, block_diagnostics, keep_summary=False)


def _distribution_brand_rows_from_sku_rows(
    sku_rows: pd.DataFrame,
    *,
    channel_name: str,
    dataset_id: str,
) -> pd.DataFrame:
    if sku_rows.empty:
        return pd.DataFrame(
            columns=[
                "product",
                "fascia",
                "period",
                "period_label",
                "metric",
                "value",
                "source",
                "chart_group",
                "tier",
                "sku",
                "region",
                "wow_delta",
                "wow_delta_label",
            ]
        )

    grouped = (
        sku_rows.groupby(["product", "fascia", "period", "period_label"], dropna=False)["value"]
        .mean()
        .reset_index()
    )
    grouped["metric"] = "Distribution %"
    grouped["source"] = f"report-backed-distribution-brand-from-sku-avg:{channel_name}:{dataset_id}"
    grouped["chart_group"] = "distribution_brand"
    grouped["tier"] = pd.NA
    grouped["sku"] = pd.NA
    grouped["region"] = pd.NA
    grouped["wow_delta"] = pd.NA
    grouped["wow_delta_label"] = pd.NA
    grouped = grouped.replace([float("inf"), float("-inf")], pd.NA)
    grouped = grouped.dropna(subset=["product", "value"])
    return grouped.reset_index(drop=True)


def _merge_brand_rows(primary_rows: pd.DataFrame, fallback_rows: pd.DataFrame) -> pd.DataFrame:
    if primary_rows.empty:
        return fallback_rows.reset_index(drop=True)
    if fallback_rows.empty:
        return primary_rows.reset_index(drop=True)

    key_columns = ["product", "fascia", "period", "period_label", "metric"]
    primary_keys = set(primary_rows[key_columns].fillna("").astype(str).agg("|".join, axis=1).tolist())
    fallback_keys = fallback_rows[key_columns].fillna("").astype(str).agg("|".join, axis=1)
    supplemental = fallback_rows[~fallback_keys.isin(primary_keys)]
    merged = pd.concat([primary_rows, supplemental], ignore_index=True)
    return merged.reset_index(drop=True)


def _brand_page_skus(reference_profile: str | None) -> tuple[str, ...]:
    """SKUs on the deck profile's brand trend pages, in page order (empty for profiles without them)."""
    from report_profiles import REPORT_PROFILES

    profile = REPORT_PROFILES.get(str(reference_profile or ""))
    if profile is None:
        return ()
    return tuple(sku for page in profile.contract.pages if page.kind == "sku_trend" for sku in page.skus)


def _deck_basis_brand_rows(
    sku_rows: pd.DataFrame, pooled_brand_rows: pd.DataFrame, *, page_skus: Iterable[str], channel_name: str,
) -> pd.DataFrame:
    """Brand figure = simple average of the brand's SKU-page values each week (agreed 6 October 2026).

    This is the client deck's definition: it reproduces the W31 deck's Distribution Summary (Energy 96.5, Sport 81.4,
    Zero 80.4, BrandX 70.6). SKUs are matched the way the SKU pages match them; a brand with no SKU page keeps its
    pooled figure (total stocked / total checked).
    """
    wanted = {normalize_page_sku_key(sku) for sku in page_skus}
    if not wanted or sku_rows.empty or not {"sku", "chart_group", "value"} <= set(sku_rows.columns):
        return pooled_brand_rows
    candidates = sku_rows[sku_rows["chart_group"].eq("distribution_sku") & sku_rows["sku"].notna()]
    keys = candidates["sku"].astype(str).map(normalize_page_sku_key)
    chosen = candidates[keys.isin(wanted)].assign(_sku_key=keys[keys.isin(wanted)])
    if chosen.empty:
        return pooled_brand_rows
    group_keys = ["product", "fascia", "period", "period_label"]
    chosen = chosen.assign(_prev=pd.to_numeric(chosen["lfl_prev_value"], errors="coerce") if "lfl_prev_value" in chosen
                           else float("nan"))

    def complete_mean(values: pd.Series) -> float:
        # A brand's like-for-like previous week exists only when every SKU behind it has one.
        return float(values.mean()) if len(values) and values.notna().all() else float("nan")

    per_sku = (
        chosen.groupby([*group_keys, "_sku_key"], dropna=False)
        .agg(value=("value", "mean"), _prev=("_prev", complete_mean)).reset_index()
    )
    derived = _distribution_brand_rows_from_sku_rows(
        per_sku.drop(columns=["_sku_key", "_prev"]), channel_name=channel_name, dataset_id="",
    )
    brand_prev = per_sku.groupby(group_keys, dropna=False)["_prev"].agg(complete_mean).rename("lfl_prev_value").reset_index()
    derived = derived.merge(brand_prev, on=group_keys, how="left")
    derived["source"] = f"deck-basis-brand-sku-page-average:{channel_name}"
    kept = pooled_brand_rows
    if not kept.empty and "product" in kept.columns:
        kept = kept[~kept["product"].isin(set(derived["product"]))]
    out = pd.concat([derived, kept], ignore_index=True) if not kept.empty else derived.reset_index(drop=True)
    out.attrs = dict(pooled_brand_rows.attrs)
    return out


def _distribution_tier_rows(
    *,
    access_token: str,
    config: PowerBIConfig,
    dataset_id: str,
    channel_name: str,
    filters: DashboardFilters,
    tier_blocks: Any = _AUTO_TIER_BLOCKS,
) -> pd.DataFrame:
    blocks, block_diagnostics = _resolve_tier_blocks(
        tier_blocks, access_token=access_token, config=config, filters=filters, channel_name=channel_name,
    )
    universe_tables, store_scope = _legacy_store_scope(config, channel_name)
    filter_tables = _distribution_filter_tables(
        filters=filters,
        channel_name=channel_name,
        week_values=_distribution_week_values_for_query(filters, max_weeks=_history_week_count(config)),
        include_tier=True,
        section_override="Drink Now",
    ) + universe_tables

    def tier_query(tables: list[str]) -> str:
        return f"""
{_distribution_as_of_define_block(store_scope)}
EVALUATE
FILTER(
    SUMMARIZECOLUMNS(
        'dim_Calendar'[Week & Year],
        'dim_Calendar'[Period Name],
        'dim_Products'[Tier]
        {_format_filter_clause(tables)},
        "DistributionPct", [{DISTRIBUTION_AS_OF_MEASURE}]
    ),
    NOT ISBLANK('dim_Products'[Tier])
)
ORDER BY
    'dim_Calendar'[Week & Year],
    'dim_Products'[Tier]
"""

    raw = _execute_partitioned_query(
        access_token=access_token, config=config, dataset_id=dataset_id,
        queries=[tier_query(filter_tables + extra) for extra in _legacy_tier_block_partitions(blocks)],
    )
    required = {"Week & Year", "Period Name", "Tier", "DistributionPct"}
    if not _query_columns_present(raw, required, metric="Distribution tiers"):
        return pd.DataFrame(
            columns=[
                "product",
                "fascia",
                "period",
                "period_label",
                "metric",
                "value",
                "source",
                "chart_group",
                "tier",
                "sku",
                "region",
                "wow_delta",
                "wow_delta_label",
                "tier_target",
                "target_delta",
            ]
        )

    tier_values = raw["Tier"].astype("string").str.strip()
    valid_mask = tier_values.map(lambda value: bool(VALID_TIER_RE.fullmatch(str(value))))
    channel_mask = tier_values.map(lambda value: _channel_allows_tier(channel_name=channel_name, tier_value=value))

    tidy = pd.DataFrame(index=raw.index.copy())
    tidy["product"] = pd.Series(pd.NA, index=raw.index, dtype="string")
    tidy["fascia"] = channel_name
    tidy["period"] = raw["Week & Year"].astype(str).map(_normalize_week_label)
    tidy["period_label"] = [
        _period_label_from_parts(period_code=period_code, week_label=week_label)
        for period_code, week_label in zip(raw["Period Name"].astype(str), tidy["period"].astype(str))
    ]
    tidy["metric"] = "Distribution %"
    tidy["value"] = pd.to_numeric(raw["DistributionPct"], errors="coerce")
    tidy["source"] = f"report-backed-distribution-tier-latest-as-of:{channel_name}:{dataset_id}"
    tidy["chart_group"] = "distribution_tier_trend"
    tidy["tier"] = tier_values
    tidy["sku"] = pd.NA
    tidy["region"] = pd.NA
    tidy["tier_target"] = tidy["tier"].map(TIER_TARGETS)
    tidy["target_delta"] = tidy["value"] - tidy["tier_target"]
    tidy = tidy.replace([float("inf"), float("-inf")], pd.NA)
    tidy = tidy[valid_mask & channel_mask]
    tidy = tidy.dropna(subset=["value"])
    tidy = _retain_selected_periods(tidy, filters)
    tidy["_week_sort"] = tidy["period"].map(_week_sort_key)
    tidy = tidy.sort_values(["fascia", "tier", "_week_sort"], kind="stable")
    tidy = _attach_calendar_week_deltas(
        tidy, keys=["fascia", "tier"], value_column="value", delta_column="wow_delta"
    )
    tidy["wow_delta_label"] = tidy["wow_delta"].map(_format_delta_pp)
    tidy = tidy.drop(columns=["_week_sort"])
    tidy = _scope_as_of_history(tidy, filters=filters, max_weeks=_history_week_count(config))
    if filters.period and not filters.week and not tidy.empty:
        latest_week = _max_week_label(tidy["period"].dropna().astype(str).tolist())
        grouped = (
            tidy.groupby(["fascia", "tier"], dropna=False)["value"]
            .mean()
            .reset_index()
        )
        grouped["product"] = pd.NA
        grouped["period"] = latest_week
        grouped["period_label"] = _filter_label(filters.period)
        grouped["metric"] = "Distribution %"
        grouped["source"] = (
            f"report-backed-distribution-tier-latest-as-of:"
            f"period-aggregate:{channel_name}:{dataset_id}"
        )
        grouped["chart_group"] = "distribution_tier_trend"
        grouped["sku"] = pd.NA
        grouped["region"] = pd.NA
        grouped["tier_target"] = grouped["tier"].map(TIER_TARGETS)
        grouped["target_delta"] = grouped["value"] - grouped["tier_target"]
        grouped["wow_delta"] = pd.NA
        grouped["wow_delta_label"] = pd.NA
        tidy = grouped

    target_rows = tidy.copy()
    target_rows["metric"] = "Distribution Target %"
    target_rows["value"] = target_rows["tier_target"]
    target_rows["source"] = f"tier-target-config:{channel_name}:{dataset_id}"
    target_rows["chart_group"] = "distribution_tier_target"
    target_rows["wow_delta"] = pd.NA
    target_rows["wow_delta_label"] = pd.NA
    target_rows["target_delta"] = pd.NA
    target_rows = target_rows.dropna(subset=["value"])

    result = _concat_tidy_frames([tidy, target_rows]).reset_index(drop=True)
    if blocks is not None and not result.empty:
        trend = result["chart_group"] == "distribution_tier_trend"
        result.loc[trend, "source"] = result.loc[trend, "source"].astype(str) + ":store-tier-blocks"
    return _with_tier_block_provenance(result, None, block_diagnostics, keep_summary=True)


def _format_delta_pp(delta: float | None) -> str | None:
    if delta is None or pd.isna(delta):
        return None
    numeric = float(delta)
    if numeric > 0:
        return f"â–² {numeric * 100:+.1f}%"
    if numeric < 0:
        return f"â–¼ {numeric * 100:+.1f}%"
    return "â–¬ 0.0%"


def _distribution_region_snapshot_rows(
    *,
    access_token: str,
    config: PowerBIConfig,
    dataset_id: str,
    channel_name: str,
    filters: DashboardFilters,
    as_of_week: str | None = None,
) -> pd.DataFrame:
    region_column = "REGION"
    selected_weeks = sorted(_normalized_week_values(filters.week), key=_week_sort_key)
    if len(selected_weeks) == 1:
        selected_week = selected_weeks[0]
        week_values = [selected_week]
        prev_week = _previous_week_label(selected_week)
        if prev_week:
            week_values.append(prev_week)
    elif selected_weeks:
        week_values = selected_weeks
    elif as_of_week:
        normalized_as_of = _normalize_week_label(as_of_week)
        week_values = [normalized_as_of]
        prev_week = _previous_week_label(normalized_as_of)
        if prev_week:
            week_values.append(prev_week)
    else:
        week_values = None

    universe_tables, store_scope = _legacy_store_scope(config, channel_name)
    filter_tables = _distribution_filter_tables(
        filters=filters,
        channel_name=channel_name,
        include_region=True,
        include_tier=False,
        section_override="Drink Now",
        week_values=week_values,
    ) + universe_tables
    filter_clause = _format_filter_clause(filter_tables)
    query = f"""
{_distribution_as_of_define_block(store_scope)}
EVALUATE
FILTER(
    SUMMARIZECOLUMNS(
        'dim_Calendar'[Week & Year],
        'dim_Calendar'[Period Name],
        'dim_Visits'[{region_column}]
        {filter_clause},
        "DistributionTier1Pct",
            CALCULATE(
                [{DISTRIBUTION_AS_OF_MEASURE}],
                KEEPFILTERS('dim_Products'[Tier] = "Tier 1")
            )
    ),
    NOT ISBLANK('dim_Visits'[{region_column}])
)
ORDER BY
    'dim_Calendar'[Week & Year],
    'dim_Visits'[{region_column}]
"""
    raw = execute_dax_query(
        access_token=access_token,
        workspace_id=config.workspace_id,
        dataset_id=dataset_id,
        dax_query=query,
        verify_ssl=config.verify_ssl,
    )
    required = {"Week & Year", "Period Name", region_column, "DistributionTier1Pct"}
    if not _query_columns_present(raw, required, metric="Regional distribution"):
        return pd.DataFrame(columns=["product", "fascia", "period", "period_label", "metric", "value", "source", "chart_group", "tier", "sku", "region", "wow_delta", "wow_delta_label"])

    region_df = raw.copy()
    region_df["period"] = region_df["Week & Year"].astype(str).map(_normalize_week_label)
    region_df["period_label"] = [
        _period_label_from_parts(period_code=period_code, week_label=week_label)
        for period_code, week_label in zip(region_df["Period Name"].astype(str), region_df["period"].astype(str))
    ]
    region_df["region"] = region_df[region_column].astype("string").str.strip()
    region_df["DistributionTier1Pct"] = pd.to_numeric(region_df["DistributionTier1Pct"], errors="coerce")
    region_df = region_df.dropna(subset=["DistributionTier1Pct"])
    region_df = region_df.dropna(subset=["region"])
    region_df = region_df[region_df["region"].astype(str).str.upper() != "NONE"]
    if region_df.empty:
        return pd.DataFrame(columns=["product", "fascia", "period", "period_label", "metric", "value", "source", "chart_group", "tier", "sku", "region", "wow_delta", "wow_delta_label"])

    region_df["week_sort"] = region_df["period"].map(_week_sort_key)
    region_df = region_df.sort_values(["region", "week_sort"]).reset_index(drop=True)
    region_df = _attach_calendar_week_deltas(
        region_df, keys=["region"], value_column="DistributionTier1Pct",
        delta_column="DistributionTier1Delta",
    )

    latest_week = (
        _week_sort_key(selected_weeks[-1]) if selected_weeks else max(region_df["week_sort"].tolist())
    )
    latest_rows = region_df[region_df["week_sort"] == latest_week].copy()
    if latest_rows.empty:
        return pd.DataFrame(columns=["product", "fascia", "period", "period_label", "metric", "value", "source", "chart_group", "tier", "sku", "region", "wow_delta", "wow_delta_label"])

    distribution_rows = pd.DataFrame(index=latest_rows.index.copy())
    distribution_rows["product"] = pd.Series(pd.NA, index=latest_rows.index, dtype="string")
    distribution_rows["fascia"] = channel_name
    distribution_rows["period"] = latest_rows["period"].astype(str)
    distribution_rows["period_label"] = latest_rows["period_label"].astype(str)
    distribution_rows["metric"] = "Distribution Tier 1 %"
    distribution_rows["value"] = latest_rows["DistributionTier1Pct"]
    distribution_rows["source"] = (
        f"report-backed-distribution-region-latest-as-of:{channel_name}:{dataset_id}"
    )
    distribution_rows["chart_group"] = "distribution_region_snapshot"
    distribution_rows["tier"] = "Tier 1"
    distribution_rows["sku"] = pd.NA
    distribution_rows["region"] = latest_rows["region"].astype(str)
    distribution_rows["wow_delta"] = latest_rows["DistributionTier1Delta"]
    distribution_rows["wow_delta_label"] = latest_rows["DistributionTier1Delta"].map(_format_delta_pp)

    out = distribution_rows
    out = out.dropna(subset=["value"])
    return out.reset_index(drop=True)


def _channel_badges(
    *,
    access_token: str,
    config: PowerBIConfig,
    channels: Iterable[str],
) -> list[str]:
    badge_values: set[str] = set()
    for channel_name in _normalize_channel_list(channels):
        dataset_id = _distribution_dataset_id(config, channel_name)
        if not dataset_id:
            continue
        scope_filters: list[str] = []
        if channel_name == CHANNEL_CONVENIENCE:
            channel_scope = _treatas_filter([_channel_group_value(channel_name)], "dim_Visits", "Group")
            if channel_scope:
                scope_filters.append(channel_scope)
        values = _distinct_values(
            access_token=access_token,
            config=config,
            dataset_id=dataset_id,
            table_name="dim_Visits",
            column_name="Badge",
            filter_tables=scope_filters,
        )
        badge_values.update(values)
    return sorted(badge_values)


def _distribution_period_from_coverage_period(period_value: str) -> str | None:
    match = re.fullmatch(r"^(\d{4})-P(\d{1,2})$", str(period_value).strip(), flags=re.IGNORECASE)
    if not match:
        return None
    return f"P{int(match.group(2))}"


def _distribution_week_index_by_period(
    *,
    access_token: str,
    config: PowerBIConfig,
    channel_name: str,
) -> dict[tuple[str, str], int]:
    dataset_id = _distribution_dataset_id(config, channel_name)
    if not dataset_id:
        return {}
    pairs = _distribution_calendar_pairs(access_token=access_token, config=config, dataset_id=dataset_id)
    period_weeks: dict[tuple[str, str], list[str]] = {}
    for week_label, period_code in pairs:
        period_label = _period_label_from_parts(period_code, week_label)
        period_weeks.setdefault((period_label, period_code), []).append(_normalize_week_label(week_label))
    lookup: dict[tuple[str, str], int] = {}
    for (_, period_code), week_labels in period_weeks.items():
        unique_weeks = sorted(set(week_labels), key=_week_sort_key)
        for week_index, week_label in enumerate(unique_weeks, start=1):
            lookup[(period_code, week_label)] = week_index
    return lookup


def _selected_report_week(
    *, access_token: str, config: PowerBIConfig, filters: DashboardFilters,
    channel_name: str, dataset_id: str | None = None,
) -> str | None:
    weeks = _normalized_week_values(filters.week)
    if weeks:
        return max(weeks, key=_week_sort_key)
    if not filters.period:
        return None
    pairs = _distribution_calendar_pairs(
        access_token=access_token, config=config,
        dataset_id=dataset_id or _distribution_dataset_id(config, channel_name),
    )
    selected = set(_filter_values(filters.period))
    return _max_week_label(
        week for week, period in pairs if _period_label_from_parts(period, week) in selected
    )


def _period_end_week_map(calendar_pairs: Iterable[tuple[str, str]]) -> dict[str, str]:
    endpoints: dict[str, str] = {}
    for week, period in calendar_pairs:
        week = _normalize_week_label(week)
        label = _period_label_from_parts(period, week)
        if not WEEK_LABEL_RE.fullmatch(week) or not PERIOD_LABEL_RE.fullmatch(label):
            continue
        if label not in endpoints or _week_sort_key(week) > _week_sort_key(endpoints[label]):
            endpoints[label] = week
    return endpoints


def _matched_year_week_window(report_week: str, *, count: int | None = None) -> list[str]:
    match = WEEK_LABEL_RE.fullmatch(report_week)
    if not match:
        return []
    week, year = int(match.group(1)), int(match.group(2))
    first = max(1, week - count + 1) if count else 1
    output = []
    for current_year in (year - 1, year):
        for number in range(first, week + 1):
            try:
                date.fromisocalendar(current_year, number, 1)
            except ValueError:
                continue
            output.append(f"W{number} {current_year}")
    return output


def _journey_plan_filter_tables(
    *,
    filters: DashboardFilters,
    channel_name: str,
    channel_badges: Iterable[str],
    store_refs: Iterable[str] | None = None,
) -> list[str]:
    tables: list[str] = []
    team_filter = _treatas_filter([_coverage_team_value(channel_name)], "Journey Plan", "TEAM")
    if team_filter:
        tables.append(team_filter)

    rtm_values = _filter_values(filters.rtm)
    if rtm_values:
        filter_table = _treatas_filter(rtm_values, "Journey Plan", "RTM")
        if filter_table:
            tables.append(filter_table)
    if filters.rbm:
        filter_table = _treatas_filter(filters.rbm, "Journey Plan", "RBM")
        if filter_table:
            tables.append(filter_table)
    rsm_values = _filter_values(filters.rsm)
    if rsm_values:
        filter_table = _treatas_filter(rsm_values, "Journey Plan", "RSM")
        if filter_table:
            tables.append(filter_table)
    sm_values = _filter_values(filters.sm)
    if sm_values:
        filter_table = _treatas_filter(sm_values, "Journey Plan", "SM")
        if filter_table:
            tables.append(filter_table)

    badge_scope = _resolve_badge_scope(selected_badges=filters.badges, channel_badges=channel_badges)
    if badge_scope:
        filter_table = _treatas_filter(badge_scope, "Journey Plan", "Badge")
        if filter_table:
            tables.append(filter_table)
    if store_refs:
        filter_table = _treatas_filter(store_refs, "Journey Plan", "PFS REF")
        if filter_table:
            tables.append(filter_table)
    elif filters.store_names:
        filter_table = _treatas_filter(filters.store_names, "Journey Plan", "Name")
        if filter_table:
            tables.append(filter_table)
    return tables


def _journey_plan_week_counts(
    *,
    access_token: str,
    config: PowerBIConfig,
    filters: DashboardFilters,
    channel_name: str,
    channel_badges: Iterable[str],
    store_refs: Iterable[str] | None = None,
) -> dict[int, float]:
    filter_tables = _journey_plan_filter_tables(
        filters=filters,
        channel_name=channel_name,
        channel_badges=channel_badges,
        store_refs=store_refs,
    )
    filter_clause = _format_filter_clause(filter_tables)
    query = f"""
EVALUATE
SUMMARIZECOLUMNS(
    'Journey Plan'[Week]
    {filter_clause},
    "PlannedVisits", COUNTROWS('Journey Plan')
)
"""
    raw = execute_dax_query(
        access_token=access_token,
        workspace_id=config.workspace_id,
        dataset_id=config.journey_plan_dataset_id,
        dax_query=query,
        verify_ssl=config.verify_ssl,
    )
    required = {"Week", "PlannedVisits"}
    if raw.empty or not required.issubset(set(raw.columns)):
        return {}

    out: dict[int, float] = {}
    for _, row in raw.iterrows():
        week_raw = row["Week"]
        if pd.isna(week_raw):
            continue
        try:
            week_num = int(week_raw)
        except (TypeError, ValueError):
            continue
        planned = pd.to_numeric(row["PlannedVisits"], errors="coerce")
        if pd.isna(planned):
            continue
        out[week_num] = float(planned)
    return out


def _coverage_store_refs_for_names(
    *,
    access_token: str,
    config: PowerBIConfig,
    channel_name: str,
    store_names: Iterable[str],
) -> list[str]:
    selected_names = _clean_values(store_names)
    if not selected_names:
        return []

    filters: list[str] = []
    team_filter = _treatas_filter([_coverage_team_value(channel_name)], "dim_Stores", "TEAM")
    if team_filter:
        filters.append(team_filter)
    store_filter = _treatas_filter(selected_names, "dim_Stores", "STORE")
    if store_filter:
        filters.append(store_filter)
    filter_clause = _format_filter_clause(filters)
    query = f"""
EVALUATE
CALCULATETABLE(
    VALUES('dim_Stores'[PFS REF])
    {filter_clause}
)
"""
    raw = execute_dax_query(
        access_token=access_token,
        workspace_id=config.workspace_id,
        dataset_id=config.coverage_dataset_id,
        dax_query=query,
        verify_ssl=config.verify_ssl,
    )
    if raw.empty:
        return []
    first_column = raw.columns[0]
    return _clean_values(raw[first_column].tolist())


def _coverage_rows(
    *,
    access_token: str,
    config: PowerBIConfig,
    filters: DashboardFilters,
    channel_name: str,
    channel_badges: list[str],
) -> pd.DataFrame:
    empty_columns = [
        "product",
        "fascia",
        "period",
        "period_label",
        "metric",
        "value",
        "source",
        "chart_group",
        "tier",
        "sku",
        "region",
        "wow_delta",
        "wow_delta_label",
    ]

    # Coverage uses a period-week journey-plan denominator. Pulling only one selected week
    # creates a numerator/denominator grain mismatch for some weeks; compute period-to-date
    # values first, then project the selected week if one is explicitly requested.
    week_index_lookup = _distribution_week_index_by_period(
        access_token=access_token, config=config, channel_name=channel_name,
    )
    filter_tables = _coverage_filter_tables(
        filters=filters,
        channel_name=channel_name,
        channel_badges=channel_badges,
        include_week=False,
    )
    comparison_weeks = _weeks_with_predecessors(filters.week)
    if comparison_weeks:
        required_periods = {
            _period_label_from_parts(period, week)
            for period, week in week_index_lookup if week in comparison_weeks
        }
        cutoff = max(comparison_weeks, key=_week_sort_key)
        reporting_weeks = [
            _to_coverage_week_label(week)
            for period, week in week_index_lookup
            if _period_label_from_parts(period, week) in required_periods
            and _week_sort_key(week) <= _week_sort_key(cutoff)
        ]
        if not reporting_weeks:
            raise RuntimeError("Coverage calendar has no period-week mapping for the selected weeks.")
        filter_tables.append(_treatas_filter(reporting_weeks, "dim_Calendar", "Year Week"))
    filter_clause = _format_filter_clause(filter_tables)
    query = f"""
EVALUATE
SUMMARIZECOLUMNS(
    'dim_Calendar'[Year Week],
    'dim_Calendar'[ISO Year Period]
    {filter_clause},
    "Visits", [# Visits],
    "ModelDistinctStores", [# Distinct Stores Visited],
    "ModelStores", [# Stores],
    "ModelCoverage", [% Coverage]
)
"""
    raw = execute_dax_query(
        access_token=access_token,
        workspace_id=config.workspace_id,
        dataset_id=config.coverage_dataset_id,
        dax_query=query,
        verify_ssl=config.verify_ssl,
    )
    required = {"Year Week", "ISO Year Period", "Visits"}
    if not _query_columns_present(raw, required, metric="Coverage"):
        return pd.DataFrame(columns=empty_columns)

    selected_week_values = sorted(_normalized_week_values(filters.week), key=_week_sort_key)
    selected_week = selected_week_values[0] if len(selected_week_values) == 1 else None
    selected_week_set = set(selected_week_values)
    comparison_week_set = set(comparison_weeks)
    if selected_week:
        previous_week = _previous_week_label(selected_week)
        if previous_week:
            comparison_week_set.add(previous_week)

    selected_period_codes = _summary_period_codes_for_comparison(filters)
    if selected_week and not selected_period_codes:
        candidate_periods = sorted(
            {period for period, week in week_index_lookup if week in comparison_week_set},
            key=_period_sort_key,
        )
        if candidate_periods:
            selected_period_codes = candidate_periods

    store_refs: list[str] = []
    if filters.store_names:
        store_refs = _coverage_store_refs_for_names(
            access_token=access_token,
            config=config,
            channel_name=channel_name,
            store_names=filters.store_names,
        )
    planned_by_week = _journey_plan_week_counts(
        access_token=access_token,
        config=config,
        filters=filters,
        channel_name=channel_name,
        channel_badges=channel_badges,
        store_refs=store_refs,
    )

    tidy = pd.DataFrame(index=raw.index.copy())
    tidy["product"] = pd.Series(pd.NA, index=raw.index, dtype="string")
    tidy["fascia"] = channel_name
    tidy["period"] = raw["Year Week"].astype(str).map(_normalize_week_label)
    distribution_period_codes = raw["ISO Year Period"].astype(str).map(_distribution_period_from_coverage_period)
    tidy["period_code"] = distribution_period_codes
    tidy["period_label"] = [
        _period_label_from_parts(period_code=period_code, week_label=week_label) if period_code else str(raw_period).replace("-", " ")
        for period_code, week_label, raw_period in zip(distribution_period_codes, tidy["period"], raw["ISO Year Period"])
    ]
    tidy["_visits"] = pd.to_numeric(raw["Visits"], errors="coerce")
    tidy["model_week_visits"] = tidy["_visits"]
    tidy["model_week_distinct_stores_visited"] = pd.to_numeric(raw.get("ModelDistinctStores"), errors="coerce")
    tidy["model_store_universe"] = pd.to_numeric(raw.get("ModelStores"), errors="coerce")
    tidy["model_week_coverage"] = pd.to_numeric(raw.get("ModelCoverage"), errors="coerce")
    tidy["week_index"] = [
        week_index_lookup.get((period_code, str(week_label)))
        if period_code
        else None
        for period_code, week_label in zip(distribution_period_codes, tidy["period"])
    ]
    tidy["_planned"] = pd.to_numeric(tidy["week_index"].map(planned_by_week), errors="coerce")
    tidy = _retain_selected_periods(tidy, filters, comparison=True)
    tidy["week_sort"] = tidy["period"].map(_week_sort_key)
    tidy = tidy.dropna(subset=["period_code", "week_index", "_visits", "_planned"])
    tidy = tidy[tidy["_planned"] > 0]

    if selected_period_codes:
        tidy = tidy[tidy["period_code"].isin(selected_period_codes)]

    if selected_week:
        selected_week_sort = _week_sort_key(selected_week)
        tidy = tidy[tidy["week_sort"] <= selected_week_sort]
    elif selected_week_set:
        required_period_labels = {
            _period_label_from_parts(period, week)
            for period, week in week_index_lookup if week in comparison_week_set
        }
        tidy = tidy[tidy["period_label"].isin(required_period_labels)]

    if tidy.empty:
        return pd.DataFrame(columns=empty_columns)

    period_frames: list[pd.DataFrame] = []
    for _, period_frame in tidy.groupby("period_label", sort=False):
        sorted_frame = period_frame.sort_values(["week_index", "week_sort"]).copy()
        sorted_frame["_cum_visits"] = sorted_frame["_visits"].cumsum()
        sorted_frame["_cum_planned"] = sorted_frame["_planned"].cumsum()
        sorted_frame["value"] = sorted_frame["_cum_visits"] / sorted_frame["_cum_planned"]
        period_frames.append(sorted_frame)
    tidy = pd.concat(period_frames, ignore_index=True)

    if selected_week_set:
        tidy = tidy[tidy["period"].isin(comparison_week_set)]

    tidy["metric"] = "Coverage %"
    tidy["source"] = (
        "report-backed-coverage:period-to-date visit coverage "
        f"([# Visits] from {config.coverage_dataset_id} / COUNTROWS(Journey Plan) from {config.journey_plan_dataset_id})"
    )
    tidy["chart_group"] = "summary"
    tidy["tier"] = pd.NA
    tidy["sku"] = pd.NA
    tidy["region"] = pd.NA
    tidy["wow_delta"] = pd.NA
    tidy["wow_delta_label"] = pd.NA
    tidy = tidy.replace([float("inf"), float("-inf")], pd.NA).dropna(subset=["value"])

    if filters.period and not filters.week and not tidy.empty:
        selected_period_codes = _distribution_period_codes(filters.period)
        comparison_period_codes = _summary_period_codes_for_comparison(filters)
        if len(selected_period_codes) == 1:
            period_rows: list[dict[str, Any]] = []
            for period_code in sorted({code for code in comparison_period_codes if code}, key=_period_sort_key):
                period_frame = tidy[(tidy["period_code"] == period_code)].dropna(subset=["_visits", "_planned"])
                total_planned = float(period_frame["_planned"].sum()) if not period_frame.empty else 0.0
                if total_planned <= 0:
                    continue
                total_visits = float(period_frame["_visits"].sum())
                latest_week = _max_week_label(period_frame["period"].dropna().astype(str).tolist())
                if not latest_week:
                    continue
                sorted_frame = period_frame.sort_values(["week_index", "week_sort"])
                period_label = str(sorted_frame["period_label"].iloc[-1]) if not sorted_frame.empty else period_code
                period_rows.append(
                    {
                        "product": pd.NA,
                        "fascia": channel_name,
                        "period": latest_week,
                        "period_label": period_label,
                        "metric": "Coverage %",
                        "value": total_visits / total_planned,
                        "source": (
                            "report-backed-coverage:period-aggregate period-to-date visit coverage "
                            f"([# Visits] from {config.coverage_dataset_id} / COUNTROWS(Journey Plan) from {config.journey_plan_dataset_id})"
                        ),
                        "chart_group": "summary",
                        "tier": pd.NA,
                        "sku": pd.NA,
                        "region": pd.NA,
                        "wow_delta": pd.NA,
                        "wow_delta_label": pd.NA,
                    }
                )
            if period_rows:
                return pd.DataFrame(period_rows).reset_index(drop=True)

        aggregate_rows = tidy.dropna(subset=["_visits", "_planned"])
        total_planned = float(aggregate_rows["_planned"].sum()) if not aggregate_rows.empty else 0.0
        if total_planned > 0:
            total_visits = float(aggregate_rows["_visits"].sum())
            latest_week = _max_week_label(tidy["period"].dropna().astype(str).tolist())
            if latest_week:
                period_row = pd.DataFrame(
                    [
                        {
                            "product": pd.NA,
                            "fascia": channel_name,
                            "period": latest_week,
                            "period_label": _filter_label(filters.period),
                            "metric": "Coverage %",
                            "value": total_visits / total_planned,
                            "source": (
                                "report-backed-coverage:period-aggregate period-to-date visit coverage "
                                f"([# Visits] from {config.coverage_dataset_id} / COUNTROWS(Journey Plan) from {config.journey_plan_dataset_id})"
                            ),
                            "chart_group": "summary",
                            "tier": pd.NA,
                            "sku": pd.NA,
                            "region": pd.NA,
                            "wow_delta": pd.NA,
                            "wow_delta_label": pd.NA,
                        }
                    ]
                )
                return period_row.reset_index(drop=True)

    tidy = tidy.drop(columns=["_visits", "_planned", "_cum_visits", "_cum_planned", "week_index", "week_sort", "period_code"], errors="ignore")
    return tidy.reset_index(drop=True)


def _cases_rows(
    *,
    access_token: str,
    config: PowerBIConfig,
    filters: DashboardFilters,
    channel_name: str,
    channel_badges: list[str],
) -> pd.DataFrame:
    filter_tables = _summary_filter_tables_for_visits(
        filters=filters,
        badge_column="Badge",
        channel_badges=channel_badges,
    )
    filter_clause = _format_filter_clause(filter_tables)
    query = f"""
{_cases_as_of_define_block()}
EVALUATE
SUMMARIZECOLUMNS(
    'dim_Calendar'[Week & Year],
    'dim_Calendar'[Period Name]
    {filter_clause},
    "CasesValue", [{CASES_AS_OF_MEASURE}]
)
ORDER BY 'dim_Calendar'[Week & Year]
"""
    raw = execute_dax_query(
        access_token=access_token,
        workspace_id=config.workspace_id,
        dataset_id=config.cases_dataset_id,
        dax_query=query,
        verify_ssl=config.verify_ssl,
    )
    required = {"Week & Year", "Period Name", "CasesValue"}
    if not _query_columns_present(raw, required, metric="Cases summary"):
        return pd.DataFrame(columns=["product", "fascia", "period", "period_label", "metric", "value", "source", "chart_group", "tier", "sku", "region", "wow_delta", "wow_delta_label"])

    tidy = pd.DataFrame(index=raw.index.copy())
    tidy["product"] = pd.Series(pd.NA, index=raw.index, dtype="string")
    tidy["fascia"] = channel_name
    tidy["period"] = raw["Week & Year"].astype(str).map(_normalize_week_label)
    period_codes = raw["Period Name"].astype(str).map(_to_distribution_period_code)
    tidy["period_code"] = [period_code if period_code else str(raw_period).strip() for period_code, raw_period in zip(period_codes, raw["Period Name"].astype(str))]
    tidy["period_label"] = [
        _period_label_from_parts(period_code=period_code, week_label=week_label) if period_code else str(raw_period).strip()
        for period_code, week_label, raw_period in zip(period_codes, tidy["period"].astype(str), raw["Period Name"].astype(str))
    ]
    tidy["metric"] = "Cases Transferred"
    tidy["value"] = pd.to_numeric(raw["CasesValue"], errors="coerce")
    tidy["source"] = (
        f"report-backed-cases-latest-as-of:# Cases Ordered:{config.cases_dataset_id}"
    )
    tidy["chart_group"] = "summary"
    tidy["tier"] = pd.NA
    tidy["sku"] = pd.NA
    tidy["region"] = pd.NA
    tidy["wow_delta"] = pd.NA
    tidy["wow_delta_label"] = pd.NA
    tidy = tidy.replace([float("inf"), float("-inf")], pd.NA).dropna(subset=["value"])
    tidy = _retain_selected_periods(tidy, filters, comparison=True)
    if filters.week:
        tidy = tidy[tidy["period"].isin(_weeks_with_predecessors(filters.week))]
    _require_weekly_grain(tidy, ["fascia"], metric="Cases summary")
    if filters.period and not filters.week and not tidy.empty:
        selected_period_codes = _distribution_period_codes(filters.period)
        comparison_period_codes = _summary_period_codes_for_comparison(filters)
        if len(selected_period_codes) == 1:
            period_rows: list[dict[str, Any]] = []
            for period_code in sorted({code for code in comparison_period_codes if code}, key=_period_sort_key):
                period_frame = tidy[tidy["period_code"] == period_code].copy()
                if period_frame.empty:
                    continue
                latest_week = _max_week_label(period_frame["period"].dropna().astype(str).tolist())
                if not latest_week:
                    continue
                period_frame["week_sort"] = period_frame["period"].map(_week_sort_key)
                period_frame = period_frame.sort_values("week_sort")
                period_label = str(period_frame["period_label"].iloc[-1])
                period_rows.append(
                    {
                        "product": pd.NA,
                        "fascia": channel_name,
                        "period": latest_week,
                        "period_label": period_label,
                        "metric": "Cases Transferred",
                        "value": float(period_frame["value"].sum()),
                        "source": (
                            "report-backed-cases-latest-as-of:"
                            f"period-aggregate:# Cases Ordered:{config.cases_dataset_id}"
                        ),
                        "chart_group": "summary",
                        "tier": pd.NA,
                        "sku": pd.NA,
                        "region": pd.NA,
                        "wow_delta": pd.NA,
                        "wow_delta_label": pd.NA,
                    }
                )
            if period_rows:
                return pd.DataFrame(period_rows).reset_index(drop=True)

        latest_week = _max_week_label(tidy["period"].dropna().astype(str).tolist())
        if latest_week:
            period_row = pd.DataFrame(
                [
                    {
                        "product": pd.NA,
                        "fascia": channel_name,
                        "period": latest_week,
                        "period_label": _filter_label(filters.period),
                        "metric": "Cases Transferred",
                        "value": float(tidy["value"].sum()),
                        "source": (
                            "report-backed-cases-latest-as-of:"
                            f"period-aggregate:# Cases Ordered:{config.cases_dataset_id}"
                        ),
                        "chart_group": "summary",
                        "tier": pd.NA,
                        "sku": pd.NA,
                        "region": pd.NA,
                        "wow_delta": pd.NA,
                        "wow_delta_label": pd.NA,
                    }
                ]
            )
            return period_row.reset_index(drop=True)
    tidy = tidy.drop(columns=["period_code"], errors="ignore")
    return tidy.reset_index(drop=True)


def _cases_detail_rows(
    *,
    access_token: str,
    config: PowerBIConfig,
    filters: DashboardFilters,
    channel_name: str,
    channel_badges: list[str],
) -> pd.DataFrame:
    empty_columns = TIDY_ROW_COLUMNS
    if channel_name != CHANNEL_CONVENIENCE:
        return pd.DataFrame(columns=empty_columns)

    history_filters = replace(filters, week=(), period=())
    filter_tables = _summary_filter_tables_for_visits(
        filters=history_filters,
        badge_column="Badge",
        channel_badges=channel_badges,
    )
    report_week = _selected_report_week(
        access_token=access_token, config=config, filters=filters,
        channel_name=channel_name, dataset_id=config.cases_dataset_id,
    )
    if filters.period and not report_week:
        raise RuntimeError("Cases calendar has no endpoint for the selected period/year.")
    if report_week:
        filter_tables.append(
            _treatas_filter(_matched_year_week_window(report_week, count=15), "dim_Calendar", "Week & Year")
        )
    filter_clause = _format_filter_clause(filter_tables)
    query = f"""
{_cases_as_of_define_block()}
EVALUATE
FILTER(
    SUMMARIZECOLUMNS(
        'dim_Calendar'[Year],
        'dim_Calendar'[Week & Year],
        'dim_Calendar'[Period Name],
        'fact_Main'[Supplier]
        {filter_clause},
        "CasesValue", [{CASES_AS_OF_MEASURE}]
    ),
    NOT ISBLANK('fact_Main'[Supplier])
)
ORDER BY
    'dim_Calendar'[Year],
    'dim_Calendar'[Week & Year],
    'fact_Main'[Supplier]
"""
    raw = execute_dax_query(
        access_token=access_token,
        workspace_id=config.workspace_id,
        dataset_id=config.cases_dataset_id,
        dax_query=query,
        verify_ssl=config.verify_ssl,
    )
    required = {"Year", "Week & Year", "Period Name", "Supplier", "CasesValue"}
    if not _query_columns_present(raw, required, metric="Cases detail"):
        return pd.DataFrame(columns=empty_columns)

    prepared = raw.copy()
    prepared["period"] = prepared["Week & Year"].astype(str).map(_normalize_week_label)
    prepared["period_code"] = prepared["Period Name"].astype(str).map(_to_distribution_period_code)
    prepared["period_label"] = [
        _period_label_from_parts(period_code=period_code, week_label=week_label)
        if period_code
        else str(raw_period).strip()
        for period_code, week_label, raw_period in zip(
            prepared["period_code"],
            prepared["period"],
            prepared["Period Name"],
        )
    ]
    prepared["supplier"] = prepared["Supplier"].astype("string").str.strip()
    prepared["supplier_key"] = prepared["supplier"].map(normalize_supplier_key)
    prepared["year"] = pd.to_numeric(prepared["Year"], errors="coerce")
    prepared["value"] = pd.to_numeric(prepared["CasesValue"], errors="coerce")
    prepared = prepared.dropna(subset=["supplier", "year", "value"])
    if report_week:
        prepared = prepared[prepared["period"].isin(_matched_year_week_window(report_week, count=15))]
    if prepared.empty:
        return pd.DataFrame(columns=empty_columns)
    iso_years = prepared["period"].map(lambda week: _week_sort_key(week)[0])
    if (iso_years != prepared["year"]).any() or prepared.duplicated(["period", "supplier_key"]).any():
        raise RuntimeError(
            "Cases detail has ambiguous calendar-year/week/supplier grain; "
            "ISO boundary or duplicate snapshot rows require model validation."
        )

    selected_weeks = sorted(_normalized_week_values(filters.week), key=_week_sort_key)
    selected_periods = set(_filter_values(filters.period))
    if selected_weeks:
        selected_week = selected_weeks[-1]
    elif selected_periods:
        selected_period_rows = prepared[prepared["period_label"].isin(selected_periods)]
        selected_week = report_week or _max_week_label(selected_period_rows["period"].tolist())
    else:
        selected_week = _max_week_label(prepared["period"].tolist())
    if not selected_week:
        return pd.DataFrame(columns=empty_columns)

    current_snapshot = prepared[prepared["period"] == selected_week].copy()
    top_supplier_rows = current_snapshot[
        current_snapshot["supplier_key"].isin(IMPULSE_TOP_CASES_SUPPLIER_KEYS)
    ].copy()
    top_supplier_rows = (
        top_supplier_rows.groupby(["period", "period_label", "supplier"], dropna=False)["value"]
        .sum()
        .reset_index()
        .sort_values(["value", "supplier"], ascending=[False, True], kind="stable")
        .reset_index(drop=True)
    )
    top_supplier_rows["product"] = pd.NA
    top_supplier_rows["fascia"] = channel_name
    top_supplier_rows["metric"] = "Cases Transferred"
    top_supplier_rows["source"] = (
        f"report-backed-cases-latest-as-of:"
        f"supplier-snapshot:# Cases Ordered:{config.cases_dataset_id}"
    )
    top_supplier_rows["chart_group"] = "cases_top_suppliers"
    top_supplier_rows["tier"] = pd.NA
    top_supplier_rows["sku"] = pd.NA
    top_supplier_rows["region"] = pd.NA
    top_supplier_rows["wow_delta"] = pd.NA
    top_supplier_rows["wow_delta_label"] = pd.NA

    selected_week_match = WEEK_LABEL_RE.fullmatch(selected_week)
    selected_year = int(selected_week_match.group(2)) if selected_week_match else int(prepared["year"].max())
    selected_week_sort = _week_sort_key(selected_week)
    prepared["week_number"] = prepared["period"].map(
        lambda value: int(match.group(1))
        if (match := WEEK_LABEL_RE.fullmatch(str(value).strip()))
        else pd.NA
    )
    current_year_weeks = sorted(
        {
            int(value)
            for value in prepared.loc[
                (prepared["year"] == selected_year)
                & (~prepared["supplier_key"].isin(IMPULSE_TOP_CASES_SUPPLIER_KEYS))
                & (prepared["period"].map(_week_sort_key) <= selected_week_sort),
                "week_number",
            ].dropna()
        }
    )
    visible_week_numbers = set(current_year_weeks[-15:])
    trend_rows = prepared[
        (~prepared["supplier_key"].isin(IMPULSE_TOP_CASES_SUPPLIER_KEYS))
        & (prepared["year"].isin([selected_year - 1, selected_year]))
        & (prepared["period"].map(_week_sort_key) <= selected_week_sort)
        & (prepared["week_number"].isin(visible_week_numbers))
    ].copy()
    trend_rows = (
        trend_rows.groupby(
            ["year", "week_number", "period", "period_label"],
            dropna=False,
        )["value"]
        .sum()
        .reset_index()
        .sort_values(["year", "week_number"], kind="stable")
        .reset_index(drop=True)
    )
    trend_rows["period"] = trend_rows["period"].map(
        lambda value: f"W{int(match.group(1))}"
        if (match := WEEK_LABEL_RE.fullmatch(str(value).strip()))
        else str(value).strip()
    )
    trend_rows["product"] = pd.NA
    trend_rows["fascia"] = channel_name
    trend_rows["metric"] = "Cases Transferred"
    trend_rows["source"] = (
        f"report-backed-cases-latest-as-of:"
        f"rest-of-trade-history:# Cases Ordered:{config.cases_dataset_id}"
    )
    trend_rows["chart_group"] = "cases_rest_of_trade_trend"
    trend_rows["tier"] = trend_rows["year"].astype(int).astype(str)
    trend_rows["sku"] = pd.NA
    trend_rows["region"] = pd.NA
    trend_rows["supplier"] = pd.NA
    trend_rows["wow_delta"] = pd.NA
    trend_rows["wow_delta_label"] = pd.NA
    trend_rows = trend_rows.drop(columns=["year", "week_number"], errors="ignore")

    return _concat_tidy_frames([top_supplier_rows, trend_rows]).reset_index(drop=True)


def _share_filter_tables(
    *, filters: DashboardFilters, channel_name: str, channel_badges: list[str],
) -> list[str]:
    tables = _summary_filter_tables_for_visits(
        filters=replace(filters, week=(), period=(), region=()),
        badge_column="Badge", channel_badges=channel_badges, use_channel_badge_fallback=False,
    )
    if not _filter_values(filters.badges):
        if channel_name == CHANNEL_CONVENIENCE:
            tables.append(
                "FILTER(ALL('dim_Visits'[Badge]), "
                "NOT UPPER(COALESCE('dim_Visits'[Badge], \"\")) IN {\"RETAILER_A\", \"RETAILER_E\"})"
            )
        else:
            tables.append(_treatas_filter(["RETAILER_A", "RETAILER_E"], "dim_Visits", "Badge"))
    # The dashboard's Capture Check slicer: faulty captures (Client at or above total, or no total) never count. No upper
    # limit on the total, as the dashboard (agreed 8 October 2026).
    tables.append(_treatas_filter([SHARE_CORRECT_CAPTURE], "fact_Facings", "Capture Check"))
    return tables


def _share_period_query(
    periods: Iterable[str], filter_tables: list[str], *, population: bool = False,
) -> str:
    variables: list[str] = []
    snapshots: list[str] = []
    calendar_columns = (
        "'dim_Calendar'[Date], 'dim_Calendar'[Period Name], 'dim_Calendar'[Week & Year]"
    )
    values = {
        "ShareValue": SHARE_MEASURE,
        "ShareNumerator": SHARE_NUMERATOR_MEASURE,
        "ShareDenominator": SHARE_DENOMINATOR_MEASURE,
        "ShareAverage": SHARE_AVERAGE_MEASURE,
        "ShareTarget": SHARE_TARGET_MEASURE,
    }
    for index, label in enumerate(_filter_values(periods)):
        predicate = _period_predicate(
            [label], table_name="dim_Calendar", period_column="Period Name", week_column="Week & Year"
        )
        variables.append(f"""
    VAR _selectedPeriod{index} = FILTER(ALL({calendar_columns}), {predicate})
    VAR _previousEnd{index} =
        MAXX(
            FILTER(
                ALL('dim_Calendar'[Date]),
                'dim_Calendar'[Date] < MINX(_selectedPeriod{index}, 'dim_Calendar'[Date])
            ),
            'dim_Calendar'[Date]
        )
    VAR _previousEndRow{index} =
        FILTER(ALL({calendar_columns}), 'dim_Calendar'[Date] = _previousEnd{index})
    VAR _previousPeriod{index} =
        FILTER(
            ALL({calendar_columns}),
            'dim_Calendar'[Period Name] = MAXX(_previousEndRow{index}, 'dim_Calendar'[Period Name])
                && RIGHT('dim_Calendar'[Week & Year], 4)
                    = RIGHT(MAXX(_previousEndRow{index}, 'dim_Calendar'[Week & Year]), 4)
        )
""")
        for role, window in (("current", f"_selectedPeriod{index}"), ("previous", f"_previousPeriod{index}")):
            measures = ",\n".join(f'            "{name}", [{measure}]' for name, measure in values.items())
            table_start = "ROW("
            table_measures = ",\n" + measures
            if population:
                table_start = f"""ADDCOLUMNS(
                    SUMMARIZECOLUMNS(
                        'dim_Visits'[Store ID],
                        "EligibleVisits", [{SHARE_VISITS_MEASURE}],
                        "ShareNumerator", [{SHARE_NUMERATOR_MEASURE}],
                        "ShareDenominator", [{SHARE_DENOMINATOR_MEASURE}]
                    ),"""
                table_measures = ""
            snapshots.append(f"""
    CALCULATETABLE(
        {table_start}
            "SnapshotRole", "{role}",
            "ComparisonFor", "{_escape_dax_string(label)}",
            "AsOfDate", MAX('dim_Calendar'[Date]),
            "Week & Year",
                MAXX(
                    TOPN(1, 'dim_Calendar', 'dim_Calendar'[Date], DESC),
                    'dim_Calendar'[Week & Year]
                ),
            "Period Name", SELECTEDVALUE('dim_Calendar'[Period Name]){table_measures}
        ),
        {window}{_format_filter_clause(filter_tables)}
    )
""")
    nonempty = (
        "[EligibleVisits] > 0"
        if population else "NOT ISBLANK([ShareValue])"
    )
    return (
        _share_define_block() + "\n" + "\n".join(variables)
        + "\nEVALUATE\nFILTER(UNION(" + ",\n".join(snapshots)
        + f"), {nonempty})\nORDER BY [AsOfDate], [SnapshotRole]"
    )


def _share_rows(
    *,
    access_token: str,
    config: PowerBIConfig,
    filters: DashboardFilters,
    channel_name: str,
    channel_badges: list[str],
) -> pd.DataFrame:
    if filters.region:
        raise RegionBridgeError(
            "regional-bridge-required",
            "Share region filters require the validated Store ID bridge; direct unscoped Share queries are blocked.",
        )
    selected_weeks = sorted(_normalized_week_values(filters.week), key=_week_sort_key)
    filter_tables = _share_filter_tables(
        filters=filters, channel_name=channel_name, channel_badges=channel_badges,
    )
    if selected_weeks:
        reporting_weeks = _distribution_week_values_for_query(
            filters, max_weeks=_history_week_count(config)
        )
        filter_tables.append(_treatas_filter(reporting_weeks, "dim_Calendar", "Week & Year"))
    filter_clause = _format_filter_clause(filter_tables)
    query = f"""
{_share_define_block()}
EVALUATE
SUMMARIZECOLUMNS(
    'dim_Calendar'[Week & Year],
    'dim_Calendar'[Period Name]
    {filter_clause},
    "ShareValue", [{SHARE_MEASURE}],
    "ShareNumerator", [{SHARE_NUMERATOR_MEASURE}],
    "ShareDenominator", [{SHARE_DENOMINATOR_MEASURE}],
    "ShareAverage", [{SHARE_AVERAGE_MEASURE}],
    "ShareTarget", [{SHARE_TARGET_MEASURE}]
)
ORDER BY 'dim_Calendar'[Week & Year]
"""
    if filters.period:
        query = _share_period_query(filters.period, filter_tables)
    raw = execute_dax_query(
        access_token=access_token,
        workspace_id=config.workspace_id,
        dataset_id=config.share_dataset_id,
        dax_query=query,
        verify_ssl=config.verify_ssl,
    )
    required = {"Week & Year", "Period Name", "ShareValue", "ShareNumerator", "ShareDenominator"}
    if filters.period:
        required.update({"SnapshotRole", "ComparisonFor", "AsOfDate"})
    if not _query_columns_present(raw, required, metric="Share of Shelf"):
        return pd.DataFrame(columns=["product", "fascia", "period", "period_label", "metric", "value", "source", "chart_group", "tier", "sku", "region", "wow_delta", "wow_delta_label"])

    tidy = pd.DataFrame(index=raw.index.copy())
    tidy["product"] = pd.Series(pd.NA, index=raw.index, dtype="string")
    tidy["fascia"] = channel_name
    tidy["period"] = raw["Week & Year"].astype(str).map(_normalize_week_label)
    period_codes = raw["Period Name"].astype(str).map(_to_distribution_period_code)
    tidy["period_code"] = [period_code if period_code else str(raw_period).strip() for period_code, raw_period in zip(period_codes, raw["Period Name"].astype(str))]
    tidy["period_label"] = [
        _period_label_from_parts(period_code=period_code, week_label=week_label) if period_code else str(raw_period).strip()
        for period_code, week_label, raw_period in zip(period_codes, tidy["period"].astype(str), raw["Period Name"].astype(str))
    ]
    tidy["metric"] = "Share of Shelf %"
    tidy["value"] = pd.to_numeric(raw["ShareValue"], errors="coerce")
    tidy["numerator"] = pd.to_numeric(raw.get("ShareNumerator"), errors="coerce")
    tidy["denominator"] = pd.to_numeric(raw.get("ShareDenominator"), errors="coerce")
    tidy["model_average"] = pd.to_numeric(raw.get("ShareAverage"), errors="coerce")
    tidy["target_value"] = pd.to_numeric(raw.get("ShareTarget"), errors="coerce")
    if filters.period:
        tidy["comparison_role"] = raw["SnapshotRole"].astype(str)
        tidy["comparison_for"] = raw["ComparisonFor"].astype(str)
        tidy["as_of_date"] = raw["AsOfDate"]
    tidy["source"] = (
        "report-backed-share:Facings %=# Client Facings/# Total Facings:"
        f"{config.share_dataset_id}"
    )
    tidy["chart_group"] = "summary"
    tidy["tier"] = pd.NA
    tidy["sku"] = pd.NA
    tidy["region"] = pd.NA
    tidy["wow_delta"] = pd.NA
    tidy["wow_delta_label"] = pd.NA
    tidy = tidy.replace([float("inf"), float("-inf")], pd.NA).dropna(subset=["value"])
    visible_filters = (
        replace(filters, week=tuple(_weeks_with_predecessors(filters.week)))
        if len(selected_weeks) > 1 else filters
    )
    tidy = _scope_as_of_history(tidy, filters=visible_filters, max_weeks=_history_week_count(config))
    if not filters.period:
        _require_weekly_grain(tidy, ["fascia"], metric="Share of Shelf")
    if filters.period and not tidy.empty:
        if tidy.duplicated(["comparison_for", "comparison_role"]).any():
            raise RuntimeError("Share period query returned duplicate period-end snapshots.")
        tidy = tidy[tidy["comparison_for"].isin(_filter_values(filters.period))].copy()
        valid_current = (
            (tidy["comparison_role"] == "current")
            & (tidy["period_label"] == tidy["comparison_for"])
        )
        valid_previous = (
            (tidy["comparison_role"] == "previous")
            & pd.Series(
                [_period_sort_key(label) < _period_sort_key(selected)
                 for label, selected in zip(tidy["period_label"], tidy["comparison_for"])],
                index=tidy.index,
            )
        )
        tidy = tidy[valid_current | valid_previous].copy()
        if tidy.empty:
            return tidy.drop(columns=["period_code"], errors="ignore").reset_index(drop=True)
        previous = tidy[tidy["comparison_role"] == "previous"].set_index("comparison_for")["value"]
        tidy["wow_delta"] = tidy.apply(
            lambda row: row["value"] - previous.get(row["comparison_for"], float("nan"))
            if row["comparison_role"] == "current" else float("nan"), axis=1,
        )
        tidy["wow_delta_label"] = tidy["wow_delta"].map(_format_delta_pp)
        tidy["source"] = (
            f"report-backed-share:period-captures:Facings %:{config.share_dataset_id}"
        )
        tidy = tidy.sort_values("comparison_role").drop_duplicates(["period_label"], keep="first")
    tidy = tidy.drop(columns=["period_code"], errors="ignore")
    return tidy.reset_index(drop=True)


def _share_population_query(
    *, config: PowerBIConfig, filters: DashboardFilters, channel_name: str,
    channel_badges: list[str], weeks: list[str],
) -> str:
    tables = _share_filter_tables(filters=filters, channel_name=channel_name, channel_badges=channel_badges)
    if filters.period:
        return _share_period_query(filters.period, tables, population=True)
    tables.append(_treatas_filter(weeks, "dim_Calendar", "Week & Year"))
    return f"""
{_share_define_block()}
EVALUATE
FILTER(
    SUMMARIZECOLUMNS(
        'dim_Calendar'[Week & Year], 'dim_Calendar'[Period Name], 'dim_Visits'[Store ID]
        {_format_filter_clause(tables)},
        "EligibleVisits", [{SHARE_VISITS_MEASURE}],
        "ShareNumerator", [{SHARE_NUMERATOR_MEASURE}],
        "ShareDenominator", [{SHARE_DENOMINATOR_MEASURE}],
        "AsOfDate", IGNORE(MAX('dim_Calendar'[Date]))
    ),
    [EligibleVisits] > 0
)
ORDER BY 'dim_Calendar'[Week & Year]
"""


def _latest_region_query(population: pd.DataFrame) -> str:
    variables, results = [], []
    for index, (scope, rows) in enumerate(population.groupby("scope", sort=False)):
        cutoff = pd.Timestamp(rows["AsOfDate"].iloc[0])
        store_filter = _treatas_filter(rows["store_id"].unique(), "dim_Visits", "Store ID")
        variables.append(f"""
    VAR _region{index} =
        VAR _cutoff = DATE({cutoff.year}, {cutoff.month}, {cutoff.day})
        VAR _latest =
            CALCULATETABLE(
                ADDCOLUMNS(
                    VALUES('dim_Visits'[Store ID]),
                    "@LatestDate",
                        CALCULATE(
                            MAX('dim_Visits'[Store Visit Date]),
                            'dim_Visits'[Store Visit Date] <= _cutoff,
                            KEEPFILTERS('dim_Visits'[Visit Type] = "Audit"),
                            REMOVEFILTERS('dim_Calendar')
                        )
                ),
                {store_filter},
                REMOVEFILTERS('dim_Calendar')
            )
        VAR _valid = FILTER(_latest, NOT ISBLANK([@LatestDate]))
        RETURN
            CALCULATETABLE(
                SUMMARIZE('dim_Visits', 'dim_Visits'[Store ID], 'dim_Visits'[REGION]),
                TREATAS(_valid, 'dim_Visits'[Store ID], 'dim_Visits'[Store Visit Date]),
                KEEPFILTERS('dim_Visits'[Visit Type] = "Audit"),
                REMOVEFILTERS('dim_Calendar')
            )
""")
        results.append(
            f'SELECTCOLUMNS(_region{index}, "scope", "{_escape_dax_string(scope)}", '
            '"store_id", \'dim_Visits\'[Store ID], "region", \'dim_Visits\'[REGION])'
        )
    body = results[0] if len(results) == 1 else "UNION(" + ",\n".join(results) + ")"
    return "DEFINE\n" + "\n".join(variables) + "\nEVALUATE\n" + body + "\nORDER BY [scope], [region]"


def _execute_bridge_lookup(*, private_store_ids: Iterable[str], **kwargs: Any) -> pd.DataFrame:
    try:
        return execute_dax_query(**kwargs)
    except (RuntimeError, requests.RequestException) as error:
        message = str(error)
        for store_id in set(private_store_ids):
            message = message.replace(store_id, "<store-id>")
        raise RegionBridgeError("regional-bridge-query-error", message) from error


def _share_region_bridge_rows(
    *, access_token: str, config: PowerBIConfig, filters: DashboardFilters,
    channel_name: str, channel_badges: list[str], controls: pd.DataFrame,
) -> pd.DataFrame:
    """Map the stores captured at each Share endpoint to unique historical Distribution regions."""
    if controls.empty:
        raise RegionBridgeError("regional-bridge-control-missing", "Share controls are unavailable; no regional values emitted.")
    controls = controls.copy()
    period_mode = bool(filters.period)
    scope_column = "period_label" if period_mode else "period"
    controls["scope"] = controls[scope_column].astype(str)
    anchor = _max_week_label(filters.week) or _max_week_label(controls["period"])
    page_weeks = _weeks_with_predecessors([anchor]) if anchor else []
    if not period_mode and not filters.region:
        controls = controls[controls["period"].isin(page_weeks)]
    if controls.empty:
        raise RegionBridgeError("regional-bridge-control-missing", "The selected current/previous Share endpoints are unavailable.")
    raw = execute_dax_query(
        access_token=access_token, workspace_id=config.workspace_id, dataset_id=config.share_dataset_id,
        dax_query=_share_population_query(
            config=config, filters=filters, channel_name=channel_name, channel_badges=channel_badges,
            weeks=controls["period"].astype(str).unique().tolist(),
        ),
        verify_ssl=config.verify_ssl,
    )
    required = {"Store ID", "Week & Year", "Period Name", "AsOfDate", "ShareNumerator", "ShareDenominator"}
    if not _query_columns_present(raw, required, metric="Regional Share population"):
        raise RegionBridgeError("regional-bridge-empty", "No eligible Share stores exist at the requested endpoints.")
    population = raw.rename(columns={"Store ID": "store_id"}).copy()
    population["period"] = population["Week & Year"].astype(str).map(_normalize_week_label)
    population["period_label"] = [
        _period_label_from_parts(code, week)
        for code, week in zip(population["Period Name"], population["period"])
    ]
    population["scope"] = population[scope_column]
    invalid_ids = population["store_id"].map(lambda value: not isinstance(value, str) or not value.strip())
    if invalid_ids.any():
        raise RegionBridgeError("regional-bridge-identifier", "Share population contains invalid text store identifiers.")
    population["store_id"] = population["store_id"].str.strip()
    previous_scopes: dict[str, str] = {}
    if period_mode:
        previous_scopes = dict(
            population.loc[population["SnapshotRole"] == "previous", ["ComparisonFor", "scope"]]
            .drop_duplicates().itertuples(index=False, name=None)
        )
    if set(population["scope"]) - set(controls["scope"]):
        raise RegionBridgeError("regional-bridge-control-missing", "Eligible-store endpoints do not match the Share controls.")
    for source, target in (("ShareNumerator", "numerator"), ("ShareDenominator", "denominator")):
        population[target] = pd.to_numeric(population[source], errors="coerce").fillna(0)
    population = population.drop_duplicates(["scope", "store_id", "numerator", "denominator"])
    if population.duplicated(["scope", "store_id"]).any():
        raise RegionBridgeError("regional-bridge-grain", "Duplicate store snapshots disagree; no regional values emitted.")
    metadata: dict[str, dict[str, Any]] = {}
    for scope, rows in population.groupby("scope", sort=False):
        endpoint = rows[["AsOfDate", "period", "period_label"]].drop_duplicates()
        if len(endpoint) != 1 or pd.isna(endpoint.iloc[0]["AsOfDate"]):
            raise RegionBridgeError("regional-bridge-grain", "An endpoint spans multiple calendar cutoffs.")
        control = controls[controls["scope"] == scope]
        if len(control) != 1:
            raise RegionBridgeError("regional-bridge-control-missing", "Share control grain is not unique.")
        control_row = control.iloc[0]
        for column in ("numerator", "denominator"):
            if pd.isna(control_row[column]) or not math.isclose(
                float(rows[column].sum()), float(control_row[column]), rel_tol=1e-10, abs_tol=1e-7
            ):
                raise RegionBridgeError(
                    "regional-bridge-not-additive",
                    f"{scope}: store-level facings do not reconcile to the model total; no regional values emitted.",
                )
        metadata[str(scope)] = {
            **endpoint.iloc[0].to_dict(),
            "comparison_role": control_row.get("comparison_role", "current" if control_row["period"] == anchor else "previous"),
            "comparison_for": control_row.get("comparison_for", pd.NA),
        }
    assignments = _execute_bridge_lookup(
        private_store_ids=population["store_id"].tolist(),
        access_token=access_token, workspace_id=config.workspace_id,
        dataset_id=_distribution_dataset_id(config, channel_name),
        dax_query=_latest_region_query(population), verify_ssl=config.verify_ssl,
    )
    if assignments.empty:
        assignments = pd.DataFrame(columns=["scope", "store_id", "region"])
    verified = validate_region_assignments(population, assignments, allow_unmapped=not bool(filters.region))
    base_filters = _share_filter_tables(filters=filters, channel_name=channel_name, channel_badges=channel_badges)
    selected_regions = {value.upper() for value in _filter_values(filters.region)}
    row_queries: list[str] = []
    expected: dict[tuple[str, str, str], tuple[float, float, int]] = {}
    measures = {
        "value": SHARE_MEASURE, "numerator": SHARE_NUMERATOR_MEASURE,
        "denominator": SHARE_DENOMINATOR_MEASURE, "model_average": SHARE_AVERAGE_MEASURE,
        "target_value": SHARE_TARGET_MEASURE,
    }
    for scope, regions in verified.stores.items():
        point = metadata[scope]
        selected = {region: ids for region, ids in regions.items() if not selected_regions or region in selected_regions}
        outputs: list[tuple[str, str, tuple[str, ...]]] = []
        if period_mode or point["period"] in page_weeks:
            outputs.extend(("share_region_snapshot", region, ids) for region, ids in selected.items())
        if selected_regions:
            union_ids = tuple(sorted({store for ids in selected.values() for store in ids}))
            if union_ids:
                outputs.append(("summary", "", union_ids))
        for group, region, ids in outputs:
            time_filter = (
                _period_filter_table([scope]) if period_mode
                else _treatas_filter([point["period"]], "dim_Calendar", "Week & Year")
            )
            tables = [*base_filters, time_filter, _treatas_filter(ids, "dim_Visits", "Store ID")]
            expressions = ",\n".join(f'"{name}", [{measure}]' for name, measure in measures.items())
            row_queries.append(f"""
    CALCULATETABLE(
        ROW("scope", "{_escape_dax_string(scope)}", "chart_group", "{group}",
            "region", "{_escape_dax_string(region)}", {expressions})
        {_format_filter_clause(tables)}
    )
""")
            members = population[(population["scope"] == scope) & population["store_id"].isin(ids)]
            expected[(scope, group, region)] = (
                float(members["numerator"].sum()), float(members["denominator"].sum()), len(ids),
            )
    if not row_queries:
        empty = pd.DataFrame(columns=TIDY_ROW_COLUMNS)
        empty.attrs["source_diagnostics"] = [{
            "code": "regional-bridge-no-selected-stores", "status": "missing", "metric": "Share of Shelf %",
            "message": "No eligible Share stores are assigned to the selected regions at these endpoints.",
        }]
        return empty
    body = row_queries[0] if len(row_queries) == 1 else "UNION(" + ",\n".join(row_queries) + ")"
    regional = _execute_bridge_lookup(
        private_store_ids=population["store_id"].tolist(),
        access_token=access_token, workspace_id=config.workspace_id, dataset_id=config.share_dataset_id,
        dax_query=_share_define_block() + "\nEVALUATE\n" + body + "\nORDER BY [scope], [region], [chart_group]",
        verify_ssl=config.verify_ssl,
    )
    if not _query_columns_present(
        regional, {"scope", "chart_group", "region", "value", "numerator", "denominator"},
        metric="Regional Share",
    ):
        raise RegionBridgeError("regional-bridge-empty", "Scoped regional Share measures returned no observations.")
    output = []
    for _, row in regional.iterrows():
        key = (str(row["scope"]), str(row["chart_group"]), str(row["region"]))
        if key not in expected:
            raise RegionBridgeError("regional-bridge-grain", "Unexpected regional result scope.")
        numerator, denominator, count = expected.pop(key)
        for column, value in (("numerator", numerator), ("denominator", denominator)):
            if pd.isna(row[column]) or not math.isclose(float(row[column]), value, rel_tol=1e-10, abs_tol=1e-7):
                raise RegionBridgeError("regional-bridge-not-additive", f"{key[0]}: regional facings do not reconcile to their store sets.")
        if denominator > 0 and (pd.isna(row["value"]) or not math.isclose(
            float(row["value"]), numerator / denominator, rel_tol=1e-9, abs_tol=1e-9,
        )):
            raise RegionBridgeError("regional-bridge-share-ratio", f"{key[0]}: regional percentage does not reconcile to its facings ratio.")
        point = metadata[key[0]]
        output.append({
            "product": pd.NA, "fascia": channel_name, "period": point["period"], "period_label": point["period_label"],
            "metric": "Share of Shelf %", "value": row["value"], "numerator": row["numerator"],
            "denominator": row["denominator"], "model_average": row.get("model_average", pd.NA),
            "target_value": row.get("target_value", pd.NA), "chart_group": key[1],
            "region": key[2] or pd.NA, "tier": pd.NA, "sku": pd.NA,
            "wow_delta": pd.NA, "wow_delta_label": pd.NA, "as_of_date": point["AsOfDate"],
            "comparison_role": point["comparison_role"], "comparison_for": point["comparison_for"],
            "bridge_store_count": count,
            "source": f"report-backed-share-region:latest-audit-Store-ID-bridge:{config.share_dataset_id}",
        })
    if expected:
        raise RegionBridgeError("regional-bridge-empty", "Some requested regional endpoints were not returned.")
    result = pd.DataFrame(output)
    result["value"] = pd.to_numeric(result["value"], errors="coerce")
    if period_mode:
        for index, row in result.iterrows():
            previous = previous_scopes.get(str(row["period_label"]))
            matching = result[
                (result["period_label"] == previous)
                & (result["chart_group"] == row["chart_group"])
                & (result["region"].fillna("") == ("" if pd.isna(row["region"]) else row["region"]))
            ]
            if row["comparison_role"] == "current" and len(matching) == 1:
                result.at[index, "wow_delta"] = float(row["value"]) - float(matching.iloc[0]["value"])
    else:
        result = _attach_calendar_week_deltas(
            result, keys=["fascia", "chart_group", "region"], value_column="value", delta_column="wow_delta"
        )
    result["wow_delta_label"] = result["wow_delta"].map(_format_delta_pp)
    empty_percentages = int(result["value"].isna().sum())
    result = result.dropna(subset=["value"])
    result.attrs["region_bridge_checks"] = verified.checks
    bridge_diagnostics: list[dict[str, Any]] = []
    unmatched_checks = [check for check in verified.checks if check["unmatched_stores"]]
    if unmatched_checks:
        bridge_diagnostics.append({
            "code": "regional-bridge-unmapped", "status": "missing", "metric": "Share of Shelf %",
            "message": "Unmapped stores remain in an explicit Unmapped bucket, never assigned to a guessed region: "
            + "; ".join(f"{check['scope']}: {check['unmatched_stores']} stores" for check in unmatched_checks),
        })
    if empty_percentages:
        bridge_diagnostics.append({
            "code": "regional-share-empty-denominator", "status": "missing", "metric": "Share of Shelf %",
            "message": f"{empty_percentages} regional endpoints have no defined facings percentage; no zero percentage is substituted.",
        })
    result.attrs["source_diagnostics"] = bridge_diagnostics
    return result.reset_index(drop=True)


def _year_from_filters(filters: DashboardFilters) -> int | None:
    week_values = _normalized_week_values(filters.week)
    if len(week_values) == 1:
        week_match = WEEK_LABEL_RE.fullmatch(week_values[0])
        if week_match:
            _, year_text = week_match.groups()
            return int(year_text)
    period_values = _filter_values(filters.period)
    if len(period_values) == 1:
        period_match = PERIOD_LABEL_RE.fullmatch(str(period_values[0]).strip())
        if period_match:
            _, year_text = period_match.groups()
            return int(year_text)
    return None


def _coverage_week_code(week_label: str) -> str:
    code = _to_coverage_week_label(week_label)
    if code:
        return code
    return week_label


def _activation_type_from_promo(promo_text: Any) -> str | None:
    text = str(promo_text or "").upper()
    if "FSDU" in text or "FSU" in text:
        return "FSDU"
    if "BOLLARD" in text:
        return "BOLLARD"
    if "LAMA" in text:
        return "LAMA"
    if "WOW" in text:
        return "WOW"
    return None


def _sort_secondary_coolers_rows(frame: pd.DataFrame) -> pd.DataFrame:
    if frame.empty or "tier" not in frame.columns or "value" not in frame.columns:
        return frame.reset_index(drop=True)

    out = frame.copy()
    out["value"] = pd.to_numeric(out["value"], errors="coerce")
    out = out.dropna(subset=["tier", "value"])
    if out.empty:
        return out.reset_index(drop=True)

    tier_totals = out.groupby("tier", dropna=False)["value"].sum().sort_values(ascending=False)
    tier_order = {tier_name: idx for idx, tier_name in enumerate(tier_totals.index.tolist())}
    out["_tier_order"] = out["tier"].map(tier_order).fillna(len(tier_order)).astype(int)

    if "period" in out.columns:
        out["_period_order"] = out["period"].astype(str).map(_week_sort_key)
        out = out.sort_values(["_tier_order", "_period_order"], ascending=[True, True], kind="stable")
        out = out.drop(columns=["_period_order"])
    else:
        out = out.sort_values(["_tier_order"], ascending=[True], kind="stable")

    return out.drop(columns=["_tier_order"]).reset_index(drop=True)


def _secondary_coolers_rows(
    *,
    access_token: str,
    config: PowerBIConfig,
    filters: DashboardFilters,
    channel_name: str,
) -> pd.DataFrame:
    if not config.cooler_dataset_id:
        return pd.DataFrame(
            columns=[
                "product",
                "fascia",
                "period",
                "period_label",
                "metric",
                "value",
                "source",
                "chart_group",
                "tier",
                "sku",
                "region",
                "wow_delta",
                "wow_delta_label",
            ]
        )

    filter_tables: list[str] = []
    channel_filter = _treatas_filter([_channel_group_value(channel_name)], "dim_Visits", "Group")
    if channel_filter:
        filter_tables.append(channel_filter)
    report_week = _selected_report_week(
        access_token=access_token, config=config, filters=filters,
        channel_name=channel_name, dataset_id=config.cooler_dataset_id,
    )
    if filters.period and not report_week:
        raise RuntimeError("Cooler calendar has no endpoint for the selected period/year.")
    week_values = []
    if report_week:
        match = WEEK_LABEL_RE.fullmatch(report_week)
        week_values = [f"W{week} {match.group(2)}" for week in range(1, int(match.group(1)) + 1)]
    if week_values:
        week_filter = _treatas_filter(week_values, "dim_Calendar", "Week & Year")
        if week_filter:
            filter_tables.append(week_filter)
    rsm_values = _filter_values(filters.rsm)
    if rsm_values:
        rsm_filter = _treatas_filter(rsm_values, "dim_Visits", "RSM")
        if rsm_filter:
            filter_tables.append(rsm_filter)
    sm_values = _filter_values(filters.sm)
    if sm_values:
        sm_filter = _treatas_filter(sm_values, "dim_Visits", "SM")
        if sm_filter:
            filter_tables.append(sm_filter)
    if filters.badges:
        badge_filter = _treatas_filter(filters.badges, "dim_Visits", "Badge")
        if badge_filter:
            filter_tables.append(badge_filter)

    selected_year = _year_from_filters(filters)
    if selected_year is not None:
        year_filter = _treatas_filter([str(selected_year)], "dim_Calendar", "Year")
        if year_filter:
            filter_tables.append(year_filter)

    filter_clause = _format_filter_clause(filter_tables)
    query = f"""
EVALUATE
FILTER(
    SUMMARIZECOLUMNS(
        'dim_Calendar'[Week & Year],
        'dim_Calendar'[Period Name],
        'dim_CoolerType'[Answer]
        {filter_clause},
        "CoolerCount", COUNTROWS('dim_CoolerType')
    ),
    NOT ISBLANK('dim_CoolerType'[Answer])
)
"""
    raw = execute_dax_query(
        access_token=access_token,
        workspace_id=config.workspace_id,
        dataset_id=config.cooler_dataset_id,
        dax_query=query,
        verify_ssl=config.verify_ssl,
    )
    required = {"Week & Year", "Period Name", "Answer", "CoolerCount"}
    if not _query_columns_present(raw, required, metric="Secondary Coolers"):
        return pd.DataFrame(
            columns=[
                "product",
                "fascia",
                "period",
                "period_label",
                "metric",
                "value",
                "source",
                "chart_group",
                "tier",
                "sku",
                "region",
                "wow_delta",
                "wow_delta_label",
            ]
        )

    tidy = pd.DataFrame(index=raw.index.copy())
    tidy["product"] = pd.Series(pd.NA, index=raw.index, dtype="string")
    tidy["fascia"] = channel_name
    tidy["period"] = raw["Week & Year"].astype(str).map(_normalize_week_label)
    tidy["period_label"] = [
        _period_label_from_parts(period_code=period_code, week_label=week_label)
        for period_code, week_label in zip(raw["Period Name"].astype(str), tidy["period"].astype(str))
    ]
    tidy["metric"] = "Secondary Coolers"
    tidy["value"] = pd.to_numeric(raw["CoolerCount"], errors="coerce")
    tidy["source"] = f"roi-cooler-audit:dim_CoolerType[Answer]:{config.cooler_dataset_id}"
    tidy["chart_group"] = "secondary_coolers_type"
    tidy["tier"] = raw["Answer"].astype("string").str.strip()
    tidy["sku"] = pd.NA
    tidy["region"] = pd.NA
    tidy["wow_delta"] = pd.NA
    tidy["wow_delta_label"] = pd.NA
    tidy = tidy.replace([float("inf"), float("-inf")], pd.NA).dropna(subset=["value", "tier"])
    tidy = tidy[tidy["tier"].astype(str).str.upper().isin({"NONE", "NAN"}) == False]
    if week_values:
        tidy = tidy[tidy["period"].isin(week_values)]
    if tidy.empty:
        return tidy

    if not tidy.empty:
        latest_week = _max_week_label(tidy["period"].dropna().astype(str).tolist())
        if not report_week:
            report_week = latest_week
            selected_year = _week_sort_key(report_week)[0]
            tidy = tidy[tidy["period"].map(_week_sort_key).map(lambda key: key[0]) == selected_year]
        grouped = tidy.groupby(["fascia", "tier"], dropna=False)["value"].sum().reset_index()
        grouped["product"] = pd.NA
        grouped["period"] = report_week or ""
        grouped["period_label"] = f"YTD {selected_year or _week_sort_key(report_week)[0]}"
        grouped["metric"] = "Secondary Coolers"
        grouped["source"] = f"roi-cooler-audit:ytd-secondary-coolers:{config.cooler_dataset_id}"
        grouped["chart_group"] = "secondary_coolers_type"
        grouped["sku"] = pd.NA
        grouped["region"] = pd.NA
        grouped["wow_delta"] = pd.NA
        grouped["wow_delta_label"] = pd.NA
        tidy = grouped

    tidy = _sort_secondary_coolers_rows(tidy)
    return tidy.reset_index(drop=True)


def _activations_rows(
    *,
    access_token: str,
    config: PowerBIConfig,
    filters: DashboardFilters,
    channel_name: str,
) -> pd.DataFrame:
    if not config.activations_dataset_id:
        return pd.DataFrame(columns=[*TIDY_ROW_COLUMNS, "target_value"])
    filter_tables: list[str] = []
    filter_tables.append(_treatas_filter([_coverage_team_value(channel_name)], "d_Reps", "Team"))
    for values, table, column in (
        (filters.rsm, "d_Reps", "RSM"), (filters.sm, "d_Reps", "SM"),
        (filters.badges, "d_Stores", "Badge"), (filters.store_names, "d_Stores", "Store"),
    ):
        clause = _treatas_filter(values, table, column)
        if clause:
            filter_tables.append(clause)
    years: set[str] = set()
    time_pairs: list[str] = []
    time_column = "Week" if filters.week else "Period"
    for label in _normalized_week_values(filters.week) if filters.week else _filter_values(filters.period):
        match = WEEK_LABEL_RE.fullmatch(label) if filters.week else PERIOD_LABEL_RE.fullmatch(label)
        if not match:
            raise RuntimeError(f"Invalid activation time selection: {label}.")
        number, year = match.groups()
        years.add(year)
        time_pairs.append(f"({int(year)}, {int(number)})")
    if time_pairs:
        filter_tables.append(
            "TREATAS({" + ", ".join(time_pairs)
            + f"}}, 'd_Calendar'[Year], 'd_Calendar'[{time_column}])"
        )
        filter_tables.append(_treatas_filter(sorted(years), "d_Features", "Year"))
    campaign = "BRAND_X" if config.reference_profile == "impulse-w37" else "ENERGY"
    if campaign == "BRAND_X":
        filter_tables.append(_treatas_filter([campaign], "d_Features", "Type"))
    else:
        filter_tables.append(
            "FILTER(ALL('d_Features'[Type]), CONTAINSSTRING(UPPER('d_Features'[Type]), \"ENERGY\"))"
        )
    filter_clause = _format_filter_clause(filter_tables)
    query = f"""
EVALUATE
SUMMARIZECOLUMNS(
    'd_Features'[Feature]
    {filter_clause},
    "ActivationCount", [Activations],
    "TargetCount", [Target],
    "ModelCampaignActivations", [Target Activations],
    "WindowStart", MIN('d_Calendar'[Date]),
    "WindowEnd", MAX('d_Calendar'[Date]),
    "WindowWeek", MAXX(
        TOPN(1, 'd_Calendar', 'd_Calendar'[Date], DESC),
        'd_Calendar'[Year Week]
    ),
    "ModelDateStart", [Date Start],
    "ModelDateEnd", [Date End]
)
ORDER BY 'd_Features'[Feature]
"""
    raw = execute_dax_query(
        access_token=access_token,
        workspace_id=config.workspace_id,
        dataset_id=config.activations_dataset_id,
        dax_query=query,
        verify_ssl=config.verify_ssl,
    )
    required = {"Feature", "ActivationCount", "TargetCount", "WindowWeek"}
    if not _query_columns_present(raw, required, metric="Activations"):
        return pd.DataFrame(columns=[*TIDY_ROW_COLUMNS, "target_value"])
    if raw.duplicated(["Feature"]).any():
        raise RuntimeError("Activation query returned duplicate feature totals; campaign targets must not be summed over weekly rows.")
    tidy = pd.DataFrame(index=raw.index)
    tidy["product"] = pd.NA
    tidy["fascia"] = channel_name
    tidy["period"] = raw["WindowWeek"].astype(str).map(_normalize_week_label)
    tidy["period_label"] = _filter_label(filters.period) or _filter_label(filters.week) or "All selected dates"
    tidy["metric"] = "Activations Count"
    tidy["value"] = pd.to_numeric(raw["ActivationCount"], errors="coerce")
    tidy["target_value"] = pd.to_numeric(raw["TargetCount"], errors="coerce")
    tidy["model_campaign_target"] = tidy["target_value"]
    tidy["model_campaign_activations"] = pd.to_numeric(raw.get("ModelCampaignActivations"), errors="coerce")
    tidy["window_start"] = raw.get("WindowStart")
    tidy["window_end"] = raw.get("WindowEnd")
    tidy["model_date_start"] = raw.get("ModelDateStart")
    tidy["model_date_end"] = raw.get("ModelDateEnd")
    tidy["campaign"] = campaign
    tidy["target_scope"] = "model campaign/rep target"
    tidy["source"] = f"roi-activations:f_Activations:[Activations]/[Target]:{campaign}:{config.activations_dataset_id}"
    tidy["chart_group"] = "activations_type"
    tidy["tier"] = raw["Feature"].map(
        lambda feature: _activation_type_from_promo(feature) or str(feature).strip()
    )
    for column in ("sku", "region", "wow_delta", "wow_delta_label"):
        tidy[column] = pd.NA
    tidy = tidy.replace([float("inf"), float("-inf")], pd.NA).dropna(subset=["value"])
    tidy = tidy.reset_index(drop=True)
    activation_diagnostics = [{
        "code": "activation-time-scope-unconfirmed", "status": "unverified",
        "metric": "Activations Count",
        "message": "Numerator uses selected calendar dates; [Target] is the model campaign/rep goal. "
        "[Target Activations] is exposed separately, not substituted for the time-filtered numerator. "
        + ("Exact BRAND_X is selected; BRAND_X AMR is excluded pending scope confirmation." if campaign == "BRAND_X" else
           "Legacy ENERGY family matching is retained."),
    }]
    target_filter_gaps = [
        name for name in ("badges", "store_names") if _filter_values(getattr(filters, name))
    ]
    if target_filter_gaps:
        tidy["target_value"] = pd.NA
        activation_diagnostics.append({
            "code": "activation-target-store-scope-unsupported", "status": "unsupported",
            "metric": "Activations Count", "filters": target_filter_gaps,
            "message": "Activation numerator honors store filters, but f_Targets has no verified store/badge mapping. "
            "target_value is withheld; the native campaign/rep goal remains model_campaign_target for provenance only.",
        })
    tidy.attrs["source_diagnostics"] = activation_diagnostics
    return tidy


def _eposfeed_rows(
    *,
    access_token: str,
    config: PowerBIConfig,
    filters: DashboardFilters,
) -> pd.DataFrame:
    if not config.eposfeed_dataset_id:
        return pd.DataFrame(
            columns=[
                "product",
                "fascia",
                "period",
                "period_label",
                "metric",
                "value",
                "source",
                "chart_group",
                "tier",
                "sku",
                "region",
                "wow_delta",
                "wow_delta_label",
            ]
        )

    filter_tables: list[str] = []
    rtm_values = _filter_values(filters.rtm)
    if rtm_values:
        rtm_filter = _treatas_filter(rtm_values, "Fact_Orders", "RTM")
        if rtm_filter:
            filter_tables.append(rtm_filter)
    rsm_values = _filter_values(filters.rsm)
    if rsm_values:
        rsm_filter = _treatas_filter(rsm_values, "Fact_Orders", "RSM")
        if rsm_filter:
            filter_tables.append(rsm_filter)
    report_week = _selected_report_week(
        access_token=access_token, config=config, filters=filters,
        channel_name=_require_single_channel(filters.channels),
    )
    if filters.period and not report_week:
        raise RuntimeError("Eposfeed report calendar has no endpoint for the selected period/year.")
    if report_week:
        match = WEEK_LABEL_RE.fullmatch(report_week)
        report_number, report_year = int(match.group(1)), int(match.group(2))
        year_filter = f"TREATAS({{{report_year - 1}, {report_year}}}, 'Fact_Orders'[Year])"
        week_filter = _treatas_filter([f"W{week:02d}" for week in range(1, report_number + 1)], "Fact_Orders", "Week #")
        if year_filter:
            filter_tables.append(year_filter)
        if week_filter:
            filter_tables.append(week_filter)

    filter_clause = _format_filter_clause(filter_tables)
    query = f"""
EVALUATE
SUMMARIZECOLUMNS(
    'Fact_Orders'[Year],
    'Fact_Orders'[Week #]
    {filter_clause},
    "Quantity", SUM('Fact_Orders'[Quantity])
)
ORDER BY 'Fact_Orders'[Year], 'Fact_Orders'[Week #]
"""
    raw = execute_dax_query(
        access_token=access_token,
        workspace_id=config.workspace_id,
        dataset_id=config.eposfeed_dataset_id,
        dax_query=query,
        verify_ssl=config.verify_ssl,
    )
    required = {"Year", "Week #", "Quantity"}
    if not _query_columns_present(raw, required, metric="Eposfeed"):
        return pd.DataFrame(
            columns=[
                "product",
                "fascia",
                "period",
                "period_label",
                "metric",
                "value",
                "source",
                "chart_group",
                "tier",
                "sku",
                "region",
                "wow_delta",
                "wow_delta_label",
            ]
        )

    prepared = raw.copy()
    prepared["Year"] = pd.to_numeric(prepared["Year"], errors="coerce")
    prepared["WeekNumber"] = pd.to_numeric(
        prepared["Week #"].astype(str).str.extract(r"(\d+)", expand=False),
        errors="coerce",
    )
    prepared["Quantity"] = pd.to_numeric(prepared["Quantity"], errors="coerce")
    prepared = prepared.dropna(subset=["Year", "WeekNumber", "Quantity"])
    if prepared.empty:
        return pd.DataFrame(
            columns=[
                "product",
                "fascia",
                "period",
                "period_label",
                "metric",
                "value",
                "source",
                "chart_group",
                "tier",
                "sku",
                "region",
                "wow_delta",
                "wow_delta_label",
            ]
        )

    requested_year = _year_from_filters(filters)
    current_year = int(
        report_year if report_week else requested_year if requested_year is not None else prepared["Year"].max()
    )
    prior_year = current_year - 1
    if report_week:
        prepared = prepared[
            prepared["Year"].isin([current_year, prior_year])
            & prepared["WeekNumber"].between(1, report_number)
        ]
    current_rows = prepared[prepared["Year"] == current_year][["WeekNumber", "Quantity"]].copy()
    if current_rows.empty:
        return pd.DataFrame(columns=TIDY_ROW_COLUMNS)
    cutoff_week = int(current_rows["WeekNumber"].max())
    prepared = prepared[prepared["WeekNumber"].between(1, cutoff_week)]
    current_rows = current_rows[current_rows["WeekNumber"] <= cutoff_week]
    prior_rows = prepared[prepared["Year"] == prior_year][["WeekNumber", "Quantity"]].copy()
    current_rows = current_rows.rename(columns={"Quantity": "CurrentQty"})
    prior_rows = prior_rows.rename(columns={"Quantity": "PriorQty"})
    merged = current_rows.merge(prior_rows, on="WeekNumber", how="outer", validate="one_to_one")
    if merged.empty:
        return pd.DataFrame(
            columns=[
                "product",
                "fascia",
                "period",
                "period_label",
                "metric",
                "value",
                "source",
                "chart_group",
                "tier",
                "sku",
                "region",
                "wow_delta",
                "wow_delta_label",
            ]
        )

    merged["WeekNumber"] = merged["WeekNumber"].astype(int)
    merged["period"] = merged["WeekNumber"].map(lambda week_num: f"W{int(week_num)} {current_year}")
    rows: list[dict[str, Any]] = []
    for _, row in merged.iterrows():
        period_text = str(row["period"])
        current_qty = float(row["CurrentQty"]) if pd.notna(row["CurrentQty"]) else None
        prior_qty = float(row["PriorQty"]) if pd.notna(row["PriorQty"]) else None
        quantities = [
            ("Eposfeed Qty Current", current_qty, "Current", "eposfeed_yoy"),
            ("Eposfeed Qty Prior", prior_qty, "Prior", "eposfeed_yoy"),
        ]
        if current_qty is not None and prior_qty is not None and prior_qty > 0:
            quantities.append(("Eposfeed YoY %", (current_qty - prior_qty) / prior_qty, pd.NA, "eposfeed_yoy_pct"))
        for metric, quantity, tier, group in quantities:
            if quantity is None:
                continue
            rows.append(
                {
                    "product": pd.NA,
                    "fascia": "Eposfeed",
                    "period": period_text,
                    "period_label": f"YTD {current_year}",
                    "metric": metric,
                    "value": quantity,
                    "source": f"eposfeed:Fact_Orders[Quantity]:{config.eposfeed_dataset_id}",
                    "chart_group": group,
                    "tier": tier,
                    "as_of_week": f"W{cutoff_week} {current_year}",
                    "sku": pd.NA,
                    "region": pd.NA,
                    "wow_delta": pd.NA,
                    "wow_delta_label": pd.NA,
                }
            )

    tidy = pd.DataFrame(rows)
    if tidy.empty:
        return tidy
    tidy["value"] = pd.to_numeric(tidy["value"], errors="coerce")
    tidy = tidy.dropna(subset=["value"])
    return tidy.reset_index(drop=True)


# Field System cutover: weeks before the cutover stay on the legacy models; later weeks
# come from the Client Availability model (Distribution) and Field System SQL (Share/Cases).
SQL_SHARE_SOURCE = "field-system-sql:Share of Space Q0000000119/Q0000000118:captures-in-week"
SQL_CASES_SOURCE = "field-system-sql:Orders Q0000000110:latest-visit-in-week"
AVAILABILITY_SOURCE = "client-availability-model:[% Availability]"
SQL_UNSUPPORTED_FILTERS = ("rtm", "rbm", "rsm", "sm", "region", "store_names")
SQL_REGION_UNSUPPORTED_FILTERS = ("rtm", "rbm", "rsm", "sm", "store_names")
AVAILABILITY_UNSUPPORTED_FILTERS = ("store_names",)
BRANDD_PRODUCT = "BRANDD"
BRANDD_SOURCE = (
    "brandd-off-licence-universe:flavour captured / off-licence stores "
    "(Field System Q0000000132/Q0000000133 latest check, else last BRANDD-report check)"
)
BRANDD_UNSUPPORTED_FILTERS = SQL_UNSUPPORTED_FILTERS
SQL_COVERAGE_SOURCE = (
    "field-system-sql:Coverage = completed / scheduled Agency calls "
    "(store-days, Complete / Complete + Not Made + Incomplete), period to date"
)
# Agreed 7 October 2026: Coverage = journey-plan stores with a completed call in the last 4 weeks / journey-plan
# stores, every week (PFS visits and Field System calls); never period to date. The old rule is only the fallback
# without a journey plan.
COVERAGE_WINDOW_WEEKS = 4
COVERAGE_4WK_SOURCE = (
    "coverage-4-weeks:journey-plan stores with a completed call in the 4 weeks to the week end "
    "(PFS visits, Field System completed calls) / journey-plan stores"
)
COVERAGE_4WK_METRICS = {
    "stores_visited": "Coverage Stores Visited",
    "total_stores": "Coverage Total Stores",
    "visits": "Coverage Visits",
}
LEGACY_COVERAGE_DISK_MAX_AGE_SECONDS = 24 * 3600
COVERAGE_SUPPORT_METRICS = {
    "completed_visits": "Coverage Visits",
    "scheduled_visits": "Coverage Scheduled Visits",
    "stores_visited": "Coverage Stores Visited",
    "stores_scheduled": "Coverage Total Stores",
}
SQL_COOLERS_SOURCE = (
    "field-system-sql:Q0000000121/Q0000000122 Client secondary coolers in store (latest audit per store)"
)
SQL_POS_SOURCE = "field-system-sql:POS Placement (ROI) new installs"
ACTIVATION_FEATURES_QUERY = """
EVALUATE
SUMMARIZECOLUMNS('d_Features'[Activation Code], 'd_Features'[Type], 'd_Features'[Feature], 'd_Features'[Year])
"""
ACTIVATION_PHOTO_COUNT = 8
ACTIVATION_PHOTO_HOST_SUFFIX = ".blob.core.windows.net"
ACTIVATION_PHOTO_CACHE_DIR = Path(__file__).resolve().parent / "activation-photo-cache"
STORE_TIER_MIX_METRIC = "Store Tier Mix %"
# Bump when a Distribution rule changes so saved week locks are not replayed (the BRANDD rule restates every week).
DISTRIBUTION_RULES_VERSION = (
    "tier3-excludes-brandb-nas-conc-850ml;brandd-off-licence-universe-v2;cooler-size-store-tier-blocks-v1;"
    "legacy-carry-forward-v3-per-product;journey-plan-store-universe-v1;brand-excludes-new-brand_x-multipacks-v1;"
    "availability-roi-audit-project-only-v1;brand-deck-sku-page-average-v1;plain-wow-like-for-like-footnote-v2;"
    "share-captures-in-week-v1;cases-in-week-v1;distribution-4-week-window-v1;"
    "store-tiers-no-later-answers-v1;coverage-4-weeks-stores-visited-v1;same-store-prev-wk-v1;"
    "incomplete-audits-set-aside-v1;record-channels-brand_x-tdr-v1;availability-lr-code-store-key-v1"
)
# Stores with no Field System audit yet keep their last legacy audit (agreed 6 Oct 2026; Impulse store list).
CARRY_FORWARD_CHANNELS = ("Convenience",)
LEGACY_CARRY_TTL_SECONDS = 6 * 3600
LEGACY_CARRY_DISK_MAX_AGE_SECONDS = 7 * 24 * 3600
_LEGACY_CARRY: dict[tuple[str, ...], tuple[float, Any]] = {}
_LEGACY_CARRY_LOCK = threading.Lock()


def _new_source_cutover(config: PowerBIConfig) -> str | None:
    label = _normalize_week_label(config.new_source_cutover_week or "")
    return label if WEEK_LABEL_RE.fullmatch(label) else None


def _is_new_source_week(week: Any, cutover: str | None) -> bool:
    if cutover is None or week is None or (not isinstance(week, str) and pd.isna(week)):
        return False
    label = _normalize_week_label(str(week))
    return bool(WEEK_LABEL_RE.fullmatch(label)) and _week_sort_key(label) >= _week_sort_key(cutover)


def _current_week_label() -> str:
    return sql_source.iso_week_label(date.today())


def latest_complete_week_label(today: date | None = None) -> str:
    """The most recent ISO week that has fully ended (Monday 5 Oct 2026 -> "W40 2026")."""
    current = today or date.today()
    return sql_source.iso_week_label(current - timedelta(days=current.isoweekday()))


def _new_source_weeks(weeks: Iterable[Any], cutover: str | None) -> list[str]:
    """New-source weeks up to the current ISO week (as-of snapshots for future weeks are not real)."""
    latest = _week_sort_key(_current_week_label())
    selected = {_normalize_week_label(str(week)) for week in weeks if _is_new_source_week(week, cutover)}
    return sorted((week for week in selected if _week_sort_key(week) <= latest), key=_week_sort_key)


def _unselected_new_source_weeks(
    *, access_token: str, config: PowerBIConfig, channel_name: str, cutover: str, legacy: pd.DataFrame,
) -> list[str]:
    """No week selected: every report-calendar week from the cutover to today, not only weeks the
    retired legacy model happened to return (legacy Distribution stops at W38)."""
    weeks = set(legacy.get("period", pd.Series(dtype="object")).dropna().astype(str))
    try:
        weeks.update(_report_week_periods(access_token=access_token, config=config, channel_name=channel_name))
    except (RuntimeError, requests.RequestException):
        pass
    return _new_source_weeks(weeks, cutover)


def _drop_new_source_weeks(frame: pd.DataFrame, cutover: str | None) -> pd.DataFrame:
    if frame.empty or "period" not in frame.columns:
        return frame
    return frame[~frame["period"].map(lambda week: _is_new_source_week(week, cutover))].copy()


def _hybrid_diagnostic(code: str, status: str, metric: str, message: str) -> dict[str, Any]:
    return {"code": code, "status": status, "metric": metric, "message": message}


def _cutover_note(metric: str, cutover: str, source: str, weeks: Iterable[str]) -> dict[str, Any]:
    return _hybrid_diagnostic(
        "source-cutover", "unverified", metric,
        f"{', '.join(weeks)} from {source}; earlier weeks stay on the legacy model (cutover {cutover}). "
        "Moves across the cutover compare two systems.",
    )


def _with_source_diagnostics(frame: pd.DataFrame, diagnostics: Iterable[dict[str, Any]]) -> pd.DataFrame:
    out = frame.reset_index(drop=True)
    out.attrs["source_diagnostics"] = list(diagnostics)
    return out


def _call_legacy_rows(
    loader: Any, *, required: bool, diagnostics: list[dict[str, Any]], metric: str, **kwargs: Any
) -> pd.DataFrame:
    """Legacy history is optional once new-source weeks are needed; otherwise errors propagate."""
    try:
        rows = loader(**kwargs)
    except (RuntimeError, requests.RequestException) as error:
        if required or isinstance(error, RegionBridgeError):
            raise
        diagnostics.append(_hybrid_diagnostic(
            "legacy-history-unavailable", "warning", metric,
            f"Legacy weeks before the cutover are unavailable: {error}",
        ))
        return pd.DataFrame(columns=TIDY_ROW_COLUMNS)
    diagnostics.extend(rows.attrs.get("source_diagnostics", []))
    return rows


def _new_source_rows(
    metric: str, filters: DashboardFilters, unsupported_fields: Iterable[str],
    build: Any, diagnostics: list[dict[str, Any]],
) -> pd.DataFrame:
    unsupported = [field for field in unsupported_fields if _filter_values(getattr(filters, field))]
    if unsupported:
        diagnostics.append(_hybrid_diagnostic(
            "new-source-filter-unsupported", "unsupported", metric,
            "Post-cutover weeks omitted: the new data has no mapping for " + ", ".join(unsupported) + " yet.",
        ))
        return pd.DataFrame(columns=TIDY_ROW_COLUMNS)
    try:
        return build()
    except (RuntimeError, requests.RequestException) as error:
        diagnostics.append(_hybrid_diagnostic(
            "new-source-error", "error", metric, f"Post-cutover weeks omitted: {error}",
        ))
        return pd.DataFrame(columns=TIDY_ROW_COLUMNS)


def _report_week_periods(*, access_token: str, config: PowerBIConfig, channel_name: str) -> dict[str, str]:
    pairs = _distribution_calendar_pairs(
        access_token=access_token, config=config, dataset_id=_distribution_dataset_id(config, channel_name),
    )
    return {_normalize_week_label(week): _period_label_from_parts(code, week) for week, code in pairs}


def _period_weeks(week_periods: dict[str, str]) -> dict[str, list[str]]:
    grouped: dict[str, list[str]] = {}
    for week, label in week_periods.items():
        grouped.setdefault(label, []).append(week)
    return {label: sorted(weeks, key=_week_sort_key) for label, weeks in grouped.items()}


def _tdr_stores(
    config: PowerBIConfig, diagnostics: list[dict[str, Any]], metric: str,
) -> journey_plan.TeamStores | None:
    """The journey plan's TDR-team stores: agreed 8 October 2026 (the dashboard's channels), their Field System records
    are TDR, never Impulse or Grocery; the BrandX rep's ROI BrandX Project records are BrandX
    (`sql_source.record_channels`)."""
    try:
        return journey_plan.load_team_stores(journey_plan.TDR_TEAM, config.journey_plan_path or None)
    except journey_plan.JourneyPlanError as error:
        diagnostics.append(_hybrid_diagnostic(
            "tdr-stores-unavailable", "warning", metric,
            f"TDR-team stores unknown ({error}); their Field System records count in their badge's channel.",
        ))
        return None


def _sql_visits(loader: Any, *, config: PowerBIConfig, filters: DashboardFilters, channel_name: str, metric: str,
                diagnostics: list[dict[str, Any]], by_store: bool = False) -> pd.DataFrame:
    """The channel's Field System records; ``by_store`` for store facts (cooler sizes, secondary coolers, BRANDD range),
    which keep every rep's answers (`sql_source.record_channels`)."""
    frame = loader()
    info = sql_source.extract_info(frame)
    if info.get("mode") == "stale-extract":
        diagnostics.append(_hybrid_diagnostic(
            "sql-stale-extract", "warning", metric,
            f"Field System SQL unavailable ({info.get('error', 'unknown error')}); "
            f"using the extract taken {info.get('extracted_at')}.",
        ))
    return sql_source.scope_visits(
        frame, channel_name=channel_name, badges=filters.badges, tdr_stores=_tdr_stores(config, diagnostics, metric),
        by_store=by_store,
    )


def _sort_by_week(frame: pd.DataFrame, keys: Iterable[str] = ()) -> pd.DataFrame:
    if frame.empty:
        return frame.reset_index(drop=True)
    out = frame.copy()
    out["_week_sort"] = out["period"].map(_week_sort_key)
    out = out.sort_values([*keys, "_week_sort"], kind="stable").drop(columns=["_week_sort"])
    return out.reset_index(drop=True)


def _sql_summary_row(*, metric: str, channel_name: str, week: str, period_label: Any,
                     value: float, source: str) -> dict[str, Any]:
    return {
        "product": pd.NA, "fascia": channel_name, "period": week, "period_label": period_label,
        "metric": metric, "value": float(value), "source": source, "chart_group": "summary",
        "tier": pd.NA, "sku": pd.NA, "region": pd.NA, "wow_delta": pd.NA, "wow_delta_label": pd.NA,
    }


def _sql_share_row(snapshot: Any, *, channel_name: str, week: str, period_label: Any) -> dict[str, Any]:
    return {
        **_sql_summary_row(
            metric="Share of Shelf %", channel_name=channel_name, week=week,
            period_label=period_label, value=snapshot.value, source=SQL_SHARE_SOURCE,
        ),
        "numerator": snapshot.numerator, "denominator": snapshot.denominator,
        "model_average": pd.NA, "target_value": pd.NA,
    }


def _share_quality_diagnostic(count: int) -> dict[str, Any]:
    return _hybrid_diagnostic(
        "share-capture-check", "ok", "Share of Shelf %",
        f"{count} capture(s) taken in the week fail the Capture Check (Client facings at or above total, or no total) "
        "and are left out, as the ROI Share of Shelf dashboard does.",
    )


def _legacy_share_week_totals(
    weeks: list[str], *, access_token: str, config: PowerBIConfig, filters: DashboardFilters,
    channel_name: str, channel_badges: list[str], diagnostics: list[dict[str, Any]],
) -> dict[str, tuple[float, float]]:
    """Client and total facings of the captures taken in each legacy week, so a period that straddles the cutover adds
    its weeks before the cutover to its Field System weeks."""
    rows = _call_legacy_rows(
        _share_rows, required=False, diagnostics=diagnostics, metric="Share of Shelf %",
        access_token=access_token, config=config,
        filters=replace(filters, period=(), week=(max(weeks, key=_week_sort_key),)),
        channel_name=channel_name, channel_badges=channel_badges,
    )
    if rows.empty or not {"period", "numerator", "denominator"} <= set(rows.columns):
        return {}
    scoped = rows[rows["period"].isin(weeks)]
    return {
        str(week): (float(pd.to_numeric(part["numerator"], errors="coerce").sum()),
                    float(pd.to_numeric(part["denominator"], errors="coerce").sum()))
        for week, part in scoped.groupby("period")
    }


def _coverage_universe(config: PowerBIConfig, channel_name: str) -> journey_plan.StoreUniverse | None:
    """The channel team's journey-plan stores (the Coverage denominator); None without a journey plan."""
    try:
        return journey_plan.load_universe(channel_name, config.journey_plan_path or None)
    except journey_plan.JourneyPlanError:
        return None


def _coverage_store_refs(universe: journey_plan.StoreUniverse, filters: DashboardFilters) -> set[str]:
    """Journey-plan stores (PFS refs) in the selected hierarchy and badges."""
    rsm_values = list(_filter_values(filters.rsm))
    if _filter_values(filters.region):
        region_rsms = availability_source.rsms_for_regions(_filter_values(filters.region))
        if rsm_values:
            wanted = {carry_forward._key(value) for value in region_rsms}
            rsm_values = [value for value in rsm_values if carry_forward._key(value) in wanted]
        else:
            rsm_values = region_rsms
        if not rsm_values:
            return set()
    scoped = carry_forward.filtered_population(universe.stores, {
        "rtm": _filter_values(filters.rtm), "rbm": _filter_values(filters.rbm), "rsm": rsm_values,
        "sm": _filter_values(filters.sm), "badges": _filter_values(filters.badges),
    })
    return {journey_plan.normalize_pfs(ref) for ref in scoped["Pfs"]} - {""}


def _legacy_coverage_visit_days(
    *, access_token: str, config: PowerBIConfig, channel_name: str, since: date,
) -> pd.DataFrame:
    """PFS calls from the legacy Coverage model since ``since``: one row per store (PFS ref) and day.
    the previous field system stopped at the cutover, so the extract is kept on disk for a day."""
    team = _coverage_team_value(channel_name)
    query = f"""
EVALUATE
SUMMARIZECOLUMNS(
    'fact_Visits'[Store_Ref], 'fact_Visits'[Date],
    TREATAS({{"{team}"}}, 'fact_Visits'[TEAM]),
    FILTER(ALL('dim_Calendar'[Date]), 'dim_Calendar'[Date] >= DATE({since.year}, {since.month}, {since.day}))
)
"""
    digest = hashlib.sha256(f"{config.workspace_id}|{config.coverage_dataset_id}|{query}".encode()).hexdigest()[:16]
    path = Path(sql_source.EXTRACT_CACHE_DIR) / f"legacy-coverage-visits-{digest}.pkl"
    raw = None
    if path.exists() and time.time() - path.stat().st_mtime < LEGACY_COVERAGE_DISK_MAX_AGE_SECONDS:
        try:
            raw = pd.read_pickle(path)
        except (OSError, ValueError, EOFError):
            raw = None
    if raw is None:
        raw = execute_dax_query(
            access_token=access_token, workspace_id=config.workspace_id, dataset_id=config.coverage_dataset_id,
            dax_query=query, verify_ssl=config.verify_ssl,
        )
        if raw.shape[1] < 2:
            raise RuntimeError("The legacy Coverage model returned no store visits.")
        raw = raw.iloc[:, :2].set_axis(["Store_Ref", "Date"], axis=1).reset_index(drop=True)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_suffix(".tmp")
            raw.to_pickle(temporary)
            temporary.replace(path)
        except OSError:
            pass
    dates = pd.to_datetime(raw["Date"], errors="coerce")
    if getattr(dates.dt, "tz", None) is not None:
        dates = dates.dt.tz_localize(None)
    frame = pd.DataFrame({"pfs": raw["Store_Ref"].map(journey_plan.normalize_pfs), "visit_date": dates.dt.date})
    frame = frame.dropna(subset=["visit_date"])
    return frame[frame["pfs"] != ""].reset_index(drop=True)


def _rm_completed_visit_days(visits: pd.DataFrame, universe: journey_plan.StoreUniverse) -> pd.DataFrame:
    """Field System completed calls as (PFS ref, day): the store's PFS ref, else its LR code on the journey plan."""
    if visits.empty:
        return pd.DataFrame(columns=["pfs", "visit_date"])
    blank = {"", "NA", "<NA>", "NAN", "NONE"}
    done = visits[visits["status"].astype("string").str.strip() == "Complete"]
    lr_to_pfs = {
        journey_plan.normalize_pfs(lr): journey_plan.normalize_pfs(pfs)
        for lr, pfs in zip(universe.stores.get("LR_Code", pd.Series(dtype="object")), universe.stores["Pfs"])
        if journey_plan.normalize_pfs(lr) not in blank
    }
    pfs = (done["pfs_ref"] if "pfs_ref" in done else pd.Series("", index=done.index)).map(journey_plan.normalize_pfs)
    pfs = pfs.where(~pfs.isin(blank), "")
    by_lr = done["lr_code"].map(lambda value: lr_to_pfs.get(journey_plan.normalize_pfs(value), ""))
    return pd.DataFrame({"pfs": pfs.where(pfs != "", by_lr), "visit_date": done["visit_date"]})


def _four_week_coverage_rows(
    *, access_token: str, config: PowerBIConfig, filters: DashboardFilters, channel_name: str,
    universe: journey_plan.StoreUniverse, outputs: list[tuple[str, Any, date, str]],
    diagnostics: list[dict[str, Any]],
) -> pd.DataFrame:
    """Coverage rows for (week, period label, as-of date, source) outputs: journey-plan stores with a completed call in
    the 4 ISO weeks to the as-of date, PFS visits before the cutover and Field System calls from it."""
    if not outputs:
        return pd.DataFrame(columns=TIDY_ROW_COLUMNS)
    days = 7 * COVERAGE_WINDOW_WEEKS
    cutover = _new_source_cutover(config)
    switch = sql_source.iso_week_end(cutover) - timedelta(days=6) if cutover else None
    earliest = min(as_of for _, _, as_of, _ in outputs) - timedelta(days=days - 1)
    latest = max(as_of for _, _, as_of, _ in outputs)
    frames: list[pd.DataFrame] = []
    legacy_ok = rm_ok = True
    if switch is None or earliest < switch:
        try:
            frames.append(_legacy_coverage_visit_days(
                access_token=access_token, config=config, channel_name=channel_name, since=earliest,
            ))
        except (RuntimeError, requests.RequestException, ValueError) as error:
            legacy_ok = False
            diagnostics.append(_hybrid_diagnostic(
                "coverage-pfs-visits-unavailable", "error", "Coverage %",
                f"PFS visits unavailable ({error}); weeks whose last 4 weeks include PFS weeks are left out.",
            ))
    if switch is not None and latest >= switch:
        try:
            visits = _sql_visits(sql_source.load_scheduled_visits, config=config, filters=filters, channel_name=channel_name,
                                 metric="Coverage %", diagnostics=diagnostics)
            frames.append(_rm_completed_visit_days(visits, universe))
        except (RuntimeError, requests.RequestException) as error:
            rm_ok = False
            diagnostics.append(_hybrid_diagnostic(
                "new-source-error", "error", "Coverage %",
                f"Field System calls unavailable ({error}); weeks from the cutover are left out.",
            ))
    calls = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=["pfs", "visit_date"])
    refs = _coverage_store_refs(universe, filters)
    rows: list[dict[str, Any]] = []
    for week, label, as_of, source in outputs:
        start = as_of - timedelta(days=days - 1)
        if (not legacy_ok and (switch is None or start < switch)) or (not rm_ok and as_of >= switch):
            continue
        snapshot = sql_source.rolling_coverage(calls, refs, as_of, weeks=COVERAGE_WINDOW_WEEKS)
        if snapshot.value is None:
            continue
        rows.append(_sql_summary_row(metric="Coverage %", channel_name=channel_name, week=week,
                                     period_label=label, value=snapshot.value, source=source))
        rows.extend(
            _sql_summary_row(metric=metric, channel_name=channel_name, week=week, period_label=label,
                             value=getattr(snapshot, field), source=source)
            for field, metric in COVERAGE_4WK_METRICS.items()
        )
    diagnostics.append(_hybrid_diagnostic(
        "coverage-4-weeks", "ok", "Coverage %",
        f"Coverage = journey-plan stores with a completed call in the last {COVERAGE_WINDOW_WEEKS} weeks / "
        f"{universe.summary()}" + (f"; PFS visits before {cutover}, Field System calls from it" if cutover else "")
        + ". Never period to date.",
    ))
    return pd.DataFrame(rows, columns=None if rows else TIDY_ROW_COLUMNS)


def _four_week_coverage(
    *, access_token: str, config: PowerBIConfig, filters: DashboardFilters, channel_name: str,
    universe: journey_plan.StoreUniverse,
) -> pd.DataFrame:
    """Coverage for the selected weeks (and the week before each), the selected periods (as of each period's last
    complete week) or, with nothing selected, the trend window to the last complete week."""
    diagnostics: list[dict[str, Any]] = []
    week_periods = _report_week_periods(access_token=access_token, config=config, channel_name=channel_name)
    latest = latest_complete_week_label()
    outputs: list[tuple[str, Any, date, str]] = []
    if filters.period and not filters.week:
        periods = _period_weeks(week_periods)
        selected = list(_filter_values(filters.period))
        labels = _period_labels_for_comparison(filters)
        groups = (
            [(label, [label]) for label in sorted(labels, key=_period_sort_key)]
            if len(selected) == 1 else [(_filter_label(filters.period), selected)]
        )
        for output_label, members in groups:
            ends = [periods[member][-1] for member in members if periods.get(member)]
            if not ends:
                continue
            end_week = max(ends, key=_week_sort_key)
            as_of_week = min(end_week, latest, key=_week_sort_key)
            outputs.append((end_week, output_label, sql_source.iso_week_end(as_of_week),
                            f"{COVERAGE_4WK_SOURCE}:period"))
    else:
        weeks = (
            _weeks_with_predecessors(filters.week) if filters.week
            else _calendar_week_window(latest, _history_week_count(config))
        )
        outputs = [
            (week, week_periods.get(week, pd.NA), sql_source.iso_week_end(week), COVERAGE_4WK_SOURCE)
            for week in weeks if _week_sort_key(week) <= _week_sort_key(_current_week_label())
        ]
    rows = _four_week_coverage_rows(
        access_token=access_token, config=config, filters=filters, channel_name=channel_name, universe=universe,
        outputs=outputs, diagnostics=diagnostics,
    )
    if not rows.empty:
        rows = _sort_by_week(rows, ["fascia", "metric"])
    return _with_source_diagnostics(rows, diagnostics)


def _coverage_period_to_date(
    week: str, *, week_periods: dict[str, str], periods: dict[str, list[str]], cutover: str,
) -> list[str]:
    """Weeks of ``week``'s report period up to ``week``, from the cutover (earlier weeks are another system)."""
    label = week_periods.get(week)
    members = periods.get(label, []) if label else []
    to_date = [
        member for member in members
        if _is_new_source_week(member, cutover) and _week_sort_key(member) <= _week_sort_key(week)
    ]
    return to_date or [week]


def _sql_coverage_rows(
    snapshot: sql_source.CoverageSnapshot, *, channel_name: str, week: str, period_label: Any, source: str,
) -> list[dict[str, Any]]:
    if snapshot.value is None:
        return []
    return [
        _sql_summary_row(metric="Coverage %", channel_name=channel_name, week=week,
                         period_label=period_label, value=snapshot.value, source=source),
        *(
            _sql_summary_row(metric=metric, channel_name=channel_name, week=week, period_label=period_label,
                             value=getattr(snapshot, field), source=source)
            for field, metric in COVERAGE_SUPPORT_METRICS.items()
        ),
    ]


def _hybrid_coverage_rows(
    *, access_token: str, config: PowerBIConfig, filters: DashboardFilters,
    channel_name: str, channel_badges: list[str],
) -> pd.DataFrame:
    kwargs = dict(access_token=access_token, config=config, filters=filters,
                  channel_name=channel_name, channel_badges=channel_badges)
    universe = _coverage_universe(config, channel_name)
    if universe is not None and not _filter_values(filters.store_names):
        return _four_week_coverage(
            access_token=access_token, config=config, filters=filters, channel_name=channel_name, universe=universe,
        )
    cutover = _new_source_cutover(config)
    if cutover is None:
        return _coverage_rows(**kwargs)
    if filters.period and not filters.week:
        return _hybrid_coverage_period_rows(cutover=cutover, **kwargs)
    planned = _new_source_weeks(_weeks_with_predecessors(filters.week), cutover) if filters.week else []
    diagnostics: list[dict[str, Any]] = []
    legacy = _call_legacy_rows(_coverage_rows, required=not planned, diagnostics=diagnostics,
                               metric="Coverage %", **kwargs)
    new_weeks = planned if filters.week else _unselected_new_source_weeks(
        access_token=access_token, config=config, channel_name=channel_name, cutover=cutover, legacy=legacy,
    )
    if not new_weeks:
        return legacy

    def build() -> pd.DataFrame:
        visits = _sql_visits(sql_source.load_scheduled_visits, config=config, filters=filters, channel_name=channel_name,
                             metric="Coverage %", diagnostics=diagnostics)
        week_periods = _report_week_periods(access_token=access_token, config=config, channel_name=channel_name)
        periods = _period_weeks(week_periods)
        rows: list[dict[str, Any]] = []
        for week in new_weeks:
            to_date = _coverage_period_to_date(week, week_periods=week_periods, periods=periods, cutover=cutover)
            rows.extend(_sql_coverage_rows(
                sql_source.coverage_snapshot(visits, to_date), channel_name=channel_name, week=week,
                period_label=week_periods.get(week, pd.NA), source=SQL_COVERAGE_SOURCE,
            ))
        diagnostics.append(_cutover_note("Coverage %", cutover, "Field System SQL", new_weeks))
        return pd.DataFrame(rows)

    new_rows = _new_source_rows("Coverage %", filters, SQL_UNSUPPORTED_FILTERS, build, diagnostics)
    merged = _sort_by_week(
        _concat_tidy_frames([_drop_new_source_weeks(legacy, cutover), new_rows]), ["fascia", "metric"],
    )
    _require_weekly_grain(merged, ["fascia", "metric"], metric="Coverage summary")
    return _with_source_diagnostics(merged, diagnostics)


def _hybrid_coverage_period_rows(
    *, cutover: str, access_token: str, config: PowerBIConfig, filters: DashboardFilters,
    channel_name: str, channel_badges: list[str],
) -> pd.DataFrame:
    kwargs = dict(access_token=access_token, config=config, filters=filters,
                  channel_name=channel_name, channel_badges=channel_badges)
    week_periods = _report_week_periods(access_token=access_token, config=config, channel_name=channel_name)
    periods = _period_weeks(week_periods)
    labels = _period_labels_for_comparison(filters)
    plans = {label: _new_source_weeks(periods.get(label, []), cutover) for label in labels}
    plans = {label: weeks for label, weeks in plans.items() if weeks}
    if not plans:
        return _coverage_rows(**kwargs)
    diagnostics: list[dict[str, Any]] = []
    legacy = _call_legacy_rows(_coverage_rows, required=False, diagnostics=diagnostics,
                               metric="Coverage %", **kwargs)
    selected = list(_filter_values(filters.period))
    groups = (
        [(label, [label]) for label in sorted(labels, key=_period_sort_key)]
        if len(selected) == 1 else [(_filter_label(filters.period), selected)]
    )
    replaced = {output for output, members in groups if any(member in plans for member in members)}

    def build() -> pd.DataFrame:
        visits = _sql_visits(sql_source.load_scheduled_visits, config=config, filters=filters, channel_name=channel_name,
                             metric="Coverage %", diagnostics=diagnostics)
        rows: list[dict[str, Any]] = []
        for output_label, members in groups:
            weeks = sorted({week for member in members for week in plans.get(member, [])}, key=_week_sort_key)
            if not weeks:
                continue
            # Period rows sit on the period-end week so period snapshots resolve them like other metrics.
            end_week = max((periods[member][-1] for member in members if periods.get(member)), key=_week_sort_key)
            rows.extend(_sql_coverage_rows(
                sql_source.coverage_snapshot(visits, weeks), channel_name=channel_name, week=end_week,
                period_label=output_label, source=f"{SQL_COVERAGE_SOURCE}:period",
            ))
        diagnostics.append(_cutover_note(
            "Coverage %", cutover, "Field System SQL",
            sorted({week for weeks in plans.values() for week in weeks}, key=_week_sort_key),
        ))
        return pd.DataFrame(rows)

    new_rows = _new_source_rows("Coverage %", filters, SQL_UNSUPPORTED_FILTERS, build, diagnostics)
    kept = legacy[~legacy["period_label"].isin(replaced)] if not legacy.empty else legacy
    return _with_source_diagnostics(_concat_tidy_frames([kept, new_rows]), diagnostics)


def _hybrid_share_rows(
    *, access_token: str, config: PowerBIConfig, filters: DashboardFilters,
    channel_name: str, channel_badges: list[str],
) -> pd.DataFrame:
    kwargs = dict(access_token=access_token, config=config, filters=filters,
                  channel_name=channel_name, channel_badges=channel_badges)
    cutover = _new_source_cutover(config)
    if cutover is None:
        return _share_rows(**kwargs)
    if filters.period:
        return _hybrid_share_period_rows(cutover=cutover, **kwargs)
    planned = (
        _new_source_weeks(_distribution_week_values_for_query(filters, max_weeks=_history_week_count(config)), cutover)
        if filters.week else []
    )
    diagnostics: list[dict[str, Any]] = []
    legacy = _call_legacy_rows(_share_rows, required=not planned, diagnostics=diagnostics,
                               metric="Share of Shelf %", **kwargs)
    new_weeks = planned if filters.week else _unselected_new_source_weeks(
        access_token=access_token, config=config, channel_name=channel_name, cutover=cutover, legacy=legacy,
    )
    if not new_weeks:
        return legacy

    def build() -> pd.DataFrame:
        visits = _sql_visits(sql_source.load_share_visits, config=config, filters=filters, channel_name=channel_name,
                             metric="Share of Shelf %", diagnostics=diagnostics)
        week_periods = _report_week_periods(access_token=access_token, config=config, channel_name=channel_name)
        rows, faulty = [], 0
        for week in new_weeks:
            snapshot = sql_source.share_snapshot(visits, sql_source.iso_week_end(week))
            if snapshot.value is None:
                continue
            faulty = max(faulty, snapshot.faulty_captures)
            rows.append(_sql_share_row(snapshot, channel_name=channel_name, week=week,
                                       period_label=week_periods.get(week, pd.NA)))
        if faulty:
            diagnostics.append(_share_quality_diagnostic(faulty))
        diagnostics.append(_cutover_note("Share of Shelf %", cutover, "Field System SQL", new_weeks))
        return pd.DataFrame(rows)

    new_rows = _new_source_rows("Share of Shelf %", filters, SQL_UNSUPPORTED_FILTERS, build, diagnostics)
    merged = _sort_by_week(_concat_tidy_frames([_drop_new_source_weeks(legacy, cutover), new_rows]), ["fascia"])
    _require_weekly_grain(merged, ["fascia"], metric="Share of Shelf")
    return _with_source_diagnostics(merged, diagnostics)


def _hybrid_share_period_rows(
    *, cutover: str, access_token: str, config: PowerBIConfig, filters: DashboardFilters,
    channel_name: str, channel_badges: list[str],
) -> pd.DataFrame:
    kwargs = dict(access_token=access_token, config=config, filters=filters,
                  channel_name=channel_name, channel_badges=channel_badges)
    week_periods = _report_week_periods(access_token=access_token, config=config, channel_name=channel_name)
    periods = _period_weeks(week_periods)
    current_key = _week_sort_key(_current_week_label())
    previous_label_for: dict[str, str] = {}
    plans: list[tuple[str, str, str, str]] = []
    for selected in _filter_values(filters.period):
        weeks = periods.get(selected, [])
        if not weeks:
            continue
        endpoints = [("current", selected, weeks)]
        previous_week = _previous_week_label(weeks[0])
        previous_label = week_periods.get(previous_week) if previous_week else None
        if previous_label and periods.get(previous_label):
            previous_label_for[selected] = previous_label
            endpoints.append(("previous", previous_label, periods[previous_label]))
        for role, label, label_weeks in endpoints:
            if _is_new_source_week(label_weeks[-1], cutover) and _week_sort_key(label_weeks[0]) <= current_key:
                plans.append((selected, role, label, tuple(label_weeks)))
    diagnostics: list[dict[str, Any]] = []
    legacy = _call_legacy_rows(_share_rows, required=not plans, diagnostics=diagnostics,
                               metric="Share of Shelf %", **kwargs)
    if not plans:
        return legacy
    rows = legacy.copy()
    for column in ("comparison_role", "comparison_for"):
        if column not in rows.columns:
            rows[column] = pd.Series(dtype="object")
    for selected, role, _, _ in plans:
        rows = rows[~((rows["comparison_for"] == selected) & (rows["comparison_role"] == role))]

    def build() -> pd.DataFrame:
        visits = _sql_visits(sql_source.load_share_visits, config=config, filters=filters, channel_name=channel_name,
                             metric="Share of Shelf %", diagnostics=diagnostics)
        # The captures taken in the period: Field System from the cutover, plus the legacy captures of any earlier weeks.
        legacy_weeks = sorted(
            {week for *_, weeks in plans for week in weeks if not _is_new_source_week(week, cutover)}, key=_week_sort_key,
        )
        legacy_totals = _legacy_share_week_totals(legacy_weeks, diagnostics=diagnostics, **kwargs) if legacy_weeks else {}
        replacements = []
        for selected, role, label, weeks in plans:
            new_weeks = [week for week in weeks if _is_new_source_week(week, cutover)]
            snapshot = sql_source.share_snapshot(
                visits, sql_source.iso_week_end(weeks[-1]), start=sql_source.iso_week_start(new_weeks[0]),
            )
            earlier = [legacy_totals.get(week, (0.0, 0.0)) for week in weeks if week not in new_weeks]
            snapshot = replace(
                snapshot, numerator=snapshot.numerator + sum(part[0] for part in earlier),
                denominator=snapshot.denominator + sum(part[1] for part in earlier),
            )
            if snapshot.value is None:
                continue
            replacements.append({
                **_sql_share_row(snapshot, channel_name=channel_name, week=weeks[-1], period_label=label),
                "source": f"{SQL_SHARE_SOURCE}:period" + ("+legacy-weeks" if earlier else ""),
                "comparison_role": role, "comparison_for": selected, "as_of_date": pd.Timestamp(snapshot.as_of),
            })
        diagnostics.append(_cutover_note(
            "Share of Shelf %", cutover, "Field System SQL", sorted({plan[3][-1] for plan in plans}, key=_week_sort_key),
        ))
        return pd.DataFrame(replacements)

    new_rows = _new_source_rows("Share of Shelf %", filters, SQL_UNSUPPORTED_FILTERS, build, diagnostics)
    merged = _concat_tidy_frames([rows, new_rows])
    if merged.empty:
        return _with_source_diagnostics(merged, diagnostics)
    value_by_label = (
        merged.assign(_value=pd.to_numeric(merged["value"], errors="coerce"))
        .groupby("period_label")["_value"].first()
    )
    deltas = []
    for _, row in merged.iterrows():
        previous = value_by_label.get(previous_label_for.get(str(row["comparison_for"]), ""), float("nan"))
        value = pd.to_numeric(pd.Series([row["value"]]), errors="coerce").iloc[0]
        deltas.append(value - previous if row["comparison_role"] == "current" else float("nan"))
    merged["wow_delta"] = deltas
    merged["wow_delta_label"] = merged["wow_delta"].map(_format_delta_pp)
    merged = merged.sort_values("comparison_role").drop_duplicates(["period_label"], keep="first")
    return _with_source_diagnostics(merged, diagnostics)


def _sql_cases_weekly_rows(
    *, weeks: list[str], week_periods: dict[str, str], config: PowerBIConfig, filters: DashboardFilters,
    channel_name: str, diagnostics: list[dict[str, Any]],
) -> pd.DataFrame:
    visits = _sql_visits(sql_source.load_order_visits, config=config, filters=filters, channel_name=channel_name,
                         metric="Cases Transferred", diagnostics=diagnostics)
    rows = []
    for week in weeks:
        snapshot = sql_source.cases_snapshot(visits, sql_source.iso_week_end(week))
        if snapshot.stores == 0:
            continue
        rows.append(_sql_summary_row(
            metric="Cases Transferred", channel_name=channel_name, week=week,
            period_label=week_periods.get(week, pd.NA), value=snapshot.total, source=SQL_CASES_SOURCE,
        ))
    return pd.DataFrame(rows)


def _hybrid_cases_rows(
    *, access_token: str, config: PowerBIConfig, filters: DashboardFilters,
    channel_name: str, channel_badges: list[str],
) -> pd.DataFrame:
    kwargs = dict(access_token=access_token, config=config, filters=filters,
                  channel_name=channel_name, channel_badges=channel_badges)
    cutover = _new_source_cutover(config)
    if cutover is None:
        return _cases_rows(**kwargs)
    if filters.period and not filters.week:
        return _hybrid_cases_period_rows(cutover=cutover, **kwargs)
    planned = _new_source_weeks(_weeks_with_predecessors(filters.week), cutover) if filters.week else []
    diagnostics: list[dict[str, Any]] = []
    legacy = _call_legacy_rows(_cases_rows, required=not planned, diagnostics=diagnostics,
                               metric="Cases Transferred", **kwargs)
    new_weeks = planned if filters.week else _unselected_new_source_weeks(
        access_token=access_token, config=config, channel_name=channel_name, cutover=cutover, legacy=legacy,
    )
    if not new_weeks:
        return legacy

    def build() -> pd.DataFrame:
        week_periods = _report_week_periods(access_token=access_token, config=config, channel_name=channel_name)
        frame = _sql_cases_weekly_rows(weeks=new_weeks, week_periods=week_periods, config=config, filters=filters,
                                       channel_name=channel_name, diagnostics=diagnostics)
        diagnostics.append(_cutover_note("Cases Transferred", cutover, "Field System SQL", new_weeks))
        return frame

    new_rows = _new_source_rows("Cases Transferred", filters, SQL_UNSUPPORTED_FILTERS, build, diagnostics)
    merged = _sort_by_week(_concat_tidy_frames([_drop_new_source_weeks(legacy, cutover), new_rows]), ["fascia"])
    _require_weekly_grain(merged, ["fascia"], metric="Cases summary")
    return _with_source_diagnostics(merged, diagnostics)


def _hybrid_cases_period_rows(
    *, cutover: str, access_token: str, config: PowerBIConfig, filters: DashboardFilters,
    channel_name: str, channel_badges: list[str],
) -> pd.DataFrame:
    kwargs = dict(access_token=access_token, config=config, filters=filters,
                  channel_name=channel_name, channel_badges=channel_badges)
    week_periods = _report_week_periods(access_token=access_token, config=config, channel_name=channel_name)
    periods = _period_weeks(week_periods)
    labels = _period_labels_for_comparison(filters)
    all_weeks = sorted({week for label in labels for week in periods.get(label, [])}, key=_week_sort_key)
    new_weeks = _new_source_weeks(all_weeks, cutover)
    if not new_weeks:
        return _cases_rows(**kwargs)
    diagnostics: list[dict[str, Any]] = []
    legacy_weeks = [week for week in all_weeks if not _is_new_source_week(week, cutover)]
    frames: list[pd.DataFrame] = []
    if legacy_weeks:
        legacy = _call_legacy_rows(
            _cases_rows, required=False, diagnostics=diagnostics, metric="Cases Transferred",
            **{**kwargs, "filters": replace(filters, period=(), week=tuple(legacy_weeks))},
        )
        if not legacy.empty:
            frames.append(legacy[legacy["period"].isin(legacy_weeks)])

    def build() -> pd.DataFrame:
        frame = _sql_cases_weekly_rows(weeks=new_weeks, week_periods=week_periods, config=config, filters=filters,
                                       channel_name=channel_name, diagnostics=diagnostics)
        diagnostics.append(_cutover_note("Cases Transferred", cutover, "Field System SQL", new_weeks))
        return frame

    frames.append(_new_source_rows("Cases Transferred", filters, SQL_UNSUPPORTED_FILTERS, build, diagnostics))
    weekly = _concat_tidy_frames(frames)
    selected = list(_filter_values(filters.period))
    groups = (
        [(label, [label]) for label in sorted(labels, key=_period_sort_key)]
        if len(selected) == 1 else [(_filter_label(filters.period), selected)]
    )
    rows = []
    for output_label, members in groups:
        frame = weekly[weekly["period_label"].isin(members)] if not weekly.empty else weekly
        if frame.empty:
            continue
        rows.append(_sql_summary_row(
            metric="Cases Transferred", channel_name=channel_name,
            week=_max_week_label(frame["period"].dropna().astype(str).tolist()), period_label=output_label,
            value=float(pd.to_numeric(frame["value"], errors="coerce").sum()),
            source="hybrid-cases-latest-as-of:period-aggregate:legacy+field-system-sql",
        ))
    return _with_source_diagnostics(pd.DataFrame(rows, columns=TIDY_ROW_COLUMNS), diagnostics)


def _trend_week_number(value: Any) -> int | None:
    match = re.fullmatch(r"W(\d{1,2})", str(value).strip())
    return int(match.group(1)) if match else None


def _hybrid_cases_detail_rows(
    *, access_token: str, config: PowerBIConfig, filters: DashboardFilters,
    channel_name: str, channel_badges: list[str],
) -> pd.DataFrame:
    kwargs = dict(access_token=access_token, config=config, filters=filters,
                  channel_name=channel_name, channel_badges=channel_badges)
    cutover = _new_source_cutover(config)
    if cutover is None or channel_name != CHANNEL_CONVENIENCE:
        return _cases_detail_rows(**kwargs)
    week_periods: dict[str, str] | None = None
    anchor: str | None = None
    if filters.week:
        anchor = _max_week_label(_normalized_week_values(filters.week))
    elif filters.period:
        week_periods = _report_week_periods(access_token=access_token, config=config, channel_name=channel_name)
        periods = _period_weeks(week_periods)
        ends = [periods[label][-1] for label in _filter_values(filters.period) if periods.get(label)]
        anchor = _max_week_label(ends) if ends else None
    needs_new = anchor is not None and _is_new_source_week(anchor, cutover)
    diagnostics: list[dict[str, Any]] = []
    legacy = _call_legacy_rows(_cases_detail_rows, required=not needs_new, diagnostics=diagnostics,
                               metric="Cases Detail", **kwargs)
    if anchor is None and not legacy.empty:
        top = legacy[legacy["chart_group"] == "cases_top_suppliers"]
        anchor = _max_week_label(top["period"].dropna().astype(str).tolist()) if not top.empty else None
        needs_new = anchor is not None and _is_new_source_week(anchor, cutover)
    if not needs_new:
        return legacy
    anchor_year = _week_sort_key(anchor)[0]
    visible = [week for week in _calendar_week_window(anchor, 15) if _week_sort_key(week)[0] == anchor_year]
    trend_weeks = _new_source_weeks(visible, cutover)
    replaced = {_week_sort_key(week)[1] for week in trend_weeks}
    kept = legacy[legacy["chart_group"] != "cases_top_suppliers"].copy() if not legacy.empty else legacy
    if not kept.empty:
        stale = (
            (kept["chart_group"] == "cases_rest_of_trade_trend")
            & (kept["tier"].astype(str) == str(anchor_year))
            & kept["period"].map(lambda value: _trend_week_number(value) in replaced)
        )
        kept = kept[~stale]

    def build() -> pd.DataFrame:
        periods_by_week = week_periods or _report_week_periods(
            access_token=access_token, config=config, channel_name=channel_name,
        )
        visits = _sql_visits(sql_source.load_order_visits, config=config, filters=filters, channel_name=channel_name,
                             metric="Cases Detail", diagnostics=diagnostics)
        snapshot = sql_source.cases_snapshot(visits, sql_source.iso_week_end(anchor))
        top_suppliers = sorted(
            ((supplier, value) for supplier, value in snapshot.by_supplier.items()
             if normalize_supplier_key(supplier) in IMPULSE_TOP_CASES_SUPPLIER_KEYS),
            key=lambda item: (-item[1], item[0]),
        )
        rows = [
            {
                **_sql_summary_row(
                    metric="Cases Transferred", channel_name=channel_name, week=anchor,
                    period_label=periods_by_week.get(anchor, pd.NA), value=value,
                    source=f"{SQL_CASES_SOURCE}:supplier-snapshot",
                ),
                "chart_group": "cases_top_suppliers", "supplier": supplier,
            }
            for supplier, value in top_suppliers
        ]
        for week in trend_weeks:
            weekly = sql_source.cases_snapshot(visits, sql_source.iso_week_end(week))
            rest_of_trade = sum(
                value for supplier, value in weekly.by_supplier.items()
                if normalize_supplier_key(supplier) not in IMPULSE_TOP_CASES_SUPPLIER_KEYS
            )
            rows.append({
                **_sql_summary_row(
                    metric="Cases Transferred", channel_name=channel_name,
                    week=f"W{_week_sort_key(week)[1]}", period_label=periods_by_week.get(week, pd.NA),
                    value=rest_of_trade, source=f"{SQL_CASES_SOURCE}:rest-of-trade-history",
                ),
                "chart_group": "cases_rest_of_trade_trend", "tier": str(anchor_year), "supplier": pd.NA,
            })
        diagnostics.append(_cutover_note(
            "Cases Detail", cutover, "Field System SQL", sorted({anchor, *trend_weeks}, key=_week_sort_key),
        ))
        return pd.DataFrame(rows)

    new_rows = _new_source_rows("Cases Detail", filters, SQL_UNSUPPORTED_FILTERS, build, diagnostics)
    merged = _concat_tidy_frames([kept, new_rows])
    if not merged.empty:
        is_top = merged["chart_group"] == "cases_top_suppliers"
        top_rows = merged[is_top].sort_values(["value", "supplier"], ascending=[False, True], kind="stable")
        trend = merged[~is_top].copy()
        trend["_year"] = pd.to_numeric(trend["tier"], errors="coerce")
        trend["_week"] = trend["period"].map(_trend_week_number)
        trend = trend.sort_values(["_year", "_week"], kind="stable").drop(columns=["_year", "_week"])
        merged = _concat_tidy_frames([top_rows, trend])
    return _with_source_diagnostics(merged, diagnostics)


def _legacy_sku_labels(*, access_token: str, config: PowerBIConfig, channel_name: str) -> list[str]:
    try:
        return _distinct_values(
            access_token=access_token, config=config, dataset_id=_distribution_dataset_id(config, channel_name),
            table_name="dim_Products", column_name="Products",
        )
    except (RuntimeError, requests.RequestException):
        return []


# Agreed 7 October 2026, until Field System stops incomplete submissions: a Field System visit whose Drink Now answers
# have at most 1 in 20 products ticked was not completed (W39-W40: 0-2 of 40 ticked at stores reading 93-100% at the
# visits before and after, with the Drink Later survey left blank too). Its answers are set aside and the store keeps
# its previous result: its last Field System visit, else its last PFS audit, within the 4-week window.
INCOMPLETE_AUDIT_MAX_SHARE = 0.05
INCOMPLETE_AUDIT_MIN_CHECKED = 10


@dataclass(frozen=True)
class _StandIn:
    """The model's answers for ``source_week`` standing in for incomplete visits in ``week``, for these stores (PFS refs
    as the model holds them) and surveys; ``window_weeks`` (0: no window) keeps them inside the reported week's window."""
    week: int
    source_week: int
    window_weeks: int
    stores: tuple[str, ...]
    surveys: tuple[str, ...]


@dataclass(frozen=True)
class _IncompleteAudits:
    visits: frozenset[str] = frozenset()
    # Incomplete visit -> the ISO week (YYYYWW) it took place in.
    visit_weeks: dict[str, int] = field(default_factory=dict)
    stand_ins: tuple[_StandIn, ...] = ()
    # Reported week -> PFS ref (normalised) -> Survey_IDs answered by the stand-in visit.
    stand_in_surveys: dict[int, dict[str, set[str]]] = field(default_factory=dict)


@dataclass(frozen=True)
class _CarryForwardContext:
    snapshot: pd.DataFrame
    population: pd.DataFrame
    covered: dict[int, dict[str, set[str]]]
    period_labels: dict[int, str]
    cutoff: date
    universe: journey_plan.StoreUniverse | None = None
    # PFS ref -> date of the last PFS audit behind the snapshot (None: no 4-week window on carried results).
    last_audit: dict[str, date] | None = None
    incomplete: _IncompleteAudits = field(default_factory=_IncompleteAudits)


def _legacy_carry_dates_query(*, cutoff: date, channel_name: str) -> str:
    group = _treatas_filter([_channel_group_value(channel_name)], "dim_Visits", "Group")
    return f"""
EVALUATE
FILTER(
    SUMMARIZECOLUMNS(
        'dim_Visits'[Store Ref No],
        {group},
        TREATAS({{"Audit"}}, 'dim_Visits'[Visit Type]),
        FILTER(ALL('dim_Visits'[Store Visit Date]),
               'dim_Visits'[Store Visit Date] <= DATE({cutoff.year}, {cutoff.month}, {cutoff.day})),
        "Last Audit", CALCULATE(MAX('dim_Visits'[Store Visit Date]))
    ),
    NOT ISBLANK([Last Audit])
)
"""


def _legacy_carry_dates(*, access_token: str, config: PowerBIConfig, channel_name: str, cutoff: date) -> dict[str, date]:
    """Each store's last legacy audit date on or before ``cutoff`` (PFS ref -> date), cached on disk like the counts."""
    dataset_id = _distribution_dataset_id(config, channel_name)
    digest = hashlib.sha256(
        f"{config.workspace_id}|{dataset_id}|{channel_name}|{cutoff.isoformat()}|dates-v1".encode()
    ).hexdigest()[:16]
    path = Path(sql_source.EXTRACT_CACHE_DIR) / f"legacy-carry-dates-{digest}.pkl"
    raw = None
    if path.exists() and time.time() - path.stat().st_mtime < LEGACY_CARRY_DISK_MAX_AGE_SECONDS:
        try:
            raw = pd.read_pickle(path)
        except (OSError, ValueError, EOFError):
            raw = None
    if raw is None:
        raw = execute_dax_query(
            access_token=access_token, workspace_id=config.workspace_id, dataset_id=dataset_id,
            dax_query=_legacy_carry_dates_query(cutoff=cutoff, channel_name=channel_name), verify_ssl=config.verify_ssl,
        )
        if raw.empty or not {"Store Ref No", "Last Audit"} <= set(raw.columns):
            raise RuntimeError(f"The legacy model returned no audit dates on or before {cutoff:%d %b %Y}.")
        raw = raw[["Store Ref No", "Last Audit"]].reset_index(drop=True)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_suffix(".tmp")
            raw.to_pickle(temporary)
            temporary.replace(path)
        except OSError:
            pass
    dates = pd.to_datetime(raw["Last Audit"], errors="coerce")
    if getattr(dates.dt, "tz", None) is not None:
        dates = dates.dt.tz_localize(None)
    last: dict[str, date] = {}
    for store, day in zip(raw["Store Ref No"].map(carry_forward._key), dates):
        if store and pd.notna(day) and (store not in last or day.date() > last[store]):
            last[store] = day.date()
    return last


def _legacy_carry_query(*, brand_filter: str, cutoff: date, channel_name: str) -> str:
    group = _treatas_filter([_channel_group_value(channel_name)], "dim_Visits", "Group")
    return f"""
{_distribution_counts_define_block()}
EVALUATE
FILTER(
    SUMMARIZECOLUMNS(
        'dim_Visits'[Store Ref No], 'dim_Products'[Products],
        {group},
        {brand_filter},
        FILTER(ALL('dim_Calendar'[Date]), 'dim_Calendar'[Date] <= DATE({cutoff.year}, {cutoff.month}, {cutoff.day})),
        "Available", [{DISTRIBUTION_AVAILABLE_AS_OF_MEASURE}],
        "Possible", [{DISTRIBUTION_POSSIBLE_AS_OF_MEASURE}]
    ),
    NOT ISBLANK([Possible])
)
"""


def _legacy_carry_raw(*, access_token: str, config: PowerBIConfig, channel_name: str, cutoff: date) -> pd.DataFrame:
    """Each store's last legacy audit on or before ``cutoff`` (full history, not only that week's visits), as
    store x product counts. The legacy model stopped at the cutover, so the extract is kept on disk for a week."""
    dataset_id = _distribution_dataset_id(config, channel_name)
    digest = hashlib.sha256(
        f"{config.workspace_id}|{dataset_id}|{channel_name}|{cutoff.isoformat()}|v1".encode()
    ).hexdigest()[:16]
    path = Path(sql_source.EXTRACT_CACHE_DIR) / f"legacy-carry-{digest}.pkl"
    if path.exists() and time.time() - path.stat().st_mtime < LEGACY_CARRY_DISK_MAX_AGE_SECONDS:
        try:
            return pd.read_pickle(path)
        except (OSError, ValueError, EOFError):
            pass
    brands = _distinct_values(
        access_token=access_token, config=config, dataset_id=dataset_id, table_name="dim_Products", column_name="Brand",
    )
    # One query per brand keeps every result under the executeQueries row limit.
    brand_filters = [_treatas_filter([brand], "dim_Products", "Brand") for brand in brands if str(brand).strip()]
    brand_filters.append("FILTER(ALL('dim_Products'[Brand]), ISBLANK('dim_Products'[Brand]))")
    raw = _execute_partitioned_query(
        access_token=access_token, config=config, dataset_id=dataset_id,
        queries=[_legacy_carry_query(brand_filter=item, cutoff=cutoff, channel_name=channel_name)
                 for item in brand_filters if item],
    )
    if raw.empty or not {"Store Ref No", "Products", "Available", "Possible"} <= set(raw.columns):
        raise RuntimeError(f"The legacy model returned no store audits on or before {cutoff:%d %b %Y}.")
    raw = raw[["Store Ref No", "Products", "Available", "Possible"]].reset_index(drop=True)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        raw.to_pickle(temporary)
        temporary.replace(path)
    except OSError:
        pass
    return raw


def _legacy_carry_snapshot(
    *, access_token: str, config: PowerBIConfig, channel_name: str, cutover: str,
) -> tuple[pd.DataFrame, date, dict[str, Any]]:
    """Each store's last legacy audit before the cutover, by PFS ref on the new product list (cached)."""
    previous = _previous_week_label(cutover)
    if previous is None:
        raise RuntimeError(f"No week before the {cutover} cutover.")
    cutoff = sql_source.iso_week_end(previous)
    key = (config.workspace_id, _distribution_dataset_id(config, channel_name), config.availability_dataset_id,
           channel_name, cutoff.isoformat())
    now = time.time()
    with _LEGACY_CARRY_LOCK:
        cached = _LEGACY_CARRY.get(key)
    if cached and now - cached[0] < LEGACY_CARRY_TTL_SECONDS:
        return cached[1]
    products = _canonical_model_labels(_execute_metadata_query(
        access_token=access_token, workspace_id=config.workspace_id, dataset_id=config.availability_dataset_id,
        dax_query=availability_source.PRODUCT_ATTRIBUTES_QUERY, verify_ssl=config.verify_ssl,
    ))
    if not {"Product", "Brand", "Section", "Tier"} <= set(products.columns):
        raise RuntimeError("The Client Availability product list returned no usable rows.")
    legacy = _legacy_carry_raw(access_token=access_token, config=config, channel_name=channel_name, cutoff=cutoff)
    snapshot, stats = carry_forward.map_legacy_snapshot(legacy, products)
    value = (snapshot, cutoff, stats)
    with _LEGACY_CARRY_LOCK:
        _LEGACY_CARRY[key] = (now, value)
    return value


def _model_store_codes(stores: pd.DataFrame | None, pfs_refs: Iterable[str]) -> list[str]:
    """LR codes (the Client Availability model's store key) of the journey-plan stores given by PFS ref; ``stores`` is
    the journey plan's store list. Without one the keys already are the model's LR codes (see ``_keyed_by_pfs``)."""
    wanted = {journey_plan.normalize_pfs(ref) for ref in pfs_refs} - {""}
    if stores is None:
        return sorted(wanted)
    return sorted({code for pfs, code in journey_plan.store_code_pairs(stores) if pfs in wanted})


def _keyed_by_pfs(raw: pd.DataFrame, stores: pd.DataFrame | None) -> pd.DataFrame:
    """Audited-survey rows with a "Pfs Ref" column from the model's LR codes: journey-plan stores take their PFS ref
    (the key of the PFS carry-forward); a store off the plan, or every store without one, keeps its LR code."""
    key = availability_source.STORE_KEY_NAME
    if raw.empty or key not in raw.columns:
        return raw
    codes = raw[key].map(journey_plan.normalize_code)
    pfs_by_lr = {code: pfs for pfs, code in journey_plan.store_code_pairs(stores)}
    return raw.assign(**{"Pfs Ref": codes.map(pfs_by_lr).fillna(codes)})


def _sm_store_codes(universe: journey_plan.StoreUniverse | None, sm_values: Iterable[str]) -> list[str]:
    """LR codes of the journey-plan stores of the selected SMs: the model has had no SM column since 9 October 2026."""
    if universe is None or "SM" not in universe.stores:
        return []
    wanted = {" ".join(str(value).upper().split()) for value in sm_values}
    names = universe.stores["SM"].map(lambda value: " ".join(str(value).upper().split()) if pd.notna(value) else "")
    return sorted({code for _, code in journey_plan.store_code_pairs(universe.stores[names.isin(wanted)])})


def _incomplete_visits(raw: pd.DataFrame) -> set[str]:
    """Visits (Visit_Ref) in audited-survey rows whose Drink Now answers have at most 1 in 20 products ticked."""
    columns = ["Visit_Ref", "YearWeek", "Drink Now Available", "Drink Now Possible"]
    if raw.empty or not set(columns) <= set(raw.columns):
        return set()
    frame = raw[columns].copy()
    frame["Visit_Ref"] = frame["Visit_Ref"].astype("string").str.strip()
    frame = frame[frame["Visit_Ref"].fillna("") != ""]
    if frame.empty:
        return set()
    for column in columns[2:]:
        frame[column] = pd.to_numeric(frame[column], errors="coerce").fillna(0.0)
    # A visit carried into later weeks repeats its answers there; count each visit once.
    per_visit = frame.groupby(["Visit_Ref", "YearWeek"])[columns[2:]].sum().groupby(level="Visit_Ref").max()
    checked = per_visit["Drink Now Possible"]
    flagged = (checked >= INCOMPLETE_AUDIT_MIN_CHECKED) & (
        per_visit["Drink Now Available"] <= INCOMPLETE_AUDIT_MAX_SHARE * checked
    )
    return {str(visit) for visit in per_visit.index[flagged]}


def _visit_flags(frame: pd.DataFrame, visits: set[str]) -> pd.Series:
    if frame.empty or not visits or "Visit_Ref" not in frame.columns:
        return pd.Series(False, index=frame.index, dtype=bool)
    return frame["Visit_Ref"].astype("string").str.strip().isin(visits).fillna(False).astype(bool)


def _incomplete_audits(
    *, access_token: str, config: PowerBIConfig, channel_name: str, raw: pd.DataFrame, cutover: str | None,
    window_weeks: int | None, plan_stores: pd.DataFrame | None = None,
) -> tuple[_IncompleteAudits, pd.DataFrame]:
    """Find incomplete Field System visits in ``raw`` (audited-survey rows) and each affected store's stand-in: the
    model's answers for the week before the incomplete visit, when that is a Field System week inside the reported
    week's window and its visit was complete. Without one, the store keeps its PFS result where it has one (carry
    forward) or has no result that week. Returns the plan and ``raw`` without the incomplete visits. ``plan_stores``
    is the journey plan's store list (PFS ref to LR code)."""
    visits = _incomplete_visits(raw)
    if not visits:
        return _IncompleteAudits(), raw
    flagged = _visit_flags(raw, visits)
    affected = raw[flagged]
    visit_weeks: dict[str, int] = {}
    wanted: dict[tuple[int, int, int], dict[str, set[str]]] = {}
    for store, survey, week, visit, visit_week in zip(
        affected["Pfs Ref"], affected["Survey_ID"], pd.to_numeric(affected["YearWeek"], errors="coerce"),
        affected["Visit_Ref"], pd.to_numeric(affected["Visit_YearWeek"], errors="coerce"),
    ):
        if pd.isna(week) or pd.isna(visit_week):
            continue
        week, visit_week = int(week), int(visit_week)
        visit_weeks[str(visit).strip()] = visit_week
        source = availability_source.previous_year_week(visit_week)
        if not _is_new_source_week(availability_source.week_label(source), cutover):
            continue
        length = 0
        if window_weeks:
            length = availability_source.stand_in_window_weeks(week, source, window_weeks) or 0
            if not length:
                continue
        wanted.setdefault((week, source, length), {}).setdefault(str(store).strip(), set()).add(str(survey).strip())
    query_kwargs = dict(access_token=access_token, workspace_id=config.workspace_id,
                        dataset_id=config.availability_dataset_id, verify_ssl=config.verify_ssl)
    stand_ins: list[_StandIn] = []
    stand_in_surveys: dict[int, dict[str, set[str]]] = {}
    for (week, source, length), stores in sorted(wanted.items()):
        found = _keyed_by_pfs(_execute_metadata_query(
            dax_query=availability_source.audited_surveys_query(
                channel_name, [availability_source.week_label(source)], _model_store_codes(plan_stores, stores),
                window_weeks=length or None,
            ),
            **query_kwargs,
        ), plan_stores)
        if found.empty or not {"Pfs Ref", "Survey_ID", "YearWeek"} <= set(found.columns):
            continue
        found = found[pd.to_numeric(found["YearWeek"], errors="coerce") == source]
        found = found[~_visit_flags(found, visits | _incomplete_visits(found))]
        held: dict[str, set[str]] = {}
        for store, survey in zip(found["Pfs Ref"], found["Survey_ID"]):
            store, survey = str(store).strip(), str(survey).strip()
            if survey in stores.get(store, set()):
                held.setdefault(store, set()).add(survey)
        groups: dict[tuple[str, ...], list[str]] = {}
        for store, surveys in sorted(held.items()):
            groups.setdefault(tuple(sorted(surveys)), []).append(store)
            stand_in_surveys.setdefault(week, {}).setdefault(journey_plan.normalize_pfs(store), set()).update(surveys)
        stand_ins.extend(
            _StandIn(week, source, length, tuple(members), surveys) for surveys, members in sorted(groups.items())
        )
    audits = _IncompleteAudits(frozenset(visits), visit_weeks, tuple(stand_ins), stand_in_surveys)
    return audits, raw[~flagged].copy()


def _incomplete_audits_without_carry(
    *, access_token: str, config: PowerBIConfig, channel_name: str, weeks: Iterable[str],
    universe: journey_plan.StoreUniverse | None,
) -> tuple[_IncompleteAudits, list[dict[str, Any]]]:
    """Incomplete Field System audits for weeks read without the PFS carry-forward (Grocery, or when it failed)."""
    cutover = _new_source_cutover(config)
    new_weeks = [week for week in weeks if _is_new_source_week(week, cutover)]
    if not new_weeks or channel_name not in availability_source.TEAM_BY_CHANNEL:
        return _IncompleteAudits(), []
    window = _distribution_window_weeks(universe)
    plan_stores = universe.stores if universe is not None else None
    try:
        raw = _keyed_by_pfs(_execute_metadata_query(
            dax_query=availability_source.audited_surveys_query(
                channel_name, new_weeks, universe.lr_codes if universe is not None else (), window_weeks=window,
            ),
            access_token=access_token, workspace_id=config.workspace_id,
            dataset_id=config.availability_dataset_id, verify_ssl=config.verify_ssl,
        ), plan_stores)
        audits, _ = _incomplete_audits(
            access_token=access_token, config=config, channel_name=channel_name, raw=raw, cutover=cutover,
            window_weeks=window, plan_stores=plan_stores,
        )
    except (RuntimeError, requests.RequestException, ValueError) as error:
        return _IncompleteAudits(), [_hybrid_diagnostic(
            "distribution-incomplete-audits-unchecked", "warning", "Distribution %",
            f"Incomplete Field System audits could not be checked ({error}); every audit counts.",
        )]
    return audits, []


def _stand_in_counts(
    *, access_token: str, config: PowerBIConfig, incomplete: _IncompleteAudits, group_by: str,
    partitions: list[list[str]], table_kwargs: dict[str, Any], labels: dict[int, str],
    plan_stores: pd.DataFrame | None = None,
) -> pd.DataFrame:
    """Stocked / checked counts from each stand-in, relabelled as the reported week."""
    frames: list[pd.DataFrame] = []
    for stand_in in incomplete.stand_ins:
        tables = availability_source.filter_tables(
            **{**table_kwargs, "window_weeks": stand_in.window_weeks or None},
            weeks=[availability_source.week_label(stand_in.source_week)],
            store_universe=_model_store_codes(plan_stores, stand_in.stores), surveys=stand_in.surveys,
        )
        frame = _execute_partitioned_query(
            access_token=access_token, config=config, dataset_id=config.availability_dataset_id,
            queries=[availability_source.availability_counts_query(group_by, tables + extra) for extra in partitions],
        )
        if frame.empty or "YearWeek" not in frame.columns:
            continue
        frame = frame[pd.to_numeric(frame["YearWeek"], errors="coerce") == stand_in.source_week].copy()
        frame["YearWeek"] = stand_in.week
        frame["PeriodLabel"] = labels.get(stand_in.week, "")
        frames.append(frame)
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def _stand_in_labels(
    *, access_token: str, config: PowerBIConfig, channel_name: str, counts: pd.DataFrame,
    carry: _CarryForwardContext | None, weeks: set[int],
) -> dict[int, str]:
    """Period label of each reported week with stand-ins: the model's label for that week, else the report calendar's."""
    labels: dict[int, str] = {}
    if not counts.empty and {"YearWeek", "PeriodLabel"} <= set(counts.columns):
        for week, label in zip(pd.to_numeric(counts["YearWeek"], errors="coerce"), counts["PeriodLabel"]):
            if pd.notna(week) and int(week) in weeks and pd.notna(label) and str(label).strip():
                labels.setdefault(int(week), str(label).strip())
    for week in weeks:
        if week not in labels and carry is not None and carry.period_labels.get(week):
            labels[week] = carry.period_labels[week]
    missing = [week for week in weeks if week not in labels]
    if missing:
        try:
            periods = _report_week_periods(access_token=access_token, config=config, channel_name=channel_name)
        except (RuntimeError, requests.RequestException):
            periods = {}
        for week in missing:
            labels[week] = periods.get(availability_source.week_label(week), "")
    return labels


def _incomplete_audits_note(incomplete: _IncompleteAudits, *, carried: bool) -> dict[str, Any] | None:
    if not incomplete.visits:
        return None
    by_week: dict[int, int] = {}
    for week in incomplete.visit_weeks.values():
        by_week[week] = by_week.get(week, 0) + 1
    parts = ", ".join(f"{availability_source.week_label(week).split()[0]} {count:,}"
                      for week, count in sorted(by_week.items()))
    fallback = ("its last Field System visit in the window, else its last PFS audit; no result if it has neither"
                if carried else "its last Field System visit in the window; no result if it has none")
    return _hybrid_diagnostic(
        "distribution-incomplete-audits", "ok", "Distribution %",
        f"Incomplete Field System audits set aside (at most 1 in 20 Drink Now products ticked; agreed 7 October 2026): "
        f"{parts}. Each of those stores keeps its previous result ({fallback}).",
    )


def _carry_forward_context(
    *, access_token: str, config: PowerBIConfig, channel_name: str, weeks: Iterable[str],
) -> tuple[_CarryForwardContext | None, list[dict[str, Any]]]:
    cutover = _new_source_cutover(config)
    if cutover is None or channel_name not in CARRY_FORWARD_CHANNELS or not config.legacy_carry_forward_enabled:
        return None, []
    new_weeks = [week for week in weeks if _is_new_source_week(week, cutover)]
    if not new_weeks:
        return None, []
    universe = _store_universe(config, channel_name)
    try:
        if universe is None:
            raise RuntimeError(
                "no journey plan for the store base; the Client Availability store list has had no PFS refs since "
                "9 October 2026, so its stores cannot be matched to their PFS audits"
            )
        snapshot, cutoff, _ = _legacy_carry_snapshot(
            access_token=access_token, config=config, channel_name=channel_name, cutover=cutover,
        )
        population = universe.stores
        query_kwargs = dict(access_token=access_token, workspace_id=config.workspace_id,
                            dataset_id=config.availability_dataset_id, verify_ssl=config.verify_ssl)
        survey_products = _execute_metadata_query(dax_query=availability_source.SURVEY_PRODUCTS_QUERY, **query_kwargs)
        raw = _keyed_by_pfs(_execute_metadata_query(
            dax_query=availability_source.audited_surveys_query(
                channel_name, new_weeks, universe.lr_codes, window_weeks=_distribution_window_weeks(universe),
            ),
            **query_kwargs,
        ), population)
        if survey_products.empty or not {"Survey_ID", "Product"} <= set(survey_products.columns):
            raise RuntimeError("the survey product list returned no Survey_ID / Product rows")
        if not raw.empty and not {"Pfs Ref", "Survey_ID", "YearWeek", "PeriodLabel"} <= set(raw.columns):
            raise RuntimeError("the audited-survey query returned no store / Survey_ID / YearWeek rows")
        incomplete, kept = _incomplete_audits(
            access_token=access_token, config=config, channel_name=channel_name, raw=raw, cutover=cutover,
            window_weeks=_distribution_window_weeks(universe), plan_stores=population,
        )
    except (RuntimeError, requests.RequestException, ValueError) as error:
        return None, [_hybrid_diagnostic(
            "legacy-carry-forward-unavailable", "warning", "Distribution %",
            f"Stores not yet audited in Field System could not keep their last legacy audit ({error}); "
            "new-source weeks cover Field System audits only.",
        )]
    products_by_survey: dict[str, set[str]] = {}
    for survey, product in zip(survey_products["Survey_ID"], survey_products["Product"]):
        products_by_survey.setdefault(str(survey).strip(), set()).add(str(product))
    covered: dict[int, dict[str, set[str]]] = {availability_source.year_week(week): {} for week in new_weeks}
    labels: dict[int, str] = {}
    if not raw.empty:
        for week, label in zip(raw["YearWeek"], raw["PeriodLabel"]):
            labels[int(week)] = str(label).strip()
    if not kept.empty:
        for store, survey, week in zip(kept["Pfs Ref"], kept["Survey_ID"], kept["YearWeek"]):
            held = covered.setdefault(int(week), {}).setdefault(journey_plan.normalize_pfs(store), set())
            held.update(products_by_survey.get(str(survey).strip(), set()))
    # Stores whose incomplete visit has a stand-in stay on Field System for the products that visit's surveys check.
    for week, stores in incomplete.stand_in_surveys.items():
        for store, surveys in stores.items():
            held = covered.setdefault(week, {}).setdefault(store, set())
            for survey in surveys:
                held.update(products_by_survey.get(survey, set()))
    missing = [week for week in covered if week not in labels]
    if missing:
        periods = _report_week_periods(access_token=access_token, config=config, channel_name=channel_name)
        for week in missing:
            labels[week] = periods.get(availability_source.week_label(week), "")
    last_audit: dict[str, date] | None = None
    notes: list[dict[str, Any]] = []
    if universe is not None:
        try:
            last_audit = _legacy_carry_dates(
                access_token=access_token, config=config, channel_name=channel_name, cutoff=cutoff,
            )
        except (RuntimeError, requests.RequestException, ValueError) as error:
            notes.append(_hybrid_diagnostic(
                "legacy-carry-window-unavailable", "warning", "Distribution %",
                f"Last PFS audit dates unavailable ({error}); PFS results count whatever their age, not only within "
                f"the last {DISTRIBUTION_WINDOW_WEEKS} weeks.",
            ))
    return _CarryForwardContext(
        snapshot, population, covered, labels, cutoff, universe, last_audit, incomplete=incomplete,
    ), notes


def _carry_forward_note(context: _CarryForwardContext, carried: dict[int, set[str]]) -> dict[str, Any] | None:
    """Per week: universe stores on Field System (and how many also keep PFS results for products their Field System
    visits did not check), stores still wholly on their last PFS audit, and stores with no audit at all."""
    population = set(context.population["Pfs"].map(journey_plan.normalize_pfs))
    parts = []
    for week, held in sorted(context.covered.items()):
        on_new = set(held) & population if context.universe is not None else set(held)
        pfs = carried.get(week, set())
        mixed = len(on_new & pfs)
        pfs_only = len(pfs - on_new)
        part = f"{availability_source.week_label(week).split()[0]} {len(on_new):,} Field System"
        part += f" ({mixed:,} also keep PFS results for products not yet checked)" if mixed else ""
        part += f" + {pfs_only:,} PFS"
        if context.universe is not None:
            never = len(population - on_new - pfs)
            missing = "with no audit in the last 4 weeks" if context.last_audit is not None else "never audited"
            part += f" ({never:,} {missing})" if never > 0 else ""
        parts.append(part)
    if not parts:
        return None
    scope = context.universe.summary() if context.universe is not None else "the model's store list"
    window = (
        f" in the last {DISTRIBUTION_WINDOW_WEEKS} weeks" if context.last_audit is not None else ""
    )
    return _hybrid_diagnostic(
        "legacy-carry-forward", "ok", "Distribution %",
        f"Store base {scope}. Each store and product keeps its latest result{window}: Field System where the store's "
        f"Field System visits checked the product, else the last PFS audit (to {context.cutoff:%d %b %Y}); stores "
        "measured: " + "; ".join(parts) + ".",
    )


def _like_for_like_previous(
    *, access_token: str, config: PowerBIConfig, carry: _CarryForwardContext, counts: pd.DataFrame,
    weeks: list[str], group_by: str, partitions: list[list[str]], table_kwargs: dict[str, Any],
    complement_kwargs: dict[str, Any], carried: dict[int, set[str]] | None = None,
) -> tuple[pd.DataFrame, dict[int, int]]:
    """Last week's counts for the same stores on the same system, keyed by the week they compare against: Prev Wk
    while stores move to Field System (agreed 7 October 2026, replacing the footnote-only like-for-like of 6 October).

    A store first audited in Field System this week counts at this week's result in both weeks, so its switch from a
    PFS result does not move the change; a store whose last PFS audit fell out of the 4-week window this week
    (``carried``: PFS refs that kept a PFS result, per week) leaves last week too. ``counts`` holds every week's
    stocked / checked counts (model plus PFS complement). Weeks where no store changed hands get no restatement, so
    they compare with the published figure. The cutover week has no comparison on one system (no store was on Field
    System the week before). Returns the restated counts (YearWeek = the current week) and the stores first audited in
    Field System per week."""
    cutover = _new_source_cutover(config)
    keys = carry_forward.GROUP_KEYS[group_by]
    population_refs = carry.population["Pfs"].map(carry_forward._key)
    queried = {availability_source.year_week(week) for week in weeks}
    week_numbers = pd.to_numeric(counts["YearWeek"], errors="coerce") if not counts.empty else pd.Series(dtype=float)
    frames: list[pd.DataFrame] = []
    switched: dict[int, int] = {}
    for week in sorted(weeks, key=_week_sort_key):
        current = availability_source.year_week(week)
        previous_label = _previous_week_label(week)
        if previous_label is None or cutover is None:
            continue
        if not _is_new_source_week(previous_label, cutover):
            switched[current] = len({carry_forward._key(store) for store in carry.covered.get(current, {})}
                                    & set(population_refs))
            continue
        previous = availability_source.year_week(previous_label)
        if previous not in queried:
            continue
        before = counts[week_numbers == previous]
        stores = carry_forward.switched_stores(carry.covered, current, previous, population_refs)
        held_now = {carry_forward._key(store) for store in carry.covered.get(current, {})}
        dropped = sorted(
            set((carried or {}).get(previous, set())) - set((carried or {}).get(current, set())) - held_now
            - set(stores)
        )
        switched[current] = len(stores)
        if not stores and not dropped:
            continue
        leaving = carry.population[population_refs.isin(set(stores) | set(dropped))]
        pfs_before, _ = carry_forward.complement_counts(
            carry.snapshot, leaving, {previous: carry.covered.get(previous, {})}, group_by=group_by, **complement_kwargs,
        )
        now: list[pd.DataFrame] = []
        if stores:
            members = carry.population[population_refs.isin(stores)]
            pfs_now, _ = carry_forward.complement_counts(
                carry.snapshot, members, {current: carry.covered.get(current, {})}, group_by=group_by,
                **complement_kwargs,
            )
            tables = availability_source.filter_tables(
                **table_kwargs, weeks=[week], store_universe=_model_store_codes(carry.population, stores),
            )
            rm_now = _execute_partitioned_query(
                access_token=access_token, config=config, dataset_id=config.availability_dataset_id,
                queries=[availability_source.availability_counts_query(group_by, tables + extra) for extra in partitions],
            )
            if not rm_now.empty and "YearWeek" in rm_now:
                rm_now = rm_now[pd.to_numeric(rm_now["YearWeek"], errors="coerce") == current]
            now = [frame for frame in (rm_now, pfs_now) if not frame.empty]
        frames.append(carry_forward.restated_previous_counts(
            before, pfs_before, pd.concat(now, ignore_index=True) if now else None, keys=keys,
        ).assign(YearWeek=current))
    restated = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=["YearWeek", *keys])
    return restated, switched


def _like_for_like_note(switched: dict[int, int]) -> dict[str, Any] | None:
    parts = [f"{availability_source.week_label(week).split()[0]} {count:,}" for week, count in sorted(switched.items())
             if count]
    if not parts:
        return None
    return _hybrid_diagnostic(
        "distribution-like-for-like", "ok", "Distribution %",
        "While stores move to Field System, Prev Wk is last week for the same stores on the same system (agreed 7 "
        "October 2026). Stores audited in Field System for the first time: " + ", ".join(parts) + "; they count at "
        "their Field System result in both weeks, because a first Field System audit reads lower than the store's last "
        "PFS audit. Last week's published figures are footnoted.",
    )


def _availability_frame(
    *, access_token: str, config: PowerBIConfig, filters: DashboardFilters, channel_name: str,
    weeks: list[str], group_by: str, section_override: str | None = None,
    tier_blocks: store_tiers.StoreTierBlocks | None = None,
) -> pd.DataFrame:
    products: list[str] = []
    if _filter_values(filters.products):
        available = _distinct_values(
            access_token=access_token, config=config, dataset_id=config.availability_dataset_id,
            table_name="d_Products", column_name="Product",
        )
        products = availability_source.new_product_names(filters.products, available)
        if not products:
            return pd.DataFrame()
    sections = list(_filter_values(filters.section)) or ([section_override] if section_override else [])
    rsm_values = list(_filter_values(filters.rsm))
    if _filter_values(filters.region):
        region_rsms = availability_source.rsms_for_regions(_filter_values(filters.region))
        if rsm_values:
            wanted = {" ".join(value.upper().split()) for value in region_rsms}
            rsm_values = [value for value in rsm_values if " ".join(value.upper().split()) in wanted]
        else:
            rsm_values = region_rsms
        if not rsm_values:
            return pd.DataFrame()
    store_filters = {
        "rtm": _filter_values(filters.rtm), "rbm": _filter_values(filters.rbm),
        "rsm": rsm_values, "sm": _filter_values(filters.sm),
        "badges": _filter_values(filters.badges),
    }
    universe = _store_universe(config, channel_name)
    # The PFS carry-forward filters the journey plan's own columns (store_filters); the model gets LR codes for SMs.
    model_store_filters = {field: values for field, values in store_filters.items() if field != "sm"}
    if store_filters["sm"]:
        model_store_filters["store_codes"] = _sm_store_codes(universe, store_filters["sm"])
        if not model_store_filters["store_codes"]:
            return pd.DataFrame()
    plan_stores = universe.stores if universe is not None else None
    blocks = tier_blocks if group_by in ("tier", "brand", "sku") else None
    partitions = _new_tier_block_partitions(blocks)
    carry, diagnostics = _carry_forward_context(
        access_token=access_token, config=config, channel_name=channel_name, weeks=weeks,
    )
    if carry is not None:
        incomplete = carry.incomplete
    else:
        incomplete, notes = _incomplete_audits_without_carry(
            access_token=access_token, config=config, channel_name=channel_name, weeks=weeks, universe=universe,
        )
        diagnostics = [*diagnostics, *notes]
    table_kwargs = dict(
        channel_name=channel_name, sections=sections, tiers=_filter_values(filters.tier),
        products=products, store_filters=model_store_filters, tier_scoped=group_by == "tier",
        brand_scoped=group_by == "brand", window_weeks=_distribution_window_weeks(universe),
        excluded_visits=tuple(sorted(incomplete.visits)),
    )
    tables = availability_source.filter_tables(
        **table_kwargs, weeks=weeks, store_universe=universe.lr_codes if universe is not None else (),
    )
    restated = pd.DataFrame()
    if carry is not None or incomplete.visits or (blocks is not None and group_by == "brand"):
        counts = _execute_partitioned_query(
            access_token=access_token, config=config, dataset_id=config.availability_dataset_id,
            queries=[availability_source.availability_counts_query(group_by, tables + extra) for extra in partitions],
        )
        if incomplete.stand_ins:
            stand_in = _stand_in_counts(
                access_token=access_token, config=config, incomplete=incomplete, group_by=group_by,
                partitions=partitions, table_kwargs=table_kwargs, plan_stores=plan_stores,
                labels=_stand_in_labels(
                    access_token=access_token, config=config, channel_name=channel_name, counts=counts,
                    carry=carry, weeks={stand_in.week for stand_in in incomplete.stand_ins},
                ),
            )
            if not stand_in.empty:
                counts = stand_in if counts.empty else pd.concat([counts, stand_in], ignore_index=True)
        if carry is not None:
            complement_kwargs = dict(
                sections=sections, tiers=_filter_values(filters.tier), products=products, store_filters=store_filters,
                tier_scoped=group_by == "tier",
                eligible=None if blocks is None else {
                    number: blocks.eligible_pfs_refs(number) for number in store_tiers.RESTRICTED_TIERS
                },
                last_audit=carry.last_audit,
                window_days=DISTRIBUTION_WINDOW_DAYS if carry.last_audit is not None else None,
            )
            complement, carried = carry_forward.complement_counts(
                carry.snapshot, carry.population, carry.covered, group_by=group_by, **complement_kwargs,
            )
            if not complement.empty:
                complement["PeriodLabel"] = complement["YearWeek"].map(carry.period_labels)
                counts = complement if counts.empty else pd.concat([counts, complement], ignore_index=True)
            note = _carry_forward_note(carry, carried)
            if note:
                diagnostics.append(note)
            restated, switched = _like_for_like_previous(
                access_token=access_token, config=config, carry=carry, counts=counts, weeks=weeks,
                group_by=group_by, partitions=partitions, table_kwargs=table_kwargs,
                complement_kwargs=complement_kwargs, carried=carried,
            )
            note = _like_for_like_note(switched)
            if note:
                diagnostics.append(note)
        raw = _combine_counts(counts, ["YearWeek", "PeriodLabel", *carry_forward.GROUP_KEYS[group_by]])
    else:
        raw = _execute_partitioned_query(
            access_token=access_token, config=config, dataset_id=config.availability_dataset_id,
            queries=[availability_source.distribution_query(group_by, tables + extra) for extra in partitions],
        )
    note = _incomplete_audits_note(incomplete, carried=carry is not None)
    if note:
        diagnostics.append(note)
    if raw.empty:
        raw.attrs["source_diagnostics"] = diagnostics
        return raw
    out = raw.copy()
    out["period"] = out["YearWeek"].map(availability_source.week_label)
    out["period_label"] = out["PeriodLabel"].astype(str).str.strip()
    out["value"] = pd.to_numeric(out["DistributionPct"], errors="coerce")
    out["lfl_prev_value"] = _restated_percentages(out, restated, keys=carry_forward.GROUP_KEYS[group_by])
    out = out.replace([float("inf"), float("-inf")], pd.NA).dropna(subset=["value"]).reset_index(drop=True)
    out.attrs["source_diagnostics"] = diagnostics
    return out


def _restated_percentages(frame: pd.DataFrame, restated: pd.DataFrame, *, keys: list[str]) -> pd.Series:
    """Like-for-like previous-week stocked / checked for each week x group row (NA where none was restated)."""
    if restated.empty or frame.empty or not {"Available", "Possible"} <= set(restated.columns):
        return pd.Series(float("nan"), index=frame.index, dtype="float64")
    lookup = {
        (int(week), *(carry_forward.group_text(value) for value in values)): float(available) / float(possible)
        for week, *values, available, possible in restated[["YearWeek", *keys, "Available", "Possible"]].itertuples(
            index=False, name=None)
        if possible
    }
    weeks = pd.to_numeric(frame["YearWeek"], errors="coerce")
    return pd.Series([
        lookup.get((int(week), *(carry_forward.group_text(value) for value in values)), float("nan"))
        if pd.notna(week) else float("nan")
        for week, *values in zip(weeks, *(frame[key] for key in keys))
    ], index=frame.index, dtype="float64")


def _distribution_base_rows(frame: pd.DataFrame, *, channel_name: str, chart_group: str, source: str) -> pd.DataFrame:
    return pd.DataFrame({
        "product": pd.Series(pd.NA, index=frame.index, dtype="object"),
        "fascia": channel_name, "period": frame["period"], "period_label": frame["period_label"],
        "metric": "Distribution %", "value": frame["value"], "source": source, "chart_group": chart_group,
        "tier": pd.NA, "sku": pd.NA, "region": pd.NA, "wow_delta": pd.NA, "wow_delta_label": pd.NA,
        "lfl_prev_value": frame["lfl_prev_value"] if "lfl_prev_value" in frame else pd.NA,
    })


def _availability_tier_rows(frame: pd.DataFrame, *, channel_name: str) -> pd.DataFrame:
    rows = _distribution_base_rows(frame, channel_name=channel_name, chart_group="distribution_tier_trend",
                                   source=f"{AVAILABILITY_SOURCE}:tier:{channel_name}")
    rows["tier"] = frame["Tier"].astype("string").str.strip()
    valid = rows["tier"].map(
        lambda value: bool(VALID_TIER_RE.fullmatch(str(value)))
        and _channel_allows_tier(channel_name=channel_name, tier_value=value)
    )
    return rows[valid].copy()


def _availability_brand_rows(frame: pd.DataFrame, *, channel_name: str) -> pd.DataFrame:
    rows = _distribution_base_rows(frame, channel_name=channel_name, chart_group="distribution_brand",
                                   source=f"{AVAILABILITY_SOURCE}:brand:{channel_name}")
    rows["product"] = frame["Brand"].map(_sanitize_distribution_product)
    return rows.dropna(subset=["product"]).copy()


def _availability_sku_rows(frame: pd.DataFrame, *, channel_name: str, legacy_labels: Iterable[str]) -> pd.DataFrame:
    rows = _distribution_base_rows(frame, channel_name=channel_name, chart_group="distribution_sku",
                                   source=f"{AVAILABILITY_SOURCE}:sku:{channel_name}")
    rows["product"] = frame["Brand"].map(_sanitize_distribution_product)
    rows["tier"] = [
        availability_source.corrected_tier(product, tier)
        for product, tier in zip(frame["Product"], frame["Tier"].astype("string").str.strip())
    ]
    names = frame["Product"].astype(str).str.strip()
    mapping = availability_source.legacy_label_map(names.unique(), legacy_labels)
    targets = pd.Series(list(mapping.values()))
    colliding = set(targets[targets.duplicated(keep=False)])
    rows["sku"] = names.map(lambda name: mapping[name] if mapping.get(name) not in (None, *colliding) else name)
    return rows.dropna(subset=["product", "sku"]).copy()


def _distribution_period_mean(rows: pd.DataFrame, *, keys: list[str], filters: DashboardFilters, source: str) -> pd.DataFrame:
    if rows.empty:
        return rows
    grouped = rows.groupby(keys, dropna=False)["value"].mean().reset_index()
    grouped["period"] = _max_week_label(rows["period"].dropna().astype(str).tolist())
    grouped["period_label"] = _filter_label(filters.period)
    grouped["metric"] = "Distribution %"
    grouped["source"] = source
    grouped["chart_group"] = rows["chart_group"].iloc[0]
    for column in ("product", "tier", "sku", "region", "wow_delta", "wow_delta_label"):
        if column not in grouped.columns:
            grouped[column] = pd.NA
    return grouped


BRANDD_INPUT_TTL_SECONDS = 600
_BRANDD_INPUTS: dict[tuple[str, ...], tuple[float, Any]] = {}
_BRANDD_INPUTS_LOCK = threading.Lock()


def _brandd_inputs(
    *, access_token: str, config: PowerBIConfig, dataset_id: str,
) -> tuple[pd.DataFrame, pd.DataFrame, str | None]:
    """Off-licence store list and legacy positive BRANDD captures (else the report's own last captures)."""
    key = (config.workspace_id, config.brandd_dataset_id, dataset_id)
    now = time.time()
    with _BRANDD_INPUTS_LOCK:
        cached = _BRANDD_INPUTS.get(key)
    if cached and now - cached[0] < BRANDD_INPUT_TTL_SECONDS:
        return cached[1]
    raw = execute_dax_query(
        access_token=access_token, workspace_id=config.workspace_id, dataset_id=config.brandd_dataset_id,
        dax_query=brandd.LEGACY_STORES_QUERY, verify_ssl=config.verify_ssl,
    )
    if raw.empty:
        raise RuntimeError("The BRANDD report store list returned no rows.")
    legacy = brandd.standardize_legacy_stores(raw)
    error: str | None = None
    try:
        facts = execute_dax_query(
            access_token=access_token, workspace_id=config.workspace_id, dataset_id=dataset_id,
            dax_query=brandd.LEGACY_CHECKS_QUERY, verify_ssl=config.verify_ssl,
        )
        if facts.empty:
            raise RuntimeError("the legacy distribution model returned no BRANDD visits")
        legacy_checks = brandd.standardize_legacy_checks(facts, legacy)
    except (RuntimeError, requests.RequestException) as failure:
        legacy_checks, error = brandd.report_checks(legacy), str(failure)
    value = (legacy, legacy_checks, error)
    with _BRANDD_INPUTS_LOCK:
        _BRANDD_INPUTS[key] = (now, value)
    return value


def _brandd_off_licence_rows(
    rows: pd.DataFrame, *, kind: str, access_token: str, config: PowerBIConfig, dataset_id: str,
    channel_name: str, filters: DashboardFilters, diagnostics: list[dict[str, Any]],
) -> pd.DataFrame:
    """Put every BRANDD brand/SKU value, legacy or new week, on the agreed off-licence-universe basis."""
    if rows.empty or "product" not in rows.columns:
        return rows
    is_brandd = rows["product"].astype("string").str.strip().eq(BRANDD_PRODUCT).fillna(False).astype(bool)
    if not is_brandd.any():
        return rows
    unsupported = [field for field in BRANDD_UNSUPPORTED_FILTERS if _filter_values(getattr(filters, field))]
    if unsupported:
        diagnostics.append(_hybrid_diagnostic(
            "brandd-filter-unsupported", "unsupported", "Distribution %",
            "BRANDD omitted: the off-licence store universe has no mapping for " + ", ".join(unsupported) + ".",
        ))
        return rows[~is_brandd].copy()
    try:
        legacy, legacy_checks, facts_error = _brandd_inputs(
            access_token=access_token, config=config, dataset_id=dataset_id,
        )
    except (RuntimeError, requests.RequestException) as error:
        diagnostics.append(_hybrid_diagnostic(
            "brandd-basis-error", "error", "Distribution %",
            f"BRANDD omitted: the off-licence store list is unavailable ({error}).",
        ))
        return rows[~is_brandd].copy()

    # Weeks behind each row: its own week, or for period rows every selected-period week up to it.
    selection: list[str] = []
    period_mode = bool(filters.period) and not filters.week
    if period_mode:
        periods = _period_weeks(_report_week_periods(access_token=access_token, config=config, channel_name=channel_name))
        selection = sorted(
            {week for label in _filter_values(filters.period) for week in periods.get(label, [])}, key=_week_sort_key,
        )
    row_weeks: dict[Any, list[str]] = {}
    for index in rows.index[is_brandd]:
        week = _normalize_week_label(str(rows.at[index, "period"]))
        members = [member for member in selection if _week_sort_key(member) <= _week_sort_key(week)]
        row_weeks[index] = members or [week]
    weeks = sorted({week for members in row_weeks.values() for week in members}, key=_week_sort_key)

    cutover = _new_source_cutover(config)
    new_weeks = [week for week in weeks if _is_new_source_week(week, cutover)]
    checks = stores = pd.DataFrame()
    unavailable: set[str] = set()
    if new_weeks:
        try:
            checks = _sql_visits(sql_source.load_brandd_checks, config=config, filters=filters, channel_name=channel_name,
                                 metric="Distribution %", diagnostics=diagnostics, by_store=True)
            stores = sql_source.load_store_off_licence()
        except (RuntimeError, requests.RequestException) as error:
            unavailable.update(new_weeks)
            diagnostics.append(_hybrid_diagnostic(
                "brandd-basis-error", "error", "Distribution %",
                f"BRANDD omitted for {', '.join(new_weeks)}: Field System BRANDD checks unavailable ({error}).",
            ))
    if facts_error:
        # The report's own last captures are only exact for weeks ending after its latest check.
        valid_from = legacy["checked_on"].dropna().max() if legacy["checked_on"].notna().any() else None
        stale = [week for week in weeks if valid_from is None or sql_source.iso_week_end(week) < valid_from]
        unavailable.update(stale)
        if stale:
            diagnostics.append(_hybrid_diagnostic(
                "brandd-history-unavailable", "missing", "Distribution %",
                f"BRANDD omitted for {stale[0]} to {stale[-1]}: legacy BRANDD visit history unavailable ({facts_error}).",
            ))
    empty = pd.DataFrame()
    snapshots = {
        week: brandd.off_licence_snapshot(
            legacy=legacy, legacy_checks=legacy_checks,
            checks=checks if _is_new_source_week(week, cutover) else empty,
            stores=stores if _is_new_source_week(week, cutover) else empty,
            channel_name=channel_name, as_of=sql_source.iso_week_end(week), badges=_filter_values(filters.badges),
        )
        for week in weeks if week not in unavailable
    }
    out = rows.copy()
    for index, members in row_weeks.items():
        flavour = None if kind == "brand" else brandd.flavour_of(out.at[index, "sku"])
        values = [
            snapshots[week].brand_rate if kind == "brand" else snapshots[week].rate(flavour)
            for week in members if week in snapshots
        ]
        complete = len(values) == len(members) and all(value is not None for value in values)
        out.at[index, "value"] = sum(values) / len(values) if complete else float("nan")
        if "lfl_prev_value" in out.columns:
            # The like-for-like restatement belongs to the model basis that this BRANDD basis replaces.
            out.at[index, "lfl_prev_value"] = float("nan")
        out.at[index, "source"] = BRANDD_SOURCE
    if snapshots and kind == "brand":
        latest_week = max(snapshots, key=_week_sort_key)
        latest = snapshots[latest_week]
        diagnostics.append(_hybrid_diagnostic(
            "brandd-off-licence-basis", "ok", "Distribution %",
            f"BRANDD {latest_week}: flavour at each store's latest BRANDD capture / {latest.universe:,} off-licence "
            f"stores ({latest.rechecked:,} last captured in Field System).",
        ))
    return out.dropna(subset=["value"])


def _hybrid_distribution_rows(
    *, kind: str, legacy_loader: Any, access_token: str, config: PowerBIConfig, dataset_id: str,
    channel_name: str, filters: DashboardFilters,
) -> pd.DataFrame:
    rows = _hybrid_distribution_rows_core(
        kind=kind, legacy_loader=legacy_loader, access_token=access_token, config=config,
        dataset_id=dataset_id, channel_name=channel_name, filters=filters,
    )
    if kind == "tier":
        return rows
    diagnostics = list(rows.attrs.get("source_diagnostics", []))
    restated = _brandd_off_licence_rows(
        rows, kind=kind, access_token=access_token, config=config, dataset_id=dataset_id,
        channel_name=channel_name, filters=filters, diagnostics=diagnostics,
    )
    return rows if restated is rows else _with_source_diagnostics(restated, diagnostics)


def _hybrid_distribution_rows_core(
    *, kind: str, legacy_loader: Any, access_token: str, config: PowerBIConfig, dataset_id: str,
    channel_name: str, filters: DashboardFilters,
) -> pd.DataFrame:
    """Shared weekly/period merge for Distribution tier, brand and SKU rows."""
    kwargs = dict(access_token=access_token, config=config, dataset_id=dataset_id,
                  channel_name=channel_name, filters=filters)
    cutover = _new_source_cutover(config)
    if cutover is None:
        return legacy_loader(**kwargs)
    metric = {"tier": "Distribution Tiers", "brand": "Distribution Brand", "sku": "Distribution SKU"}[kind]
    keys = {"tier": ["fascia", "tier"], "brand": ["product", "fascia"], "sku": ["product", "fascia", "tier", "sku"]}[kind]
    period_mode = bool(filters.period) and not filters.week
    # One cooler-size store-tier mapping per run, shared by the legacy and new-model weeks.
    blocks, block_diagnostics = _store_tier_blocks(
        access_token=access_token, config=config, filters=filters, channel_name=channel_name,
    )
    diagnostics: list[dict[str, Any]] = [
        item for item in [*_store_universe_diagnostics(config, channel_name), *block_diagnostics]
        if kind == "tier" or item["status"] != "ok"
    ]
    loader_kwargs = {**kwargs, "tier_blocks": blocks}
    if period_mode:
        periods = _period_weeks(_report_week_periods(access_token=access_token, config=config, channel_name=channel_name))
        period_weeks = sorted({week for label in _filter_values(filters.period) for week in periods.get(label, [])},
                              key=_week_sort_key)
        new_weeks = _new_source_weeks(period_weeks, cutover)
        if not new_weeks:
            return legacy_loader(**kwargs)
        legacy_weeks = [week for week in period_weeks if not _is_new_source_week(week, cutover)]
        legacy = pd.DataFrame(columns=TIDY_ROW_COLUMNS)
        if legacy_weeks:
            legacy = _call_legacy_rows(
                legacy_loader, required=False, diagnostics=diagnostics, metric=metric,
                **{**loader_kwargs, "filters": replace(filters, period=(), week=tuple(legacy_weeks))},
            )
            legacy = legacy[legacy["period"].isin(legacy_weeks)] if not legacy.empty else legacy
    else:
        planned = (
            _new_source_weeks(_distribution_week_values_for_query(filters, max_weeks=_history_week_count(config)), cutover)
            if filters.week else []
        )
        legacy = _call_legacy_rows(legacy_loader, required=not planned, diagnostics=diagnostics, metric=metric,
                                   **loader_kwargs)
        new_weeks = planned if filters.week else _unselected_new_source_weeks(
            access_token=access_token, config=config, channel_name=channel_name, cutover=cutover, legacy=legacy,
        )
        if not new_weeks:
            return _with_source_diagnostics(legacy, diagnostics)
    legacy_trend = legacy[legacy["chart_group"] != "distribution_tier_target"] if not legacy.empty else legacy

    def build() -> pd.DataFrame:
        frame = _availability_frame(
            access_token=access_token, config=config, filters=filters, channel_name=channel_name,
            weeks=new_weeks, group_by=kind, section_override="Drink Now" if kind == "tier" else None,
            tier_blocks=blocks,
        )
        diagnostics.append(_cutover_note(metric, cutover, "the Client Availability model", new_weeks))
        diagnostics.extend(
            {**item, "metric": metric} for item in frame.attrs.get("source_diagnostics", [])
        )
        if kind == "brand":
            diagnostics.append(_hybrid_diagnostic(
                "brand-product-list", "ok", metric,
                "Brand figures keep the same product list every week: "
                + " and ".join(availability_source.BRAND_EXCLUDED_PRODUCTS)
                + " are new in Field System (never checked in PFS), so they keep their SKU figures but are left out "
                "of the brand figure.",
            ))
        if frame.empty:
            return pd.DataFrame(columns=TIDY_ROW_COLUMNS)
        if kind == "tier":
            return _availability_tier_rows(frame, channel_name=channel_name)
        if kind == "brand":
            return _availability_brand_rows(frame, channel_name=channel_name)
        legacy_labels = [
            *_legacy_sku_labels(access_token=access_token, config=config, channel_name=channel_name),
            *legacy_trend.get("sku", pd.Series(dtype="object")).dropna().astype(str).tolist(),
        ]
        rows = _availability_sku_rows(frame, channel_name=channel_name, legacy_labels=legacy_labels)
        if not legacy_trend.empty and not rows.empty:
            # A mapped SKU keeps its legacy brand so each label stays a single (brand, SKU) series.
            legacy_brand = (
                legacy_trend.dropna(subset=["sku", "product"])
                .assign(_week=lambda frame: frame["period"].map(_week_sort_key))
                .sort_values("_week").groupby("sku")["product"].last()
            )
            rows["product"] = [legacy_brand.get(sku, product) for sku, product in zip(rows["sku"], rows["product"])]
        return rows

    new_rows = _new_source_rows(metric, filters, AVAILABILITY_UNSUPPORTED_FILTERS, build, diagnostics)
    weekly = _concat_tidy_frames([_drop_new_source_weeks(legacy_trend, cutover), new_rows])
    weekly = weekly.replace([float("inf"), float("-inf")], pd.NA).dropna(subset=["value"])
    if kind == "tier" and not weekly.empty:
        weekly["tier_target"] = weekly["tier"].map(TIER_TARGETS)
        weekly["target_delta"] = pd.to_numeric(weekly["value"], errors="coerce") - weekly["tier_target"]
    if period_mode:
        source = f"hybrid-distribution-{kind}:period-aggregate:legacy+{AVAILABILITY_SOURCE}"
        result = _distribution_period_mean(weekly, keys=keys, filters=filters, source=source)
        if kind == "tier" and not result.empty:
            result["tier_target"] = result["tier"].map(TIER_TARGETS)
            result["target_delta"] = result["value"] - result["tier_target"]
    else:
        result = _sort_by_week(weekly, keys)
        if kind == "tier" and not result.empty:
            result = _attach_calendar_week_deltas(result, keys=["fascia", "tier"], value_column="value",
                                                  delta_column="wow_delta")
            result["wow_delta_label"] = result["wow_delta"].map(_format_delta_pp)
        result = _scope_as_of_history(result, filters=filters, max_weeks=_history_week_count(config))
        _require_weekly_grain(result, keys, metric=metric)
    if kind == "tier" and not result.empty:
        targets = result.copy()
        targets["metric"] = "Distribution Target %"
        targets["value"] = targets["tier_target"]
        targets["source"] = f"tier-target-config:{channel_name}:{dataset_id}"
        targets["chart_group"] = "distribution_tier_target"
        targets["wow_delta"] = pd.NA
        targets["wow_delta_label"] = pd.NA
        targets["target_delta"] = pd.NA
        targets["lfl_prev_value"] = pd.NA
        result = _concat_tidy_frames([result, targets.dropna(subset=["value"])])
    return _with_source_diagnostics(result, diagnostics)


def _hybrid_distribution_tier_rows(**kwargs: Any) -> pd.DataFrame:
    return _hybrid_distribution_rows(kind="tier", legacy_loader=_distribution_tier_rows, **kwargs)


def _hybrid_distribution_brand_rows(**kwargs: Any) -> pd.DataFrame:
    return _hybrid_distribution_rows(kind="brand", legacy_loader=_distribution_brand_rows, **kwargs)


def _hybrid_distribution_sku_rows(**kwargs: Any) -> pd.DataFrame:
    return _hybrid_distribution_rows(kind="sku", legacy_loader=_distribution_sku_rows, **kwargs)


def _region_unavailable(metric: str, anchor: str, cutover: str) -> pd.DataFrame:
    return _with_source_diagnostics(pd.DataFrame(columns=TIDY_ROW_COLUMNS), [_hybrid_diagnostic(
        "new-source-region-unavailable", "missing", metric,
        f"{anchor} is on or after the {cutover} cutover; period-end regional views are not built from the "
        "new sources yet.",
    )])


def _region_weeks(anchor: str, cutover: str) -> list[str]:
    previous = _previous_week_label(anchor)
    return [week for week in (previous, anchor) if week and _is_new_source_week(week, cutover)]


def _availability_store_regions(*, access_token: str, config: PowerBIConfig) -> dict[str, str]:
    """Region of each store in the model's store list, by LR code (the model's Store_ID is the Field System store
    number, not the SQL extracts' store id)."""
    raw = _execute_metadata_query(
        access_token=access_token, workspace_id=config.workspace_id, dataset_id=config.availability_dataset_id,
        dax_query=availability_source.STORE_RSM_QUERY, verify_ssl=config.verify_ssl,
    )
    key = availability_source.STORE_KEY_NAME
    if raw.empty or not {key, "RSM"} <= set(raw.columns):
        raise RuntimeError(f"The Client Availability store list returned no {key}/RSM rows.")
    regions = raw["RSM"].map(availability_source.region_for_rsm)
    return {
        code: region
        for code, region in zip(raw[key].map(journey_plan.normalize_code), regions) if isinstance(region, str) and code
    }


def _with_region_deltas(rows: list[dict[str, Any]], keys: list[str]) -> pd.DataFrame:
    frame = pd.DataFrame(rows)
    if frame.empty:
        return pd.DataFrame(columns=TIDY_ROW_COLUMNS)
    frame = _attach_calendar_week_deltas(frame, keys=keys, value_column="value", delta_column="wow_delta")
    frame["wow_delta_label"] = frame["wow_delta"].map(_format_delta_pp)
    return frame


def _new_source_tier1_region_rows(
    *, access_token: str, config: PowerBIConfig, filters: DashboardFilters, channel_name: str,
    anchor: str, cutover: str, diagnostics: list[dict[str, Any]],
) -> pd.DataFrame:
    frame = _availability_frame(
        access_token=access_token, config=config, filters=replace(filters, tier=("Tier 1",)),
        channel_name=channel_name, weeks=_region_weeks(anchor, cutover), group_by="rsm",
        section_override="Drink Now",
    )
    diagnostics.extend(
        {**item, "metric": "Distribution Tier 1 %"} for item in frame.attrs.get("source_diagnostics", [])
        if item["status"] != "ok"
    )
    if frame.empty:
        return pd.DataFrame(columns=TIDY_ROW_COLUMNS)
    frame["region"] = frame["RSM"].map(availability_source.region_for_rsm)
    unmapped = sorted({str(value) for value in frame.loc[frame["region"].isna(), "RSM"].dropna()})
    if unmapped:
        diagnostics.append(_hybrid_diagnostic(
            "region-rsm-unmapped", "missing", "Distribution Tier 1 %",
            "RSMs with no region mapping are left out of the regional view: " + ", ".join(unmapped),
        ))
    rows = [
        {
            "product": pd.NA, "fascia": channel_name, "period": row["period"], "period_label": row["period_label"],
            "metric": "Distribution Tier 1 %", "value": float(row["value"]),
            "source": f"{AVAILABILITY_SOURCE}:tier1-by-RSM-region:{channel_name}",
            "chart_group": "distribution_region_snapshot", "tier": "Tier 1", "sku": pd.NA, "region": row["region"],
            "lfl_prev_value": row.get("lfl_prev_value", pd.NA),
        }
        for _, row in frame.dropna(subset=["region"]).iterrows()
    ]
    result = _with_region_deltas(rows, ["fascia", "region"])
    return result[result["period"] == anchor].reset_index(drop=True) if not result.empty else result


def _new_source_share_region_rows(
    *, access_token: str, config: PowerBIConfig, filters: DashboardFilters, channel_name: str,
    anchor: str, cutover: str, diagnostics: list[dict[str, Any]],
) -> pd.DataFrame:
    visits = _sql_visits(sql_source.load_share_visits, config=config, filters=replace(filters, region=()),
                         channel_name=channel_name, metric="Regional Share", diagnostics=diagnostics)
    # Stores missing from the new store list take their journey-plan RSM's region.
    plan_regions: dict[str, str] = {}
    universe = _store_universe(config, channel_name)
    if universe is not None and "RSM" in universe.stores:
        plan_regions.update({
            journey_plan.normalize_pfs(ref): region
            for ref, region in zip(universe.stores["Pfs"], universe.stores["RSM"].map(availability_source.region_for_rsm))
            if isinstance(region, str)
        })
    store_regions = _availability_store_regions(access_token=access_token, config=config)
    week_periods = _report_week_periods(access_token=access_token, config=config, channel_name=channel_name)
    selected = {value.strip().upper() for value in _filter_values(filters.region)}
    region_weeks = _region_weeks(anchor, cutover)
    # With a Region filter the Space summary also comes from here, so it covers the whole post-cutover trend window.
    summary_weeks = (
        _new_source_weeks(_distribution_week_values_for_query(filters, max_weeks=_history_week_count(config)), cutover)
        if selected else []
    )
    rows: list[dict[str, Any]] = []
    unmapped = 0
    for week in sorted({*region_weeks, *summary_weeks}, key=_week_sort_key):
        if _week_sort_key(week) > _week_sort_key(anchor):
            continue
        captured = sql_source.share_captures(visits, sql_source.iso_week_end(week))
        if captured.empty:
            continue
        regions = (
            captured["lr_code"].map(journey_plan.normalize_code).map(store_regions) if "lr_code" in captured
            else pd.Series(pd.NA, index=captured.index, dtype="object")
        )
        if "pfs_ref" in captured:
            regions = regions.fillna(captured["pfs_ref"].map(plan_regions))
        captured = captured.assign(region=regions)
        unmapped = max(unmapped, int(captured.loc[captured["region"].isna(), "store_id"].nunique()))
        groups = []
        if week in region_weeks:
            groups.extend(
                (region, captured[captured["region"] == region], "share_region_snapshot")
                for region in sorted(captured["region"].dropna().unique()) if not selected or region in selected
            )
        if week in summary_weeks:
            groups.append((pd.NA, captured[captured["region"].isin(selected)], "summary"))
        for region, part, group in groups:
            numerator = float(part["client_facings"].fillna(0).sum())
            denominator = float(part["total_facings"].fillna(0).sum())
            if denominator <= 0:
                continue
            rows.append({
                "product": pd.NA, "fascia": channel_name, "period": week,
                "period_label": week_periods.get(week, pd.NA), "metric": "Share of Shelf %",
                "value": numerator / denominator, "numerator": numerator, "denominator": denominator,
                "model_average": pd.NA, "target_value": pd.NA, "chart_group": group, "region": region,
                "tier": pd.NA, "sku": pd.NA, "bridge_store_count": int(part["store_id"].nunique()),
                "source": f"{SQL_SHARE_SOURCE}:by-RSM-region",
            })
    if unmapped:
        diagnostics.append(_hybrid_diagnostic(
            "region-store-unmapped", "warning", "Regional Share",
            f"{unmapped} store(s) captured in the week have no RSM region (not in the new store list or the journey "
            "plan); they count in the channel total but not in any region.",
        ))
    return _with_region_deltas(rows, ["fascia", "chart_group", "region"])


def _hybrid_distribution_region_snapshot_rows(
    *, access_token: str, config: PowerBIConfig, dataset_id: str, channel_name: str,
    filters: DashboardFilters, as_of_week: str | None = None,
) -> pd.DataFrame:
    cutover = _new_source_cutover(config)
    anchor = _max_week_label(_normalized_week_values(filters.week)) or as_of_week
    if cutover and anchor and _is_new_source_week(anchor, cutover):
        if filters.period and not filters.week:
            return _region_unavailable("Distribution Tier 1 %", anchor, cutover)
        diagnostics: list[dict[str, Any]] = []
        rows = _new_source_rows(
            "Distribution Tier 1 %", filters, AVAILABILITY_UNSUPPORTED_FILTERS,
            lambda: _new_source_tier1_region_rows(
                access_token=access_token, config=config, filters=filters, channel_name=channel_name,
                anchor=anchor, cutover=cutover, diagnostics=diagnostics,
            ),
            diagnostics,
        )
        return _with_source_diagnostics(rows, diagnostics)
    return _distribution_region_snapshot_rows(
        access_token=access_token, config=config, dataset_id=dataset_id, channel_name=channel_name,
        filters=filters, as_of_week=as_of_week,
    )


def _hybrid_share_region_bridge_rows(
    *, access_token: str, config: PowerBIConfig, filters: DashboardFilters,
    channel_name: str, channel_badges: list[str], controls: pd.DataFrame,
) -> pd.DataFrame:
    cutover = _new_source_cutover(config)
    anchor = _max_week_label(_normalized_week_values(filters.week))
    if anchor is None and not controls.empty:
        anchor = _max_week_label(controls["period"].dropna().astype(str).tolist())
    if cutover and anchor and _is_new_source_week(anchor, cutover):
        if filters.period:
            return _region_unavailable("Regional Share", anchor, cutover)
        diagnostics: list[dict[str, Any]] = []
        rows = _new_source_rows(
            "Regional Share", filters, SQL_REGION_UNSUPPORTED_FILTERS,
            lambda: _new_source_share_region_rows(
                access_token=access_token, config=config, filters=filters, channel_name=channel_name,
                anchor=anchor, cutover=cutover, diagnostics=diagnostics,
            ),
            diagnostics,
        )
        return _with_source_diagnostics(rows, diagnostics)
    return _share_region_bridge_rows(
        access_token=access_token, config=config, filters=filters, channel_name=channel_name,
        channel_badges=channel_badges, controls=controls,
    )


def _audit_snapshot_anchor(
    *, access_token: str, config: PowerBIConfig, filters: DashboardFilters, channel_name: str,
) -> tuple[str | None, str | None]:
    cutover = _new_source_cutover(config)
    if cutover is None:
        return None, None
    anchor = _report_anchor_week(access_token=access_token, config=config, filters=filters, channel_name=channel_name)
    return cutover, anchor if _is_new_source_week(anchor, cutover) else None


def _hybrid_secondary_coolers_rows(
    *, access_token: str, config: PowerBIConfig, filters: DashboardFilters, channel_name: str,
) -> pd.DataFrame:
    """From the cutover: Client secondary coolers in store by type, from each store's latest audit (agreed
    5 Oct 2026: coolers in store now, not placements). Earlier anchors keep the legacy cooler model."""
    kwargs = dict(access_token=access_token, config=config, filters=filters, channel_name=channel_name)
    cutover, anchor = _audit_snapshot_anchor(**kwargs)
    if anchor is None:
        return _secondary_coolers_rows(**kwargs)
    diagnostics: list[dict[str, Any]] = []

    def build() -> pd.DataFrame:
        visits = _sql_visits(sql_source.load_secondary_coolers, config=config, filters=filters, channel_name=channel_name,
                             metric="Secondary Coolers", diagnostics=diagnostics, by_store=True)
        snapshot = sql_source.secondary_coolers_snapshot(visits, sql_source.iso_week_end(anchor))
        note = (
            f"Client secondary coolers in store at each store's latest audit to {anchor}: "
            f"{snapshot.stores_with_secondary:,} of {snapshot.stores_audited:,} stores audited have one"
            + (f"; {snapshot.store_owned:,} store-owned coolers not counted" if snapshot.store_owned else "")
        )
        diagnostics.append(_hybrid_diagnostic("secondary-coolers-audit", "ok", "Secondary Coolers", note + "."))
        return pd.DataFrame([
            {
                "product": pd.NA, "fascia": channel_name, "period": anchor, "period_label": f"As of {anchor}",
                "metric": "Secondary Coolers", "value": float(count), "source": SQL_COOLERS_SOURCE,
                "chart_group": "secondary_coolers_type", "tier": name, "sku": pd.NA, "region": pd.NA,
                "wow_delta": pd.NA, "wow_delta_label": pd.NA, "estate_note": note,
            }
            for name, count in snapshot.counts.items()
        ])

    rows = _new_source_rows("Secondary Coolers", filters, SQL_UNSUPPORTED_FILTERS, build, diagnostics)
    return _with_source_diagnostics(_sort_secondary_coolers_rows(rows), diagnostics)


def _activation_campaign(config: PowerBIConfig) -> str:
    return "BRAND_X" if config.reference_profile == "impulse-w37" else "ENERGY"


def _campaign_matches(campaign: str, campaign_type: Any) -> bool:
    """Exact BRAND_X (BRAND_X AMR is a separate campaign); the legacy ENERGY family otherwise."""
    text = " ".join(str(campaign_type or "").upper().split())
    return text == campaign if campaign == "BRAND_X" else campaign in text


def _activation_feature_codes(*, access_token: str, config: PowerBIConfig, campaign: str, year: int) -> dict[str, str]:
    """Campaign activation codes -> feature (FSDU, LAMA, BOLLARD COVER ...) from the campaign list (d_Features)."""
    raw = _execute_metadata_query(
        access_token=access_token, workspace_id=config.workspace_id, dataset_id=config.activations_dataset_id,
        dax_query=ACTIVATION_FEATURES_QUERY, verify_ssl=config.verify_ssl,
    )
    if raw.empty or not {"Activation Code", "Type", "Feature", "Year"} <= set(raw.columns):
        raise RuntimeError("The activation campaign list (d_Features) returned no rows.")
    rows = raw[raw["Year"].astype(str).str.strip() == str(year)]
    return {
        str(code).strip().upper(): str(feature).strip()
        for code, kind, feature in zip(rows["Activation Code"], rows["Type"], rows["Feature"])
        if _campaign_matches(campaign, kind) and str(code).strip()
    }


def _legacy_activation_photos(
    *, access_token: str, config: PowerBIConfig, codes: Iterable[str], channel_name: str, since: date, until: date,
) -> pd.DataFrame:
    code_list = ", ".join(f'"{_escape_dax_string(code)}"' for code in sorted(codes))
    if not code_list:
        return pd.DataFrame(columns=["code", "date", "url", "store_id"])
    raw = execute_dax_query(
        access_token=access_token, workspace_id=config.workspace_id, dataset_id=config.activations_dataset_id,
        dax_query=f"""
EVALUATE
SELECTCOLUMNS(
    FILTER(
        'f_Activations',
        'f_Activations'[Activation Code] IN {{{code_list}}}
            && CONTAINSSTRING('f_Activations'[Rep_Key], "{_coverage_team_value(channel_name)}")
            && 'f_Activations'[Date] >= DATE({since.year}, {since.month}, {since.day})
            && 'f_Activations'[Date] <= DATE({until.year}, {until.month}, {until.day})
            && NOT ISBLANK('f_Activations'[ImageLink])
    ),
    "Code", 'f_Activations'[Activation Code], "Date", 'f_Activations'[Date], "ImageLink", 'f_Activations'[ImageLink],
    "Store", 'f_Activations'[Store_ID]
)
""", verify_ssl=config.verify_ssl,
    )
    if raw.empty or not {"Code", "Date", "ImageLink"} <= set(raw.columns):
        return pd.DataFrame(columns=["code", "date", "url", "store_id"])
    return pd.DataFrame({
        "code": raw["Code"].astype(str).str.strip().str.upper(),
        "date": pd.to_datetime(raw["Date"], errors="coerce").dt.date,
        "url": raw["ImageLink"].astype(str).str.strip(),
        "store_id": raw["Store"].astype(str).str.strip() if "Store" in raw else "",
    })


def _activation_photo_path(url: str) -> Path | None:
    """Download an installation photo once (Field System / legacy Azure blob storage only)."""
    parsed = urlparse(str(url))
    if parsed.scheme != "https" or not (parsed.hostname or "").endswith(ACTIVATION_PHOTO_HOST_SUFFIX):
        return None
    suffix = Path(parsed.path).suffix.lower() if Path(parsed.path).suffix.lower() in {".jpg", ".jpeg", ".png"} else ".jpg"
    path = ACTIVATION_PHOTO_CACHE_DIR / f"{hashlib.sha256(str(url).encode()).hexdigest()[:24]}{suffix}"
    if path.exists() and path.stat().st_size > 0:
        return path
    try:
        response = requests.get(str(url), timeout=20)
        response.raise_for_status()
    except requests.RequestException:
        return None
    if not response.headers.get("Content-Type", "").lower().startswith("image/") or not response.content:
        return None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(path.suffix + ".tmp")
        temporary.write_bytes(response.content)
        temporary.replace(path)
    except OSError:
        return None
    return path


def _activation_photo_order(candidates: pd.DataFrame) -> list[str]:
    """Newest first, taking turns across activation types so the photo bank shows each type."""
    if candidates.empty:
        return []
    ordered = candidates.dropna(subset=["url"]).drop_duplicates("url").sort_values(
        ["date", "url"], ascending=[False, True], kind="stable",
    )
    queues = {feature: list(group["url"]) for feature, group in ordered.groupby("feature", sort=False)}
    picked: list[str] = []
    while any(queues.values()):
        for feature in list(queues):
            if queues[feature]:
                picked.append(queues[feature].pop(0))
    return picked


@dataclass(frozen=True)
class _ActivationPhoto:
    path: str
    banner: str = ""
    place: str = ""


def _photo_caption(badge: Any, store: Any) -> tuple[str, str]:
    """Photo-bank caption: banner in capitals and the store's place ("RETAILERB GLENVALE , MAIN ST" -> RETAILERB, Glenvale)."""
    def text(value: Any) -> str:
        return "" if value is None or pd.isna(value) else str(value)

    banner = " ".join(text(badge).split()).upper()
    if banner in {"NA", "N/A", "NAN", "NONE"}:
        banner = ""
    words = text(store).split(",")[0].split()
    size = len(banner.split())
    if banner and " ".join(words[:size]).upper() == banner:
        words = words[size:]
    return banner, re.sub(r"'S\b", "'s", " ".join(words).title())


def _pfs_ref_from_legacy_store(store_id: Any) -> str:
    """Legacy activation store keys are the PFS ref plus the team ("S0000000001IMPULSE")."""
    text = journey_plan.normalize_pfs(store_id)
    for team in ("IMPULSE", "GROCERY"):
        if text.endswith(team):
            return text[: -len(team)].strip()
    return text


def _universe_store_names(config: PowerBIConfig, channel_name: str) -> dict[str, tuple[str, str]]:
    """PFS ref -> (badge, store name) from the journey plan, for legacy photo captions."""
    universe = _store_universe(config, channel_name)
    if universe is None:
        return {}
    stores = universe.stores
    return {
        journey_plan.normalize_pfs(pfs): (str(badge or ""), str(name or ""))
        for pfs, badge, name in zip(stores["Pfs"], stores.get("Badge", ""), stores.get("Store", ""))
    }


def _activation_photos(candidates: pd.DataFrame, limit: int = ACTIVATION_PHOTO_COUNT) -> list[_ActivationPhoto]:
    captions: dict[str, tuple[str, str]] = {}
    if {"banner", "place"} <= set(candidates.columns):
        for url, banner, place in zip(candidates["url"], candidates["banner"], candidates["place"]):
            captions.setdefault(str(url), (str(banner or ""), str(place or "")))
    photos: list[_ActivationPhoto] = []
    order = _activation_photo_order(candidates)[: limit * 3]
    with ThreadPoolExecutor(max_workers=4) as pool:
        for start in range(0, len(order), limit):
            batch = order[start:start + limit]
            for url, path in zip(batch, pool.map(_activation_photo_path, batch)):
                if path is not None and len(photos) < limit:
                    photos.append(_ActivationPhoto(str(path), *captions.get(str(url), ("", ""))))
            if len(photos) >= limit:
                break
    return photos


def _hybrid_activations_rows(
    *, access_token: str, config: PowerBIConfig, filters: DashboardFilters, channel_name: str,
) -> pd.DataFrame:
    """Campaign activations to date by type against the campaign targets, with the latest installation photos.

    Legacy f_Activations count the weeks before the cutover; Field System POS Placement records count new installs
    from the cutover (a "Maintained" record is an existing unit, already counted when it went in). Targets are the
    legacy campaign / rep targets."""
    cutover = _new_source_cutover(config)
    anchor = _report_anchor_week(access_token=access_token, config=config, filters=filters, channel_name=channel_name)
    match = WEEK_LABEL_RE.fullmatch(anchor)
    if not match:
        raise RuntimeError(f"Invalid activation report week: {anchor}.")
    number, year = int(match.group(1)), int(match.group(2))
    current = _week_sort_key(_current_week_label())
    weeks = [label for label in (f"W{week} {year}" for week in range(1, number + 1)) if _week_sort_key(label) <= current]
    legacy_weeks = [week for week in weeks if not _is_new_source_week(week, cutover)]
    new_weeks = [week for week in weeks if _is_new_source_week(week, cutover)]
    campaign = _activation_campaign(config)
    diagnostics: list[dict[str, Any]] = []
    legacy = pd.DataFrame(columns=[*TIDY_ROW_COLUMNS, "target_value"])
    if legacy_weeks:
        legacy = _call_legacy_rows(
            _activations_rows, required=not new_weeks, diagnostics=diagnostics, metric="Activations Count",
            access_token=access_token, config=config, channel_name=channel_name,
            filters=replace(filters, week=tuple(legacy_weeks), period=()),
        )
        diagnostics[:] = [item for item in diagnostics if item.get("code") != "activation-time-scope-unconfirmed"]

    codes: dict[str, str] = {}
    try:
        codes = _activation_feature_codes(access_token=access_token, config=config, campaign=campaign, year=year)
    except (RuntimeError, requests.RequestException) as error:
        diagnostics.append(_hybrid_diagnostic(
            "activation-campaign-list-unavailable", "warning", "Activations Count",
            f"Campaign activation codes unavailable ({error}); Field System installs and photos omitted.",
        ))
    candidates: list[pd.DataFrame] = []
    new_counts = pd.Series(dtype="float64")
    first_dates: list[date] = []
    if new_weeks and codes:
        unsupported = [field for field in SQL_UNSUPPORTED_FILTERS if _filter_values(getattr(filters, field))]
        if unsupported:
            diagnostics.append(_hybrid_diagnostic(
                "new-source-filter-unsupported", "unsupported", "Activations Count",
                "Field System installs omitted: no mapping for " + ", ".join(unsupported) + " yet.",
            ))
        else:
            try:
                visits = _sql_visits(sql_source.load_pos_placements, config=config, filters=filters, channel_name=channel_name,
                                     metric="Activations Count", diagnostics=diagnostics)
            except (RuntimeError, requests.RequestException) as error:
                diagnostics.append(_hybrid_diagnostic(
                    "new-source-error", "error", "Activations Count",
                    f"Field System installs from {cutover} omitted: {error}",
                ))
                visits = pd.DataFrame()
            if not visits.empty:
                window = visits[
                    visits["visit_date"].map(sql_source.iso_week_label).isin(set(new_weeks))
                    & visits["code"].isin(set(codes))
                ]
                maintained = window["new_maintained"].fillna("").str.upper() == "MAINTAINED"
                installs = window[~maintained].assign(feature=lambda frame: frame["code"].map(codes))
                new_counts = installs.groupby("feature")["installed"].sum()
                if not installs.empty:
                    first_dates.append(min(installs["visit_date"]))
                    captions = [_photo_caption(badge, store) for badge, store in zip(installs["badge"], installs["store"])]
                    candidates.append(installs.assign(
                        date=installs["visit_date"], url=installs["photo_link"],
                        banner=[banner for banner, _ in captions], place=[place for _, place in captions],
                    )[["feature", "date", "url", "banner", "place"]])
                diagnostics.append(_hybrid_diagnostic(
                    "activations-field-system-installs", "ok", "Activations Count",
                    f"{campaign.title()} installs from {cutover}: {int(new_counts.sum()):,} new units in Field System "
                    f"POS Placement records; {int(maintained.sum()):,} maintained units not counted again.",
                ))
    if codes:
        until = sql_source.iso_week_end(legacy_weeks[-1]) if legacy_weeks else None
        if until is not None:
            try:
                legacy_photos = _legacy_activation_photos(
                    access_token=access_token, config=config, codes=codes, channel_name=channel_name,
                    since=date(year, 1, 1), until=until,
                )
                if not legacy_photos.empty:
                    first_dates.append(min(legacy_photos["date"].dropna(), default=until))
                    stores = _universe_store_names(config, channel_name)
                    captions = [
                        _photo_caption(*stores.get(_pfs_ref_from_legacy_store(store), ("", "")))
                        for store in legacy_photos.get("store_id", pd.Series("", index=legacy_photos.index))
                    ]
                    candidates.append(legacy_photos.assign(
                        feature=legacy_photos["code"].map(codes),
                        banner=[banner for banner, _ in captions], place=[place for _, place in captions],
                    )[["feature", "date", "url", "banner", "place"]])
            except (RuntimeError, requests.RequestException):
                pass

    types: dict[str, dict[str, float | None]] = {}
    for tier, value, target in zip(legacy.get("tier", ()), legacy.get("value", ()), legacy.get("target_value", ())):
        entry = types.setdefault(str(tier), {"value": 0.0, "target": None})
        entry["value"] = float(entry["value"] or 0.0) + (float(value) if pd.notna(value) else 0.0)
        if pd.notna(target):
            entry["target"] = float(entry["target"] or 0.0) + float(target)
    for feature, value in new_counts.items():
        entry = types.setdefault(_activation_type_from_promo(feature) or str(feature), {"value": 0.0, "target": None})
        entry["value"] = float(entry["value"] or 0.0) + float(value)
    if not types:
        return _with_source_diagnostics(pd.DataFrame(columns=[*TIDY_ROW_COLUMNS, "target_value"]), diagnostics)
    start = sql_source.iso_week_label(min(first_dates)) if first_dates else None
    span = f"{start.split()[0]}\u2013W{number}" if start and start != anchor else f"W{number}"
    window_label = f"Campaign to date ({span})"
    photos = _activation_photos(pd.concat(candidates, ignore_index=True)) if candidates else []
    if len(photos) < ACTIVATION_PHOTO_COUNT:
        diagnostics.append(_hybrid_diagnostic(
            "activation-photos-partial", "warning", "Activations Count",
            f"{len(photos)} of {ACTIVATION_PHOTO_COUNT} installation photos available for the photo bank.",
        ))
    source = f"{config.activations_dataset_id}:{campaign}:legacy [Activations]" + (
        f" to {cutover} + {SQL_POS_SOURCE}" if new_weeks else ""
    ) + "; legacy campaign/rep [Target]"
    rows = pd.DataFrame([
        {
            "product": pd.NA, "fascia": channel_name, "period": anchor, "period_label": window_label,
            "metric": "Activations Count", "value": entry["value"],
            "target_value": entry["target"] if entry["target"] is not None else pd.NA,
            "model_campaign_target": entry["target"] if entry["target"] is not None else pd.NA,
            "source": source, "chart_group": "activations_type", "tier": tier, "sku": pd.NA, "region": pd.NA,
            "wow_delta": pd.NA, "wow_delta_label": pd.NA, "campaign": campaign, "window_label": window_label,
            "photo_paths": "|".join(photo.path for photo in photos),
            "photo_labels": "|".join(f"{photo.banner}\t{photo.place}" for photo in photos),
        }
        for tier, entry in types.items()
    ])
    return _with_source_diagnostics(rows, diagnostics)


def _store_tier_mix_rows(
    *, access_token: str, config: PowerBIConfig, filters: DashboardFilters, channel_name: str,
) -> pd.DataFrame:
    """Live store mix by cooler-size tier for the Core Range page (replaces the W37 reference mix)."""
    blocks, diagnostics = _store_tier_blocks(
        access_token=access_token, config=config, filters=filters, channel_name=channel_name,
    )
    if blocks is None:
        return _with_source_diagnostics(pd.DataFrame(columns=TIDY_ROW_COLUMNS), [
            item for item in diagnostics if item["status"] != "ok"
        ])
    anchor = _report_anchor_week(access_token=access_token, config=config, filters=filters, channel_name=channel_name)
    universe = _store_universe(config, channel_name)
    store_ids = None
    if universe is not None:
        refs = set(universe.pfs_refs)
        store_ids = {store for store, ref in blocks.pfs_refs.items() if ref in refs}
    tiers = {store: tier for store, tier in blocks.tiers.items() if store_ids is None or store in store_ids}
    note = (
        f"Store mix: main cooler size audit, {len(tiers):,} "
        + ("journey-plan " if universe is not None else "")
        + f"stores as of {blocks.as_of:%d %b %Y}"
    )
    counts = {tier: list(tiers.values()).count(tier) for tier in (1, 2, 3)}
    rows = [
        {
            "product": pd.NA, "fascia": channel_name, "period": anchor, "period_label": f"As of {anchor}",
            "metric": STORE_TIER_MIX_METRIC, "value": share, "source": "field-system-sql:Q0000000117 main cooler size",
            "chart_group": "store_tier_mix", "tier": f"Tier {tier}", "sku": pd.NA, "region": pd.NA,
            "wow_delta": pd.NA, "wow_delta_label": pd.NA, "store_count": counts.get(tier, 0), "mix_note": note,
        }
        for tier, share in blocks.store_mix(store_ids).items()
    ]
    return pd.DataFrame(rows)


def _distribution_lock_source_variant(
    config: PowerBIConfig, filters: DashboardFilters, channel_name: str | None = None,
) -> str:
    if not _normalized_week_values(filters.week):
        return ""
    universe = _store_universe(config, channel_name) if channel_name else None
    rules = f"rules:{DISTRIBUTION_RULES_VERSION}" + (f":universe:{universe.digest}" if universe is not None else "")
    cutover = _new_source_cutover(config)
    if cutover is None:
        return rules
    window = _distribution_week_values_for_query(filters, max_weeks=_history_week_count(config))
    if not any(_is_new_source_week(week, cutover) for week in window):
        return rules
    return f"availability:{config.availability_dataset_id}:cutover:{cutover}:{rules}"


def load_tidy_dataframe(
    config: PowerBIConfig,
    filters: DashboardFilters | None = None,
) -> tuple[pd.DataFrame, dict[str, str]]:
    """Return observations and provenance without substituting unavailable metrics.

    ``Data Diagnostics`` is JSON containing code/status/metric/message records,
    with optional fascia, filters and product. ``Data Status`` is the highest severity:
    error, unsupported, missing, unverified, warning, or ok. Consumers must gate
    affected report sections rather than turn absent observations into zeros.

    Period Share rows expose comparison_role, comparison_for and as_of_date.
    Eposfeed's existing quantity metrics share an as_of_week cutoff; summing each
    quantity series gives its YTD total through sources["Eposfeed Cutoff"].
    attrs["report_anchor"] is the latest explicitly selected week/period, not an
    observed-row fallback. attrs["period_end_weeks"] comes from the report calendar,
    independently of observations; a missing mapping must not be inferred from rows.
    Sources mirror these as "Report Anchor" and JSON "Period End Weeks".
    """
    active_filters = filters or DashboardFilters()
    validate_dashboard_filters(active_filters)
    active_filters = replace(
        active_filters,
        week=tuple(_normalized_week_values(active_filters.week)),
        period=tuple(
            f"P{int(match.group(1))} {match.group(2)}"
            for label in _filter_values(active_filters.period)
            if (match := PERIOD_LABEL_RE.fullmatch(label))
        ),
    )
    selected_channel = _require_single_channel(active_filters.channels)
    selected_channels = [selected_channel]

    access_token = get_cached_access_token(config)
    channel_badges = _channel_badges(access_token=access_token, config=config, channels=selected_channels)

    metric_group_map = {
        "Coverage %": "Coverage",
        "Distribution %": "Distribution",
        "Distribution Target %": "Distribution",
        "Distribution Tier 1 %": "Distribution",
        "Space %": "Distribution",
        "Cases Transferred": "Cases",
        "Share of Shelf %": "Share of Shelf",
        "Secondary Coolers": "Secondary Coolers",
        "Activations Count": "Activations",
        "Eposfeed Qty Current": "Eposfeed",
        "Eposfeed Qty Prior": "Eposfeed",
        "Eposfeed YoY %": "Eposfeed",
    }

    frames: list[pd.DataFrame] = []
    source_index: dict[str, str] = {}
    regional_bridge_checks: list[dict[str, Any]] = []
    report_anchors = sorted(
        _filter_values(active_filters.period) or _normalized_week_values(active_filters.week),
        key=_period_sort_key if active_filters.period else _week_sort_key,
    )
    report_anchor = report_anchors[-1] if report_anchors else None
    period_end_weeks: dict[str, str] = {}
    diagnostics: list[dict[str, Any]] = [
        {
            "code": "coverage-definition-unverified", "status": "unverified", "metric": "Coverage %",
            "message": "The period-week Journey Plan denominator remains unverified; year indexing is corrected, not its business definition.",
        },
        {
            "code": "as-of-eligibility-unverified", "status": "unverified", "metric": "Distribution / Share / Cases",
            "message": "Existing eligible-store DAX is preserved. Relationship-dependent carry-forward and supplier additivity require model validation.",
        },
    ]
    source_index["BRANDD Universe"] = (
        "BRANDD = flavour at each off-licence store's latest positive BRANDD capture / off-licence stores "
        f"(Client_brandd_OffLicence store list {config.brandd_dataset_id}; agreed 5 Oct 2026). Legacy weeks are "
        "rebuilt from the retired distribution model's BRANDD visits and reproduce the BRANDD report's store statuses "
        "exactly; from the cutover, Field System captures are added."
    )
    if config.reference_profile == "impulse-w37":
        diagnostics.append({
            "code": "brand-deck-basis", "status": "ok", "metric": "Distribution %",
            "message": "Impulse brand values are the simple average of the brand's SKU-page values each week, the "
            "client deck's definition (agreed 6 October 2026; reproduces the W31 deck: Energy 96.5, Sport 81.4, "
            "Zero 80.4, BrandX 70.6). A brand with no SKU page keeps total stocked / total checked.",
        })
        diagnostics.append({
            "code": "cooler-count-definition-unverified", "status": "unverified",
            "metric": "Secondary Coolers",
            "message": "Secondary Coolers currently counts dim_CoolerType responses by type. "
            "Native [# Total Coolers] and [# Total New Coolers] have different totals/grains; "
            "the placed-units/type definition is not reconciled to the reference and has not been switched to match it.",
        })
    if active_filters.period:
        diagnostics.append({
            "code": "period-aggregation-unverified", "status": "unverified", "metric": "Distribution / Cases",
            "message": "Legacy period Distribution averages and Cases sums retain their existing definitions; their authoritative period aggregation is unverified. Share uses period-end snapshots, not these aggregations.",
        })
        try:
            period_end_weeks = _period_end_week_map(_distribution_calendar_pairs(
                access_token=access_token, config=config,
                dataset_id=_distribution_dataset_id(config, selected_channel),
            ))
        except (RuntimeError, requests.RequestException) as error:
            diagnostics.append({
                "code": "period-end-calendar-error", "status": "error", "metric": "Report",
                "message": f"Cannot establish report-calendar period endpoints: {error}",
            })
        missing_endpoints = set(_period_labels_for_comparison(active_filters)) - set(period_end_weeks)
        if missing_endpoints:
            diagnostics.append({
                "code": "period-end-calendar-missing", "status": "missing", "metric": "Report",
                "message": "No calendar endpoint for " + ", ".join(sorted(missing_endpoints, key=_period_sort_key))
                + "; do not substitute the last observed week.",
            })
    visit_filters = {"rtm", "rbm", "rsm", "sm", "badges", "store_names"}
    supported = {
        "Coverage %": visit_filters, "Cases Transferred": visit_filters,
        "Cases Detail": visit_filters, "Share of Shelf %": visit_filters | {"region"},
        "Regional Share": visit_filters | {"region"},
        "Secondary Coolers": {"rsm", "sm", "badges"},
        "Activations Count": {"sm", "rsm", "badges", "store_names"}, "Eposfeed": {"rtm", "rsm"},
    }

    def fetch(metric: str, loader: Any, **kwargs: Any) -> pd.DataFrame:
        scoped = kwargs.get("filters", active_filters)
        if metric == "Cases Detail" and selected_channel != CHANNEL_CONVENIENCE:
            return pd.DataFrame(columns=TIDY_ROW_COLUMNS)
        unsupported = [
            field for field in ("rtm", "rbm", "region", "rsm", "sm", "tier", "section", "products", "badges", "store_names")
            if metric in supported and field not in supported[metric] and _filter_values(getattr(scoped, field))
        ]
        if metric == "Distribution Tier 1 %" and any(
            tier != "Tier 1" for tier in _filter_values(scoped.tier)
        ):
            unsupported.append("tier")
        context = {"metric": metric, "fascia": _filter_label(scoped.badges) or selected_channel}
        if unsupported:
            diagnostics.append({
                **context, "code": "unsupported-filter", "status": "unsupported", "filters": unsupported,
                "message": "Metric omitted: no verified mapping for " + ", ".join(unsupported) + ".",
            })
            return pd.DataFrame(columns=TIDY_ROW_COLUMNS)
        if metric in {"Cases Transferred", "Cases Detail"} and not scoped.badges and not kwargs.get("channel_badges"):
            diagnostics.append({
                **context, "code": "missing-channel-scope", "status": "missing",
                "message": "Cases omitted: the channel badge universe is unavailable; querying the whole dataset would be unscoped.",
            })
            return pd.DataFrame(columns=TIDY_ROW_COLUMNS)
        try:
            rows = loader(**kwargs)
        except RegionBridgeError as error:
            diagnostics.append({**context, "code": error.code, "status": "error", "message": str(error)})
            return pd.DataFrame(columns=TIDY_ROW_COLUMNS)
        except (RuntimeError, requests.RequestException) as error:
            diagnostics.append({**context, "code": "query-error", "status": "error", "message": str(error)})
            source_index.setdefault(metric, "")
            source_index[metric] += f"unavailable ({error}); "
            return pd.DataFrame(columns=TIDY_ROW_COLUMNS)
        diagnostics.extend(rows.attrs.get("source_diagnostics", []))
        if rows.empty:
            diagnostics.append({
                **context, "code": "no-observations", "status": "missing",
                "message": "No observations returned for this scope; absence is not zero.",
            })
            return rows
        if metric == "Share of Shelf %":
            denominator = pd.to_numeric(rows.get("denominator"), errors="coerce")
            numerator = pd.to_numeric(rows.get("numerator"), errors="coerce")
            ratio = numerator / denominator.where(denominator != 0)
            mismatch = denominator.isna() | numerator.isna() | (denominator <= 0)
            mismatch |= (pd.to_numeric(rows["value"], errors="coerce") - ratio).abs() > 1e-8
            if mismatch.any():
                diagnostics.append({
                    **context, "code": "share-components-mismatch", "status": "error",
                    "message": "Share percentages do not reconcile to valid returned facings numerator/denominator.",
                })
        if metric == "Activations Count" and rows["target_value"].isna().any():
            diagnostics.append({
                **context, "code": "activation-target-missing", "status": "missing",
                "message": "Some activation target denominators are unavailable; missing targets are not zero.",
            })
        weeks = _normalized_week_values(scoped.week)
        snapshot_metrics = {
            "Coverage %", "Cases Transferred", "Share of Shelf %",
            "Distribution Brand", "Distribution SKU", "Distribution Tiers", "Distribution Tier 1 %",
        }
        if len(weeks) == 1 and metric in snapshot_metrics and weeks[0] not in set(rows["period"]):
            diagnostics.append({
                **context, "code": "selected-week-missing", "status": "missing",
                "message": f"No {weeks[0]} observation; historical rows must not replace the selected snapshot.",
            })
        if metric == "Share of Shelf %" and scoped.period:
            current = rows[rows.get("comparison_role", pd.Series(index=rows.index, dtype="string")) == "current"]
            missing_periods = set(_filter_values(scoped.period)) - set(current["period_label"])
            if missing_periods:
                diagnostics.append({
                    **context, "code": "selected-period-missing", "status": "missing",
                    "message": "Missing period-end snapshot: " + ", ".join(sorted(missing_periods)),
                })
            if not current.empty and current["wow_delta"].isna().any():
                diagnostics.append({
                    **context, "code": "comparison-period-missing", "status": "missing",
                    "message": "The immediately previous period-end Share snapshot is unavailable.",
                })
        return rows

    filter_variants: list[tuple[str, DashboardFilters]] = [(selected_channel, active_filters)]
    if selected_channel == CHANNEL_GROCERY and not active_filters.badges and not active_filters.store_names:
        filter_variants = [
            ("RETAILER_A", replace(active_filters, badges=("RETAILER_A",))),
            ("RETAILER_E", replace(active_filters, badges=("RETAILER_E",))),
        ]

    for channel_name in selected_channels:
        dataset_id = _distribution_dataset_id(config, channel_name)
        if not dataset_id:
            continue

        for fascia_name, scoped_filters in filter_variants:
            coverage_rows = _with_fascia(
                fetch("Coverage %", _hybrid_coverage_rows,
                    access_token=access_token,
                    config=config,
                    filters=scoped_filters,
                    channel_name=selected_channel,
                    channel_badges=channel_badges,
                ),
                fascia_name,
            )
            cases_rows = _with_fascia(
                fetch("Cases Transferred", _hybrid_cases_rows,
                    access_token=access_token,
                    config=config,
                    filters=scoped_filters,
                    channel_name=selected_channel,
                    channel_badges=channel_badges,
                ),
                fascia_name,
            )
            cases_detail_rows = _with_fascia(
                fetch("Cases Detail", _hybrid_cases_detail_rows,
                    access_token=access_token,
                    config=config,
                    filters=scoped_filters,
                    channel_name=selected_channel,
                    channel_badges=channel_badges,
                ),
                fascia_name,
            )
            share_rows = _with_fascia(
                fetch("Share of Shelf %", _hybrid_share_rows,
                    access_token=access_token,
                    config=config,
                    filters=replace(scoped_filters, region=()),
                    channel_name=selected_channel,
                    channel_badges=channel_badges,
                ),
                fascia_name,
            )
            bridged_share = _with_fascia(
                fetch(
                    "Regional Share", _hybrid_share_region_bridge_rows,
                    access_token=access_token, config=config, filters=scoped_filters,
                    channel_name=selected_channel, channel_badges=channel_badges, controls=share_rows,
                ),
                fascia_name,
            )
            regional_bridge_checks.extend(
                {"fascia": fascia_name, **check}
                for check in bridged_share.attrs.get("region_bridge_checks", [])
            )
            share_region_rows = bridged_share[bridged_share["chart_group"] == "share_region_snapshot"].copy()
            if scoped_filters.region:
                share_rows = bridged_share[bridged_share["chart_group"] == "summary"].copy()
            scoped_summary_rows = _concat_tidy_frames([coverage_rows, cases_rows, share_rows])
            scoped_as_of_week = _determine_as_of_week(scoped_summary_rows) if not scoped_summary_rows.empty else None

            distribution_lock_used = False
            lock_state_label = "not-applicable" if config.distribution_week_lock_enabled else "disabled"
            if _distribution_week_lock_active(config=config, filters=scoped_filters):
                lock_key = _distribution_week_lock_signature(
                    channel_name=channel_name,
                    dataset_id=dataset_id,
                    filters=scoped_filters,
                    reference_profile=config.reference_profile,
                    workspace_id=config.workspace_id,
                    source_variant=_distribution_lock_source_variant(config, scoped_filters, channel_name),
                )
                try:
                    locked_distribution_rows = _load_distribution_week_lock(lock_key=lock_key)
                except RuntimeError as error:
                    locked_distribution_rows = None
                    diagnostics.append({
                        "metric": "Distribution %", "code": "invalid-week-lock",
                        "status": "warning", "message": str(error),
                    })
                if locked_distribution_rows is not None and not locked_distribution_rows.empty:
                    metadata = locked_distribution_rows.attrs.get("lock_metadata", {})
                    missing = _distribution_lock_missing(
                        locked_distribution_rows, filters=scoped_filters, channel_name=channel_name,
                        expected_manifest=metadata.get("series_manifest"),
                    )
                    if (
                        not missing and metadata.get("selected_week") == _normalized_week_values(scoped_filters.week)[0]
                        and metadata.get("reference_profile") == config.reference_profile
                    ):
                        distribution_lock_used = True
                        lock_state_label = "loaded"
                        brand_rows = locked_distribution_rows[
                            locked_distribution_rows["chart_group"] == "distribution_brand"
                        ].copy()
                        sku_rows = locked_distribution_rows[
                            locked_distribution_rows["chart_group"] == "distribution_sku"
                        ].copy()
                        tier_rows = locked_distribution_rows[
                            locked_distribution_rows["chart_group"].isin(
                                ["distribution_tier_trend", "distribution_tier_target"]
                            )
                        ].copy()
                        region_rows = locked_distribution_rows[
                            locked_distribution_rows["chart_group"] == "distribution_region_snapshot"
                        ].copy()
                    else:
                        lock_state_label = "rebuild-missing-groups"
                else:
                    lock_state_label = "create-new"

            if not distribution_lock_used:
                sku_rows = _with_fascia(
                    fetch("Distribution SKU", _hybrid_distribution_sku_rows,
                        access_token=access_token,
                        config=config,
                        dataset_id=dataset_id,
                        channel_name=channel_name,
                        filters=scoped_filters,
                    ),
                    fascia_name,
                )
                fallback_brand_rows = _with_fascia(
                    fetch("Distribution Brand", _hybrid_distribution_brand_rows,
                        access_token=access_token,
                        config=config,
                        dataset_id=dataset_id,
                        channel_name=channel_name,
                        filters=scoped_filters,
                    ),
                    fascia_name,
                )
                brand_rows = fallback_brand_rows
                page_skus = _brand_page_skus(config.reference_profile) if channel_name == CHANNEL_CONVENIENCE else ()
                if page_skus:
                    brand_rows = _deck_basis_brand_rows(
                        sku_rows, fallback_brand_rows, page_skus=page_skus, channel_name=channel_name,
                    )
                tier_rows = _with_fascia(
                    fetch("Distribution Tiers", _hybrid_distribution_tier_rows,
                        access_token=access_token,
                        config=config,
                        dataset_id=dataset_id,
                        channel_name=channel_name,
                        filters=scoped_filters,
                    ),
                    fascia_name,
                )
                region_rows = _with_fascia(
                    fetch("Distribution Tier 1 %", _hybrid_distribution_region_snapshot_rows,
                        access_token=access_token,
                        config=config,
                        dataset_id=dataset_id,
                        channel_name=channel_name,
                        filters=scoped_filters,
                        as_of_week=scoped_as_of_week,
                    ),
                    fascia_name,
                )
                if len(_normalized_week_values(scoped_filters.week)) == 1:
                    rows_to_lock = _concat_tidy_frames([brand_rows, sku_rows, tier_rows, region_rows])
                    missing = _distribution_lock_missing(
                        rows_to_lock, filters=scoped_filters, channel_name=channel_name,
                    )
                    lock_active = _distribution_week_lock_active(config=config, filters=scoped_filters)
                    if lock_active and not rows_to_lock.empty and not missing:
                        lock_key = _distribution_week_lock_signature(
                            channel_name=channel_name,
                            dataset_id=dataset_id,
                            filters=scoped_filters,
                            reference_profile=config.reference_profile,
                            workspace_id=config.workspace_id,
                            source_variant=_distribution_lock_source_variant(config, scoped_filters, channel_name),
                        )
                        _save_distribution_week_lock(
                            lock_key=lock_key, rows=rows_to_lock,
                            selected_week=_normalized_week_values(scoped_filters.week)[0],
                            reference_profile=config.reference_profile,
                        )
                        if lock_state_label in {"create-new", "rebuild-missing-groups"}:
                            lock_state_label = "saved"
                    elif missing:
                        lock_state_label = "incomplete-not-saved" if lock_active else "disabled-incomplete"
                        diagnostics.append({
                            "metric": "Distribution %", "fascia": fascia_name,
                            "code": "incomplete-week-lock", "status": "missing",
                            "message": "; ".join(missing),
                        })
            frames.extend(
                [
                    brand_rows,
                    sku_rows,
                    tier_rows,
                    region_rows,
                    coverage_rows,
                    cases_rows,
                    cases_detail_rows,
                    share_rows,
                    share_region_rows,
                ]
            )

            try:
                secondary_coolers_rows = _with_fascia(
                    fetch("Secondary Coolers", _hybrid_secondary_coolers_rows,
                        access_token=access_token,
                        config=config,
                        filters=scoped_filters,
                        channel_name=selected_channel,
                    ),
                    fascia_name,
                )
                frames.append(secondary_coolers_rows)
                source_index.setdefault("Secondary Coolers", "")
                source_index["Secondary Coolers"] += (
                    f"{fascia_name}:{SQL_COOLERS_SOURCE}; "
                    if not secondary_coolers_rows.empty
                    and secondary_coolers_rows["source"].astype(str).eq(SQL_COOLERS_SOURCE).all()
                    else f"{fascia_name}:{config.cooler_dataset_id}:dim_CoolerType counts; "
                )
            except (RuntimeError, requests.RequestException) as error:
                source_index.setdefault("Secondary Coolers", "")
                source_index["Secondary Coolers"] += (
                    f"{fascia_name}:{config.cooler_dataset_id}:unavailable ({error}); "
                )

            try:
                activations_rows = _with_fascia(
                    fetch("Activations Count", _hybrid_activations_rows,
                        access_token=access_token,
                        config=config,
                        filters=scoped_filters,
                        channel_name=selected_channel,
                    ),
                    fascia_name,
                )
                frames.append(activations_rows)
                source_index.setdefault("Activations Count", "")
                activation_sources = (
                    activations_rows["source"].dropna().astype(str).unique().tolist()
                    if "source" in activations_rows.columns else []
                )
                source_index["Activations Count"] += (
                    f"{fascia_name}:{activation_sources[0]} (campaign to date); " if activation_sources
                    else f"{fascia_name}:{config.activations_dataset_id}:{_activation_campaign(config)}: no rows; "
                )
            except (RuntimeError, requests.RequestException) as error:
                source_index.setdefault("Activations Count", "")
                source_index["Activations Count"] += (
                    f"{fascia_name}:{config.activations_dataset_id}:unavailable ({error}); "
                )

            if selected_channel in STORE_TIER_CHANNELS:
                mix_rows = _store_tier_mix_rows(
                    access_token=access_token, config=config, filters=scoped_filters, channel_name=selected_channel,
                )
                diagnostics.extend(
                    item for item in mix_rows.attrs.get("source_diagnostics", []) if item not in diagnostics
                )
                frames.append(_with_fascia(mix_rows, fascia_name))

            source_index.setdefault("Distribution %", "")
            source_index["Distribution %"] += (
                f"{fascia_name}:{dataset_id}:query-scoped Latest As Of measure "
                "(latest Audit visit per store on or before each calendar context); "
            )
            source_index.setdefault("Distribution Week Lock", "")
            selected_week_values = sorted(_normalized_week_values(scoped_filters.week), key=_week_sort_key)
            selected_week_text = ",".join(selected_week_values) if selected_week_values else "none"
            source_index["Distribution Week Lock"] += (
                f"{fascia_name}:{selected_week_text}:{lock_state_label}; "
            )
            source_index.setdefault("Distribution Tier 1 %", "")
            source_index["Distribution Tier 1 %"] += (
                f"{fascia_name}:{dataset_id}:region snapshot with Tier 1 filter and default Section=Drink Now; "
            )
            source_index.setdefault("Distribution Target %", "")
            source_index["Distribution Target %"] += (
                f"{fascia_name}:{dataset_id}:tier target map(95/80/75), default Section=Drink Now; "
            )
            source_index.setdefault("Space %", "")
            source_index["Space %"] += (
                f"{fascia_name}:{config.share_dataset_id}:"
                + ("regional Facings % and numerator/denominator via validated as-of Store ID bridge; "
                   if not share_region_rows.empty else "regional facings unavailable; see Data Diagnostics; ")
            )
            source_index.setdefault("Coverage %", "")
            source_index["Coverage %"] += (
                f"{fascia_name}:{config.coverage_dataset_id}+{config.journey_plan_dataset_id}:"
                "visit coverage (# Visits / Journey Plan rows by period-week); "
            )
            source_index.setdefault("Cases Transferred", "")
            source_index["Cases Transferred"] += (
                f"{fascia_name}:{config.cases_dataset_id}:"
                "query-scoped Latest As Of # Cases Ordered (badge-scoped); "
            )
            if not cases_detail_rows.empty:
                source_index.setdefault("Cases Detail", "")
                source_index["Cases Detail"] += (
                    f"{fascia_name}:{config.cases_dataset_id}:"
                    "supplier snapshot plus rest-of-trade weekly history; "
                )
            source_index.setdefault("Share of Shelf %", "")
            source_index["Share of Shelf %"] += (
                f"{fascia_name}:{config.share_dataset_id}:"
                "query-scoped Latest As Of Facings % = # Client Facings / # Total Facings "
                "(Impulse excludes only RETAILER_A/RETAILER_E; Grocery uses RETAILER_A/RETAILER_E); "
            )

    try:
        eposfeed_rows = fetch("Eposfeed", _eposfeed_rows,
            access_token=access_token,
            config=config,
            filters=active_filters,
        )
        frames.append(eposfeed_rows)
        source_index.setdefault("Eposfeed", f"{config.eposfeed_dataset_id}:Fact_Orders quantity by week (current vs prior year)")
        if not eposfeed_rows.empty and "as_of_week" in eposfeed_rows:
            source_index["Eposfeed Cutoff"] = str(eposfeed_rows["as_of_week"].iloc[0])
            if not (eposfeed_rows["metric"] == "Eposfeed Qty Prior").any():
                diagnostics.append({
                    "code": "comparison-year-missing", "status": "missing", "metric": "Eposfeed",
                    "message": "Prior-year quantities are missing through the shared chart/YTD cutoff.",
                })
    except (RuntimeError, requests.RequestException) as error:
        source_index["Eposfeed"] = f"{config.eposfeed_dataset_id}:unavailable ({error})"

    cutover = _new_source_cutover(config)
    coverage_on_new_source = False
    if cutover:
        sql_config = sql_source.SqlSourceConfig.from_env()
        source_index["Source Cutover"] = (
            f"From {cutover}: Distribution = Client Availability model {config.availability_dataset_id} "
            "([% Availability], store results carried forward to the next visit; Brandb Pineapple & Passionfruit "
            "NAS Conc 850ml left out of Tier 3, confirmed 5 Oct 2026); BRANDD = flavour captured / off-licence stores "
            f"(BRANDD report {config.brandd_dataset_id} store list and last checks, then Field System checks); "
            f"Coverage, Share of Shelf and Cases = Field System SQL {sql_config.server}/{sql_config.database} "
            "(Coverage: completed / scheduled Agency calls, period to date; Share and Cases: latest store visit as of "
            "each week); Secondary Coolers = Client secondary coolers in store at each store's latest audit "
            "(Q0000000121/Q0000000122); Activations = additional features achieved in the audit "
            "(Q0000000183-Q0000000191, period to date). Regions come from RSM territory (approved 5 Oct 2026): "
            + ", ".join(f"{rsm} = {region.title()}" for rsm, region in availability_source.RSM_REGIONS.items())
            + ". Earlier weeks stay on the legacy models. Every week: Tier 2 and 3 Drink Now SKUs count only in "
            "stores whose main cooler (Q0000000117) is 12ft+ / 16ft+ (confirmed 5 Oct 2026)."
        )
        anchor_week = (
            _max_week_label(_normalized_week_values(active_filters.week)) if active_filters.week
            else period_end_weeks.get(report_anchor) if report_anchor else None
        )
        if anchor_week and _is_new_source_week(anchor_week, cutover):
            coverage_on_new_source = True
            # Coverage, Secondary Coolers and Activations now come from the Field System audit for this anchor.
            diagnostics[:] = [
                item for item in diagnostics
                if item.get("code") not in {"coverage-definition-unverified", "cooler-count-definition-unverified"}
            ]

    if not any(not frame.empty for frame in frames):
        diagnostics.append({
            "code": "no-report-data", "status": "missing", "metric": "Report",
            "message": "No rows were returned for the selected filters. See source diagnostics; do not export empty KPIs.",
        })

    tidy_df = _concat_tidy_frames(frames)
    tidy_df["product"] = tidy_df["product"].astype("string").str.strip()
    tidy_df.loc[tidy_df["product"] == "", "product"] = pd.NA
    tidy_df["fascia"] = tidy_df["fascia"].astype("string").str.strip()
    tidy_df["period"] = tidy_df["period"].astype("string").str.strip().map(_normalize_week_label)
    tidy_df["period_label"] = tidy_df["period_label"].astype("string").str.strip()
    tidy_df["metric"] = tidy_df["metric"].astype("string").str.strip()
    tidy_df["chart_group"] = tidy_df["chart_group"].astype("string").str.strip()
    tidy_df["tier"] = tidy_df["tier"].astype("string").str.strip()
    tidy_df["sku"] = tidy_df["sku"].map(_normalize_sku_label).astype("string")
    tidy_df["region"] = tidy_df["region"].map(_normalize_region_label).astype("string")
    tidy_df["value"] = pd.to_numeric(tidy_df["value"], errors="coerce")
    tidy_df["wow_delta"] = pd.to_numeric(tidy_df["wow_delta"], errors="coerce")
    tidy_df["kpi_group"] = tidy_df["metric"].map(metric_group_map).fillna(tidy_df["metric"]).astype(str)
    tidy_df = tidy_df.dropna(subset=["value"])

    if not active_filters.week and not active_filters.period:
        as_of_week = _determine_as_of_week(tidy_df)
        if as_of_week:
            cutoff = _week_sort_key(as_of_week)
            exempt_chart_groups = {
                "secondary_coolers_type",
                "activations_type",
                "eposfeed_yoy",
                "eposfeed_yoy_pct",
                "cases_rest_of_trade_trend",
                "store_tier_mix",
            }
            keep_mask = tidy_df["chart_group"].isin(exempt_chart_groups) | tidy_df["period"].map(
                lambda value: _week_sort_key(str(value)) <= cutoff
            )
            tidy_df = tidy_df[keep_mask]
            source_index["As-of Week"] = as_of_week

    source_index["Coverage Definition"] = (
        "From the cutover: completed / scheduled Agency calls (store-days), period to date from the cutover week; "
        "Stores = stores with a completed call / stores with any scheduled call (agreed 5 Oct 2026)."
        if coverage_on_new_source else "UNVERIFIED: period-week Journey Plan denominator."
    )
    source_index["Coverage Supporting Measures"] = (
        "Weekly rows expose model_week_visits, model_week_distinct_stores_visited, "
        "model_store_universe and model_week_coverage from native model measures. "
        "These do not redefine the legacy period-to-date Coverage % value."
    )
    source_index["As-of Eligibility"] = "UNVERIFIED: original eligible-store expression preserved; model validation required."
    source_index["Activations Time Policy"] = (
        "Selected calendar-date activity / model campaign-rep target. "
        "Campaign-to-date and inclusion of BRAND_X AMR require confirmation; no cumulative count is substituted."
    )
    source_index["Eposfeed Time Basis"] = (
        "Fact_Orders reporting Year and padded Week # (W01...), bounded by the selected reporting week. "
        "This is not the one-week-later Submitted-date calendar axis."
    )
    source_index["Regional Share Bridge"] = json.dumps(regional_bridge_checks, ensure_ascii=False)
    if active_filters.period:
        source_index["Share Period Policy"] = "Latest As Of selected period end; comparator immediately previous period end."
    if report_anchor is not None:
        source_index["Report Anchor"] = report_anchor
    source_index["Period End Weeks"] = json.dumps(period_end_weeks, sort_keys=True)
    priorities = {"ok": 0, "warning": 1, "unverified": 2, "missing": 3, "unsupported": 4, "error": 5}
    source_index[DATA_STATUS_KEY] = max(
        (item["status"] for item in diagnostics), key=priorities.__getitem__, default="ok"
    )
    source_index[DATA_DIAGNOSTICS_KEY] = json.dumps(diagnostics, ensure_ascii=False)
    source_index = {metric: details.strip() for metric, details in source_index.items() if details.strip()}
    tidy_df = tidy_df.reset_index(drop=True)
    tidy_df.attrs.update({
        "report_anchor": report_anchor,
        "report_anchors": report_anchors,
        "period_end_weeks": period_end_weeks,
    })
    return tidy_df, source_index
