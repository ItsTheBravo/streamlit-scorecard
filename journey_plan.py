"""Fixed store universe from the journey plan (agreed 6 October 2026).

Every week of the Distribution figures is measured over the same stores: the channel team of the latest period's
journey plan ("Uniques" sheet), less the Bootcamp RBM. Each store takes its latest Field System audit as of the week
end, else its latest PFS audit; stores with neither are left out and counted. Drop each period's workbook into
``journey-plans/P<n> <yyyy>/`` (or point CLIENT_JOURNEY_PLAN at it); the newest period applies to every week shown.
"""
from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import pandas as pd

JOURNEY_PLAN_DIR = Path(__file__).resolve().parent / "journey-plans"
JOURNEY_PLAN_ENV = "CLIENT_JOURNEY_PLAN"
UNIVERSE_SHEET = "Uniques"
TEAM_BY_CHANNEL = {"Convenience": "IMPULSE", "Grocery": "GROCERY"}
# Agreed 8 October 2026 (the dashboard's channels): TDR-team stores are their own channel, never Impulse or Grocery.
TDR_TEAM = "TDR"
EXCLUDED_RBMS = ("BOOTCAMP",)
COLUMNS = {
    "PFS REF": "Pfs", "Code": "LR_Code", "Name": "Store", "Badge": "Badge", "SM": "SM", "RTM": "RTM", "RSM": "RSM",
    "RBM": "RBM", "Freq": "Frequency", "TEAM": "Team",
}
_PERIOD_DIR_RE = re.compile(r"^P(\d{1,2})\s+(\d{4})$", re.IGNORECASE)


class JourneyPlanError(RuntimeError):
    """The journey plan workbook is missing or not in the expected layout."""


@dataclass(frozen=True)
class StoreUniverse:
    channel: str
    label: str
    source: str
    stores: pd.DataFrame = field(repr=False)
    excluded: dict[str, int] = field(default_factory=dict)

    @property
    def pfs_refs(self) -> list[str]:
        return sorted(self.stores["Pfs"].tolist())

    @property
    def lr_codes(self) -> list[str]:
        """The stores' LR codes: the Client Availability model's store key (see ``store_code_pairs``)."""
        return sorted({code for _, code in store_code_pairs(self.stores)})

    @property
    def digest(self) -> str:
        return hashlib.sha256("|".join(self.pfs_refs).encode()).hexdigest()[:12]

    def summary(self) -> str:
        left_out = ", ".join(f"{count:,} {reason}" for reason, count in self.excluded.items() if count)
        return f"{self.label}: {len(self.stores):,} {self.channel} stores" + (f" ({left_out} left out)" if left_out else "")


@dataclass(frozen=True)
class TeamStores:
    """Every store a journey-plan team covers (any RBM), by LR code and PFS ref (upper-case)."""
    team: str
    label: str
    lr_codes: frozenset[str]
    pfs_refs: frozenset[str]
    stores: int = 0

    def summary(self) -> str:
        return f"{self.label}: {self.stores:,} {self.team}-team stores"


def normalize_pfs(value: object) -> str:
    text = "" if value is None or (isinstance(value, float) and pd.isna(value)) else str(value)
    return " ".join(text.upper().split())


def normalize_code(value: object) -> str:
    """Upper-case LR code; blanks (None, NaN, pd.NA and Field System's "NA") become ""."""
    if value is None or pd.isna(value):
        return ""
    text = " ".join(str(value).upper().split())
    return "" if text in ("NA", "NAN", "NONE", "<NA>") else text


def store_code_pairs(stores: pd.DataFrame | None) -> list[tuple[str, str]]:
    """(PFS ref, LR code) for every journey-plan store with both. On 9 October 2026 the Data Team rebuilt the Client
    Availability model's store list from Field System: its Store_ID became the Field System store number and the Pfs
    Ref column was dropped, so the model's rows are matched to the journey plan by LR code."""
    if stores is None or not {"Pfs", "LR_Code"} <= set(stores.columns):
        return []
    return [
        (pfs, code)
        for pfs, code in zip(stores["Pfs"].map(normalize_pfs), stores["LR_Code"].map(normalize_code))
        if pfs and code
    ]


def journey_plan_path(explicit: str | os.PathLike[str] | None = None) -> Path | None:
    """The configured workbook, else the newest workbook with a "Uniques" sheet in the latest period folder."""
    candidate = explicit or os.getenv(JOURNEY_PLAN_ENV)
    if candidate:
        path = Path(candidate)
        return path if path.is_file() else None
    if not JOURNEY_PLAN_DIR.is_dir():
        return None
    periods = sorted(
        ((int(match.group(2)), int(match.group(1)), folder) for folder in JOURNEY_PLAN_DIR.iterdir()
         if folder.is_dir() and (match := _PERIOD_DIR_RE.match(folder.name.strip()))),
        reverse=True,
    )
    for _, _, folder in periods:
        books = sorted(
            (book for book in folder.glob("*.xlsx") if "journey plan" in book.name.lower() and not book.name.startswith("~$")),
            key=lambda book: book.stat().st_mtime, reverse=True,
        )
        if books:
            return books[0]
    return None


def _period_label(path: Path) -> str:
    match = _PERIOD_DIR_RE.match(path.parent.name.strip())
    return f"P{int(match.group(1))} {match.group(2)} journey plan" if match else f"journey plan {path.stem}"


def universe_from_frame(frame: pd.DataFrame, *, channel: str, label: str, source: str) -> StoreUniverse:
    team = TEAM_BY_CHANNEL.get(channel)
    if team is None:
        raise JourneyPlanError(f"No journey plan team for channel {channel!r}.")
    missing = [column for column in ("PFS REF", "TEAM", "RBM") if column not in frame.columns]
    if missing:
        raise JourneyPlanError(f"Journey plan {source} lacks columns {missing}.")
    rows = frame.rename(columns=COLUMNS)[[name for name in COLUMNS.values() if name in frame.rename(columns=COLUMNS)]]
    rows = rows[rows["Team"].map(normalize_pfs) == team].copy()
    rows["Pfs"] = rows["Pfs"].map(normalize_pfs)
    blank = int((rows["Pfs"] == "").sum())
    rows = rows[rows["Pfs"] != ""]
    excluded_rbm = rows["RBM"].map(normalize_pfs).isin(EXCLUDED_RBMS)
    bootcamp = int(rows.loc[excluded_rbm, "Pfs"].nunique())
    rows = rows[~excluded_rbm]
    duplicates = int(rows["Pfs"].duplicated().sum())
    rows = rows.drop_duplicates("Pfs").reset_index(drop=True)
    for column in ("LR_Code", "Store", "Badge", "SM", "RTM", "RSM", "RBM", "Frequency"):
        if column in rows:
            rows[column] = rows[column].astype("string").str.strip()
    if rows.empty:
        raise JourneyPlanError(f"Journey plan {source} has no {team} stores.")
    return StoreUniverse(
        channel=channel, label=label, source=source, stores=rows,
        excluded={"Bootcamp RBM": bootcamp, "blank PFS ref": blank, "duplicate rows": duplicates},
    )


def team_stores_from_frame(frame: pd.DataFrame, *, team: str, label: str) -> TeamStores:
    if "TEAM" not in frame.columns or not {"Code", "PFS REF"} & set(frame.columns):
        raise JourneyPlanError(f"Journey plan {label} lacks the TEAM column or store codes.")
    rows = frame[frame["TEAM"].map(normalize_pfs) == team]
    codes = rows["Code"].map(normalize_pfs) if "Code" in rows else pd.Series("", index=rows.index)
    refs = rows["PFS REF"].map(normalize_pfs) if "PFS REF" in rows else pd.Series("", index=rows.index)
    keys = {(code, ref) for code, ref in zip(codes, refs) if code or ref}
    return TeamStores(
        team=team, label=label, lr_codes=frozenset(code for code in codes if code),
        pfs_refs=frozenset(ref for ref in refs if ref), stores=len(keys),
    )


@lru_cache(maxsize=4)
def _cached_sheet(path: str, modified: int, size: int) -> pd.DataFrame:
    # Reading the sheet takes ~8s (40-sheet workbook), so the parsed sheet is kept beside it until the file changes.
    sidecar = Path(path).parent / ".cache" / (hashlib.sha256(f"{path}|{modified}|{size}".encode()).hexdigest()[:20] + ".pkl")
    frame = None
    if sidecar.is_file():
        try:
            frame = pd.read_pickle(sidecar)
        except (OSError, ValueError, EOFError):
            frame = None
    if frame is None:
        try:
            frame = pd.read_excel(path, sheet_name=UNIVERSE_SHEET)
        except (OSError, ValueError) as error:
            raise JourneyPlanError(f"Cannot read the {UNIVERSE_SHEET!r} sheet of {path}: {error}") from error
        try:
            sidecar.parent.mkdir(exist_ok=True)
            frame.to_pickle(sidecar)
        except OSError:
            pass
    return frame


@lru_cache(maxsize=8)
def _cached_universe(path: str, channel: str, modified: int, size: int) -> StoreUniverse:
    return universe_from_frame(
        _cached_sheet(path, modified, size), channel=channel, label=_period_label(Path(path)), source=path,
    )


@lru_cache(maxsize=8)
def _cached_team_stores(path: str, team: str, modified: int, size: int) -> TeamStores:
    return team_stores_from_frame(_cached_sheet(path, modified, size), team=team, label=_period_label(Path(path)))


def _workbook(path: str | os.PathLike[str] | None) -> Path:
    workbook = journey_plan_path(path)
    if workbook is None:
        raise JourneyPlanError(
            f"No journey plan workbook found (put it in {JOURNEY_PLAN_DIR}\\P<n> <yyyy>\\ or set {JOURNEY_PLAN_ENV})."
        )
    return workbook


def load_universe(channel: str, path: str | os.PathLike[str] | None = None) -> StoreUniverse | None:
    """None when the channel has no journey-plan universe; JourneyPlanError when the workbook is missing or unusable."""
    if channel not in TEAM_BY_CHANNEL:
        return None
    workbook = _workbook(path)
    stat = workbook.stat()
    return _cached_universe(str(workbook), channel, stat.st_mtime_ns, stat.st_size)


def load_team_stores(team: str, path: str | os.PathLike[str] | None = None) -> TeamStores:
    """Every store on the latest journey plan's ``team``; JourneyPlanError when the workbook is missing or unusable."""
    workbook = _workbook(path)
    stat = workbook.stat()
    return _cached_team_stores(str(workbook), normalize_pfs(team), stat.st_mtime_ns, stat.st_size)
