from __future__ import annotations

import math
import re
from functools import lru_cache
from typing import Any

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
from scorecard_content import metric_snapshot, summary_snapshots
from scorecard_time import latest_pair
from scorecard_theme import DEFAULT_THEME, ThemeConfig
from core_range_spec import (
    CORE_RANGE_TIER_TARGETS,
    TIER_1_ORDERED_SKUS,
    TIER_2_ORDERED_SKUS,
    TIER_3_ORDERED_SKUS,
    TIER_COOLER_SIZE,
    infer_product_from_sku,
    normalize_sku_key,
)

ChartSpec = dict[str, Any]

WEEK_LABEL_RE = re.compile(r"^W(\d{1,2})(?:\s+(\d{4}))?$", re.IGNORECASE)
WEEK_WORD_LABEL_RE = re.compile(r"^Week\s+(\d{1,2})\s+(\d{4})$", re.IGNORECASE)
ISO_WEEK_LABEL_RE = re.compile(r"^(\d{4})-W(\d{1,2})$", re.IGNORECASE)


def _extract_week_parts(label: str) -> tuple[int | None, int | None]:
    text = str(label).strip()
    match = WEEK_LABEL_RE.fullmatch(text)
    if match:
        week_text, year_text = match.groups()
        week = int(week_text)
        year = int(year_text) if year_text else None
        return (year, week)

    match = WEEK_WORD_LABEL_RE.fullmatch(text)
    if match:
        week_text, year_text = match.groups()
        return (int(year_text), int(week_text))

    match = ISO_WEEK_LABEL_RE.fullmatch(text)
    if match:
        year_text, week_text = match.groups()
        return (int(year_text), int(week_text))

    return (None, None)


def _week_sort_key(week_label: str) -> tuple[int, int, str]:
    text = str(week_label).strip()
    year, week = _extract_week_parts(text)
    if week is None:
        return (0, 0, text)
    sort_year = year if year is not None else 0
    return (int(sort_year), int(week), text)


def _week_axis_tick_labels(values: pd.Series) -> tuple[list[str], list[str]] | None:
    parsed: dict[str, tuple[int | None, int]] = {}
    for raw in values.dropna():
        text = str(raw).strip()
        year, week = _extract_week_parts(text)
        if week is None:
            return None
        parsed[text] = (year, week)
    if not parsed:
        return None

    ordered_items = sorted(
        parsed.items(),
        key=lambda item: (
            item[1][0] if item[1][0] is not None else 0,
            item[1][1],
            item[0],
        ),
    )
    years = {year for year, _ in parsed.values() if year is not None}
    include_year = len(years) > 1
    tickvals = [value for value, _ in ordered_items]
    ticktext = [
        f"W{week} {year}" if include_year and year is not None else f"W{week}"
        for _, (year, week) in ordered_items
    ]
    return (tickvals, ticktext)


def _latest_previous_periods(period_values: pd.Series) -> tuple[str | None, str | None]:
    return latest_pair(period_values)


def _format_point_label(value: Any, tick_format: str | None) -> str:
    if value is None or pd.isna(value):
        return ""
    numeric_value = float(value)
    if tick_format:
        try:
            return format(numeric_value, tick_format)
        except ValueError:
            return f"{numeric_value:,.2f}"
    return f"{numeric_value:,.2f}"


def _delta_symbol(delta_value: float | None, *, tolerance: float = 1e-9) -> tuple[str, str]:
    if delta_value is None or pd.isna(delta_value):
        return ("▬", "flat")
    if float(delta_value) > tolerance:
        return ("▲", "positive")
    if float(delta_value) < -tolerance:
        return ("▼", "negative")
    return ("▬", "flat")


def _axis_title_from_column(x_col: str) -> str:
    text = str(x_col).strip()
    if text.lower() == "period":
        return "Week"
    if not text:
        return ""
    return text.replace("_", " ").title()


def _ordered_axis_categories(values: pd.Series) -> list[str]:
    ordered: list[str] = []
    seen: set[str] = set()
    for raw_value in values.tolist():
        text = str(raw_value).strip()
        if not text or text in seen:
            continue
        seen.add(text)
        ordered.append(text)
    return ordered


def _abbreviate_axis_label(label: str, *, max_chars: int) -> str:
    if len(label) <= max_chars:
        return label
    if max_chars <= 1:
        return "…"
    truncated = label[: max_chars - 1].rstrip()
    if not truncated:
        return "…"
    return f"{truncated}…"


def _series_colors(theme: ThemeConfig) -> list[str]:
    palette = theme.get("series_palette")
    if isinstance(palette, list):
        normalized = [str(value).strip() for value in palette if str(value).strip()]
        if normalized:
            return normalized
    return [str(theme.get("accent", DEFAULT_THEME["accent"])), str(theme.get("accent_alt", DEFAULT_THEME["accent_alt"]))]


def _line_fill_gradient(theme: ThemeConfig) -> dict[str, Any] | None:
    start = str(theme.get("line_fill_gradient_start", "")).strip()
    end = str(theme.get("line_fill_gradient_end", "")).strip()
    if not start or not end:
        return None
    return {
        "type": "vertical",
        "colorscale": [
            [0.0, end],
            [1.0, start],
        ],
    }


def _base_layout(fig: go.Figure, theme: ThemeConfig, title: str) -> go.Figure:
    fig.update_layout(
        title={
            "text": title,
            "x": 0.01,
            "xanchor": "left",
            "font": {"size": 15, "color": theme["text"]},
        },
        paper_bgcolor=theme["background"],
        plot_bgcolor=theme["surface"],
        font={"family": theme["font_family"], "color": theme["text"]},
        margin={"l": 46, "r": 20, "t": 82, "b": 48},
        legend={
            "font": {"color": theme["text"], "size": 11},
            "orientation": "h",
            "yanchor": "bottom",
            "y": 1.02,
            "xanchor": "right",
            "x": 1.0,
        },
    )
    fig.update_xaxes(
        gridcolor=theme["grid"],
        zerolinecolor=theme["grid"],
        linecolor=theme["grid"],
        tickfont={"color": theme["muted_text"], "size": 10},
        title_font={"color": theme["muted_text"], "size": 11},
    )
    fig.update_yaxes(
        gridcolor=theme["grid"],
        zerolinecolor=theme["grid"],
        linecolor=theme["grid"],
        tickfont={"color": theme["muted_text"], "size": 10},
        title_font={"color": theme["muted_text"], "size": 11},
    )
    return fig


def build_trend_line_chart(
    df: pd.DataFrame,
    *,
    title: str,
    x_col: str = "period",
    y_col: str = "value",
    series_col: str | None = "product",
    tick_format: str | None = None,
    theme: ThemeConfig = DEFAULT_THEME,
    label_strategy: str = "none",
    x_axis_title: str | None = None,
    y_axis_range: tuple[float, float] | None = None,
    show_y_axis: bool = True,
) -> go.Figure:
    line_df = df.copy()
    week_ticks = _week_axis_tick_labels(line_df[x_col]) if x_col in line_df.columns else None
    if week_ticks is not None:
        tickvals, _ = week_ticks
        week_order = {label: idx for idx, label in enumerate(tickvals)}
        line_df["_x_sort"] = line_df[x_col].astype(str).map(week_order)
    else:
        line_df["_x_sort"] = range(len(line_df))
    sort_columns = ["_x_sort"]
    if series_col and series_col in line_df.columns:
        sort_columns.append(series_col)
    line_df = line_df.sort_values(sort_columns)

    line_df["_point_label"] = ""
    if label_strategy == "first_last_min_max":
        if series_col and series_col in line_df.columns:
            grouped_items = line_df.groupby(series_col, dropna=False)
        else:
            grouped_items = [("__single__", line_df)]
        for _, grouped in grouped_items:
            if grouped.empty:
                continue
            numeric = pd.to_numeric(grouped[y_col], errors="coerce")
            valid_group = grouped.loc[numeric.notna()]
            if valid_group.empty:
                continue
            first_idx = valid_group.index[0]
            last_idx = valid_group.index[-1]
            min_idx = numeric.loc[valid_group.index].idxmin()
            max_idx = numeric.loc[valid_group.index].idxmax()
            highlight_idx = {first_idx, last_idx, min_idx, max_idx}
            for idx in highlight_idx:
                line_df.at[idx, "_point_label"] = _format_point_label(line_df.at[idx, y_col], tick_format)
    elif label_strategy == "none":
        line_df["_point_label"] = ""
    else:
        line_df["_point_label"] = line_df[y_col].map(lambda value: _format_point_label(value, tick_format))

    use_series = False
    if series_col and series_col in line_df.columns:
        unique_series = [value for value in line_df[series_col].dropna().unique().tolist() if str(value).strip()]
        use_series = len(unique_series) > 1

    if week_ticks is not None:
        tickvals, _ = week_ticks
        week_order = {label: idx for idx, label in enumerate(tickvals)}
        line_df["_week_order"] = line_df[x_col].astype(str).map(week_order)
        sort_columns = ["_week_order"]
        if series_col and series_col in line_df.columns:
            sort_columns.append(series_col)
        line_df = line_df.sort_values(sort_columns).drop(columns=["_week_order"], errors="ignore")
    else:
        line_df = line_df.sort_values(x_col)

    fig = px.line(
        line_df,
        x=x_col,
        y=y_col,
        text="_point_label",
        color=series_col if use_series else None,
        markers=True,
        color_discrete_sequence=_series_colors(theme),
    )
    fig.update_traces(
        mode="lines+markers+text",
        line={"width": 2.5},
        marker={"size": 7},
        textposition="top center",
        textfont={"size": 11, "color": theme["text"]},
        cliponaxis=False,
    )
    if not use_series:
        gradient = _line_fill_gradient(theme)
        if gradient is not None:
            fig.update_traces(fill="tozeroy", fillgradient=gradient)
        else:
            subtle_fill = str(theme.get("accent_subtle", "")).strip()
            if subtle_fill:
                fig.update_traces(fill="tozeroy", fillcolor=subtle_fill)
    resolved_x_axis_title = x_axis_title if x_axis_title is not None else _axis_title_from_column(x_col)
    fig.update_layout(xaxis_title=resolved_x_axis_title)
    if week_ticks is not None:
        tickvals, ticktext = week_ticks
        fig.update_xaxes(
            type="category",
            categoryorder="array",
            categoryarray=tickvals,
            tickmode="array",
            tickvals=tickvals,
            ticktext=ticktext,
            tickangle=0,
            automargin=True,
        )
    else:
        fig.update_xaxes(tickangle=0, automargin=True)
    if tick_format:
        fig.update_yaxes(tickformat=tick_format)
    if y_axis_range is not None:
        fig.update_yaxes(range=list(y_axis_range))
    fig = _base_layout(fig, theme, title)
    fig.update_layout(showlegend=use_series)
    fig.update_yaxes(title_text=None if show_y_axis else "", visible=show_y_axis, showgrid=show_y_axis)
    return fig


def build_grouped_bar_chart(
    df: pd.DataFrame,
    *,
    title: str,
    x_col: str = "fascia",
    y_col: str = "value",
    series_col: str | None = "metric",
    text_col: str | None = None,
    tick_format: str | None = None,
    theme: ThemeConfig = DEFAULT_THEME,
    y_axis_title: str | None = None,
    y_axis_range: tuple[float, float] | None = None,
    abbreviate_x_labels: bool = True,
    x_tick_angle: int | None = None,
) -> go.Figure:
    bar_df = df.copy()
    resolved_text_col = text_col if isinstance(text_col, str) and text_col in bar_df.columns else None
    use_series = False
    if series_col and series_col in bar_df.columns:
        unique_series = [value for value in bar_df[series_col].dropna().unique().tolist() if str(value).strip()]
        use_series = len(unique_series) > 1
    fig = px.bar(
        bar_df,
        x=x_col,
        y=y_col,
        color=series_col if use_series else None,
        text=resolved_text_col,
        barmode="group",
        color_discrete_sequence=_series_colors(theme),
    )
    if resolved_text_col:
        fig.update_traces(textposition="outside")
    resolved_y_axis_title = y_axis_title if y_axis_title is not None else None
    fig.update_layout(yaxis_title=resolved_y_axis_title, xaxis_title=_axis_title_from_column(x_col), showlegend=use_series)
    if x_col in bar_df.columns:
        ordered_categories = _ordered_axis_categories(bar_df[x_col])
        if ordered_categories:
            longest_label = max(len(category) for category in ordered_categories)
            needs_compact_axis = len(ordered_categories) >= 5 or longest_label > 18
            if needs_compact_axis:
                ticktext = (
                    [_abbreviate_axis_label(category, max_chars=22) for category in ordered_categories]
                    if abbreviate_x_labels
                    else ordered_categories
                )
                fig.update_xaxes(
                    type="category",
                    categoryorder="array",
                    categoryarray=ordered_categories,
                    tickmode="array",
                    tickvals=ordered_categories,
                    ticktext=ticktext,
                    tickangle=x_tick_angle if x_tick_angle is not None else -30,
                    automargin=True,
                )
            else:
                fig.update_xaxes(tickangle=0, automargin=True)
    if tick_format:
        fig.update_yaxes(tickformat=tick_format)
    if y_axis_range is not None:
        fig.update_yaxes(range=list(y_axis_range))
    return _base_layout(fig, theme, title)


def build_kpi_indicator_chart(
    value: float,
    *,
    title: str,
    theme: ThemeConfig = DEFAULT_THEME,
    tick_format: str = ".1%",
    delta: float | None = None,
) -> go.Figure:
    indicator = go.Indicator(
        mode="number+delta" if delta is not None else "number",
        value=value,
        number={"valueformat": tick_format, "font": {"size": 46, "color": theme["text"]}},
    )
    if delta is not None:
        indicator.delta = {
            "reference": value - delta,
            "relative": False,
            "valueformat": tick_format,
            "increasing": {"color": theme["delta_positive"]},
            "decreasing": {"color": theme["delta_negative"]},
        }

    fig = go.Figure(indicator)
    fig.update_layout(
        title=title,
        paper_bgcolor=theme["background"],
        plot_bgcolor=theme["surface"],
        margin={"l": 20, "r": 20, "t": 60, "b": 20},
        font={"family": theme["font_family"], "color": theme["text"]},
    )
    return fig


def _text_figure(
    *,
    title: str,
    body: str,
    theme: ThemeConfig = DEFAULT_THEME,
    x: float = 0.02,
    y: float = 0.98,
    font_size: int = 20,
) -> go.Figure:
    fig = go.Figure()
    fig.add_annotation(
        text=body,
        showarrow=False,
        x=x,
        y=y,
        xref="paper",
        yref="paper",
        xanchor="left",
        yanchor="top",
        font={"size": font_size, "color": theme["text"]},
        align="left",
    )
    fig.update_xaxes(visible=False)
    fig.update_yaxes(visible=False)
    return _base_layout(fig, theme, title)


def _distribution_summary_table(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:
        return pd.DataFrame(columns=["Category", "This Week %", "Prev Week %", "WoW %"])
    base = df[df["metric"] == "Distribution %"].copy()
    latest_period, prev_period = _latest_previous_periods(base["period"])
    if latest_period is None:
        return pd.DataFrame(columns=["Category", "This Week %", "Prev Week %", "WoW %"])

    latest_rows = base[base["period"] == latest_period]
    latest_values = latest_rows.groupby("product", dropna=False)["value"].mean().rename("This Week %")
    out = latest_values.reset_index().rename(columns={"product": "Category"})
    if prev_period:
        prev_rows = base[base["period"] == prev_period]
        prev_values = prev_rows.groupby("product", dropna=False)["value"].mean().rename("Prev Week %").reset_index()
        out = out.merge(prev_values, left_on="Category", right_on="product", how="left").drop(columns=["product"], errors="ignore")
        out["WoW %"] = out["This Week %"] - out["Prev Week %"]
    else:
        out["Prev Week %"] = pd.NA
        out["WoW %"] = pd.NA

    out = out.sort_values("Category", na_position="last").reset_index(drop=True)
    return out


def _core_range_context_table(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:
        return pd.DataFrame(columns=["Cooler Size", "Tier", "SKU Count", "Distribution %", "Target %", "Gap"])

    sku_rows = df[df["chart_group"] == "distribution_sku"].copy()
    tier_rows = df[(df["chart_group"] == "distribution_tier_trend") & (df["metric"] == "Distribution %")].copy()
    if sku_rows.empty or tier_rows.empty:
        return pd.DataFrame(columns=["Cooler Size", "Tier", "SKU Count", "Distribution %", "Target %", "Gap"])

    latest_period, _ = _latest_previous_periods(tier_rows["period"])
    if latest_period is None:
        return pd.DataFrame(columns=["Cooler Size", "Tier", "SKU Count", "Distribution %", "Target %", "Gap"])

    latest_tier = (
        tier_rows[tier_rows["period"] == latest_period]
        .groupby("tier", dropna=False)["value"]
        .mean()
        .rename("Distribution %")
        .reset_index()
    )
    sku_count = (
        sku_rows.groupby("tier", dropna=False)["sku"]
        .nunique()
        .rename("SKU Count")
        .reset_index()
    )
    out = latest_tier.merge(sku_count, on="tier", how="left")
    target_map = {"Tier 1": 0.95, "Tier 2": 0.80, "Tier 3": 0.75}
    out["Target %"] = out["tier"].map(target_map)
    out["Gap"] = out["Distribution %"] - out["Target %"]
    out["Cooler Size"] = out["tier"].map(TIER_COOLER_SIZE).fillna(out["tier"])
    out = out.rename(columns={"tier": "Tier"})
    out = out[["Cooler Size", "Tier", "SKU Count", "Distribution %", "Target %", "Gap"]]
    out = out.sort_values("Tier").reset_index(drop=True)
    return out


def _latest_core_range_tier_distribution(df: pd.DataFrame) -> dict[str, float]:
    tier_rows = df[(df["chart_group"] == "distribution_tier_trend") & (df["metric"] == "Distribution %")].copy()
    if tier_rows.empty:
        return {}
    latest_period, _ = _latest_previous_periods(tier_rows["period"])
    if latest_period is None:
        return {}
    latest_rows = tier_rows[tier_rows["period"] == latest_period].copy()
    latest_rows["value"] = pd.to_numeric(latest_rows["value"], errors="coerce")
    latest_rows = latest_rows.dropna(subset=["tier", "value"])
    if latest_rows.empty:
        return {}
    grouped = latest_rows.groupby("tier", dropna=False)["value"].mean()
    return {str(tier_name).strip(): float(value) for tier_name, value in grouped.items()}


def _compact_sku_label(sku_name: str) -> str:
    text = str(sku_name).strip()
    text = re.sub(r"\(PMP/NON FLASHED\)", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\bPMP\b", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\bNON FLASHED\b", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= 24:
        return text
    shortened = text[:23].rstrip()
    return f"{shortened}…"


def _core_range_packshot_data_uri(product_name: str, sku_name: str) -> str | None:
    try:
        import export_pdf as export_pdf_module
    except ImportError:
        return None
    best_packshot = getattr(export_pdf_module, "_best_packshot_path", None)
    file_to_data_uri = getattr(export_pdf_module, "_file_to_data_uri", None)
    if not callable(best_packshot) or not callable(file_to_data_uri):
        return None
    packshot_path = best_packshot(str(product_name), str(sku_name))
    if packshot_path is None:
        return None
    return file_to_data_uri(str(packshot_path))


def _build_core_range_grid_figure(
    df: pd.DataFrame,
    *,
    title: str,
    theme: ThemeConfig = DEFAULT_THEME,
) -> go.Figure:
    fig = go.Figure()
    fig.add_trace(
        go.Scatter(
            x=[0.0, 1.0],
            y=[0.0, 1.0],
            mode="markers",
            marker={"opacity": 0.0},
            hoverinfo="skip",
            showlegend=False,
        )
    )

    sku_product_lookup: dict[str, tuple[str, str]] = {}
    sku_rows = df[
        (df["chart_group"] == "distribution_sku")
        & df["sku"].notna()
        & df["product"].notna()
    ].copy()
    if not sku_rows.empty:
        for _, row in sku_rows[["product", "sku"]].dropna().drop_duplicates().iterrows():
            product_name = str(row["product"]).strip()
            sku_name = str(row["sku"]).strip()
            key = normalize_sku_key(sku_name)
            if key and key not in sku_product_lookup:
                sku_product_lookup[key] = (product_name, sku_name)

    tier_distribution = _latest_core_range_tier_distribution(df)
    tier_columns: list[tuple[str, str, tuple[str, ...]]] = [
        (TIER_COOLER_SIZE["Tier 1"], "Tier 1", tuple(TIER_1_ORDERED_SKUS)),
        (TIER_COOLER_SIZE["Tier 2"], "Tier 2", tuple(TIER_2_ORDERED_SKUS)),
        (TIER_COOLER_SIZE["Tier 3"], "Tier 3", tuple(TIER_3_ORDERED_SKUS)),
    ]

    left_margin = 0.02
    right_margin = 0.02
    column_gap = 0.02
    column_width = (1.0 - left_margin - right_margin - (column_gap * 2)) / 3.0
    grid_top = 0.92
    grid_bottom = 0.27
    context_top = 0.22
    context_bottom = 0.03

    for column_index, (cooler_size, tier_name, skus) in enumerate(tier_columns):
        x0 = left_margin + column_index * (column_width + column_gap)
        x1 = x0 + column_width

        fig.add_shape(
            type="rect",
            xref="paper",
            yref="paper",
            x0=x0,
            x1=x1,
            y0=grid_bottom,
            y1=grid_top,
            line={"color": theme["grid"], "width": 1},
            fillcolor=theme["surface"],
            layer="below",
        )
        fig.add_annotation(
            x=(x0 + x1) / 2.0,
            y=0.965,
            xref="paper",
            yref="paper",
            showarrow=False,
            text=f"<b>{cooler_size} Cooler</b><br><span style='font-size:10px'>{tier_name}</span>",
            align="center",
            font={"size": 12, "color": theme["text"]},
        )

        sku_count = len(skus)
        rows = max(1, int(math.ceil(sku_count / 2)))
        inner_x_padding = 0.008
        inner_y_padding = 0.012
        row_gap = 0.01
        col_gap = 0.008
        cell_width = (column_width - (inner_x_padding * 2) - col_gap) / 2.0
        cell_height = (grid_top - grid_bottom - (inner_y_padding * 2) - row_gap * (rows - 1)) / rows
        label_band = min(0.034, max(0.022, cell_height * 0.30))

        for sku_index, canonical_sku in enumerate(skus):
            row_index = sku_index // 2
            col_index = sku_index % 2
            cell_x0 = x0 + inner_x_padding + col_index * (cell_width + col_gap)
            cell_x1 = cell_x0 + cell_width
            cell_y1 = grid_top - inner_y_padding - row_index * (cell_height + row_gap)
            cell_y0 = cell_y1 - cell_height

            key = normalize_sku_key(canonical_sku)
            mapped = sku_product_lookup.get(key)
            if mapped is None:
                product_name = infer_product_from_sku(canonical_sku)
                filter_sku_name = canonical_sku
            else:
                product_name, filter_sku_name = mapped
            data_uri = _core_range_packshot_data_uri(product_name, filter_sku_name)

            image_y1 = cell_y1 - 0.003
            image_y0 = cell_y0 + label_band
            if data_uri:
                fig.add_layout_image(
                    dict(
                        source=data_uri,
                        xref="paper",
                        yref="paper",
                        x=cell_x0 + 0.002,
                        y=image_y1,
                        sizex=max(0.0, cell_width - 0.004),
                        sizey=max(0.0, image_y1 - image_y0),
                        xanchor="left",
                        yanchor="top",
                        sizing="contain",
                        layer="above",
                    )
                )
            else:
                fig.add_shape(
                    type="rect",
                    xref="paper",
                    yref="paper",
                    x0=cell_x0 + 0.003,
                    x1=cell_x1 - 0.003,
                    y0=image_y0,
                    y1=image_y1,
                    line={"color": theme["grid"], "width": 1, "dash": "dot"},
                    fillcolor=theme["surface_soft"],
                    layer="below",
                )
                fig.add_annotation(
                    x=(cell_x0 + cell_x1) / 2.0,
                    y=(image_y0 + image_y1) / 2.0,
                    xref="paper",
                    yref="paper",
                    showarrow=False,
                    text="missing",
                    font={"size": 8, "color": theme["muted_text"]},
                )

            fig.add_annotation(
                x=(cell_x0 + cell_x1) / 2.0,
                y=cell_y0 + (label_band * 0.45),
                xref="paper",
                yref="paper",
                showarrow=False,
                text=_compact_sku_label(canonical_sku),
                align="center",
                font={"size": 8, "color": theme["text"]},
            )

        current_value = tier_distribution.get(tier_name)
        target_value = CORE_RANGE_TIER_TARGETS.get(cooler_size)
        gap_value = current_value - target_value if current_value is not None and target_value is not None else None
        symbol, gap_key = _delta_symbol(gap_value)
        if gap_key == "positive":
            gap_color = theme["delta_positive"]
        elif gap_key == "negative":
            gap_color = theme["delta_negative"]
        else:
            gap_color = theme["delta_flat"]
        current_text = _format_percent_or_na(current_value)
        target_text = _format_percent_or_na(target_value if target_value is not None else None)
        if gap_value is None:
            gap_text = "Gap n/a"
        else:
            gap_text = f"Gap {symbol} {gap_value * 100:+.1f}pp"

        fig.add_shape(
            type="rect",
            xref="paper",
            yref="paper",
            x0=x0,
            x1=x1,
            y0=context_bottom,
            y1=context_top,
            line={"color": theme["grid"], "width": 1},
            fillcolor=theme["surface"],
            layer="below",
        )
        fig.add_annotation(
            x=(x0 + x1) / 2.0,
            y=(context_bottom + context_top) / 2.0,
            xref="paper",
            yref="paper",
            showarrow=False,
            align="center",
            text=(
                f"<b>{cooler_size} Target Context</b><br>"
                f"SKU count: {sku_count}<br>"
                f"Target: {target_text} | Current: {current_text}<br>"
                f"<span style='color:{gap_color}'>{gap_text}</span>"
            ),
            font={"size": 10, "color": theme["text"]},
        )

    fig.update_layout(
        title={
            "text": title,
            "x": 0.01,
            "xanchor": "left",
            "font": {"size": 15, "color": theme["text"]},
        },
        paper_bgcolor=theme["background"],
        plot_bgcolor=theme["surface"],
        font={"family": theme["font_family"], "color": theme["text"]},
        margin={"l": 16, "r": 16, "t": 72, "b": 18},
        showlegend=False,
    )
    fig.update_xaxes(visible=False, range=[0, 1], fixedrange=True)
    fig.update_yaxes(visible=False, range=[0, 1], fixedrange=True)
    return fig


def _table_figure(
    table_df: pd.DataFrame,
    *,
    title: str,
    theme: ThemeConfig = DEFAULT_THEME,
) -> go.Figure:
    if table_df.empty:
        return _text_figure(title=title, body="No data available for this table.", theme=theme)

    values: list[list[Any]] = []
    font_colors: list[list[str]] = []
    for col in table_df.columns:
        col_values: list[Any] = []
        col_font_colors: list[str] = []
        is_delta_column = "wow" in col.lower() or "gap" in col.lower()
        for value in table_df[col]:
            if isinstance(value, float) and pd.notna(value):
                if "%" in col or col.endswith("Gap"):
                    col_values.append(f"{value:.1%}")
                elif col.endswith("Week") or col.endswith("Count"):
                    col_values.append(f"{value:,.0f}")
                else:
                    col_values.append(f"{value:,.2f}")
            else:
                col_values.append(value)
            if is_delta_column:
                numeric_value = pd.to_numeric(value, errors="coerce")
                _, delta_key = _delta_symbol(float(numeric_value) if pd.notna(numeric_value) else None)
                if delta_key == "positive":
                    col_font_colors.append(theme["delta_positive"])
                elif delta_key == "negative":
                    col_font_colors.append(theme["delta_negative"])
                else:
                    col_font_colors.append(theme["delta_flat"])
            else:
                col_font_colors.append(theme["text"])
        values.append(col_values)
        font_colors.append(col_font_colors)

    row_count = len(table_df.index)
    figure_height = min(700, max(220, 108 + row_count * 34))

    fig = go.Figure(
        data=[
            go.Table(
                header={
                    "values": [f"<b>{column}</b>" for column in table_df.columns],
                    "fill_color": theme["surface"],
                    "line_color": theme["grid"],
                    "font": {"color": theme["accent"], "size": 13},
                    "align": "left",
                },
                cells={
                    "values": values,
                    "fill_color": theme["surface"],
                    "line_color": theme["grid"],
                    "font": {"color": font_colors, "size": 12},
                    "align": "left",
                },
            )
        ]
    )
    fig.update_layout(
        title=title,
        paper_bgcolor=theme["background"],
        plot_bgcolor=theme["surface"],
        margin={"l": 14, "r": 14, "t": 62, "b": 16},
        height=figure_height,
        font={"family": theme["font_family"], "color": theme["text"]},
    )
    return fig


def _aggregate_for_chart(df: pd.DataFrame, spec: ChartSpec) -> pd.DataFrame:
    if df.empty:
        return df

    metric_name = spec.get("metric")
    chart_df = df[df["metric"] == metric_name].copy() if metric_name else df.copy()
    if chart_df.empty:
        return chart_df

    x_col = spec.get("x_col", "period")
    series_col = spec.get("series_col")
    aggregation = spec.get("aggregation", "mean")
    if aggregation == "none":
        return chart_df.reset_index(drop=True)

    group_cols = [x_col]
    if series_col and series_col in chart_df.columns:
        group_cols.append(series_col)

    grouped = chart_df.groupby(group_cols, dropna=False)["value"]
    if aggregation == "sum":
        out = grouped.sum().reset_index()
    else:
        out = grouped.mean().reset_index()
    return out


def _build_region_mover_text(df: pd.DataFrame) -> str:
    distribution = df[df["metric"] == "Distribution Tier 1 %"].copy()
    if distribution.empty or "wow_delta" not in distribution.columns:
        return "No biggest-mover data available."
    distribution["wow_delta"] = pd.to_numeric(distribution["wow_delta"], errors="coerce")
    distribution = distribution.dropna(subset=["wow_delta", "region"])
    if distribution.empty:
        return "No biggest-mover data available."
    top = distribution.loc[distribution["wow_delta"].abs().idxmax()]
    return f"Biggest mover: {top['region']} ({top['wow_delta']:+.1%} WoW)"


def _build_tier_wow_text(df: pd.DataFrame) -> str:
    base = df[df["metric"] == "Distribution %"].copy()
    if base.empty:
        return "No tier trend data available."
    latest_period, prev_period = _latest_previous_periods(base["period"])
    if latest_period is None or prev_period is None:
        return "Not enough weekly history for WoW tier movement."
    latest = base[base["period"] == latest_period].groupby("tier", dropna=False)["value"].mean()
    prev = base[base["period"] == prev_period].groupby("tier", dropna=False)["value"].mean()
    parts: list[str] = []
    for tier_name in sorted(
        set(latest.index).intersection(set(prev.index)),
        key=lambda name: int(str(name).replace("Tier", "").strip()) if str(name).startswith("Tier") else str(name),
    ):
        delta = latest[tier_name] - prev[tier_name]
        parts.append(f"{tier_name}: {delta:+.1%}")
    if not parts:
        return "Not enough weekly history for WoW tier movement."
    return "Tier WoW deltas<br>" + "<br>".join(parts)


def _latest_metric_snapshot(
    df: pd.DataFrame,
    *,
    metric: str,
    chart_group: str | None = None,
    aggregation: str = "mean",
) -> tuple[float | None, float | None]:
    snapshot = metric_snapshot(
        df, metric=metric, chart_group=chart_group,
        aggregation="sum" if aggregation == "sum" else "mean",
    )
    return (snapshot.current, snapshot.previous)


def _format_delta_inline(delta_value: float | None, *, is_percent: bool) -> str:
    symbol, delta_key = _delta_symbol(delta_value)
    if delta_value is None or pd.isna(delta_value):
        return f"{symbol} n/a"
    if is_percent:
        value_text = f"{delta_value * 100:+.1f}%"
    else:
        value_text = f"{delta_value:+,.0f}"
    if delta_key == "flat":
        return f"{symbol} 0.0{'%' if is_percent else ''}"
    return f"{symbol} {value_text}"


def _build_periodic_summary_body(df: pd.DataFrame) -> str:
    snapshots = summary_snapshots(df, channel_key=df.attrs.get("channel_key", "convenience"))

    def line(name: str, *, percent: bool = True) -> str:
        snapshot = snapshots[name]
        value = (
            format(snapshot.current, ".1%" if percent else ",.0f")
            if snapshot.current is not None else "n/a"
        )
        previous = (
            format(snapshot.previous, ".1%" if percent else ",.0f")
            if snapshot.previous is not None else "n/a"
        )
        delta = _format_delta_inline(snapshot.delta, is_percent=percent)
        return f"{name}: {value} ({delta}; prev {previous})"

    body_lines = [
        "<b>Periodic Summary</b>", line("Coverage"), line("Space"),
        "<b>Distribution</b><br>" + "<br>".join(line(tier) for tier in ("Tier 1", "Tier 2", "Tier 3")),
        line("Cases Transferred", percent=False),
    ]
    return "<br>".join(body_lines)


def _format_percent_or_na(value: float | None) -> str:
    if value is None or pd.isna(value):
        return "n/a"
    return f"{float(value):.1%}"


def _build_tier_distribution_kpi_body(df: pd.DataFrame) -> str:
    tier_rows = df[
        (df["chart_group"] == "distribution_tier_trend")
        & (df["metric"] == "Distribution %")
        & df["tier"].notna()
    ].copy()
    if tier_rows.empty:
        return "<b>Distribution by Tier</b><br>No tier data available for selected filters."

    latest_period, prev_period = _latest_previous_periods(tier_rows["period"])
    if latest_period is None:
        return "<b>Distribution by Tier</b><br>No tier data available for selected filters."

    latest_rows = tier_rows[tier_rows["period"] == latest_period]
    prev_rows = tier_rows[tier_rows["period"] == prev_period] if prev_period else pd.DataFrame(columns=tier_rows.columns)
    lines = [f"<b>Distribution by Tier ({latest_period})</b>"]
    displayed = False
    for tier_name in ["Tier 1", "Tier 2", "Tier 3"]:
        latest_values = pd.to_numeric(latest_rows.loc[latest_rows["tier"] == tier_name, "value"], errors="coerce").dropna()
        if latest_values.empty:
            continue
        current_value = float(latest_values.mean())
        prev_values = pd.to_numeric(prev_rows.loc[prev_rows["tier"] == tier_name, "value"], errors="coerce").dropna()
        previous_value = float(prev_values.mean()) if not prev_values.empty else None
        delta_value = current_value - previous_value if previous_value is not None else None
        lines.append(
            f"{tier_name}: <b>{current_value:.1%}</b> ({_format_delta_inline(delta_value, is_percent=True)})"
        )
        displayed = True
    if not displayed:
        lines.append("Tier data unavailable.")
    return "<br>".join(lines)


def _build_region_summary_kpi_body(df: pd.DataFrame) -> str:
    region_rows = df[df["chart_group"] == "distribution_region_snapshot"].copy()
    if region_rows.empty:
        return "<b>Region Summary</b><br>No region data available for selected filters."

    latest_period, _ = _latest_previous_periods(region_rows["period"])
    if latest_period is None:
        return "<b>Region Summary</b><br>No region data available for selected filters."

    latest_rows = region_rows[region_rows["period"] == latest_period].copy()
    latest_rows["value"] = pd.to_numeric(latest_rows["value"], errors="coerce")
    latest_rows["wow_delta"] = pd.to_numeric(latest_rows.get("wow_delta"), errors="coerce")
    latest_rows = latest_rows.dropna(subset=["region", "metric"], how="any")
    if latest_rows.empty:
        return "<b>Region Summary</b><br>No region data available for selected filters."

    ordered_regions = sorted({str(value).strip() for value in latest_rows["region"].dropna().tolist() if str(value).strip()})
    lines = [f"<b>Region Summary ({latest_period})</b>"]
    for region_name in ordered_regions:
        scoped = latest_rows[latest_rows["region"].astype(str) == region_name]
        if scoped.empty:
            continue
        dist_row = scoped[scoped["metric"] == "Distribution Tier 1 %"].head(1)
        space_row = scoped[scoped["metric"] == "Space %"].head(1)
        dist_value = float(dist_row["value"].iloc[0]) if not dist_row.empty and pd.notna(dist_row["value"].iloc[0]) else None
        dist_delta = float(dist_row["wow_delta"].iloc[0]) if not dist_row.empty and pd.notna(dist_row["wow_delta"].iloc[0]) else None
        space_value = float(space_row["value"].iloc[0]) if not space_row.empty and pd.notna(space_row["value"].iloc[0]) else None
        space_delta = float(space_row["wow_delta"].iloc[0]) if not space_row.empty and pd.notna(space_row["wow_delta"].iloc[0]) else None
        lines.append(
            "<b>{region}</b>: Space {space} ({space_delta}) | Tier 1 {dist} ({dist_delta})".format(
                region=region_name,
                space=_format_percent_or_na(space_value),
                space_delta=_format_delta_inline(space_delta, is_percent=True),
                dist=_format_percent_or_na(dist_value),
                dist_delta=_format_delta_inline(dist_delta, is_percent=True),
            )
        )
    lines.append(_build_region_mover_text(region_rows))
    return "<br>".join(lines)


def _build_core_range_kpi_body(df: pd.DataFrame) -> str:
    context_table = _core_range_context_table(df)
    if context_table.empty:
        return "<b>Core Range Context</b><br>No core-range context data available."
    lines = ["<b>Core Range Context</b>"]
    for _, row in context_table.iterrows():
        distribution_value = pd.to_numeric(row.get("Distribution %"), errors="coerce")
        target_value = pd.to_numeric(row.get("Target %"), errors="coerce")
        gap_value = pd.to_numeric(row.get("Gap"), errors="coerce")
        sku_count = pd.to_numeric(row.get("SKU Count"), errors="coerce")
        lines.append(
            "{cooler} ({tier}): <b>{distribution}</b> vs target {target} ({gap}) | SKU count {sku_count}".format(
                cooler=str(row.get("Cooler Size", "Unknown")),
                tier=str(row.get("Tier", "Unknown")),
                distribution=_format_percent_or_na(float(distribution_value) if pd.notna(distribution_value) else None),
                target=_format_percent_or_na(float(target_value) if pd.notna(target_value) else None),
                gap=_format_delta_inline(float(gap_value) if pd.notna(gap_value) else None, is_percent=True),
                sku_count=f"{int(sku_count):,}" if pd.notna(sku_count) else "n/a",
            )
        )
    return "<br>".join(lines)


def _build_activations_target_kpi_body(df: pd.DataFrame) -> str:
    activation_rows = df[
        (df["chart_group"] == "activations_type")
        & (df["metric"] == "Activations Count")
        & df["tier"].notna()
    ].copy()
    if activation_rows.empty:
        return "<b>Activations</b><br>No activation data available for selected filters."

    latest_period, _ = _latest_previous_periods(activation_rows["period"])
    if latest_period:
        activation_rows = activation_rows[activation_rows["period"] == latest_period]

    activation_rows["value"] = pd.to_numeric(activation_rows["value"], errors="coerce")
    if "target_value" in activation_rows.columns:
        activation_rows["target_value"] = pd.to_numeric(activation_rows["target_value"], errors="coerce")
    else:
        activation_rows["target_value"] = pd.NA
    activation_rows = activation_rows.dropna(subset=["value", "tier"])
    if activation_rows.empty:
        return "<b>Activations</b><br>No activation data available for selected filters."

    lines = [f"<b>Activations ({latest_period})</b>" if latest_period else "<b>Activations</b>"]
    for activation_type in sorted({str(value).strip() for value in activation_rows["tier"].dropna().tolist() if str(value).strip()}):
        scoped = activation_rows[activation_rows["tier"].astype(str) == activation_type]
        if scoped.empty:
            continue
        current_value = float(pd.to_numeric(scoped["value"], errors="coerce").dropna().sum())
        target_series = pd.to_numeric(scoped["target_value"], errors="coerce").dropna()
        target_value = float(target_series.sum()) if not target_series.empty else None
        if target_value is not None and target_value > 0:
            ratio = current_value / target_value
            lines.append(f"{activation_type}: <b>{current_value:,.0f}</b> of {target_value:,.0f} ({ratio:.1%})")
        else:
            lines.append(f"{activation_type}: <b>{current_value:,.0f}</b> of n/a")
    return "<br>".join(lines)


def _build_kpi_number_body(df: pd.DataFrame, spec: ChartSpec) -> str:
    mode = str(spec.get("kpi_mode", "")).strip().lower()
    if mode == "tier_distribution":
        return _build_tier_distribution_kpi_body(df)
    if mode == "region_summary":
        return _build_region_summary_kpi_body(df)
    if mode == "core_range_context":
        return _build_core_range_kpi_body(df)
    if mode == "activations_target":
        return _build_activations_target_kpi_body(df)

    metric_name = str(spec.get("metric") or "").strip()
    if not metric_name:
        return "No KPI data available for selected filters."
    metric_df = df[df["metric"] == metric_name]
    if metric_df.empty:
        return f"No data for {metric_name}."
    aggregation = spec.get("aggregation", "mean")
    latest_period, prev_period = _latest_previous_periods(metric_df["period"])
    if latest_period is None:
        return f"No data for {metric_name}."
    latest_rows = metric_df[metric_df["period"] == latest_period]
    current_value = float(latest_rows["value"].sum() if aggregation == "sum" else latest_rows["value"].mean())
    prev_value: float | None = None
    if prev_period:
        prev_rows = metric_df[metric_df["period"] == prev_period]
        if not prev_rows.empty:
            prev_value = float(prev_rows["value"].sum() if aggregation == "sum" else prev_rows["value"].mean())
    delta_value = current_value - prev_value if prev_value is not None else None
    tick_format = str(spec.get("tick_format") or "")
    if "%" in tick_format:
        current_text = f"{current_value:.1%}"
        delta_text = _format_delta_inline(delta_value, is_percent=True)
    else:
        current_text = f"{current_value:,.0f}"
        delta_text = _format_delta_inline(delta_value, is_percent=False)
    return f"<b>{metric_name}</b><br>{current_text} ({delta_text})"


def _wow_delta_color(theme: ThemeConfig, delta_class: str) -> str:
    key = str(delta_class).strip().lower()
    if key == "positive":
        return str(theme.get("delta_positive", DEFAULT_THEME["delta_positive"]))
    if key == "negative":
        return str(theme.get("delta_negative", DEFAULT_THEME["delta_negative"]))
    return str(theme.get("delta_flat", DEFAULT_THEME["delta_flat"]))


def _apply_wow_delta_callout(fig: go.Figure, spec: ChartSpec, theme: ThemeConfig) -> None:
    wow_text = str(spec.get("wow_delta_text", "")).strip()
    if not wow_text:
        return
    margin = fig.layout.margin.to_plotly_json() if fig.layout.margin is not None else {}
    margin["t"] = max(int(margin.get("t", 82)), 98)
    fig.update_layout(margin=margin)
    fig.add_annotation(
        x=1.0,
        y=1.11,
        xref="paper",
        yref="paper",
        xanchor="right",
        yanchor="top",
        text=wow_text,
        showarrow=False,
        font={"size": 22, "color": _wow_delta_color(theme, str(spec.get("wow_delta_class", "flat")))},
        align="right",
    )


def build_figure_from_spec(
    df: pd.DataFrame,
    spec: ChartSpec,
    theme: ThemeConfig | None = None,
) -> go.Figure:
    chart_theme = theme or DEFAULT_THEME
    chart_type = spec.get("chart_type", "line")
    title = spec.get("title", "Chart")

    if chart_type == "cover":
        heading = spec.get("heading", "Client Weekly Scorecard")
        subheading = spec.get("subheading", "")
        summary_lines = [str(line).strip() for line in spec.get("summary_lines", []) if str(line).strip()]
        detail_block = "<br><br>" + "<br>".join(summary_lines) if summary_lines else ""
        return _text_figure(
            title=title,
            body=f"<b>{heading}</b><br><br>{subheading}{detail_block}",
            theme=chart_theme,
            y=0.9,
            font_size=22,
        )

    if chart_type == "periodic_summary":
        body = _build_periodic_summary_body(df)
        return _text_figure(title=title, body=body, theme=chart_theme, y=0.96, font_size=15)

    if chart_type == "closing":
        return _text_figure(title="", body="<b>Agency</b>", theme=chart_theme, y=0.5, font_size=54)

    if chart_type == "kpi_number":
        body = _build_kpi_number_body(df, spec)
        return _text_figure(title=title, body=body, theme=chart_theme, y=0.96, font_size=15)

    if chart_type == "text":
        text_mode = spec.get("text_mode")
        if text_mode == "region_mover":
            body = _build_region_mover_text(df)
        elif text_mode == "tier_wow":
            body = _build_tier_wow_text(df)
        else:
            body = spec.get("text", "No additional narrative available.")
        return _text_figure(title=title, body=body, theme=chart_theme)

    if chart_type == "table":
        table_mode = spec.get("table_mode")
        if table_mode == "distribution_summary":
            table_df = _distribution_summary_table(df)
        elif table_mode == "core_range_context":
            table_df = _core_range_context_table(df)
        else:
            table_df = df.copy()
        return _table_figure(table_df, title=title, theme=chart_theme)

    if chart_type == "core_range_grid":
        return _build_core_range_grid_figure(df, title=title, theme=chart_theme)

    if chart_type in {"kpi", "kpi_delta"}:
        metric_name = spec.get("metric")
        metric_df = df[df["metric"] == metric_name]
        tick_format = spec.get("tick_format", ".1%")
        aggregation = spec.get("aggregation", "mean")
        if metric_df.empty:
            return _text_figure(title=title, body="No data for selected filters.", theme=chart_theme)

        if chart_type == "kpi_delta":
            latest_period, prev_period = _latest_previous_periods(metric_df["period"])
            if latest_period is None:
                return _text_figure(title=title, body="No data for selected filters.", theme=chart_theme)
            latest_rows = metric_df[metric_df["period"] == latest_period]
            current_value = float(latest_rows["value"].sum() if aggregation == "sum" else latest_rows["value"].mean())
            delta_value: float | None = None
            if prev_period:
                prev_rows = metric_df[metric_df["period"] == prev_period]
                if not prev_rows.empty:
                    prev_value = float(prev_rows["value"].sum() if aggregation == "sum" else prev_rows["value"].mean())
                    delta_value = current_value - prev_value
            return build_kpi_indicator_chart(
                current_value,
                title=title,
                theme=chart_theme,
                tick_format=tick_format,
                delta=delta_value,
            )

        value = float(metric_df["value"].sum() if aggregation == "sum" else metric_df["value"].mean())
        return build_kpi_indicator_chart(value, title=title, theme=chart_theme, tick_format=tick_format)

    chart_df = _aggregate_for_chart(df, spec)
    if chart_df.empty:
        return _text_figure(title=title, body=f"No data for {title}", theme=chart_theme)

    x_col = spec.get("x_col", "period")
    series_col = spec.get("series_col", "product")
    resolved_series_col = series_col if isinstance(series_col, str) and series_col in chart_df.columns else None
    tick_format = spec.get("tick_format")
    text_col = spec.get("text_col")
    if chart_type == "bar":
        raw_y_axis_range = spec.get("y_axis_range")
        y_axis_range: tuple[float, float] | None = None
        if isinstance(raw_y_axis_range, (list, tuple)) and len(raw_y_axis_range) == 2:
            y_axis_range = (float(raw_y_axis_range[0]), float(raw_y_axis_range[1]))
        return build_grouped_bar_chart(
            chart_df,
            title=title,
            x_col=x_col if x_col in chart_df.columns else "fascia",
            y_col="value",
            series_col=resolved_series_col,
            text_col=text_col if isinstance(text_col, str) else None,
            tick_format=tick_format,
            theme=chart_theme,
            y_axis_title=spec.get("y_axis_title"),
            y_axis_range=y_axis_range,
            abbreviate_x_labels=bool(spec.get("abbreviate_x_labels", True)),
            x_tick_angle=(
                int(spec["x_tick_angle"])
                if spec.get("x_tick_angle") is not None
                else None
            ),
        )

    raw_y_axis_range = spec.get("y_axis_range")
    y_axis_range = None
    if isinstance(raw_y_axis_range, (list, tuple)) and len(raw_y_axis_range) == 2:
        y_axis_range = (float(raw_y_axis_range[0]), float(raw_y_axis_range[1]))
    fig = build_trend_line_chart(
        chart_df,
        title=title,
        x_col=x_col if x_col in chart_df.columns else "period",
        y_col="value",
        series_col=resolved_series_col,
        tick_format=tick_format,
        theme=chart_theme,
        label_strategy=str(spec.get("label_strategy", "none")),
        x_axis_title=spec.get("x_axis_title"),
        y_axis_range=y_axis_range,
        show_y_axis=bool(spec.get("show_y_axis", True)),
    )
    _apply_wow_delta_callout(fig, spec, chart_theme)
    return fig
