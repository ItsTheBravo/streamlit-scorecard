"""Every model id the app's sidebar offers by default comes from data_layer, so scripts/check_datasets.py checks exactly
the models the app reads. Seven ids were hard-coded twice (data_layer and the sidebar) until 29 Oct 2026; the
activations id went stale in exactly that way (see test_activations_dataset_id.py)."""
from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import data_layer as d

ROOT = Path(__file__).resolve().parents[1]
GUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"


def sidebar_defaults() -> list[tuple[str, str]]:
    source = (ROOT / "streamlit_app.py").read_text(encoding="utf-8")
    return re.findall(r'os\.getenv\("PBI_(\w+)_DATASET_ID", ([^)]+)\)', source)


def test_every_sidebar_model_default_comes_from_data_layer():
    found = sidebar_defaults()
    assert len(found) >= 8
    for name, default in found:
        assert default == f"_data_layer.DEFAULT_{name}_DATASET_ID", (name, default)
        assert re.fullmatch(GUID, getattr(d, f"DEFAULT_{name}_DATASET_ID")), name
        assert not re.search(GUID, default), name


def test_the_dataset_check_covers_every_model_the_sidebar_reads():
    check = (ROOT / "scripts" / "check_datasets.py").read_text(encoding="utf-8")
    checked = set(re.findall(r'"(DEFAULT_\w+_DATASET_ID)":', check))
    assert {f"DEFAULT_{name}_DATASET_ID" for name, _ in sidebar_defaults()} <= checked
