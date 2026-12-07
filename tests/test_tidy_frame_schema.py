from __future__ import annotations

import sys
import warnings
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from data_layer import TIDY_ROW_COLUMNS, _concat_tidy_frames


def test_concat_tidy_frames_preserves_schema_without_future_warning() -> None:
    left = pd.DataFrame(
        [
            {
                "metric": "Cases Transferred",
                "value": 10,
                "supplier": "SUPPLIER A",
                "tier": pd.NA,
            }
        ]
    )
    right = pd.DataFrame(
        [
            {
                "metric": "Cases Transferred",
                "value": 20,
                "supplier": pd.NA,
                "tier": "2026",
            }
        ]
    )

    with warnings.catch_warnings():
        warnings.simplefilter("error", FutureWarning)
        result = _concat_tidy_frames([left, right])

    assert len(result.index) == 2
    assert set(TIDY_ROW_COLUMNS).issubset(result.columns)
    assert result.loc[0, "supplier"] == "SUPPLIER A"
    assert result.loc[1, "tier"] == "2026"


def test_concat_preserves_all_missing_optional_measure_columns() -> None:
    frame = pd.DataFrame([{"metric": "Activations Count", "value": 5, "target_value": float("nan")}])
    other = pd.DataFrame([{"metric": "Share of Shelf %", "value": 0.2, "numerator": float("nan")}])
    with warnings.catch_warnings():
        warnings.simplefilter("error", FutureWarning)
        result = _concat_tidy_frames([frame, other])
    assert result["target_value"].isna().all()
    assert result["numerator"].isna().all()
