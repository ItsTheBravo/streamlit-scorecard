from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pandas as pd
from jinja2 import Template

from core_range_spec import TIER_1_ORDERED_SKUS, TIER_2_ORDERED_SKUS, TIER_3_ORDERED_SKUS
from scorecard_content import MetricSnapshot, metric_snapshot, same_store_note
from scorecard_time import parse_label

CATEGORY_ORDER = ("BrandX", "Energy", "Brandb", "Sport", "Zero", "BRANDD")
REGION_ORDER = ("West", "South", "Midlands", "Dublin")
STORE_TIER_MIX_METRIC = "Store Tier Mix %"
ACTIVATION_PHOTO_SLOTS = 8
ACTIVATION_PHOTO_COLUMNS = 4


# The share of stores per cooler size is the W37 reference mix; a live mix from the cooler-size audit replaces it
# whenever the frame carries "Store Tier Mix %" rows (see store_tiers.py).
CORE_GROUPS = (
    {
        "size": "8ft", "count": 14, "columns": 7, "share": "13%", "target": "95%", "tier": "Tier 1",
        "eligibility": "ALL stores", "skus": TIER_1_ORDERED_SKUS,
    },
    {
        "size": "12ft", "count": 11, "columns": 6, "share": "56%", "target": "75%", "tier": "Tier 2",
        "eligibility": "stores with 12ft or above", "skus": TIER_2_ORDERED_SKUS,
    },
    {
        "size": "16ft+", "count": 6, "columns": 3, "share": "30%", "target": "75%", "tier": "Tier 3",
        "eligibility": "stores with 16ft or above", "skus": TIER_3_ORDERED_SKUS,
    },
)


def display_value(value: float | None, *, percent: bool = False) -> str:
    return "n/a" if value is None or pd.isna(value) else format(value, ".1%" if percent else ",.0f")


COVERAGE_SUPPORT_REQUIRED = ("Coverage Stores Visited", "Coverage Total Stores", "Coverage Visits")


def coverage_support_lines(supports: dict[str, float | None]) -> list[str]:
    """Coverage card counts; "completed / scheduled Visits" once the scheduled-call count exists (new source)."""
    visits = display_value(supports.get("Coverage Visits"))
    scheduled = supports.get("Coverage Scheduled Visits")
    return [
        f"{display_value(supports.get('Coverage Stores Visited'))} / "
        f"{display_value(supports.get('Coverage Total Stores'))} Stores",
        f"{visits} / {display_value(scheduled)} Visits" if scheduled is not None and not pd.isna(scheduled)
        else f"{visits} Visits",
    ]


def delta_fields(value: float | None, *, percent: bool = True) -> dict[str, Any]:
    if value is None or pd.isna(value):
        return {"delta": None, "delta_text": "\u25ac n/a", "delta_class": "delta-flat"}
    # Direction follows the displayed figure, so a move that rounds to 0.0 never shows as a fall or rise.
    shown = round(value * 100, 1) if percent else round(value)
    direction = "positive" if shown > 0 else "negative" if shown < 0 else "flat"
    symbol = {"positive": "\u25b2", "negative": "\u25bc", "flat": "\u25ac"}[direction]
    number = f"{shown + 0.0:+.1f}%" if percent else f"{shown + 0:+,.0f}"
    return {"delta": value, "delta_text": f"{symbol} {number}", "delta_class": f"delta-{direction}"}


def _region_snapshot(frame: pd.DataFrame, *, metric: str, group: str) -> MetricSnapshot:
    snapshot = metric_snapshot(frame, metric=metric, chart_group=group)
    if snapshot.current is not None and snapshot.previous is None and "wow_delta" in frame:
        current_rows = frame.loc[
            (frame["metric"] == metric) & (frame["chart_group"] == group)
            & (frame["period"] == snapshot.current_label)
        ]
        deltas = pd.to_numeric(current_rows["wow_delta"], errors="coerce").dropna()
        if len(deltas) == 1:
            return MetricSnapshot(
                snapshot.current, snapshot.current - float(deltas.iloc[0]),
                snapshot.current_label, snapshot.previous_label,
            )
    return snapshot


def comparison_rows(frame: pd.DataFrame) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for category in CATEGORY_ORDER:
        scoped = frame.loc[frame["product"] == category]
        value = metric_snapshot(scoped, metric="Distribution %", chart_group="distribution_brand")
        rows.append({
            "category": category, "current": display_value(value.current, percent=True),
            "previous": display_value(value.previous, percent=True), **delta_fields(value.delta),
        })
    return rows


def prepare_eposfeed(frame: pd.DataFrame, *, anchor: str) -> tuple[pd.DataFrame, dict[str, Any]]:
    wanted = parse_label(anchor)
    current = frame.loc[frame["metric"] == "Eposfeed Qty Current"].dropna(subset=["value"])
    current = current.loc[current["period"].map(lambda label: parse_label(label).number <= wanted.number)]
    if current.empty:
        return frame.iloc[:0], {"title": "YTD TOTAL", "value": "n/a", "header": "Eposfeed data unavailable"}
    cutoff = max(parse_label(label).number for label in current["period"])
    scoped = frame.loc[frame["period"].map(lambda label: parse_label(label).number <= cutoff)].copy()
    scoped["period"] = scoped["period"].map(lambda label: f"W{parse_label(label).number} {wanted.year}")
    totals = scoped.groupby("metric")["value"].sum(min_count=1)
    current_total = totals.get("Eposfeed Qty Current")
    prior_total = totals.get("Eposfeed Qty Prior")
    current_total = None if current_total is None or pd.isna(current_total) else float(current_total)
    prior_total = None if prior_total is None or pd.isna(prior_total) else float(prior_total)
    difference = current_total - prior_total if current_total is not None and prior_total is not None else None
    relative = difference / prior_total if difference is not None and prior_total else None
    movement = delta_fields(difference, percent=False)
    header = movement["delta_text"] + " YoY"
    if relative is not None:
        header += f" ({relative:+.2%})"
    return scoped, {
        "title": f"YTD TOTAL (W01\u2013W{cutoff:02d})", "value": display_value(current_total),
        "header": header, "delta_class": movement["delta_class"],
        "cutoff_week": cutoff, "current_total": current_total, "prior_total": prior_total,
        "series_names": {"Eposfeed Qty Current": str(wanted.year), "Eposfeed Qty Prior": str(wanted.year - 1)},
    }


def special_payload(
    frame: pd.DataFrame, spec: dict[str, Any], *, embed: Callable[[str, int], str | None]
) -> dict[str, Any] | None:
    mode = spec.get("render_mode")
    if mode not in {"region_map", "comparison_table", "core_range_guide", "activation_story"}:
        return None
    from scorecard_assets import artwork_path, resolve_packshot_path

    issues: list[str] = []
    missing_packshots: list[str] = []

    def image(path: Path | None, label: str, *, resolution: int = 420) -> str | None:
        uri = embed(str(path), resolution) if path is not None else None
        if not uri:
            issues.append(f"Missing image: {label}")
        return uri

    payload: dict[str, Any] = {
        "content_kind": mode, "chart_type": spec["chart_type"], "is_table": mode == "comparison_table",
        "is_sku_card": False, "issues": issues, "missing_packshots": missing_packshots,
    }
    if mode == "region_map":
        regions: list[dict[str, Any]] = []
        for name in REGION_ORDER:
            rows = frame.loc[frame["region"].astype("string").str.upper() == name.upper()]
            share = _region_snapshot(rows, metric="Share of Shelf %", group="share_region_snapshot")
            tier = _region_snapshot(rows, metric="Distribution Tier 1 %", group="distribution_region_snapshot")
            regions.append({
                "name": name, "share": display_value(share.current, percent=True),
                "tier": display_value(tier.current, percent=True),
                "share_movement": delta_fields(share.delta), "tier_movement": delta_fields(tier.delta),
            })
            if share.current is None:
                issues.append(f"{name}: regional facings Share unavailable; availability is not a substitute.")
            if tier.current is None:
                issues.append(f"{name}: Tier 1 result unavailable.")
        movers = [region for region in regions if region["tier_movement"]["delta"] is not None]
        mover = max(movers, key=lambda region: abs(region["tier_movement"]["delta"])) if movers else None
        payload.update(
            regions=regions, map_uri=image(artwork_path("region_map"), "Ireland region map", resolution=900),
            mover=(
                f"Biggest mover this week: {mover['name']} Distribution "
                f"{mover['tier_movement']['delta_text']} vs last week" if mover else "Biggest mover unavailable"
            ),
            mover_class=mover["tier_movement"]["delta_class"] if mover else "delta-flat",
        )
    elif mode == "comparison_table":
        rows = comparison_rows(frame)
        increasing = [row for row in rows if row["delta"] is not None and row["delta"] > 0]
        decreasing = [row for row in rows if row["delta"] is not None and row["delta"] < 0]
        payload.update(
            rows=rows, anchor=spec["as_of_label"].split(" ")[0],
            previous=metric_snapshot(frame, metric="Distribution %").previous_label,
            winner=max(increasing, key=lambda row: row["delta"]) if increasing else None,
            loser=min(decreasing, key=lambda row: row["delta"]) if decreasing else None,
            note=same_store_note(frame, chart_group="distribution_brand", key="product", order=CATEGORY_ORDER),
        )
        issues.extend(f"{row['category']}: category result unavailable." for row in rows if row["current"] == "n/a")
    elif mode == "core_range_guide":
        mix_rows = frame.loc[frame["metric"] == STORE_TIER_MIX_METRIC] if "metric" in frame else frame.iloc[:0]
        live_share = {
            str(tier): float(value) for tier, value in zip(mix_rows.get("tier", ()), mix_rows.get("value", ()))
            if pd.notna(value)
        }
        groups: list[dict[str, Any]] = []
        for definition in CORE_GROUPS:
            items = []
            for sku in definition["skus"]:
                uri = image(resolve_packshot_path(sku), sku)
                if not uri:
                    missing_packshots.append(sku)
                items.append({"sku": sku, "image_uri": uri})
            share = live_share.get(definition["tier"])
            groups.append({**definition, "share": f"{share:.0%}" if share is not None else definition["share"],
                           "items": items})
        notes = mix_rows["mix_note"].dropna().astype(str) if "mix_note" in mix_rows else pd.Series(dtype=str)
        payload.update(
            groups=groups, reference_only=not live_share,
            mix_note=notes.iloc[0] if live_share and not notes.empty else "Reference range and store mix: W37 2026",
        )
    else:
        cards: list[dict[str, Any]] = []
        counts: list[float] = []
        targets: list[float] = []
        for label, terms in (("Bollard Cover", ("BOLLARD",)), ("LAMA", ("LAMA",)), ("FSDU", ("FSDU",))):
            rows = frame.loc[frame["tier"].astype("string").str.upper().str.contains("|".join(terms), na=False)]
            numbers = pd.to_numeric(rows["value"], errors="coerce").dropna()
            target_values = pd.to_numeric(rows.get("target_value", pd.Series(dtype=float)), errors="coerce").dropna()
            count = float(numbers.sum()) if not numbers.empty else None
            target = float(target_values.sum()) if not target_values.empty else None
            cards.append({
                "label": label, "count": display_value(count),
                "target": display_value(target), "rate": display_value(count / target if count is not None and target else None, percent=True),
            })
            if count is None or target is None:
                issues.append(f"BRAND_X {label}: activation count/target unavailable.")
            if count is not None:
                counts.append(count)
            if target is not None:
                targets.append(target)
        total = sum(counts) if len(counts) == 3 else None
        total_target = sum(targets) if len(targets) == 3 else None
        live_photos = _live_activation_photos(frame)
        windows = frame.get("window_label", pd.Series(dtype=str)).dropna().astype(str)
        window = windows.iloc[0] if not windows.empty else ""
        if live_photos:
            photos = [
                {"uri": image(Path(path), f"Installation photo {number}"), "banner": banner, "place": place}
                for number, (path, banner, place) in enumerate(live_photos, 1)
            ]
            note = (f"{window} \u00b7 " if window else "") + "Photos: latest installations"
        else:
            photos = [
                {"uri": image(artwork_path(f"activation_photo_{number}"), f"BrandX photo {number}"), "banner": "", "place": ""}
                for number in range(1, 9)
            ]
            note = (f"{window} \u00b7 " if window else "") + "Campaign photographs: W37 reference (no installation photos available)"
        photos = photos[:ACTIVATION_PHOTO_SLOTS]
        payload.update(
            cards=cards, total=display_value(total),
            total_rate=display_value(total / total_target if total is not None and total_target else None, percent=True),
            photos=photos, photo_note=note,
            # Newest photos run along the top row; alternate columns are stepped down in the page CSS.
            photo_columns=[photos[start::ACTIVATION_PHOTO_COLUMNS] for start in range(ACTIVATION_PHOTO_COLUMNS)],
        )
    return payload


def _live_activation_photos(frame: pd.DataFrame) -> list[tuple[str, str, str]]:
    """(path, banner, place) per installation photo; captions are blank when the labels don't line up."""
    if "photo_paths" not in frame:
        return []
    rows = frame.loc[frame["photo_paths"].notna()].head(1)
    if rows.empty:
        return []
    paths = str(rows["photo_paths"].iloc[0]).split("|")
    label_value = rows["photo_labels"].iloc[0] if "photo_labels" in rows else None
    labels = str(label_value).split("|") if label_value is not None and pd.notna(label_value) else []
    if len(labels) != len(paths):
        labels = [""] * len(paths)
    return [
        (path, *(label.split("\t", 1) + [""])[:2])
        for path, label in zip(paths, labels) if path
    ]


W37_MACROS = """
{% macro region_page(chart, theme) %}
<article class="w37-region-page">
  <div class="region-layout">
    {% if chart.map_uri %}<img class="region-map" src="{{ chart.map_uri }}" alt="Ireland regions: West, South, Midlands and Dublin" />{% endif %}
    {% for region in chart.regions %}
    <div class="region-card region-{{ region.name|lower }}" style="--region-color: {{ theme.region_colors[region.name] }}">
      <h3>{{ region.name }}</h3>
      <div class="region-measure"><span>SPACE</span> <strong>{{ region.share }}</strong></div>
      <div class="{{ region.share_movement.delta_class }}">{{ region.share_movement.delta_text }}</div>
      <div class="region-measure region-tier"><span>TIER 1</span> <strong>{{ region.tier }}</strong></div>
      <div class="{{ region.tier_movement.delta_class }}">{{ region.tier_movement.delta_text }}</div>
    </div>
    {% endfor %}
    <svg class="region-connectors" viewBox="0 0 1456 600" aria-hidden="true">
      <defs>{% for name in ("West", "South", "Midlands", "Dublin") %}
        <marker id="arrow-{{ name }}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
          <path d="M1 1 L9 5 L1 9" fill="none" stroke="{{ theme.region_colors[name] }}" stroke-width="1.5" />
        </marker>{% endfor %}</defs>
      <path d="M686 165 L363 130" stroke="{{ theme.region_colors.West }}" marker-end="url(#arrow-West)" />
      <path d="M730 455 L362 430" stroke="{{ theme.region_colors.South }}" marker-end="url(#arrow-South)" />
      <path d="M835 216 L1084 131" stroke="{{ theme.region_colors.Midlands }}" marker-end="url(#arrow-Midlands)" />
      <path d="M925 340 L1088 400" stroke="{{ theme.region_colors.Dublin }}" marker-end="url(#arrow-Dublin)" />
    </svg>
  </div>
  <div class="region-mover {{ chart.mover_class }}">{{ chart.mover }}</div>
</article>
{% endmacro %}
{% macro comparison_page(chart, theme) %}
<article class="w37-comparison">
  <table class="comparison-table" aria-label="Distribution Summary">
    <thead><tr><th>Category</th><th>{{ chart.anchor }}</th><th>Prev Wk ({{ chart.previous.split(" ")[0] if chart.previous else "n/a" }})</th><th>% Diff WoW</th></tr></thead>
    <tbody>{% for row in chart.rows %}<tr>
      <td>{{ row.category }}</td><td>{{ row.current }}</td><td>{{ row.previous }}</td>
      <td class="{{ row.delta_class }}" data-delta-unit="percentage-points">{{ row.delta_text.split(" ", 1)[1] }}</td>
    </tr>{% endfor %}</tbody>
  </table>
  {% if chart.note %}<div class="comparison-note">{{ chart.note }}</div>{% endif %}
  <div class="comparison-movers">
    {% if chart.loser %}<span class="delta-negative">&#9660; {{ chart.loser.category }} down {{ chart.loser.delta_text.split(" ", 1)[1] }} to {{ chart.loser.current }}</span>{% endif %}
    {% if chart.winner %}<span class="delta-positive">&#9650; {{ chart.winner.category }} up {{ chart.winner.delta_text.split(" ", 1)[1] }} to {{ chart.winner.current }}</span>{% endif %}
  </div>
</article>
{% endmacro %}
{% macro core_page(chart, theme) %}
<article class="w37-core-guide">
  <header><h2>ROI Core Range 2026</h2><span>SKU Order &ndash;<br>Left to Right</span></header>
  <div class="core-groups">
    {% for group in chart.groups %}<section class="core-group" style="--sku-columns: {{ group.columns }}">
      <h3>{{ "+" if loop.index > 1 else "" }}{{ group.count }} SKUs</h3>
      <div class="core-packshots">
        {% for item in group["items"] %}<div class="core-packshot">
          {% if item.image_uri %}<img src="{{ item.image_uri }}" alt="{{ item.sku }}" />
          {% else %}<span class="missing-asset">{{ item.sku }}: packshot missing</span>{% endif %}
        </div>{% endfor %}
      </div>
      <div class="core-size">{{ group.size|upper }}</div>
      <div class="core-target"><strong>Cooler Size {{ group.size }}<br>{{ group.share }} of Stores</strong>
        <p>Target {{ group.target }} Distribution of <strong>{{ group.eligibility }}</strong>.</p>
      </div>
    </section>{% endfor %}
  </div>
  <footer><span>{{ chart.mix_note or "Reference range and store mix: W37 2026" }} </span><strong>CLIENT</strong></footer>
</article>
{% endmacro %}
{% macro activation_page(chart, theme) %}
<article class="w37-activation">
  <div class="activation-photos">{% for column in chart.photo_columns %}
    <div class="photo-column">{% for photo in column %}
      <figure class="photo-tile">
        {% if photo.uri %}<img src="{{ photo.uri }}" alt="Installation photograph{% if photo.place %}: {{ photo.banner }} {{ photo.place }}{% endif %}" />
        {% else %}<div class="missing-asset">Campaign photograph unavailable</div>{% endif %}
        {% if photo.banner or photo.place %}<figcaption>
          {% if photo.banner %}<span class="photo-banner" style="color: {{ (theme.badge_colors or {}).get(photo.banner, theme.accent) }}">{{ photo.banner }}</span>{% endif %}
          {% if photo.place %}<strong class="photo-place">{{ photo.place }}</strong>{% endif %}
        </figcaption>{% endif %}
      </figure>{% endfor %}
    </div>{% endfor %}
  </div>
  <div class="activation-metrics">
    {% for card in chart.cards %}<div class="activation-card">
      <strong>{{ card.count }}</strong><span>{{ card.label }} {{ card.rate }}</span>
      <small>of {{ card.target }} target</small>
    </div>{% endfor %}
    <div class="activation-card activation-total"><strong>{{ chart.total }}</strong><span>Total Activations {{ chart.total_rate }}</span></div>
  </div>
  <div class="campaign-photo-note">{{ chart.photo_note or "Campaign photographs: W37 reference; counts follow the selected reporting context." }}</div>
</article>
{% endmacro %}
"""


def w37_css(theme: dict[str, Any]) -> str:
    return Template("""
    .summary-value-zone { display: contents; }
    .profile-w37.pdf-page {
      padding: 104px 64px 24px 72px; position: relative; background-color: {{ theme.background }};
      background-image: var(--w37-background); background-size: 100% 100%;
      font-family: {{ theme.font_family }};
    }
    .profile-w37.pdf-page.branded-page { padding: 0; background-image: none; }
    .profile-w37 .divider-card { width: 100%; height: 100%; }
    .profile-w37 .divider-title {
      position: absolute; z-index: 2; left: 0; right: 0; top: 46.7%; transform: translateY(-50%);
      text-align: center; color: #FFFFFF; font-family: "Calibri Light", Calibri, Arial, sans-serif;
      font-weight: 300; font-size: 67.5px; line-height: 1;
    }
    .profile-w37.page--summary, .profile-w37.page--secondary_coolers, .profile-w37.page--eposfeed { background-image: var(--w37-background-summary); }
    .profile-w37 .page-header {
      flex: 0 0 64px; position: relative; margin: 0 16px 16px 64px; padding: 0;
      border-bottom: 3px solid {{ theme.grid }}; align-items: flex-start;
    }
    .profile-w37 .page-title { font-size: 46.7px; letter-spacing: -1.8px; line-height: 1.12; padding-top: 6px; }
    .profile-w37 .page-title::before {
      content: ""; position: absolute; width: 56px; height: 56px; left: -34px; top: -12px;
      border-top: 12px solid {{ theme.agency_blue }}; border-left: 12px solid {{ theme.agency_blue }};
      border-top-left-radius: 14px;
    }
    .profile-w37 .page-subtitle { display: none; }
    .profile-w37 .header-callout { margin-left: auto; font-size: 30px; font-weight: 700; padding-top: 12px; white-space: nowrap; }
    .profile-w37 .chart-grid { gap: 28px; min-height: 0; }
    .profile-w37 .chart-card { border: 0; padding: 0; border-radius: 0; background: transparent; overflow: visible; }
    .profile-w37 .chart-grid.dense .chart-card { padding: 0; }
    .profile-w37 .chart-grid .sku-layout-card, .profile-w37 .chart-grid.dense .sku-layout-card { padding: 0 0 6px; }
    .profile-w37 .sku-layout { gap: 20px; margin-left: -44px; }
    .profile-w37 .sku-product-zone { min-width: 112px; width: 112px; max-width: 112px; overflow: visible; }
    .profile-w37 .sku-product-zone img { min-height: 0; max-height: 260px; max-width: 108px; }
    .profile-w37.is-dense .sku-product-zone img { max-height: 184px; }
    .profile-w37 .sku-chart-zone { border: 0; padding: 0; border-radius: 0; background: transparent; }
    .profile-w37 .sku-meta { height: 28px; min-height: 28px; flex: 0 0 28px; margin: 0 12px 2px; align-items: center; transform: translateY(-4px); }
    .profile-w37 .sku-name { color: {{ theme.accent }}; font-family: Calibri, Arial, sans-serif; font-size: 22px; max-width: calc(100% - 310px); }
    .profile-w37 .sku-wow { font-size: 30px; line-height: 1; }
    .profile-w37 .chart-plot-wrap {
      flex: 1; position: relative; height: 100%; border-radius: 18px; min-height: 0;
      background: {{ theme.panel_gradient }}; border: 1px solid {{ theme.accent }};
      box-shadow: 0 0 5px {{ theme.accent_subtle }}; overflow: hidden; box-sizing: border-box;
    }
    .profile-w37 .chartjs-energy-line { border: 0; border-radius: 0; background: transparent; }
    .profile-w37 .chart-card { min-height: 0; }
    .profile-w37.page--sku_trend .page-header, .profile-w37.page--tier_trend .page-header { margin-bottom: 0; border-bottom: 0; }
    .profile-w37 .panel-meta { display: flex; justify-content: space-between; flex: 0 0 32px; font-size: 22px; font-weight: bold; color: {{ theme.accent }}; padding: 0 16px 6px; }
    .profile-w37 .panel-meta .panel-delta { font-size: 26px; }
    .profile-w37.page--summary { font-family: {{ theme.summary_font_family }}; }
    .profile-w37.page--summary .page-header { margin-left: 52px; border: 0; margin-bottom: 0; padding-top: 5px; }
    .profile-w37.page--summary .page-title { font-size: 48px; font-weight: 800; letter-spacing: 0; }
    .profile-w37.page--summary .page-title::before { display: none; }
    .profile-w37.page--summary .periodic-summary-card { display: block; }
    .profile-w37 .periodic-summary-layout { display: block; margin: 0; }
    .profile-w37 .summary-metric-card { position: absolute; top: 232px; width: 350px; border: 0; border-radius: 0; background: transparent; padding: 0; min-height: 0; display: flex; flex-direction: column; justify-content: flex-start; align-items: center; gap: 0; }
    .profile-w37 .metric-coverage { left: 112px; }.profile-w37 .metric-space { left: 490px; }.profile-w37 .metric-distribution { left: 864px; }.profile-w37 .metric-cases { left: 1193px; }
    .profile-w37 .summary-icon { width: 156px; height: 156px; margin: 0 0 6px; display: flex; justify-content: center; align-items: flex-end; }
    .profile-w37 .summary-icon img { max-width: 100%; max-height: 100%; object-fit: contain; }
    .profile-w37 .metric-space .summary-icon img { width: 151px; height: 151px; }
    .profile-w37 .metric-distribution .summary-icon img { width: 142px; height: 142px; }
    .profile-w37 .metric-cases .summary-icon img { width: 124px; height: 124px; }
    .profile-w37 .summary-icon svg { width: 100%; height: 100%; }
    .profile-w37 .summary-value-zone { display: flex; flex-direction: column; justify-content: flex-start; align-items: center; height: 182px; flex-shrink: 0; width: 100%; }
    .profile-w37 .summary-value { font-size: 66px; line-height: 1.1; font-weight: 700; margin: 0; }
    .profile-w37 .metric-space .summary-value { padding-top: 6px; }
    .profile-w37 .metric-cases .summary-value { padding-top: 28px; }
    .profile-w37 .summary-distribution-values { gap: 0; padding: 0; margin-top: -22px; }
    .profile-w37 .summary-distribution-value-row { font-size: 46.7px; line-height: 1.2; font-weight: 700; white-space: nowrap; }
    .profile-w37 .summary-support-text { font-size: 23px; line-height: 1.4; min-height: 0; margin-top: 14px; font-weight: 700; color: {{ theme.summary_muted_text }}; }
    .profile-w37 .metric-coverage .summary-support-text { display: none; }
    .profile-w37 .coverage-counts { font-size: 24px; line-height: 1.7; text-align: center; font-weight: 700; color: {{ theme.summary_muted_text }}; margin-top: 10px; }
    .profile-w37 .summary-title { font-size: 40px; line-height: 1.25; margin: 0 0 12px; font-weight: 700; white-space: nowrap; }
    .profile-w37 .summary-delta { font-size: 23px; line-height: 1.3; font-weight: 700; }
    .profile-w37 .summary-distribution-deltas { gap: 0; margin: 0; }
    .profile-w37 .summary-distribution-deltas .summary-delta { font-size: 18px; line-height: 1.25; }
    .profile-w37 .metric-coverage .summary-title, .profile-w37 .metric-cases .summary-title { color: {{ theme.agency_blue }}; }
    .profile-w37 .metric-space .summary-title { color: {{ theme.agency_green }}; }
    .profile-w37 .metric-distribution .summary-title { color: {{ theme.agency_red }}; }
    /* The footnotes stack (a two-line note pushes the next one down instead of overlapping it). */
    .profile-w37 .summary-footnotes { position: absolute; left: 112px; right: 72px; bottom: 104px; display: flex; flex-direction: column; gap: 4px; }
    .profile-w37 .summary-footnote { font-size: 17px; line-height: 1.3; font-style: italic; font-weight: 700; }
    .profile-w37.page--region_summary .page-header { flex-basis: 88px; margin-bottom: 28px; }
    .w37-region-page { height: 100%; position: relative; }
    .region-layout { display: grid; grid-template-columns: 360px minmax(0, 1fr) 360px; grid-template-rows: 252px 252px; gap: 48px 32px; }
    .region-map { position: absolute; left: 470px; top: -15px; width: 600px; height: 608px; object-fit: contain; }
    .region-connectors { position: absolute; left: 0; top: 0; width: 100%; height: 600px; overflow: visible; pointer-events: none; }
    .region-connectors > path { fill: none; stroke-width: 3; }
    .region-card { border: 3px solid var(--region-color); border-radius: 22px; text-align: center; background: {{ theme.surface }}; font-size: 23px; padding: 20px 12px; }
    .region-card h3 { margin: 4px 0 12px; font-size: 30px; color: var(--region-color); }
    .region-measure { line-height: 1.1; }
    .region-measure span { color: {{ theme.muted_text }}; font-size: 20px; font-weight: bold; }
    .region-measure strong { font-size: 38px; color: {{ theme.text }}; }
    .region-tier { margin-top: 18px; }
    .region-west { grid-column: 1; grid-row: 1; }.region-south { grid-column: 1; grid-row: 2; }
    .region-midlands { grid-column: 3; grid-row: 1; }.region-dublin { grid-column: 3; grid-row: 2; }
    .region-mover { text-align: center; margin-top: 46px; font-size: 24px; font-weight: bold; }
    .profile-w37 .chart-grid.table-centered { display: block; }
    .w37-comparison { padding: 94px 34px 0; height: 100%; box-sizing: border-box; }
    .comparison-table { width: 100%; border-collapse: collapse; font-size: 27px; }
    .comparison-table th { background: {{ theme.surface_soft }}; color: {{ theme.accent }}; font-size: 23px; height: 60px; }
    .comparison-table td { height: 61px; text-align: center; padding: 0 12px; background: {{ theme.surface }}; }
    .comparison-table th, .comparison-table td { border: 1px solid {{ theme.background }}; }
    .comparison-table td:first-child { text-align: left; width: 28%; }
    .comparison-table td:last-child { font-weight: bold; }
    .comparison-movers { margin-top: 94px; display: flex; justify-content: center; gap: 48px; font-size: 30px; }
    .comparison-note { margin-top: 14px; font-size: 17px; line-height: 20px; font-style: italic; font-weight: 700; color: {{ theme.muted_text }}; }
    .comparison-note + .comparison-movers { margin-top: 60px; }
    .profile-w37.page--core_range { padding: 36px 64px; }
    .w37-core-guide { background: {{ theme.paper }}; color: {{ theme.agency_blue }}; height: 100%; display: flex; flex-direction: column; padding-top: 28px; box-sizing: border-box; }
    .w37-core-guide > header { flex: 0 0 100px; box-sizing: border-box; display: flex; justify-content: space-between; align-items: center; background: {{ theme.range_header }}; color: {{ theme.text }}; padding: 12px 28px; }
    .w37-core-guide h2 { margin: 0; font-size: 58px; }
    .w37-core-guide > header > span { font-size: 28px; padding: 8px 18px; border: 2px solid {{ theme.accent }}; border-radius: 14px; }
    .core-groups { flex: 1; display: grid; grid-template-columns: 2fr 1fr 1fr; padding: 18px 10px 0; margin-right: 146px; min-height: 0; box-sizing: border-box; }
    .core-group { display: flex; flex-direction: column; position: relative; min-width: 0; min-height: 0; }
    .core-group h3 { position: absolute; top: -22px; margin: 0; left: 50%; transform: translateX(-50%); padding: 4px 12px; font-size: 28px; white-space: nowrap; background: {{ theme.agency_blue }}; color: {{ theme.text }}; border: 2px solid {{ theme.accent }}; border-radius: 6px; z-index: 1; }
    .core-packshots { display: grid; grid-template-columns: repeat(var(--sku-columns), minmax(0, 1fr)); grid-template-rows: 1fr 1fr; gap: 12px 4px; height: 390px; flex: 0 0 390px; box-sizing: border-box; border: 4px solid {{ theme.agency_blue }}; border-right-width: 0; padding: 42px 16px 18px; }
    .core-group:last-child .core-packshots { border-right-width: 4px; }
    .core-packshot { min-width: 0; min-height: 0; display: flex; justify-content: center; align-items: flex-end; }
    .core-packshot img { max-width: 100%; max-height: 100%; object-fit: contain; }
    .core-size { color: {{ theme.accent }}; font-size: 27px; text-align: center; border-bottom: 2px solid {{ theme.accent }}; height: 30px; flex: 0 0 30px; box-sizing: border-box; }
    .core-target { flex: 1; min-height: 0; box-sizing: border-box; margin-top: 8px; border: 2px solid {{ theme.agency_blue }}; border-radius: 30px; font-size: 27px; line-height: 1.15; text-align: center; padding: 18px 12px 10px; }
    .core-target p { margin: 10px 0 0; }.core-target > strong { text-decoration: underline; }
    .w37-core-guide footer { display: flex; justify-content: space-between; align-items: end; color: {{ theme.text }}; background: {{ theme.range_header }}; padding: 8px 16px; height: 56px; flex: 0 0 56px; box-sizing: border-box; }
    .w37-core-guide footer > span { font-size: 13px; }.w37-core-guide footer > strong { font-size: 27px; line-height: .9; }.w37-core-guide footer small { font-size: 11px; }
    .profile-w37.page--activations { padding: 64px 32px 20px; background-image: none; }
    .profile-w37.page--activations .page-header { margin: 0 8px 14px; flex-basis: 60px; border-color: {{ theme.accent }}; }
    .profile-w37.page--activations .page-title { font-size: 38px; letter-spacing: 0; }
    .profile-w37.page--activations .page-title::before, .profile-w37.page--eposfeed .page-title::before, .profile-w37.page--secondary_coolers .page-title::before { display: none; }
    .w37-activation { display: grid; grid-template-columns: minmax(0, 1fr) 320px; grid-template-rows: minmax(0, 1fr) auto; gap: 8px 40px; height: 100%; position: relative; padding-bottom: 20px; box-sizing: border-box; }
    .activation-photos { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 10px; min-height: 0; }
    .photo-column { display: flex; flex-direction: column; gap: 10px; min-height: 0; box-sizing: border-box; }
    .photo-column:nth-child(odd) { padding-bottom: 48px; }
    .photo-column:nth-child(even) { padding-top: 48px; }
    .photo-tile { position: relative; flex: 0 0 calc(50% - 5px); margin: 0; min-height: 0; overflow: hidden; border-radius: 10px; background: {{ theme.surface }}; }
    .photo-tile img { display: block; width: 100%; height: 100%; object-fit: cover; }
    .photo-tile figcaption { position: absolute; left: 0; right: 0; bottom: 0; display: flex; flex-direction: column; gap: 2px; padding: 46px 12px 10px; background: linear-gradient(to top, {{ theme.photo_caption_fade }}, {{ theme.transparent }}); }
    .photo-banner { font-size: 12px; font-weight: 800; letter-spacing: 0.04em; text-transform: uppercase; }
    .photo-place { color: {{ theme.text }}; font-size: 19px; font-weight: 800; line-height: 1.1; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .activation-metrics { display: grid; grid-template-rows: repeat(4, 1fr); gap: 24px; border: 2px solid {{ theme.accent }}; border-radius: 14px; padding: 10px; min-height: 0; }
    .activation-card { display: flex; flex-direction: column; justify-content: center; align-items: center; gap: 8px; background: {{ theme.surface }}; border: 1px solid {{ theme.accent }}; border-radius: 12px; }
    .activation-card > strong { font-size: 56px; color: {{ theme.accent }}; }.activation-card > span { font-size: 17px; font-weight: bold; }.activation-card > small { color: {{ theme.muted_text }}; font-size: 14px; }
    .activation-total, .activation-total > strong, .activation-total > span { border-color: {{ theme.delta_positive }}; color: {{ theme.delta_positive }}; }
    .campaign-photo-note { grid-column: 1 / -1; color: {{ theme.muted_text }}; font-size: 12px; }
    .profile-w37.page--share .chart-grid { margin: 0 80px; }
    .profile-w37.page--eposfeed { padding-top: 80px; }
    .profile-w37.page--eposfeed .page-header { margin-left: 16px; border: 0; flex-basis: 88px; }
    .profile-w37.page--eposfeed .page-title { font-size: 40px; }
    .profile-w37.page--secondary_coolers { padding-top: 64px; }
    .profile-w37.page--secondary_coolers .page-header { margin-left: -24px; flex-basis: 64px; border: 0; }
    .profile-w37.page--secondary_coolers .page-title { font-size: 38px; letter-spacing: 0; }
    .profile-w37.page--secondary_coolers .chart-grid { margin: 0 34px 58px; }
    .chart-callout { position: absolute; z-index: 2; right: 80px; top: 4px; background: {{ theme.accent }}; color: {{ theme.paper_text }}; border-radius: 10px; min-width: 205px; text-align: center; padding: 8px 12px; }
    .chart-callout small { display: block; font-size: 16px; font-weight: bold; }.chart-callout strong { font-size: 42px; line-height: 1.1; }
    .cooler-total { position: absolute; top: 28px; right: 72px; z-index: 2; font-size: 26px; font-weight: bold; }
    .cooler-note { position: absolute; top: 66px; right: 72px; z-index: 2; max-width: 560px; text-align: right; font-size: 13px; color: {{ theme.muted_text }}; }
    .missing-asset { color: {{ theme.delta_negative }}; font-size: 13px; padding: 4px; text-align: center; }
    """).render(theme=theme)
