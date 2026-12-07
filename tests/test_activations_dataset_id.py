"""The activations dataset id (Client ROI Activations PFS). On 20 Oct 2026 the legacy activations model moved to a new id
and its old id (b18de319-...) was republished as a Field System model with another schema, so every activation query
failed and Activations dropped out of the deck without an error. The id lives in one place, data_layer."""
from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import data_layer as d

ROOT = Path(__file__).resolve().parents[1]
PFS_ACTIVATIONS = "00000000-0000-0000-0000-000000000000"
REPUBLISHED = "00000000-0000-0000-0000-000000000000"   # now "Client ROI Activations" on Field System (d_SMs, f_Targets)


def test_default_activations_dataset_is_the_legacy_pfs_model():
    assert d.DEFAULT_ACTIVATIONS_DATASET_ID == PFS_ACTIVATIONS
    assert d.PowerBIConfig(workspace_id="w", core_dataset_id="c").activations_dataset_id == PFS_ACTIVATIONS


def test_the_live_app_takes_the_activations_default_from_data_layer():
    source = (ROOT / "streamlit_app.py").read_text(encoding="utf-8")
    assert 'os.getenv("PBI_ACTIVATIONS_DATASET_ID", _data_layer.DEFAULT_ACTIVATIONS_DATASET_ID)' in source
    assert REPUBLISHED not in source


def test_env_example_matches_the_default():
    lines = (ROOT / ".env.example").read_text(encoding="utf-8").splitlines()
    values = [line.split("=", 1)[1].strip() for line in lines if line.startswith("PBI_ACTIVATIONS_DATASET_ID=")]
    assert values == [d.DEFAULT_ACTIVATIONS_DATASET_ID]


def test_activation_queries_use_the_legacy_schema():
    # The queries need the legacy model's names; the republished model has 'Activation_Code', d_SMs and no Rep_Key.
    source = (ROOT / "data_layer.py").read_text(encoding="utf-8")
    assert "'d_Features'[Activation Code]" in d.ACTIVATION_FEATURES_QUERY
    for needed in ("'f_Activations'[Activation Code]", "'f_Activations'[Rep_Key]", '"d_Reps", "Team"'):
        assert needed in source, needed
    assert re.search(r"DEFAULT_ACTIVATIONS_DATASET_ID = \"" + PFS_ACTIVATIONS + "\"", source)
