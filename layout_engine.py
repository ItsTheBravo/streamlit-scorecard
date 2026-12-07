from __future__ import annotations

from datetime import date
import math
import re
import textwrap
from typing import Any

import pandas as pd
from core_range_spec import TREND_PAGE_GROUPS, infer_product_from_sku, normalize_sku_key
from deck_contracts import GROCERY_WEEKLY_W36
from report_profiles import (
    GROCERY_WEEKLY_W39, IMPULSE_WEEKLY_W37, get_report_profile, grocery_w39_chart_range, w37_chart_range,
)
from scorecard_content import metric_snapshot, series_delta
from scorecard_time import latest_pair, parse_label, trailing_weeks

ChartSpec = dict[str, Any]
PageLayout = dict[str, Any]

CORE_SCORECARD_PRODUCT_ORDER = [
    "Energy",
    "Sport",
    "Zero",
    "Brandb",
    "BrandX",
    "Alert",
    "Brandc",
    "BRANDD",
]

WEEK_LABEL_RE = re.compile(r"^W(\d{1,2})\s+(\d{4})$")
PERIOD_LABEL_RE = re.compile(r"^P(\d{1,2})\s+(\d{4})$", re.IGNORECASE)


def _period_sort_key(period_value: str) -> tuple[int, int, int, str]:
    period = str(period_value).strip()
    week_match = WEEK_LABEL_RE.fullmatch(period)
    if week_match:
        week_text, year_text = week_match.groups()
        return (1, int(year_text), int(week_text), period)
    period_match = PERIOD_LABEL_RE.fullmatch(period)
    if period_match:
        period_text, year_text = period_match.groups()
        return (2, int(year_text), int(period_text), period)
    return (0, 0, 0, period)


def _display_week_label(week_label: str) -> str:
    text = str(week_label).strip()
    match = WEEK_LABEL_RE.fullmatch(text)
    if not match:
        return text
    week_text, _ = match.groups()
    return f"W{int(week_text)}"


def _wc_date_label(week_label: str) -> str:
    text = str(week_label).strip()
    match = WEEK_LABEL_RE.fullmatch(text)
    if not match:
        return f"WC {text}" if text else "WC N/A"
    week_text, year_text = match.groups()
    try:
        monday = date.fromisocalendar(int(year_text), int(week_text), 1)
    except ValueError:
        return f"WC {text}"
    return f"WC {monday:%d/%m/%Y}"


def _week_range_label(df: pd.DataFrame) -> str:
    week_values = sorted(
        {str(value).strip() for value in df["period"].dropna().astype(str).tolist() if str(value).strip()},
        key=_period_sort_key,
    )
    if not week_values:
        return "Week range unavailable"
    first_week = _display_week_label(week_values[0])
    last_week = _display_week_label(week_values[-1])
    if first_week == last_week:
        return first_week
    return f"{first_week} - {last_week}"


def _period_range_label(df: pd.DataFrame) -> str:
    period_values = sorted(
        {
            str(value).strip()
            for value in df["period_label"].dropna().astype(str).tolist()
            if str(value).strip().upper().startswith("P")
        },
        key=_period_sort_key,
    )
    if not period_values:
        return "Period range unavailable"
    if period_values[0] == period_values[-1]:
        return period_values[0]
    return f"{period_values[0]} - {period_values[-1]}"


def _selected_filter_values(active_filters: Any | None, field_name: str) -> tuple[str, ...]:
    if active_filters is None:
        return ()
    if isinstance(active_filters, dict):
        raw_values = active_filters.get(field_name, ())
    else:
        raw_values = getattr(active_filters, field_name, ())
    if raw_values is None:
        return ()
    if isinstance(raw_values, str):
        candidates = [raw_values]
    else:
        candidates = [value for value in raw_values]
    normalized = [str(value).strip() for value in candidates if str(value).strip()]
    return tuple(normalized)


def _normalize_channel_label(channel_value: str) -> str | None:
    normalized = str(channel_value).strip().lower()
    if normalized in {"convenience", "impulse"}:
        return "Impulse"
    if normalized in {"grocery"}:
        return "Grocery"
    return None


def _cover_channel_label(
    df: pd.DataFrame,
    *,
    selected_channel: str | None,
    active_filters: Any | None,
) -> str:
    direct_channel = _normalize_channel_label(selected_channel or "")
    if direct_channel is not None:
        return direct_channel

    for channel_value in _selected_filter_values(active_filters, "channels"):
        filter_channel = _normalize_channel_label(channel_value)
        if filter_channel is not None:
            return filter_channel

    if "fascia" in df.columns:
        fascia_values = {
            str(value).strip().upper() for value in df["fascia"].dropna().astype(str).tolist() if str(value).strip()
        }
        if {"RETAILER_A", "RETAILER_E", "GROCERY"}.intersection(fascia_values):
            return "Grocery"
        if {"CONVENIENCE", "IMPULSE"}.intersection(fascia_values):
            return "Impulse"

    return "Impulse"


def _cover_period_subheading(*, df: pd.DataFrame, selected_periods: tuple[str, ...]) -> str:
    if selected_periods:
        period_values = sorted(set(selected_periods), key=_period_sort_key)
    else:
        period_values = sorted(
            {
                str(value).strip()
                for value in df["period_label"].dropna().astype(str).tolist()
                if str(value).strip().upper().startswith("P")
            },
            key=_period_sort_key,
        )
    if not period_values:
        return "Period unavailable"

    scoped = df
    if "period_label" in scoped.columns:
        scoped_period_labels = scoped["period_label"].fillna("").astype(str).str.strip()
        scoped = scoped.loc[scoped_period_labels.isin(period_values)]

    week_values = sorted(
        {
            str(value).strip()
            for value in scoped.get("period", pd.Series(dtype="object")).dropna().astype(str).tolist()
            if WEEK_LABEL_RE.fullmatch(str(value).strip())
        },
        key=_period_sort_key,
    )
    if week_values:
        first_week_label = _wc_date_label(week_values[0])
        last_week_label = _wc_date_label(week_values[-1])
        if first_week_label == last_week_label:
            return first_week_label
        return f"{first_week_label} - {last_week_label}"

    if len(period_values) == 1:
        return period_values[0]
    return f"{period_values[0]} - {period_values[-1]}"


def _cover_cadence_and_subheading(
    *,
    df: pd.DataFrame,
    reference_week: str,
    active_filters: Any | None,
) -> tuple[str, str]:
    selected_weeks = _selected_filter_values(active_filters, "week")
    selected_periods = _selected_filter_values(active_filters, "period")
    if selected_periods and not selected_weeks:
        return ("Period", _cover_period_subheading(df=df, selected_periods=selected_periods))
    if selected_weeks:
        selected_week_values = sorted(set(selected_weeks), key=_period_sort_key)
        return ("Weekly", _wc_date_label(selected_week_values[-1]))
    return ("Weekly", _wc_date_label(reference_week))


def _latest_period(df: pd.DataFrame, *, chart_group: str | None = None, metric: str | None = None) -> str:
    source = df
    if chart_group is not None:
        source = source[source["chart_group"] == chart_group]
    if metric is not None:
        source = source[source["metric"] == metric]
    periods = [str(value).strip() for value in source["period"].dropna().unique() if str(value).strip()]
    return max(periods, key=_period_sort_key) if periods else ""


def _tick_format_for_metric(metric_name: str) -> str:
    if "%" in metric_name:
        return ".1%"
    if metric_name in {"Cases Transferred", "Secondary Coolers", "Activations Count", "Eposfeed Qty Current", "Eposfeed Qty Prior"}:
        return ",.0f"
    return ",.2f"


def _product_sort_key(value: str) -> tuple[int, str]:
    text = str(value).strip()
    if text in CORE_SCORECARD_PRODUCT_ORDER:
        return (CORE_SCORECARD_PRODUCT_ORDER.index(text), text)
    return (len(CORE_SCORECARD_PRODUCT_ORDER), text)


def _wrap_title(value: str, *, max_chars: int = 56, max_lines: int = 3) -> str:
    text = str(value).strip()
    if not text:
        return text
    lines = textwrap.wrap(text, width=max_chars, break_long_words=False, break_on_hyphens=False)
    if len(lines) <= max_lines:
        return "<br>".join(lines)
    clipped = lines[:max_lines]
    clipped[-1] = clipped[-1].rstrip() + "..."
    return "<br>".join(clipped)


def _balanced_chunks(values: list[Any], *, max_per_chunk: int) -> list[list[Any]]:
    if not values:
        return []
    if max_per_chunk < 1:
        max_per_chunk = 1
    if len(values) <= max_per_chunk:
        return [values]

    chunk_count = int(math.ceil(len(values) / max_per_chunk))
    base_size = len(values) // chunk_count
    remainder = len(values) % chunk_count

    chunks: list[list[str]] = []
    start = 0
    for idx in range(chunk_count):
        chunk_size = base_size + (1 if idx < remainder else 0)
        end = start + chunk_size
        chunks.append(values[start:end])
        start = end
    return chunks


def _latest_metric_values(
    df: pd.DataFrame,
    *,
    metric: str,
    chart_group: str | None = None,
    fascia_filter: str | None = None,
    aggregation: str = "mean",
) -> tuple[float | None, float | None]:
    frame = df[df["metric"] == metric].copy()
    if chart_group is not None:
        frame = frame[frame["chart_group"] == chart_group]
    if fascia_filter is not None:
        frame = frame[frame["fascia"] == fascia_filter]
    if frame.empty:
        return (None, None)

    snapshot = metric_snapshot(
        frame, metric=metric, aggregation="sum" if aggregation == "sum" else "mean"
    )
    return (snapshot.current, snapshot.previous)


def _percent_callout_text(
    df: pd.DataFrame,
    *,
    metric: str,
    chart_group: str,
    fascia_filter: str | None = None,
) -> str:
    current, previous = _latest_metric_values(
        df,
        metric=metric,
        chart_group=chart_group,
        fascia_filter=fascia_filter,
        aggregation="mean",
    )
    if current is None:
        return "No latest value available."
    if previous is None:
        return f"Latest {metric}: {current:.1%}"
    delta = current - previous
    return f"Latest {metric}: {current:.1%} (WoW {delta * 100:+.1f}pp)"


def _region_mover_text(df: pd.DataFrame, *, fascia_filter: str | None = None) -> str:
    frame = df[
        (df["chart_group"] == "distribution_region_snapshot")
        & (df["metric"] == "Distribution Tier 1 %")
    ].copy()
    if fascia_filter is not None:
        frame = frame[frame["fascia"] == fascia_filter]
    if frame.empty or "wow_delta" not in frame.columns:
        return "No biggest mover available."
    frame["wow_delta"] = pd.to_numeric(frame["wow_delta"], errors="coerce")
    frame = frame.dropna(subset=["wow_delta", "region"])
    if frame.empty:
        return "No biggest mover available."
    top = frame.loc[frame["wow_delta"].abs().idxmax()]
    return f"Biggest mover: {top['region']} ({top['wow_delta'] * 100:+.1f}pp WoW)"


def _tier_wow_text(df: pd.DataFrame, *, fascia_filter: str | None = None) -> str:
    base = df[
        (df["chart_group"] == "distribution_tier_trend")
        & (df["metric"] == "Distribution %")
    ].copy()
    if fascia_filter is not None:
        base = base[base["fascia"] == fascia_filter]
    if base.empty:
        return "No tier WoW movement available."

    periods = sorted(
        {str(value).strip() for value in base["period"].dropna().astype(str).tolist() if str(value).strip()},
        key=_period_sort_key,
    )
    if len(periods) < 2:
        return "No tier WoW movement available."

    latest = base[base["period"].astype(str) == periods[-1]].groupby("tier", dropna=False)["value"].mean()
    prev = base[base["period"].astype(str) == periods[-2]].groupby("tier", dropna=False)["value"].mean()
    tier_names = sorted(
        set(latest.index).intersection(set(prev.index)),
        key=lambda name: int(str(name).replace("Tier", "").strip()) if str(name).startswith("Tier") else str(name),
    )
    if not tier_names:
        return "No tier WoW movement available."
    parts = [f"{tier_name}: {(latest[tier_name] - prev[tier_name]) * 100:+.1f}pp" for tier_name in tier_names]
    return "Tier WoW — " + " | ".join(parts)


def _tier_sort_key(value: str) -> tuple[int, str]:
    text = str(value).strip()
    if text.upper().startswith("TIER"):
        suffix = text.split(" ", 1)[-1].strip()
        if suffix.isdigit():
            return (int(suffix), text)
    return (999, text)


def _latest_period_delta(frame: pd.DataFrame, *, aggregation: str = "mean") -> float | None:
    if frame.empty:
        return None
    if aggregation == "sum":
        grouped = frame.groupby("period", as_index=False)["value"].sum(min_count=1)
        grouped.attrs.update(frame.attrs)
        return series_delta(grouped, percent=False)
    return series_delta(frame)


def _wow_delta_payload(delta_value: float | None) -> tuple[str, str]:
    if delta_value is None or pd.isna(delta_value):
        return ("▬ n/a wk-on-wk", "flat")
    delta = float(delta_value)
    if round(delta * 100, 1) > 0:
        return (f"▲ {delta:+.1%} wk-on-wk", "positive")
    if round(delta * 100, 1) < 0:
        return (f"▼ {delta:+.1%} wk-on-wk", "negative")
    return ("▬ +0.0% wk-on-wk", "flat")


def _tier_distribution_trend_specs(df: pd.DataFrame, *, fascia_filter: str | None = None) -> list[ChartSpec]:
    tier_rows = df[
        (df["chart_group"] == "distribution_tier_trend")
        & (df["metric"] == "Distribution %")
        & df["tier"].notna()
    ].copy()
    if fascia_filter is not None:
        tier_rows = tier_rows[tier_rows["fascia"] == fascia_filter]
    if tier_rows.empty:
        return []

    specs: list[ChartSpec] = []
    ordered_tiers = sorted(
        {str(value).strip() for value in tier_rows["tier"].dropna().tolist() if str(value).strip()},
        key=_tier_sort_key,
    )
    for tier_name in ordered_tiers:
        scoped = tier_rows[tier_rows["tier"].astype(str) == tier_name]
        if scoped.empty:
            continue
        wow_text, wow_class = _wow_delta_payload(_latest_period_delta(scoped, aggregation="mean"))
        tier_slug = re.sub(r"[^a-z0-9]+", "-", tier_name.lower()).strip("-")
        filters: dict[str, list[str]] = {
            "metrics": ["Distribution %"],
            "chart_groups": ["distribution_tier_trend"],
            "tiers": [tier_name],
        }
        if fascia_filter is not None:
            filters["fascia"] = [fascia_filter]
        specs.append(
            {
                "id": f"distribution-tier-trend-{tier_slug}",
                "title": f"{tier_name} - Average Availability",
                "chart_type": "line",
                "metric": "Distribution %",
                "aggregation": "mean",
                "tick_format": ".1%",
                "x_col": "period",
                "series_col": None,
                "x_axis_title": "",
                "y_axis_range": [0.0, 1.0],
                "show_y_axis": False,
                "label_strategy": "all",
                "wow_delta_text": wow_text,
                "wow_delta_class": wow_class,
                "filters": filters,
            }
        )
    return specs


def filter_dataframe_for_spec(df: pd.DataFrame, spec: ChartSpec) -> pd.DataFrame:
    filtered = df.copy()
    filters = spec.get("filters", {})

    products = filters.get("products")
    if products:
        filtered = filtered[filtered["product"].isin(products)]

    skus = filters.get("skus")
    if skus:
        filtered = filtered[filtered["sku"].isin(skus)]

    fascia = filters.get("fascia")
    if fascia:
        filtered = filtered[filtered["fascia"].isin(fascia)]

    metrics = filters.get("metrics")
    if metrics:
        filtered = filtered[filtered["metric"].isin(metrics)]

    periods = filters.get("periods")
    if periods:
        period_set = {str(value) for value in periods}
        filtered = filtered[filtered["period"].astype(str).isin(period_set)]

    chart_groups = filters.get("chart_groups")
    if chart_groups:
        filtered = filtered[filtered["chart_group"].isin(chart_groups)]

    tiers = filters.get("tiers")
    if tiers:
        filtered = filtered[filtered["tier"].isin(tiers)]

    regions = filters.get("regions")
    if regions:
        filtered = filtered[filtered["region"].isin(regions)]

    anchor = spec.get("as_of_label")
    if anchor:
        filtered.attrs["report_anchor"] = anchor
    if spec.get("channel_key"):
        filtered.attrs["channel_key"] = spec["channel_key"]
    if spec.get("history_weeks") and anchor:
        weeks = trailing_weeks(anchor, spec["history_weeks"], earliest=spec.get("earliest_week"))
        filtered = filtered.loc[filtered["period"].isin(weeks)]
        filtered.attrs["report_anchor"] = anchor
        filtered.attrs["expected_weeks"] = weeks
    return filtered.reset_index(drop=True)


def _create_page(
    *,
    page_id: str,
    title: str,
    subtitle: str,
    specs: list[ChartSpec],
    columns: int = 2,
) -> PageLayout:
    if columns < 1:
        columns = 1
    rows = max(1, int(math.ceil(len(specs) / columns)))
    slots: list[dict[str, Any]] = []
    for idx, spec in enumerate(specs):
        slots.append(
            {
                "spec": spec,
                "row": idx // columns,
                "col": idx % columns,
                "row_span": 1,
                "col_span": 1,
            }
        )
    return {
        "page_id": page_id,
        "title": title,
        "subtitle": subtitle,
        "rows": rows,
        "columns": columns,
        "charts": slots,
    }


def _weekly_summary_specs(reference_week: str, *, fascia_filter: str | None = None) -> list[ChartSpec]:
    week_label = _display_week_label(reference_week) if reference_week else ""
    week_suffix = f" ({week_label})" if week_label else ""
    fascia_clause = {"fascia": [fascia_filter]} if fascia_filter else {}
    return [
        {
            "id": "weekly-summary-periodic",
            "title": f"Periodic Summary{week_suffix}",
            "chart_type": "periodic_summary",
            "metric": None,
            "aggregation": "none",
            "filters": fascia_clause,
        },
    ]


def _closing_page() -> PageLayout:
    return _create_page(
        page_id="closing-page",
        title="Closing",
        subtitle="",
        specs=[
            {
                "id": "closing",
                "title": "Closing",
                "chart_type": "closing",
                "filters": {},
            }
        ],
        columns=1,
    )


def _reference_slide_page(*, page_id: str, title: str, asset_key: str) -> PageLayout:
    return _create_page(
        page_id=page_id,
        title=title,
        subtitle="Approved reference snapshot",
        specs=[
            {
                "id": page_id,
                "title": title,
                "chart_type": "reference_slide",
                "asset_key": asset_key,
                "filters": {},
            }
        ],
        columns=1,
    )


def _impulse_late_pages(df: pd.DataFrame) -> list[PageLayout]:
    top_supplier_rows = df[df["chart_group"] == "cases_top_suppliers"].copy()
    top_supplier_total = pd.to_numeric(top_supplier_rows.get("value"), errors="coerce").dropna().sum()
    rest_rows = df[df["chart_group"] == "cases_rest_of_trade_trend"].copy()
    rest_years = sorted({str(value).strip() for value in rest_rows["tier"].dropna() if str(value).strip()})
    rest_subtitle = "Live weekly cases outside the approved supplier scope"
    if len(rest_years) < 2:
        rest_subtitle += " - prior-year series unavailable in the current model"

    return [
        _create_page(
            page_id="cases-top-20-wholesalerb",
            title="ROI - Cases Transferred - Top 20 WholesalerB",
            subtitle=f"Total cases ordered: {top_supplier_total:,.0f}",
            specs=[
                {
                    "id": "cases-top-suppliers-bar",
                    "title": "Cases Ordered by Supplier",
                    "chart_type": "bar",
                    "metric": "Cases Transferred",
                    "aggregation": "none",
                    "tick_format": ",.0f",
                    "x_col": "supplier",
                    "series_col": None,
                    "text_col": "value",
                    "abbreviate_x_labels": False,
                    "x_tick_angle": -45,
                    "filters": {
                        "metrics": ["Cases Transferred"],
                        "chart_groups": ["cases_top_suppliers"],
                    },
                }
            ],
            columns=1,
        ),
        _reference_slide_page(
            page_id="activations-brand_x",
            title="Activations - BrandX",
            asset_key="impulse-activation-brand_x",
        ),
        _create_page(
            page_id="cases-rest-of-trade",
            title="ROI - Cases Transferred - Rest of Trade",
            subtitle=rest_subtitle,
            specs=[
                {
                    "id": "cases-rest-of-trade-line",
                    "title": "Rest of Trade Weekly Cases",
                    "chart_type": "line",
                    "metric": "Cases Transferred",
                    "aggregation": "none",
                    "tick_format": ",.0f",
                    "x_col": "period",
                    "series_col": "tier",
                    "label_strategy": "first_last_min_max",
                    "filters": {
                        "metrics": ["Cases Transferred"],
                        "chart_groups": ["cases_rest_of_trade_trend"],
                    },
                }
            ],
            columns=1,
        ),
        _reference_slide_page(
            page_id="npd-mandarin",
            title="ROI Mandarin Availability",
            asset_key="impulse-npd-mandarin",
        ),
        _reference_slide_page(
            page_id="npd-brand_x",
            title="ROI BrandX Availability",
            asset_key="impulse-npd-brand_x",
        ),
        _reference_slide_page(
            page_id="npd-brandb-summer-fruits",
            title="ROI Brandb Summer Fruits Availability",
            asset_key="impulse-npd-brandb-summer-fruits",
        ),
        _reference_slide_page(
            page_id="npd-cool-mint",
            title="ROI Cool Mint Availability",
            asset_key="impulse-npd-cool-mint",
        ),
    ]


def _category_pages(
    df: pd.DataFrame,
    *,
    fascia_filter: str | None = None,
    group_order: tuple[str, ...] | None = None,
) -> list[PageLayout]:
    pages: list[PageLayout] = []
    scoped_df = df
    if fascia_filter is not None:
        scoped_df = scoped_df[scoped_df["fascia"] == fascia_filter]
    brand_df = scoped_df[(scoped_df["chart_group"] == "distribution_brand") & scoped_df["product"].notna()].copy()
    sku_df = scoped_df[
        (scoped_df["chart_group"] == "distribution_sku")
        & scoped_df["product"].notna()
        & scoped_df["sku"].notna()
    ].copy()
    if brand_df.empty:
        return pages

    available_products = {
        str(value).strip()
        for value in brand_df["product"].dropna().unique()
        if str(value).strip()
    }
    product_lookup: dict[str, tuple[str, str]] = {}
    if not sku_df.empty:
        sku_pairs = sku_df[["product", "sku"]].dropna().drop_duplicates()
        for _, row in sku_pairs.iterrows():
            product_name = str(row["product"]).strip()
            sku_name = str(row["sku"]).strip()
            key = normalize_sku_key(sku_name)
            if key and key not in product_lookup:
                product_lookup[key] = (product_name, sku_name)

    group_lookup = dict(TREND_PAGE_GROUPS)
    ordered_group_names = group_order or tuple(group_lookup)
    for group_name in ordered_group_names:
        canonical_skus = group_lookup.get(group_name, ())
        grouped_skus: list[tuple[str, str, str]] = []
        for canonical_sku in canonical_skus:
            core_key = normalize_sku_key(canonical_sku)
            resolved = product_lookup.get(core_key)
            if resolved is None:
                if fascia_filter is not None:
                    continue
                product_name = infer_product_from_sku(canonical_sku)
                sku_filter_value = canonical_sku
            else:
                product_name, sku_filter_value = resolved
            if product_name not in available_products:
                continue
            grouped_skus.append((canonical_sku, sku_filter_value, product_name))
        if not grouped_skus:
            continue

        sku_chunks = _balanced_chunks(grouped_skus, max_per_chunk=3)
        effective_group_name = group_name
        if group_name == "Alert / Brandc":
            available_group_products = {product_name for _, _, product_name in grouped_skus}
            if available_group_products == {"Alert"}:
                effective_group_name = "Alert"
            elif available_group_products == {"Brandc"}:
                effective_group_name = "Brandc"
        group_slug = re.sub(r"[^a-z0-9]+", "-", effective_group_name.lower()).strip("-") or "group"
        for chunk_index, sku_chunk in enumerate(sku_chunks, start=1):
            specs: list[ChartSpec] = []
            for sku_display_name, sku_filter_value, product_name in sku_chunk:
                filters: dict[str, list[str]] = {
                    "products": [product_name],
                    "skus": [sku_filter_value],
                    "metrics": ["Distribution %"],
                    "chart_groups": ["distribution_sku"],
                }
                if fascia_filter is not None:
                    filters["fascia"] = [fascia_filter]
                spec_scope = f"{fascia_filter}::{effective_group_name}" if fascia_filter else effective_group_name
                specs.append(
                    {
                        "id": f"sku-trend::{spec_scope}::{sku_display_name}::{chunk_index}",
                        "title": _wrap_title(str(sku_display_name), max_chars=70, max_lines=2),
                        "chart_type": "line",
                        "render_mode": (
                            "chartjs_energy_pilot"
                            if fascia_filter is None and effective_group_name == "Energy"
                            else "plotly"
                        ),
                        "metric": "Distribution %",
                        "aggregation": "mean",
                        "tick_format": ".1%",
                        "x_col": "period",
                        "series_col": None,
                        "x_axis_title": "Week",
                        "y_axis_range": [0.0, 1.0],
                        "show_y_axis": True,
                        "label_strategy": "all",
                        "product_name": product_name,
                        "sku_name": str(sku_display_name),
                        "filters": filters,
                    }
                )
            subtitle = f"SKU availability trends (part {chunk_index}/{len(sku_chunks)})"
            page_id_prefix = fascia_filter.lower() if fascia_filter else "category"
            pages.append(
                _create_page(
                    page_id=f"{page_id_prefix}-{group_slug}-{chunk_index}",
                    title=f"{effective_group_name} Availability",
                    subtitle=subtitle,
                    specs=specs,
                    columns=1,
                )
            )
    return pages


def _retailer_summary_pages(df: pd.DataFrame, retailer_name: str) -> list[PageLayout]:
    retailer_df = df[df["fascia"] == retailer_name]
    reference_week = _latest_period(retailer_df, chart_group="summary", metric="Coverage %")
    if not reference_week:
        reference_week = _latest_period(retailer_df)

    weekly_page = _create_page(
        page_id=f"{retailer_name.lower()}-weekly-summary",
        title=f"{retailer_name.title()} Weekly Summary",
        subtitle="Coverage, space, tier distribution, and cases transferred",
        specs=_weekly_summary_specs(reference_week, fascia_filter=retailer_name),
        columns=1,
    )

    tier_page = _create_page(
        page_id=f"{retailer_name.lower()}-tier-trend",
        title=f"{retailer_name.title()} ROI Distribution",
        subtitle="Retailer-specific tier trend and WoW callout",
        specs=[
            {
                "id": f"{retailer_name.lower()}-distribution-tier-trend",
                "title": "Distribution by Tier",
                "chart_type": "kpi_number",
                "kpi_mode": "tier_distribution",
                "metric": "Distribution %",
                "aggregation": "mean",
                "filters": {
                    "metrics": ["Distribution %"],
                    "chart_groups": ["distribution_tier_trend"],
                    "fascia": [retailer_name],
                },
            },
            {
                "id": f"{retailer_name.lower()}-distribution-summary-table",
                "title": "Distribution Summary Table",
                "chart_type": "table",
                "table_mode": "distribution_summary",
                "filters": {
                    "metrics": ["Distribution %"],
                    "chart_groups": ["distribution_brand"],
                    "fascia": [retailer_name],
                },
            },
        ],
        columns=1,
    )
    return [weekly_page, tier_page]


def _retailer_category_pages(df: pd.DataFrame, retailer_name: str) -> list[PageLayout]:
    retailer_sku_rows = df[
        (df["fascia"] == retailer_name)
        & (df["chart_group"] == "distribution_sku")
        & df["product"].notna()
        & df["sku"].notna()
    ].copy()
    product_lookup: dict[str, tuple[str, str]] = {}
    if not retailer_sku_rows.empty:
        for _, row in retailer_sku_rows[["product", "sku"]].drop_duplicates().iterrows():
            product_name = str(row["product"]).strip()
            sku_name = str(row["sku"]).strip()
            key = normalize_sku_key(sku_name)
            if key and key not in product_lookup:
                product_lookup[key] = (product_name, sku_name)

    pages: list[PageLayout] = []
    for page_contract in GROCERY_WEEKLY_W36.pages:
        if page_contract.retailer != retailer_name or page_contract.kind != "sku_trend":
            continue
        specs: list[ChartSpec] = []
        for canonical_sku in page_contract.skus:
            resolved = product_lookup.get(normalize_sku_key(canonical_sku))
            if resolved is None:
                product_name = infer_product_from_sku(canonical_sku)
                sku_filter_value = canonical_sku
            else:
                product_name, sku_filter_value = resolved
            specs.append(
                {
                    "id": f"sku-trend::{retailer_name}::{canonical_sku}::{page_contract.page_id}",
                    "title": _wrap_title(canonical_sku, max_chars=70, max_lines=2),
                    "chart_type": "line",
                    "render_mode": "plotly",
                    "metric": "Distribution %",
                    "aggregation": "mean",
                    "tick_format": ".1%",
                    "x_col": "period",
                    "series_col": None,
                    "x_axis_title": "Week",
                    "y_axis_range": [0.0, 1.0],
                    "show_y_axis": True,
                    "label_strategy": "all",
                    "product_name": product_name,
                    "sku_name": canonical_sku,
                    "filters": {
                        "fascia": [retailer_name],
                        "products": [product_name],
                        "skus": [sku_filter_value],
                        "metrics": ["Distribution %"],
                        "chart_groups": ["distribution_sku"],
                    },
                }
            )
        pages.append(
            _create_page(
                page_id=page_contract.page_id,
                title=page_contract.title,
                subtitle=f"{retailer_name.title()} SKU availability trends",
                specs=specs,
                columns=1,
            )
        )
    return pages


def _w37_sku_sources(df: pd.DataFrame) -> dict[str, tuple[str, str]]:
    """Normalised SKU key -> (brand, source SKU label) from the frame's SKU rows (one identity per key)."""
    sku_rows = df.loc[df["chart_group"] == "distribution_sku", ["product", "sku"]].dropna().drop_duplicates()
    sources: dict[str, tuple[str, str]] = {}
    for product, sku in sku_rows.itertuples(index=False, name=None):
        key = normalize_sku_key(sku)
        existing = sources.get(key)
        if existing is not None and existing != (product, sku):
            raise ValueError(f"Ambiguous source SKU identity for {sku!r}; use an explicit source member mapping.")
        sources[key] = (str(product), str(sku))
    return sources


def _w37_line_spec(
    spec_id: str, title: str, metric: str | None, chart_group: str,
    *, history: int | None = None, labels: str = "all", **extra: Any,
) -> ChartSpec:
    return {
        "id": spec_id, "title": title, "chart_type": "line", "metric": metric,
        "aggregation": "mean", "tick_format": ".1%", "x_col": "period",
        "series_col": None, "label_strategy": labels, "show_y_axis": False,
        "history_weeks": history,
        "filters": {"chart_groups": [chart_group], **({"metrics": [metric]} if metric else {})},
        **extra,
    }


GROCERY_W39_HISTORY_WEEKS = 21


def _grocery_w39_layout(df: pd.DataFrame, *, anchor: str) -> list[PageLayout]:
    """The Grocery deck as sent for W39 (GROCERY_WEEKLY_W39), one retailer block each for RetailerA and RetailerE."""
    sources = _w37_sku_sources(df)
    pages: list[PageLayout] = []
    for definition in GROCERY_WEEKLY_W39.pages:
        kind, retailer = definition.kind, definition.retailer
        specs: list[ChartSpec] = []
        if kind == "cover":
            specs = [{
                "id": "cover", "chart_type": "cover", "heading": "Grocery Weekly Scorecard",
                "client": "Client", "subheading": _wc_date_label(anchor),
            }]
        elif kind == "closing":
            specs = [{"id": "closing", "chart_type": "closing"}]
        elif kind == "divider":
            specs = [{"id": definition.page_id, "chart_type": "divider", "heading": definition.title}]
        elif kind == "tier_trend":
            for number in (1, 2):
                spec = _w37_line_spec(
                    f"{definition.page_id}-tier-{number}", f"Tier {number}", "Distribution %",
                    "distribution_tier_trend", history=GROCERY_W39_HISTORY_WEEKS,
                )
                spec["filters"].update({"tiers": [f"Tier {number}"], "fascia": [retailer]})
                specs.append(spec)
        elif kind == "sku_trend":
            for sku in definition.skus:
                product, source_sku = sources.get(normalize_sku_key(sku), (infer_product_from_sku(sku), sku))
                spec = _w37_line_spec(
                    f"sku-trend::{definition.page_id}::{sku}", sku, "Distribution %", "distribution_sku",
                    history=GROCERY_W39_HISTORY_WEEKS, sku_name=sku, product_name=product, render_mode="plotly",
                )
                spec["filters"].update({"products": [product], "skus": [source_sku], "fascia": [retailer]})
                specs.append(spec)
        else:
            raise ValueError(f"Grocery W39 page kind {kind!r} has no renderer specification.")
        for spec in specs:
            if spec["chart_type"] == "line":
                spec["y_axis_range"] = grocery_w39_chart_range(definition.source_slide, spec["title"])
                spec["axis_headroom"] = True
            spec.update({
                "reference_profile": "grocery-w39", "as_of_label": anchor,
                "channel_key": "grocery", "title": spec.get("title", definition.title),
            })
        page = _create_page(page_id=definition.page_id, title=definition.title, subtitle="", specs=specs, columns=1)
        page.update({
            "reference_profile": "grocery-w39", "as_of_label": anchor, "channel_key": "grocery",
            "source_slide": definition.source_slide, "page_number": len(pages) + 1, "kind": kind,
            "retailer": retailer,
        })
        pages.append(page)
    return pages


def _w37_layout(df: pd.DataFrame, *, anchor: str) -> list[PageLayout]:
    sources = _w37_sku_sources(df)
    line_spec = _w37_line_spec
    pages: list[PageLayout] = []
    for definition in IMPULSE_WEEKLY_W37.pages:
        kind = definition.kind
        page_title = definition.title
        specs: list[ChartSpec] = []
        if kind == "cover":
            specs = [{
                "id": "cover", "chart_type": "cover", "heading": "Impulse Weekly Scorecard",
                "client": "Client", "subheading": _wc_date_label(anchor),
            }]
        elif kind == "closing":
            specs = [{"id": "closing", "chart_type": "closing"}]
        elif kind == "summary":
            specs = [{"id": "weekly-summary-periodic", "chart_type": "periodic_summary", "filters": {}}]
        elif kind == "region_summary":
            specs = [{
                "id": "region-summary", "chart_type": "kpi_number", "kpi_mode": "region_summary",
                "render_mode": "region_map",
                "filters": {"chart_groups": ["share_region_snapshot", "distribution_region_snapshot"]},
            }]
        elif kind == "tier_trend":
            for number in (1, 2, 3):
                spec = line_spec(
                    f"distribution-tier-trend-tier-{number}", f"Tier {number} \u2013 Average Availability",
                    "Distribution %", "distribution_tier_trend", history=23,
                )
                spec["filters"]["tiers"] = [f"Tier {number}"]
                specs.append(spec)
        elif kind == "distribution_summary":
            specs = [{
                "id": "distribution-summary-table", "chart_type": "table",
                "table_mode": "distribution_summary", "render_mode": "comparison_table",
                "filters": {"metrics": ["Distribution %"], "chart_groups": ["distribution_brand"]},
            }]
        elif kind == "sku_trend":
            for sku in definition.skus:
                product, source_sku = sources.get(
                    normalize_sku_key(sku), (infer_product_from_sku(sku), sku)
                )
                spec = line_spec(
                    f"sku-trend::{definition.page_id}::{sku}", sku, "Distribution %", "distribution_sku",
                    history=23 if product == "BRANDD" else 20,
                    sku_name=sku, product_name=product,
                    render_mode="chartjs_energy_pilot" if product == "Energy" else "plotly",
                )
                spec["filters"].update({"products": [product], "skus": [source_sku]})
                if normalize_sku_key(sku) == normalize_sku_key("BRANDA ZERO MANDARIN 500ML"):
                    spec["earliest_week"] = "W23 2026"
                specs.append(spec)
        elif kind == "core_range":
            specs = [{"id": "w37-core-range", "chart_type": "core_range_grid", "render_mode": "core_range_guide"}]
        elif kind == "share":
            specs = [line_spec(
                "w37-share-trend", definition.title, "Share of Shelf %", "summary",
                history=20, render_mode="share_trend",
            )]
        elif kind == "secondary_coolers":
            specs = [{
                "id": "secondary-coolers-ytd", "chart_type": "bar", "metric": "Secondary Coolers",
                "render_mode": "coolers_ytd", "aggregation": "none", "tick_format": ",.0f",
                "x_col": "tier", "series_col": None, "abbreviate_x_labels": False, "x_tick_angle": -45,
                "filters": {"metrics": ["Secondary Coolers"], "chart_groups": ["secondary_coolers_type"]},
            }]
        elif kind == "activations":
            specs = [{
                "id": "activations-brand_x-progress", "chart_type": "kpi_number",
                "kpi_mode": "activations_target", "render_mode": "activation_story",
                "campaign": "BRAND_X",
                "filters": {"metrics": ["Activations Count"], "chart_groups": ["activations_type"]},
            }]
        elif kind == "eposfeed":
            specs = [line_spec(
                "eposfeed-yoy-line", definition.title, None, "eposfeed_yoy", labels="none",
                render_mode="eposfeed_ytd", aggregation="none", tick_format=",.0f", series_col="metric",
            )]
            specs[0]["filters"]["metrics"] = ["Eposfeed Qty Current", "Eposfeed Qty Prior"]
        else:
            raise ValueError(f"W37 page kind {kind!r} has no renderer specification.")
        for spec in specs:
            if spec["chart_type"] == "line" and kind != "eposfeed":
                spec["y_axis_range"] = w37_chart_range(definition.source_slide, spec["title"])
            spec.update({
                "reference_profile": "impulse-w37", "as_of_label": anchor,
                "channel_key": "convenience", "title": spec.get("title", page_title),
            })
        page = _create_page(
            page_id=definition.page_id, title=page_title, subtitle="", specs=specs, columns=1
        )
        page.update({
            "reference_profile": "impulse-w37", "as_of_label": anchor, "channel_key": "convenience",
            "source_slide": definition.source_slide, "page_number": len(pages) + 1, "kind": kind,
        })
        pages.append(page)
    return pages


def compute_layout(
    df: pd.DataFrame,
    *,
    charts_per_page: int = 6,
    columns_per_page: int = 2,
    selected_channel: str | None = None,
    active_filters: Any | None = None,
    reference_profile: str | None = None,
) -> list[PageLayout]:
    del charts_per_page
    del columns_per_page
    if df.empty:
        return []

    reference_week = _latest_period(df, chart_group="summary", metric="Coverage %")
    if not reference_week:
        reference_week = _latest_period(df)
    cover_channel = _cover_channel_label(df, selected_channel=selected_channel, active_filters=active_filters)
    retailer_mode = cover_channel == "Grocery"
    selected_weeks = _selected_filter_values(active_filters, "week")
    if selected_weeks:
        reference_week = max(selected_weeks, key=lambda value: parse_label(value).key)
    if reference_profile is not None:
        profile = get_report_profile(
            reference_profile, channel="grocery" if retailer_mode else "convenience",
            cadence="period" if _selected_filter_values(active_filters, "period") else "weekly",
        )
        if not profile.implemented:
            raise NotImplementedError(f"{profile.label}: calculation data is available, but this layout is not implemented.")
        if reference_profile == "impulse-w37":
            return _w37_layout(df, anchor=reference_week)
        if reference_profile == "grocery-w39":
            return _grocery_w39_layout(df, anchor=reference_week)
    cover_cadence, cover_subheading = _cover_cadence_and_subheading(
        df=df,
        reference_week=reference_week,
        active_filters=active_filters,
    )
    cover_heading = f"{cover_channel} {cover_cadence} Scorecard"
    reference_week_label = _display_week_label(reference_week) if reference_week else ""
    region_mover = _region_mover_text(df)
    tier_wow = _tier_wow_text(df)
    share_callout = _percent_callout_text(df, metric="Share of Shelf %", chart_group="summary")
    eposfeed_callout = _percent_callout_text(df, metric="Eposfeed YoY %", chart_group="eposfeed_yoy_pct")

    pages: list[PageLayout] = []
    pages.append(
        _create_page(
            page_id="cover-page",
            title="Cover",
            subtitle=cover_subheading,
            specs=[
                {
                    "id": "cover",
                    "title": cover_heading,
                    "chart_type": "cover",
                    "heading": cover_heading,
                    "client": "Client",
                    "subheading": cover_subheading,
                    "summary_lines": [],
                    "filters": {},
                }
            ],
            columns=1,
        )
    )

    if retailer_mode:
        retailer_pages: list[PageLayout] = [pages[0]]
        selected_badges = {value.upper() for value in _selected_filter_values(active_filters, "badges")}
        scoped_retailers = selected_badges.intersection(("RETAILER_A", "RETAILER_E"))
        for retailer_name in ("RETAILER_A", "RETAILER_E"):
            if scoped_retailers and retailer_name not in scoped_retailers:
                continue
            retailer_pages.extend(_retailer_summary_pages(df, retailer_name))
            retailer_pages.extend(_retailer_category_pages(df, retailer_name))
        retailer_pages.append(_closing_page())
        titles = {page.page_id: page.title for page in GROCERY_WEEKLY_W36.pages}
        for page_number, page in enumerate(retailer_pages, start=1):
            page["page_number"] = page_number
            page["title"] = titles.get(page["page_id"], page["title"])
            for slot in page["charts"]:
                slot["spec"]["channel_key"] = "grocery"
        return retailer_pages

    pages.append(
        _create_page(
            page_id="weekly-summary",
            title="Weekly Summary",
            subtitle="Coverage, Space, Tier distribution, and Cases Transferred",
            specs=_weekly_summary_specs(reference_week),
            columns=1,
        )
    )

    pages.append(
        _create_page(
            page_id="by-region-summary",
            title="By Region Summary",
            subtitle=f"Space % and Distribution Tier 1 % — {region_mover}",
            specs=[
                {
                    "id": "distribution-region-snapshot",
                    "title": f"Region Snapshot ({reference_week_label or 'N/A'})",
                    "chart_type": "kpi_number",
                    "kpi_mode": "region_summary",
                    "metric": None,
                    "aggregation": "none",
                    "filters": {
                        "metrics": ["Space %", "Distribution Tier 1 %"],
                        "chart_groups": ["distribution_region_snapshot"],
                    },
                },
            ],
            columns=1,
        )
    )

    pages.append(
        _create_page(
            page_id="roi-distribution-tier",
            title="ROI Distribution",
            subtitle=f"Tier 1/2/3 availability trends — {tier_wow}",
            specs=(
                _tier_distribution_trend_specs(df)
                or [
                    {
                        "id": "distribution-tier-trend-fallback",
                        "title": "Distribution by Tier",
                        "chart_type": "kpi_number",
                        "kpi_mode": "tier_distribution",
                        "metric": "Distribution %",
                        "aggregation": "mean",
                        "filters": {"metrics": ["Distribution %"], "chart_groups": ["distribution_tier_trend"]},
                    }
                ]
            ),
            columns=1,
        )
    )

    pages.append(
        _create_page(
            page_id="distribution-summary-table",
            title="Distribution Summary",
            subtitle="Category this week vs previous week with WoW diff",
            specs=[
                {
                    "id": "distribution-summary-table",
                    "title": "Category Summary Table",
                    "chart_type": "table",
                    "table_mode": "distribution_summary",
                    "filters": {"metrics": ["Distribution %"], "chart_groups": ["distribution_brand"]},
                }
            ],
            columns=1,
        )
    )

    pages.extend(_category_pages(df))

    pages.append(
        _create_page(
            page_id="roi-core-range-2026",
            title="ROI Core Range 2026",
            subtitle="Core range packshots by cooler tier with target context",
            specs=[
                {
                    "id": "core-range-grid",
                    "title": "Core Range by Cooler Tier",
                    "chart_type": "core_range_grid",
                    "filters": {
                        "metrics": ["Distribution %"],
                        "chart_groups": ["distribution_tier_trend", "distribution_sku"],
                    },
                }
            ],
            columns=1,
        )
    )

    pages.append(
        _create_page(
            page_id="roi-share-of-shelf",
            title="ROI Share of Shelf",
            subtitle=f"Dedicated trend — {share_callout}",
            specs=[
                {
                    "id": "share-trend",
                    "title": "Share of Shelf % Trend",
                    "chart_type": "line",
                    "metric": "Share of Shelf %",
                    "aggregation": "mean",
                    "tick_format": ".1%",
                    "x_col": "period",
                    "series_col": None,
                    "filters": {"metrics": ["Share of Shelf %"], "chart_groups": ["summary"]},
                },
            ],
            columns=1,
        )
    )

    pages.append(
        _create_page(
            page_id="secondary-coolers",
            title="Secondary Coolers by Type",
            subtitle="YTD placements by cooler type",
            specs=[
                {
                    "id": "secondary-coolers-ytd",
                    "title": "Secondary Coolers by Type (YTD)",
                    "chart_type": "bar",
                    "metric": "Secondary Coolers",
                    "aggregation": "none",
                    "tick_format": ",.0f",
                    "x_col": "tier",
                    "series_col": None,
                    "filters": {"metrics": ["Secondary Coolers"], "chart_groups": ["secondary_coolers_type"]},
                }
            ],
            columns=1,
        )
    )

    pages.append(
        _create_page(
            page_id="activations",
            title="Activations",
            subtitle="FSDU / Bollard / LAMA / WOW counts",
            specs=[
                {
                    "id": "activations-counts",
                    "title": "Activation Progress by Type",
                    "chart_type": "kpi_number",
                    "kpi_mode": "activations_target",
                    "metric": "Activations Count",
                    "aggregation": "none",
                    "filters": {"metrics": ["Activations Count"], "chart_groups": ["activations_type"]},
                }
            ],
            columns=1,
        )
    )

    pages.append(
        _create_page(
            page_id="eposfeed-yoy",
            title="ROI - Eposfeed",
            subtitle=f"Weekly quantity current vs prior year — {eposfeed_callout}",
            specs=[
                {
                    "id": "eposfeed-yoy-line",
                    "title": "Eposfeed Qty YoY Trend",
                    "chart_type": "line",
                    "metric": None,
                    "aggregation": "none",
                    "tick_format": ",.0f",
                    "x_col": "period",
                    "series_col": "metric",
                    "label_strategy": "none",
                    "filters": {
                        "metrics": ["Eposfeed Qty Current", "Eposfeed Qty Prior"],
                        "chart_groups": ["eposfeed_yoy"],
                    },
                },
            ],
            columns=1,
        )
    )

    pages.extend(_impulse_late_pages(df))
    pages.append(_closing_page())

    for page_number, page in enumerate(pages, start=1):
        page["page_number"] = page_number

    return pages
