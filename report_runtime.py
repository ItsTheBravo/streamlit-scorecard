from __future__ import annotations

from dataclasses import asdict, is_dataclass
import hashlib
import json
from pathlib import Path
from typing import Any, Mapping

import pandas as pd

ROOT = Path(__file__).resolve().parent


def canonical_options(value: Any) -> dict[str, Any]:
    if is_dataclass(value) and not isinstance(value, type):
        values = asdict(value)
    elif isinstance(value, Mapping):
        values = dict(value)
    else:
        raise TypeError("Report options must be a dataclass instance or mapping.")
    return {
        key: sorted(item) if isinstance(item, (tuple, list, set)) and all(isinstance(entry, str) for entry in item)
        else item
        for key, item in values.items()
    }


def file_version(paths: list[Path]) -> str:
    digest = hashlib.sha256()
    for path in sorted(paths):
        digest.update(str(path).encode("utf-8"))
        digest.update(path.read_bytes())
    return digest.hexdigest()


def rendering_version() -> str:
    paths = [
        ROOT / name for name in (
            "chart_builder.py", "layout_engine.py", "export_pdf.py", "export_pptx.py",
            "export_shared_styles.py", "core_range_spec.py", "deck_contracts.py",
            "report_profiles.py", "report_runtime.py", "w37_rendering.py",
        )
    ]
    paths.extend(ROOT.glob("scorecard_*.py"))
    paths.append(ROOT / "reference_data" / "w37_chart_geometry.json")
    paths.append(ROOT / "files" / "vendor" / "chart.umd.min.js")
    asset_folder = ROOT / "files" / "scorecard_w37"
    if asset_folder.exists():
        paths.extend(path for path in asset_folder.rglob("*") if path.is_file())
    cover_folder = ROOT / "files" / "agency_slide_templates"
    if cover_folder.exists():
        paths.extend(path for path in cover_folder.iterdir() if path.is_file())
    font_folder = ROOT / "files" / "fonts"
    if font_folder.exists():
        paths.extend(path for path in font_folder.iterdir() if path.is_file())
    return file_version(paths)


def report_context_key(
    *, config: Any, filters: Any, profile_id: str, version: str, frame: pd.DataFrame
) -> str:
    digest = hashlib.sha256(pd.util.hash_pandas_object(frame, index=True).values.tobytes())
    digest.update(json.dumps({
        "config": canonical_options(config), "filters": canonical_options(filters),
        "profile": profile_id, "rendering_version": version,
        "columns": list(frame.columns), "attributes": frame.attrs,
    }, sort_keys=True, default=str).encode("utf-8"))
    return digest.hexdigest()


def source_issues(sources: Mapping[str, str]) -> list[str]:
    issues = [
        f"{name}: {description}" for name, description in sources.items()
        if any(marker in name.lower() for marker in ("error", "warning", "unsupported", "unavailable"))
    ]
    diagnostics = json.loads(sources.get("Data Diagnostics", "[]"))
    if not isinstance(diagnostics, list):
        raise ValueError("Data Diagnostics must contain a JSON list.")
    for record in diagnostics:
        if not isinstance(record, dict) or not all(isinstance(record.get(key), str) for key in ("code", "status", "metric", "message")):
            raise ValueError("A data diagnostic is missing its code, status, metric or message.")
        if record["status"] not in ("ok", "info", "verified"):
            issues.append(f"{record['metric']}: {record['message']} [{record['code']}]")
    return sorted(set(issues))


def implementation_key() -> str:
    return file_version(list(ROOT.glob("*.py")))


LOADED_IMPLEMENTATION_KEY = implementation_key()


def require_current_implementation() -> None:
    if implementation_key() != LOADED_IMPLEMENTATION_KEY:
        raise RuntimeError(
            f"Source files changed after this app process loaded. Restart Streamlit from {ROOT} "
            "before querying or exporting; mixed old/new modules are not a valid report."
        )
