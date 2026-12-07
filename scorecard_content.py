from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Literal

import pandas as pd

from scorecard_time import latest_pair, rows_for_label


@dataclass(frozen=True)
class MetricSnapshot:
    current: float | None
    previous: float | None
    current_label: str | None
    previous_label: str | None
    percent: bool = True
    # Agreed 7 October 2026: while stores move to Field System, Prev Wk is last week for the same stores on the same
    # system (``same_stores``); ``published_previous`` keeps last week's published figure for the footnote.
    same_stores: bool = False
    published_previous: float | None = None

    @property
    def delta(self) -> float | None:
        """The change between the two figures as printed, so it always adds up on the page."""
        if self.current is None or self.previous is None:
            return None
        return shown_difference(self.current, self.previous, percent=self.percent)


def shown(value: float, *, percent: bool = True) -> float:
    """``value`` as printed: percentages to 0.1 point (``format(value, ".1%")``), counts to the unit."""
    return round(float(value) * 100, 1) / 100 if percent else float(round(float(value)))


def shown_difference(current: float, previous: float, *, percent: bool = True) -> float:
    return shown(current, percent=percent) - shown(previous, percent=percent)


def metric_snapshot(
    frame: pd.DataFrame,
    *,
    metric: str,
    chart_group: str | None = None,
    aggregation: Literal["mean", "sum"] = "mean",
    anchor: str | None = None,
) -> MetricSnapshot:
    """Current and previous value. Prev Wk is last week's published figure, except while stores move to Field System:
    then it is last week for the same stores on the same system (the current week's ``lfl_prev_value``; agreed
    7 October 2026), and ``published_previous`` keeps the published figure."""
    percent = aggregation != "sum" and str(metric).rstrip().endswith("%")
    if frame.empty:
        current_label, previous = latest_pair((), anchor=anchor or frame.attrs.get("report_anchor"))
        return MetricSnapshot(None, None, current_label, previous, percent)
    scoped = frame.loc[frame["metric"] == metric]
    if chart_group is not None:
        scoped = scoped.loc[scoped["chart_group"] == chart_group]
    current_label, previous = latest_pair(
        scoped["period"], anchor=anchor or frame.attrs.get("report_anchor")
    )
    if "comparison_for" in scoped and scoped["comparison_for"].notna().any():
        scoped = scoped.loc[scoped["comparison_for"] == current_label]

    def value(label: str | None) -> float | None:
        rows = rows_for_label(scoped, label)
        numbers = pd.to_numeric(rows["value"], errors="coerce").dropna()
        if numbers.empty:
            return None
        return float(numbers.sum() if aggregation == "sum" else numbers.mean())

    current, published = value(current_label), value(previous)
    restated = (
        _like_for_like_previous(rows_for_label(scoped, current_label))
        if current is not None and aggregation != "sum" else None
    )
    if restated is not None:
        return MetricSnapshot(current, restated, current_label, previous, percent, True, published)
    return MetricSnapshot(current, published, current_label, previous, percent, False, published)


def _like_for_like_previous(current_rows: pd.DataFrame) -> float | None:
    """Mean same-store previous-week value carried on the current week's rows, when every row has one: last week for
    the stores measured this week, with stores first audited in Field System this week at their Field System result."""
    if current_rows.empty or "lfl_prev_value" not in current_rows:
        return None
    rows = current_rows.loc[pd.to_numeric(current_rows["value"], errors="coerce").notna()]
    restated = pd.to_numeric(rows["lfl_prev_value"], errors="coerce")
    if restated.empty or restated.isna().any():
        return None
    return float(restated.mean())


def same_store_note(
    frame: pd.DataFrame, *, chart_group: str, key: str, order: Iterable[str] | None = None,
) -> str:
    """Footnote for pages whose Prev Wk is the same-store figure: what it means and last week's published figure per
    group (e.g. tier or brand)."""
    if frame.empty or "lfl_prev_value" not in frame or "chart_group" not in frame or key not in frame:
        return ""
    scoped = frame.loc[(frame["chart_group"] == chart_group) & (frame["metric"] == "Distribution %")]
    if scoped.empty:
        return ""
    current, previous = latest_pair(scoped["period"], anchor=frame.attrs.get("report_anchor"))
    groups = list(order) if order is not None else sorted(scoped[key].dropna().astype(str).unique())
    parts: list[str] = []
    for group in groups:
        rows = scoped.loc[scoped[key].astype("string") == group]
        if _like_for_like_previous(rows_for_label(rows, current)) is None:
            continue
        published = pd.to_numeric(rows_for_label(rows, previous)["value"], errors="coerce").dropna()
        if not published.empty:
            parts.append(f"{group} {float(published.mean()):.1%}")
    if not parts:
        return ""
    week = str(previous).split()[0] if previous else "Last week"
    return (f"Prev Wk = {week} for the stores measured this week, on the same system (stores first audited in Field "
            f"System this week count at their Field System result). {week} headline (all stores): " + ", ".join(parts))


def scope_share_rows(frame: pd.DataFrame, *, channel_key: str) -> pd.DataFrame:
    scoped = frame.loc[
        (frame["metric"] == "Share of Shelf %") & (frame["chart_group"] == "summary")
    ]
    if scoped.empty or "fascia" not in scoped:
        return scoped
    fascia = scoped["fascia"].astype("string").fillna("").str.strip().str.upper()
    if channel_key == "grocery":
        return scoped.loc[fascia.isin(("RETAILER_A", "RETAILER_E", "GROCERY"))]
    if channel_key in ("convenience", "impulse"):
        return scoped.loc[~fascia.isin(("RETAILER_A", "RETAILER_E", "GROCERY"))]
    raise ValueError(f"Unsupported summary channel: {channel_key!r}.")


def summary_snapshots(frame: pd.DataFrame, *, channel_key: str = "convenience") -> dict[str, MetricSnapshot]:
    current, _ = latest_pair(frame.get("period", ()), anchor=frame.attrs.get("report_anchor"))
    result = {
        "Coverage": metric_snapshot(frame, metric="Coverage %", chart_group="summary", anchor=current),
        "Space": metric_snapshot(
            scope_share_rows(frame, channel_key=channel_key),
            metric="Share of Shelf %", chart_group="summary", anchor=current,
        ),
        "Cases Transferred": metric_snapshot(
            frame, metric="Cases Transferred", chart_group="summary", aggregation="sum", anchor=current,
        ),
    }
    for tier in ("Tier 1", "Tier 2", "Tier 3"):
        scoped = frame.loc[frame["tier"] == tier] if "tier" in frame else frame.iloc[:0]
        result[tier] = metric_snapshot(
            scoped, metric="Distribution %", chart_group="distribution_tier_trend", anchor=current
        )
    return result


def series_change(
    frame: pd.DataFrame, *, time_column: str = "period", anchor: str | None = None, percent: bool = True,
) -> tuple[float | None, bool]:
    """Change between the last two points as printed, and whether it compares the same stores (while stores move to
    Field System the previous point is last week for the same stores, carried as ``lfl_prev_value``)."""
    if frame.empty:
        return None, False
    current, previous = latest_pair(frame[time_column], anchor=anchor or frame.attrs.get("report_anchor"))
    current_rows = rows_for_label(frame, current, time_column=time_column)
    current_values = pd.to_numeric(current_rows["value"], errors="coerce").dropna()
    if current_values.empty:
        return None, False
    restated = _like_for_like_previous(current_rows) if percent else None
    if restated is not None:
        return shown_difference(float(current_values.mean()), restated, percent=percent), True
    previous_values = pd.to_numeric(
        rows_for_label(frame, previous, time_column=time_column)["value"], errors="coerce"
    ).dropna()
    if previous_values.empty:
        return None, False
    return shown_difference(float(current_values.mean()), float(previous_values.mean()), percent=percent), False


def series_delta(
    frame: pd.DataFrame, *, time_column: str = "period", anchor: str | None = None, percent: bool = True,
) -> float | None:
    """Change between the last two points as printed on the chart (same stores while stores move to Field System)."""
    return series_change(frame, time_column=time_column, anchor=anchor, percent=percent)[0]


def restate_previous_point(
    frame: pd.DataFrame, *, time_column: str = "period", anchor: str | None = None,
) -> pd.DataFrame:
    """Trend line whose last-week point is on the wk-on-wk callout's basis: while stores move to Field System, last week
    for the same stores on the same system (agreed 7 October 2026), so the line and its callout always agree. The
    published figure stays in the Weekly Summary / Distribution Summary footnote. Unchanged when nothing is restated."""
    if frame.empty or time_column not in frame or "lfl_prev_value" not in frame:
        return frame
    current, previous = latest_pair(frame[time_column], anchor=anchor or frame.attrs.get("report_anchor"))
    restated = _like_for_like_previous(rows_for_label(frame, current, time_column=time_column))
    previous_rows = rows_for_label(frame, previous, time_column=time_column).index
    if restated is None or previous_rows.empty:
        return frame
    out = frame.copy()
    out.attrs = dict(frame.attrs)
    out.loc[previous_rows, "value"] = restated
    return out
