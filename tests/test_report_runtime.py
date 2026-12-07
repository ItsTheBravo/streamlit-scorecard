from __future__ import annotations

from dataclasses import dataclass

import pandas as pd
import pytest

from report_runtime import report_context_key, source_issues


@dataclass(frozen=True)
class Options:
    week: tuple[str, ...] = ("W37 2026", "W36 2026")


def _key(**overrides) -> str:
    args = {
        "config": {"dataset": "model-a"}, "filters": Options(),
        "profile_id": "impulse-w37", "version": "source-and-assets-v1",
        "frame": pd.DataFrame({"metric": ["Coverage %"], "value": [.975]}),
    }
    args.update(overrides)
    return report_context_key(**args)


def test_equivalent_multiselect_order_has_same_key() -> None:
    assert _key() == _key(filters=Options(("W36 2026", "W37 2026")))


@pytest.mark.parametrize("override", [
    {"config": {"dataset": "model-b"}}, {"profile_id": "impulse-w36"},
    {"version": "source-and-assets-v2"}, {"filters": Options(("W35 2026",))},
    {"frame": pd.DataFrame({"metric": ["Coverage %"], "value": [.980]})},
])
def test_every_material_context_change_invalidates_exports(override) -> None:
    assert _key() != _key(**override)


def test_source_failures_remain_distinguishable_from_empty_data() -> None:
    result = source_issues({"Activations error": "Cannot find table fact_Activations", "Coverage %": "coverage model"})
    assert result == ["Activations error: Cannot find table fact_Activations"]


def test_structured_unverified_and_error_diagnostics_gate_exports() -> None:
    import json
    records = [
        {"code": "scope-unknown", "status": "unverified", "metric": "Space", "message": "Scope needs approval"},
        {"code": "schema-error", "status": "error", "metric": "Activations", "message": "Table unavailable"},
    ]
    assert len(source_issues({"Data Diagnostics": json.dumps(records), "Data Status": "error"})) == 2
    with pytest.raises(ValueError, match="diagnostic"):
        source_issues({"Data Diagnostics": '[{"status":"error"}]'})


def test_mixed_loaded_and_on_disk_code_cannot_export(monkeypatch) -> None:
    import report_runtime
    monkeypatch.setattr(report_runtime, "implementation_key", lambda: "different-code-version")
    with pytest.raises(RuntimeError, match="Restart Streamlit"):
        report_runtime.require_current_implementation()
