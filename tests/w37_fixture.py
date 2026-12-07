from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

from core_range_spec import infer_product_from_sku
from scorecard_time import parse_label

REFERENCE_PATH = Path(__file__).resolve().parents[1] / "reference_data" / "impulse_w37.json"


def reference_frame() -> pd.DataFrame:
    reference = json.loads(REFERENCE_PATH.read_text(encoding="utf-8"))
    rows = []

    def add(metric, group, week, value, **extra):
        parsed = parse_label(week)
        rows.append({
            "metric": metric, "chart_group": group, "period": week,
            "period_label": f"P{min(13, (parsed.number - 1) // 4 + 1)} {parsed.year}",
            "value": value, "product": None, "sku": None, "tier": None, "region": None,
            "fascia": "Convenience", "source": "reviewed-W37-PDF-fixture", "wow_delta": None, **extra,
        })

    for metric, values in reference["summary"].items():
        add(metric, "summary", "W37 2026", values["current"])
        add(metric, "summary", "W36 2026", values["previous"])
    for page, series in reference["series"].items():
        for chart in series:
            for week, value in zip(chart["weeks"], chart["values"]):
                if page == "4":
                    add("Distribution %", "distribution_tier_trend", week, value, tier=chart["title"][:6])
                elif page == "21":
                    add("Share of Shelf %", "summary", week, value)
                else:
                    add("Distribution %", "distribution_sku", week, value,
                        product=infer_product_from_sku(chart["title"]), sku=chart["title"])
    for category in reference["categories"]:
        for field, week in (("current", "W37 2026"), ("previous", "W36 2026")):
            add("Distribution %", "distribution_brand", week, category[field], product=category["category"])
    for region in reference["regions"]:
        for metric, group, field, delta in (
            ("Share of Shelf %", "share_region_snapshot", "share", "share_delta"),
            ("Distribution Tier 1 %", "distribution_region_snapshot", "tier", "tier_delta"),
        ):
            add(metric, group, "W37 2026", region[field], region=region["region"], wow_delta=region[delta])
            add(metric, group, "W36 2026", region[field] - region[delta], region=region["region"])
    for name, value in (
        ("Slim 109", 375), ("Max 450", 93), ("Max 900", 85), ("Max 700", 77),
        ("Smart 450", 32), ("New Easy Reach Express 3.0", 30), ("Max 1000", 19), ("Easy Reach", 17),
        ("AHT BANNERQ (AFT)", 14), ("Smart 900", 14), ("AHTS", 7), ("AC Slim", 4),
        ("AHT 75L", 2), ("OPXL (AFT)", 2), ("AHT 20 CN", 1), ("AHT Counter Top", 1),
    ):
        add("Secondary Coolers", "secondary_coolers_type", "W37 2026", value, tier=name)
    for name, count, target in (("Bollard Cover", 85, 176), ("LAMA", 72, 217), ("FSDU", 73, 175)):
        add("Activations Count", "activations_type", "W37 2026", count, tier=name, target_value=target)
    frame = pd.DataFrame(rows)
    frame.attrs["report_anchor"] = reference["anchor"]
    frame.attrs["channel_key"] = "convenience"
    frame.attrs["reference_fixture"] = reference["source_sha256"]
    return frame
