from __future__ import annotations

IMPULSE_TOP_CASES_SUPPLIERS: tuple[str, ...] = (
    # Placeholder supplier names: the real list is configuration and is not published.
    "SUPPLIER 01",
    "SUPPLIER 02",
    "SUPPLIER 03",
    "SUPPLIER 04",
    "SUPPLIER 05",
    "SUPPLIER 06",
    "SUPPLIER 07",
    "SUPPLIER 08",
    "SUPPLIER 09",
    "SUPPLIER 10",
    "SUPPLIER 11",
    "SUPPLIER 12",
    "SUPPLIER 13",
    "SUPPLIER 14",
    "SUPPLIER 15",
    "SUPPLIER 16",
    "SUPPLIER 17",
    "SUPPLIER 18",
    "SUPPLIER 19",
    "SUPPLIER 20",
)


def normalize_supplier_key(value: str) -> str:
    return " ".join(str(value).strip().upper().replace("\u00a0", " ").split())


IMPULSE_TOP_CASES_SUPPLIER_KEYS = {
    normalize_supplier_key(supplier_name)
    for supplier_name in IMPULSE_TOP_CASES_SUPPLIERS
}
