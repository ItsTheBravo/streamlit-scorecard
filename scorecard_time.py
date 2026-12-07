from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
import re
from typing import Iterable, Literal

import pandas as pd

_LABEL = re.compile(r"^(W|P)(\d{1,2})(?:\s+(\d{4}))?$", re.IGNORECASE)
_ISO_WEEK = re.compile(r"^(\d{4})-W(\d{1,2})$", re.IGNORECASE)
_WORD_WEEK = re.compile(r"^Week\s+(\d{1,2})\s+(\d{4})$", re.IGNORECASE)


@dataclass(frozen=True)
class PeriodLabel:
    kind: Literal["W", "P"]
    number: int
    year: int | None

    @property
    def label(self) -> str:
        return f"{self.kind}{self.number}" + (f" {self.year}" if self.year is not None else "")

    @property
    def key(self) -> tuple[int, int, int]:
        return (self.year or 0, self.number, int(self.kind == "P"))


def parse_label(value: str) -> PeriodLabel:
    text = str(value).strip()
    match = _LABEL.fullmatch(text)
    if match:
        kind, number, year = match.groups()
    elif match := _ISO_WEEK.fullmatch(text):
        year, number = match.groups()
        kind = "W"
    elif match := _WORD_WEEK.fullmatch(text):
        number, year = match.groups()
        kind = "W"
    else:
        raise ValueError(f"Unsupported scorecard time label: {text!r}. Expected Wn YYYY or Pn YYYY.")
    numeric = int(number)
    numeric_year = int(year) if year else None
    if kind.upper() == "W":
        if numeric_year is not None:
            date.fromisocalendar(numeric_year, numeric, 1)
        elif not 1 <= numeric <= 53:
            raise ValueError(f"Invalid ISO week: {text!r}.")
        return PeriodLabel("W", numeric, numeric_year)
    if not 1 <= numeric <= 13:
        raise ValueError(f"Invalid four-week reporting period: {text!r}.")
    return PeriodLabel("P", numeric, numeric_year)


def previous_label(value: str) -> str | None:
    parsed = parse_label(value)
    if parsed.kind == "P":
        if parsed.number > 1:
            return PeriodLabel("P", parsed.number - 1, parsed.year).label
        return PeriodLabel("P", 13, parsed.year - 1).label if parsed.year else None
    if parsed.year is None:
        return f"W{parsed.number - 1}" if parsed.number > 1 else None
    previous_monday = date.fromisocalendar(parsed.year, parsed.number, 1) - timedelta(weeks=1)
    year, week, _ = previous_monday.isocalendar()
    return f"W{week} {year}"


def latest_pair(labels: Iterable[str], *, anchor: str | None = None) -> tuple[str | None, str | None]:
    if anchor:
        current = parse_label(anchor).label
    else:
        values = [parse_label(str(value)) for value in labels if pd.notna(value) and str(value).strip()]
        if not values:
            return (None, None)
        current = max(values, key=lambda value: value.key).label
    return (current, previous_label(current))


def rows_for_label(frame: pd.DataFrame, label: str | None, *, time_column: str = "period") -> pd.DataFrame:
    if label is None or frame.empty:
        return frame.iloc[:0]
    canonical = parse_label(label)
    values = frame[time_column].map(
        lambda value: parse_label(str(value)).label if pd.notna(value) and str(value).strip() else ""
    )
    direct = frame.loc[values == canonical.label]
    if not direct.empty or canonical.kind == "W":
        return direct
    endpoint = frame.attrs.get("period_end_weeks", {}).get(canonical.label)
    if endpoint:
        return frame.loc[values == endpoint]
    if "period_label" not in frame:
        return frame.iloc[:0]
    period_rows = frame.loc[frame["period_label"].astype(str).str.strip() == canonical.label]
    if period_rows[time_column].nunique() > 1:
        raise ValueError(
            f"Period-end calendar mapping is required for {canonical.label}; "
            "refusing to average weekly snapshots or select the last available week."
        )
    return period_rows


def week_start(value: str) -> date:
    parsed = parse_label(value)
    if parsed.kind != "W" or parsed.year is None:
        raise ValueError(f"A year-qualified week is required, got {value!r}.")
    return date.fromisocalendar(parsed.year, parsed.number, 1)


def trailing_weeks(anchor: str, count: int, *, earliest: str | None = None) -> tuple[str, ...]:
    if count < 1:
        raise ValueError("A trend history window must contain at least one week.")
    end = week_start(anchor)
    start = end - timedelta(weeks=count - 1)
    if earliest:
        start = max(start, week_start(earliest))
    weeks: list[str] = []
    while start <= end:
        year, week, _ = start.isocalendar()
        weeks.append(f"W{week} {year}")
        start += timedelta(weeks=1)
    return tuple(weeks)
