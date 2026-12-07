"""Query builders for the SQL-backed "Client Availability" model (DF_Availability).

Distribution from 2026 W39 onwards comes from this model. Only query text and
label normalisation live here; execution stays in data_layer.

Stores are matched by LR code ('d_Stores'[Vendor Code]): on 9 October 2026 the Data Team rebuilt d_Stores from Field
System, so Store_ID is the Field System store number (not the SQL extract's store id) and the Pfs Ref and SM Owner
columns are gone. data_layer translates journey-plan PFS refs to LR codes and back.
"""
from __future__ import annotations

import os
import re
from datetime import date, timedelta
from typing import Any, Iterable

DEFAULT_AVAILABILITY_DATASET_ID = os.getenv("PBI_AVAILABILITY_DATASET_ID", "")
AVAILABILITY_MEASURE = "% Availability"
TEAM_BY_CHANNEL = {"Convenience": "IMPULSE", "Grocery": "GROCERY"}
# Agreed 6 October 2026: count the ROI Audit Project surveys only, as the Client Availability report pages do
# (page filter on 'd_Projects'[Project_Name]). The ROI BrandX Project's surveys re-check the BrandX range at other
# visits, and the dataflow keeps one row per survey, so they would count those store x products twice in a week.
AUDIT_PROJECT = "ROI Audit Project (Agency)"
GROUP_COLUMNS = {
    "tier": ("'d_Products'[Tier]",),
    "brand": ("'d_Products'[Brand]",),
    "sku": ("'d_Products'[Brand]", "'d_Products'[Product]", "'d_Products'[Tier]"),
    "rsm": ("'d_Stores'[RSM]",),
}
STORE_KEY = "'d_Stores'[Vendor Code]"
STORE_KEY_NAME = "Vendor Code"
# The SM filter has no model column: data_layer turns it into the journey-plan stores' LR codes ("store_codes").
STORE_FILTER_COLUMNS = {
    "rtm": "RTM",
    "rbm": "RBM",
    "rsm": "RSM",
    "badges": "Badge",
    "store_codes": STORE_KEY_NAME,
}
STORE_RSM_QUERY = """
EVALUATE
SUMMARIZECOLUMNS('d_Stores'[Vendor Code], 'd_Stores'[RSM])
"""
STORE_ATTRIBUTES_QUERY = """
EVALUATE
SUMMARIZECOLUMNS('d_Stores'[Store_ID], 'd_Stores'[Team], 'd_Stores'[RSM], 'd_Stores'[Badge], 'd_Stores'[Covered])
"""
PRODUCT_ATTRIBUTES_QUERY = """
EVALUATE
SUMMARIZECOLUMNS('d_Products'[Product], 'd_Products'[Brand], 'd_Products'[Section], 'd_Products'[Tier])
"""
# Product-list correction (confirmed 5 October 2026): the new product list tags this 850ml concentrate Drink Now /
# Tier 3, but it is not a tier product (the other Brandb 850ml lines are Drink Later / Non Core; the 500ml stays Tier 3).
TIER_EXCLUDED_PRODUCTS = ("BRANDB PINEAPPLE & PASSIONFRUIT NAS CONC 850ML",)
_TIER_EXCLUDED_KEYS = {" ".join(name.upper().split()) for name in TIER_EXCLUDED_PRODUCTS}
# Agreed 6 October 2026: brand figures keep the same product list every week, as in the PFS-era deck. These packs are
# new in Field System (PFS never checked them), so they are reported as SKUs but left out of the brand figure.
BRAND_EXCLUDED_PRODUCTS = (
    "BRAND_X MANGO AND LEMON ENERGY DRINK 4 X 335ML",
    "BRAND_X RASPBERRY AND PEACH ENERGY DRINK 4 X 335ML",
)
# Section whose answers show whether a Field System audit was completed (the Drink Now survey, 38-40 products).
INCOMPLETE_AUDIT_SECTION = "Drink Now"
# Region from RSM territory (approved 5 October 2026). The new store list has no Region column; in the
# legacy data every store of each RSM sat in exactly one region, and the new list has the same four RSMs.
RSM_REGIONS = {
    "Casey Moore": "DUBLIN",
    "Morgan Quinn": "MIDLANDS",
    "Riley Vale": "SOUTH",
    "Sasha Quinn": "WEST",
}
_REGION_BY_RSM_KEY = {" ".join(name.upper().split()): region for name, region in RSM_REGIONS.items()}
if len(set(RSM_REGIONS.values())) != len(RSM_REGIONS):
    raise RuntimeError("Each region must map to exactly one RSM; RSM-level percentages cannot be averaged.")
# The Data Team's 9 October 2026 rebuild upper-cased the model's labels ("DRINK NOW", "TIER 1", "ENERGY", "CASEY
# MOORE"). DAX filters ignore case, but the scorecard matches labels in Python, so results are put back in its
# casing before they meet PFS results or the deck's names.
MODEL_LABEL_COLUMNS = ("Brand", "Section", "Tier", "RSM")
_RSM_BY_KEY = {key: name for name, key in ((name, " ".join(name.upper().split())) for name in RSM_REGIONS)}
_UPPER_CASE_LABELS = frozenset({"XGS", "BRANDD"})
WEEK_LABEL_RE = re.compile(r"^W(\d{1,2})\s+(\d{4})$")
_PRICE_TAG_RE = re.compile(r"\bPMP\b\s*[â‚¬Â£]?\s*\d+(?:\.\d+)?|[â‚¬Â£]\s*\d+(?:\.\d+)?|\bPMP\b")
_SIZE_TOKEN_RE = re.compile(r"^\d+(?:ML|CL|L|PK|G)$")
_SKU_TYPOS = {"RASBERRY": "RASPBERRY", "PSSFRUIT": "PASSIONFRUIT", "MANDARIN": "MANDRIN"}


def year_week(week_label: str) -> int:
    match = WEEK_LABEL_RE.fullmatch(str(week_label).strip())
    if not match:
        raise ValueError(f"Invalid week label: {week_label!r}")
    return int(match.group(2)) * 100 + int(match.group(1))


def week_label(year_week_value: Any) -> str:
    value = int(year_week_value)
    return f"W{value % 100} {value // 100}"


def week_end(year_week_value: Any) -> date:
    value = int(year_week_value)
    return date.fromisocalendar(value // 100, value % 100, 7)


def _week_monday(year_week_value: Any) -> date:
    value = int(year_week_value)
    return date.fromisocalendar(value // 100, value % 100, 1)


def previous_year_week(year_week_value: Any) -> int:
    iso = (_week_monday(year_week_value) - timedelta(weeks=1)).isocalendar()
    return iso.year * 100 + iso.week


def stand_in_window_weeks(year_week_value: Any, source_week: Any, weeks: int) -> int | None:
    """Window length that, counted back from ``source_week``, starts where ``year_week_value``'s ``weeks``-week window
    starts (W40 with W39 answers: 3), so stand-in answers stay inside the reported week's window; None when
    ``source_week`` is outside that window or not earlier than the reported week."""
    start = _week_monday(window_start_week(year_week_value, weeks))
    source = _week_monday(source_week)
    if source < start or source >= _week_monday(year_week_value):
        return None
    return (source - start).days // 7 + 1


def window_start_week(year_week_value: Any, weeks: int) -> int:
    """First ISO week of the ``weeks``-week window ending with ``year_week_value`` (202640, 4 -> 202637)."""
    value = int(year_week_value)
    monday = date.fromisocalendar(value // 100, value % 100, 1) - timedelta(weeks=weeks - 1)
    iso = monday.isocalendar()
    return iso.year * 100 + iso.week


def window_table(year_weeks: Iterable[int], weeks: int) -> str:
    """Keep only answers from visits in the ``weeks`` ISO weeks to each reported week: the model carries a survey's
    latest answer forward indefinitely, so older answers drop out here (agreed 7 October 2026)."""
    cases = ", ".join(f"{int(value)}, {window_start_week(value, weeks)}" for value in sorted(set(year_weeks)))
    return (
        "FILTER(ALL('f_Availability'[YearWeek], 'f_Availability'[Visit_YearWeek]), "
        f"'f_Availability'[Visit_YearWeek] >= SWITCH('f_Availability'[YearWeek], {cases}))"
    )


def region_for_rsm(rsm: Any) -> str | None:
    return _REGION_BY_RSM_KEY.get(" ".join(("" if rsm is None else str(rsm)).upper().split()))


def rsms_for_regions(regions: Iterable[str]) -> list[str]:
    wanted = {str(region).strip().upper() for region in regions if str(region).strip()}
    return sorted(name for name, region in RSM_REGIONS.items() if region in wanted)


def corrected_tier(product: Any, tier: Any) -> Any:
    return "Non Core" if " ".join(str(product or "").upper().split()) in _TIER_EXCLUDED_KEYS else tier


def canonical_label(value: Any) -> Any:
    """A model label in the scorecard's casing: "DRINK NOW" -> "Drink Now", "TIER 1" -> "Tier 1", "NON CORE" ->
    "Non Core", "ENERGY" -> "Energy", RSMs as named in RSM_REGIONS ("Casey Moore" -> "Casey Moore").
    Mixed-case labels, "XGS" and "BRANDD" are kept as they are."""
    if not isinstance(value, str):
        return value
    text = " ".join(value.split())
    key = text.upper()
    if key in _RSM_BY_KEY:
        return _RSM_BY_KEY[key]
    if not text.isupper() or key in _UPPER_CASE_LABELS:
        return text
    return text.title()


def _dax_text(value: str) -> str:
    return '"' + str(value).replace('"', '""') + '"'


def _treatas_text(values: Iterable[str], column: str) -> str | None:
    cleaned = sorted({str(value).strip() for value in values if str(value).strip()})
    if not cleaned:
        return None
    return "TREATAS({" + ", ".join(_dax_text(value) for value in cleaned) + "}, " + column + ")"


def filter_tables(
    *,
    channel_name: str,
    weeks: Iterable[str],
    sections: Iterable[str] = (),
    tiers: Iterable[str] = (),
    products: Iterable[str] = (),
    store_filters: dict[str, Iterable[str]] | None = None,
    tier_scoped: bool = False,
    store_universe: Iterable[str] = (),
    brand_scoped: bool = False,
    window_weeks: int | None = None,
    excluded_visits: Iterable[str] = (),
    surveys: Iterable[str] = (),
) -> list[str]:
    team = TEAM_BY_CHANNEL.get(channel_name)
    if team is None:
        raise ValueError(f"Unsupported channel {channel_name!r} for the Availability model.")
    year_weeks = sorted({year_week(week) for week in weeks})
    if not year_weeks:
        raise ValueError("At least one week is required for an Availability query.")
    tables = [
        _treatas_text([team], "'d_Stores'[Team]"),
        _treatas_text([AUDIT_PROJECT], "'d_Projects'[Project_Name]"),
        "TREATAS({" + ", ".join(str(value) for value in year_weeks) + "}, 'd_Calendar'[YearWeek])",
    ]
    if window_weeks:
        tables.append(window_table(year_weeks, window_weeks))
    tiers = list(tiers)
    for values, column in (
        (sections, "'d_Products'[Section]"),
        (tiers, "'d_Products'[Tier]"),
        (products, "'d_Products'[Product]"),
    ):
        table = _treatas_text(values, column)
        if table:
            tables.append(table)
    if tier_scoped or any(str(value).strip() for value in tiers):
        excluded = ", ".join(_dax_text(name) for name in TIER_EXCLUDED_PRODUCTS)
        tables.append(f"FILTER(ALL('d_Products'[Product]), NOT ('d_Products'[Product] IN {{{excluded}}}))")
    if brand_scoped:
        excluded = ", ".join(_dax_text(name) for name in BRAND_EXCLUDED_PRODUCTS)
        tables.append(f"FILTER(ALL('d_Products'[Product]), NOT ('d_Products'[Product] IN {{{excluded}}}))")
    for field, values in (store_filters or {}).items():
        column = STORE_FILTER_COLUMNS.get(field)
        if column is None:
            raise ValueError(f"Unsupported store filter {field!r} for the Availability model.")
        table = _treatas_text(values, f"'d_Stores'[{column}]")
        if table:
            tables.append(table)
    universe = _treatas_text(store_universe, STORE_KEY)   # the stores' LR codes
    if universe:
        tables.append(universe)
    visits = sorted({str(value).strip() for value in excluded_visits if str(value).strip()})
    if visits:
        listed = ", ".join(_dax_text(value) for value in visits)
        tables.append(f"FILTER(ALL('f_Availability'[Visit_Ref]), NOT ('f_Availability'[Visit_Ref] IN {{{listed}}}))")
    tables.append(_treatas_text(surveys, "'f_Availability'[Survey_ID]"))
    return [table for table in tables if table]


def distribution_query(group_by: str, tables: list[str]) -> str:
    if group_by not in GROUP_COLUMNS:
        raise ValueError(f"Unsupported grouping {group_by!r}.")
    columns = ["'d_Calendar'[YearWeek]", "'d_Calendar'[PeriodLabel]", *GROUP_COLUMNS[group_by]]
    filters = "".join(f",\n        {table}" for table in tables)
    return f"""
EVALUATE
FILTER(
    SUMMARIZECOLUMNS(
        {", ".join(columns)}{filters},
        "DistributionPct", [{AVAILABILITY_MEASURE}]
    ),
    NOT ISBLANK([DistributionPct])
)
ORDER BY 'd_Calendar'[YearWeek]
"""


def availability_counts_query(group_by: str, tables: list[str]) -> str:
    """Stocked and checked store x SKU counts; [% Availability] = [# Available] / [# Possible] at any grain."""
    if group_by not in GROUP_COLUMNS:
        raise ValueError(f"Unsupported grouping {group_by!r}.")
    columns = ["'d_Calendar'[YearWeek]", "'d_Calendar'[PeriodLabel]", *GROUP_COLUMNS[group_by]]
    filters = "".join(f",\n        {table}" for table in tables)
    return f"""
EVALUATE
FILTER(
    SUMMARIZECOLUMNS(
        {", ".join(columns)}{filters},
        "Available", [# Available],
        "Possible", [# Possible]
    ),
    NOT ISBLANK([Possible])
)
ORDER BY 'd_Calendar'[YearWeek]
"""


def audited_surveys_query(
    channel_name: str, weeks: Iterable[str], store_universe: Iterable[str] = (), *, window_weeks: int | None = None,
) -> str:
    """Field System surveys in effect per store (LR code, ``STORE_KEY_NAME``) and week (the model carries each survey's
    latest answer), with the visit behind each and that visit's Drink Now products stocked / checked, to spot
    incomplete audits. ``store_universe`` holds LR codes."""
    team = TEAM_BY_CHANNEL.get(channel_name)
    if team is None:
        raise ValueError(f"Unsupported channel {channel_name!r} for the Availability model.")
    year_weeks = sorted({year_week(week) for week in weeks})
    if not year_weeks:
        raise ValueError("At least one week is required for an Availability query.")
    universe = _treatas_text(store_universe, STORE_KEY)
    window = f"\n        {window_table(year_weeks, window_weeks)}," if window_weeks else ""
    section = _dax_text(INCOMPLETE_AUDIT_SECTION)
    return f"""
EVALUATE
FILTER(
    SUMMARIZECOLUMNS(
        {STORE_KEY}, 'f_Availability'[Survey_ID], 'd_Calendar'[YearWeek], 'd_Calendar'[PeriodLabel],
        'f_Availability'[Visit_Ref], 'f_Availability'[Visit_YearWeek],
        {_treatas_text([team], "'d_Stores'[Team]")},
        {_treatas_text([AUDIT_PROJECT], "'d_Projects'[Project_Name]")},{f"{chr(10)}        {universe}," if universe else ""}{window}
        TREATAS({{{", ".join(str(value) for value in year_weeks)}}}, 'd_Calendar'[YearWeek]),
        "Possible", [# Possible],
        "Drink Now Available", CALCULATE([# Available], 'd_Products'[Section] = {section}),
        "Drink Now Possible", CALCULATE([# Possible], 'd_Products'[Section] = {section})
    ),
    NOT ISBLANK([Possible])
)
"""


SURVEY_PRODUCTS_QUERY = """
EVALUATE
FILTER(
    SUMMARIZECOLUMNS('f_Availability'[Survey_ID], 'd_Products'[Product], "Possible", [# Possible]),
    NOT ISBLANK([Possible])
)
"""


def tier_block_partitions(eligible: dict[int, list[str]], *, section: str = "Drink Now") -> list[list[str]]:
    """Extra filter tables per query: products outside the restricted tiers in every store, then each
    restricted Drink Now tier in its eligible stores only (``eligible`` maps tier number to the stores' LR codes)."""
    excluded = ", ".join(_dax_text(name) for name in TIER_EXCLUDED_PRODUCTS)
    restricted = ", ".join(_dax_text(f"Tier {number}") for number in sorted(eligible))
    partitions = [[
        "FILTER(ALL('d_Products'[Section], 'd_Products'[Tier], 'd_Products'[Product]), "
        f"NOT ('d_Products'[Section] = {_dax_text(section)} && 'd_Products'[Tier] IN {{{restricted}}}) "
        f"|| 'd_Products'[Product] IN {{{excluded}}})"
    ]]
    for number, store_codes in sorted(eligible.items()):
        stores = _treatas_text(store_codes, STORE_KEY)
        if stores is None:
            continue
        partitions.append([
            _treatas_text([section], "'d_Products'[Section]"),
            _treatas_text([f"Tier {number}"], "'d_Products'[Tier]"),
            f"FILTER(ALL('d_Products'[Product]), NOT ('d_Products'[Product] IN {{{excluded}}}))",
            stores,
        ])
    return partitions


def sku_match_key(name: Any) -> str:
    """Pack/price-tag-insensitive key so new SKU names line up with legacy labels."""
    text = str(name or "").upper().replace("\u00a0", " ").replace("\ufffd", "â‚¬")
    text = text.replace("(PMP/NON FLASHED)", " ").replace("NON FLASHED", " ")
    text = _PRICE_TAG_RE.sub(" ", text)
    for wrong, right in _SKU_TYPOS.items():
        text = re.sub(rf"\b{wrong}\b", right, text)
    text = text.replace("PASSION FRUIT", "PASSIONFRUIT")
    tokens = re.sub(r"[^A-Z0-9&]+", " ", text).split()
    return " ".join(sorted(set(tokens)))


def _without_sizes(key: str) -> str:
    return " ".join(token for token in key.split() if not _SIZE_TOKEN_RE.fullmatch(token))


def legacy_label_map(new_names: Iterable[str], legacy_names: Iterable[str]) -> dict[str, str]:
    """Map each new product name to a unique legacy label (exact, then key, then size-less legacy label).

    Legacy spellings that differ only in case/spacing collapse to the last one given, so callers pass
    labels taken from legacy rows last to reuse their exact spelling.
    """
    canonical: dict[str, str] = {}
    for name in (str(value) for value in legacy_names if str(value).strip()):
        canonical[" ".join(name.upper().split())] = name
    exact = canonical
    by_key: dict[str, set[str]] = {}
    sizeless: dict[str, set[str]] = {}
    for name in canonical.values():
        key = sku_match_key(name)
        by_key.setdefault(key, set()).add(name)
        if _without_sizes(key) == key:
            sizeless.setdefault(key, set()).add(name)
    mapping: dict[str, str] = {}
    unmatched: dict[str, str] = {}
    for name in {str(value) for value in new_names if str(value).strip()}:
        normalized = " ".join(name.upper().split())
        if normalized in exact:
            mapping[name] = exact[normalized]
            continue
        key = sku_match_key(name)
        candidates = by_key.get(key, set())
        if len(candidates) == 1:
            mapping[name] = next(iter(candidates))
        elif not candidates:
            unmatched[name] = _without_sizes(key)
    # A legacy label that omits the pack size (e.g. "... NAS CONC") matches only when unambiguous both ways.
    counts: dict[str, int] = {}
    for key in unmatched.values():
        counts[key] = counts.get(key, 0) + 1
    for name, key in unmatched.items():
        candidates = sizeless.get(key, set())
        if counts[key] == 1 and len(candidates) == 1:
            mapping[name] = next(iter(candidates))
    return mapping


def new_product_names(selected: Iterable[str], available: Iterable[str]) -> list[str]:
    """Translate legacy product selections into the model's product names."""
    keys = {sku_match_key(value) for value in selected if str(value).strip()}
    return sorted({str(name) for name in available if sku_match_key(name) in keys})
