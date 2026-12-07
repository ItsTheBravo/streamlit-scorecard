from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import sql_source


def _captures(*rows: tuple[str, float, float]) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {"visit_id": visit, "store_id": f"store-{i}", "visit_date": date(2026, 10, 21),
             "client_facings": client, "total_facings": total}
            for i, (visit, client, total) in enumerate(rows)
        ]
    )


def test_listed_invalid_capture_is_left_out_of_space() -> None:
    # W43 2026: Bannerl Clonroche's 25,098 total facings must not reach the Space figure.
    listed = next(iter(sql_source.INVALID_SHARE_CAPTURES))
    frame = _captures(("ok-1", 60.0, 280.0), (listed, 71.0, 25098.0), ("ok-2", 70.0, 290.0))

    kept = sql_source.correct_share_captures(frame)
    snapshot = sql_source.share_snapshot(frame, date(2026, 10, 25))

    assert listed not in set(kept["visit_id"])
    assert snapshot.numerator == 130.0 and snapshot.denominator == 570.0
    assert snapshot.faulty_captures == 1


def test_no_general_upper_limit_on_total_facings() -> None:
    # Only listed captures are excluded: a large but unlisted total still counts (agreed 8 October 2026).
    frame = _captures(("big", 100.0, 3000.0), ("ok", 60.0, 280.0))

    snapshot = sql_source.share_snapshot(frame, date(2026, 10, 25))

    assert snapshot.denominator == 3280.0
    assert snapshot.faulty_captures == 0
