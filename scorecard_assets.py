"""Reviewed, local-only W37 artwork and exact SKU-to-packshot resolution.

The manifest is extracted from the SHA-256-approved reference PDF, not inferred
from Digital Assets filenames. Only punctuation/case normalization and explicit
manifest aliases are permitted. Unknown identities return None; a registered
asset with missing or changed bytes raises AssetCatalogError.

Call validate_catalog() before rendering a report. Individual lookups also
recheck the selected file, so a cached path cannot conceal later file changes.
The validated index and resolved paths are reused only while the manifest bytes
and tracked filesystem signatures remain unchanged. File hashes and image
checks are still performed on every requested asset, even if timestamps were
preserved during a modification.
The extraction utility and the reference PDF are not runtime dependencies.
The reviewed identity fingerprint deliberately binds aliases and SKU/artwork
labels to decoded image pixels; changing a label and its file hash together
cannot silently register a different flavor.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
from io import BytesIO
import json
from pathlib import Path, PureWindowsPath
import re
import stat
from threading import RLock
import unicodedata

from PIL import Image


CATALOG_PATH = Path(__file__).resolve().parent / "files" / "scorecard_w37" / "manifest.json"
SOURCE_SHA256 = "b466cd4f751b8d8064f56ad65d6f6430ff73bdefc219ad6f053de541fbbee5fe"
_REVIEWED_IDENTITY_SHA256 = "bac1f305c234f3f6e696efaf4fa9208c6184d48661049f716bbe5005184e4770"
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_ARTWORK_NAMES = frozenset({
    "background", "summary_background", "region_map", "heading_accent",
    "coverage_icon", "space_icon", "distribution_icon", "cases_icon",
    *(f"activation_photo_{number}" for number in range(1, 9)),
})
_ARTWORK_ALIASES = {
    "icon_coverage": "coverage_icon",
    "icon_space": "space_icon",
    "icon_distribution": "distribution_icon",
    "icon_cases": "cases_icon",
    "background_summary": "summary_background",
}


class AssetCatalogError(ValueError):
    """The reviewed asset catalog is not safe to use."""


class AssetCatalogSchemaError(AssetCatalogError):
    """The manifest has an unsupported or malformed schema."""


class AssetCatalogIdentityError(AssetCatalogError):
    """A SKU, alias, provenance record or artwork identity is inconsistent."""


class AssetCatalogFileError(AssetCatalogError):
    """A registered asset is missing, unreadable or not the declared image."""


class AssetCatalogHashError(AssetCatalogFileError):
    """A registered asset's bytes or decoded pixels changed after review."""


@dataclass(frozen=True)
class _CatalogCache:
    catalog_path: Path
    manifest_bytes: bytes
    document: dict
    sku_index: dict[str, dict]
    artwork_index: dict[str, dict]
    asset_paths: dict[str, Path]
    watched_paths: tuple[Path, ...]
    filesystem_signature: tuple


_CATALOG_CACHE: _CatalogCache | None = None
_CATALOG_LOCK = RLock()


def _clear_catalog_cache() -> None:
    global _CATALOG_CACHE
    with _CATALOG_LOCK:
        _CATALOG_CACHE = None


def normalize_sku_key(sku: str) -> str:
    """Normalize only case, Unicode presentation, punctuation and whitespace.

    Flavor, container, size, token order and promotional qualifiers remain
    significant. Spelling mistakes and repeated sizes are *not* corrected here;
    those require explicit, reviewed aliases in manifest.json.
    """
    if not isinstance(sku, str):
        raise TypeError("SKU identity must be a string.")
    normalized = unicodedata.normalize("NFKC", sku).casefold()
    return re.sub(r"[^a-z0-9]+", " ", normalized).strip()


def _object_without_duplicate_keys(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise AssetCatalogSchemaError(f"Duplicate JSON field in asset manifest: {key!r}.")
        result[key] = value
    return result


def _read_manifest_bytes() -> bytes:
    try:
        return CATALOG_PATH.read_bytes()
    except OSError as exc:
        raise AssetCatalogFileError(f"Cannot read reviewed asset manifest {CATALOG_PATH}: {exc}") from exc


def _read_manifest_document(raw: bytes | None = None) -> dict:
    if raw is None:
        raw = _read_manifest_bytes()
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=_object_without_duplicate_keys)
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise AssetCatalogSchemaError(f"Invalid JSON asset manifest {CATALOG_PATH}: {exc}") from exc


def _object(value: object, label: str) -> dict:
    if not isinstance(value, dict):
        raise AssetCatalogSchemaError(f"{label} must be an object.")
    return value


def _text(value: object, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise AssetCatalogSchemaError(f"{label} must be a nonempty string.")
    return value


def _integer(value: object, label: str, *, minimum: int = 1) -> int:
    if type(value) is not int or value < minimum:
        raise AssetCatalogSchemaError(f"{label} must be an integer >= {minimum}.")
    return value


def _sha256(value: object, label: str) -> str:
    if not isinstance(value, str) or not _SHA256.fullmatch(value):
        raise AssetCatalogSchemaError(f"{label} must be a lowercase SHA-256 digest.")
    return value


def _rect(value: object, label: str) -> None:
    if (
        not isinstance(value, list)
        or len(value) != 4
        or any(type(number) not in (float, int) for number in value)
        or not (0 <= value[0] < value[2] <= 961 and 0 <= value[1] < value[3] <= 541)
    ):
        raise AssetCatalogSchemaError(f"{label} must contain valid source-page bounds in PDF points.")


def _relative_asset_path(entry: dict, label: str, kind: str) -> PureWindowsPath:
    relative = PureWindowsPath(_text(entry.get("file"), f"{label}.file"))
    if (
        relative.is_absolute()
        or relative.drive
        or len(relative.parts) != 2
        or relative.parts[0] != kind
        or ".." in relative.parts
        or relative.suffix.lower() != ".png"
        or ":" in relative.name
    ):
        raise AssetCatalogSchemaError(f"{label}: image file must be a PNG directly inside {kind}\\.")
    return relative


def _asset_path(entry: dict, label: str, kind: str, *, root: Path) -> Path:
    relative = _relative_asset_path(entry, label, kind)
    try:
        path = root.joinpath(*relative.parts).resolve()
    except (OSError, ValueError) as exc:
        raise AssetCatalogFileError(f"{label}: cannot resolve the registered asset path: {relative}.") from exc
    if not path.is_relative_to(root):
        raise AssetCatalogSchemaError(f"{label}: image path escapes the reviewed catalog: {path}.")
    return path


def _check_entry(entry: object, label: str, kind: str) -> dict:
    entry = _object(entry, label)
    _sha256(entry.get("sha256"), f"{label}.sha256")
    _sha256(entry.get("pixel_sha256"), f"{label}.pixel_sha256")
    _integer(entry.get("width"), f"{label}.width")
    _integer(entry.get("height"), f"{label}.height")
    if entry.get("mode") not in ("RGB", "RGBA"):
        raise AssetCatalogSchemaError(f"{label}.mode must be RGB or RGBA.")
    source = _object(entry.get("provenance"), f"{label}.provenance")
    page = _integer(source.get("page"), f"{label}.provenance.page")
    if page > 25:
        raise AssetCatalogSchemaError(f"{label}: reference page must be between 1 and 25.")
    _rect(source.get("pdf_bounds"), f"{label}.provenance.pdf_bounds")
    method = source.get("method")
    if method in ("embedded-image", "embedded-image-cleaned"):
        _integer(source.get("xref"), f"{label}.provenance.xref")
        _integer(source.get("smask_xref"), f"{label}.provenance.smask_xref", minimum=0)
        if source["smask_xref"] and entry["mode"] != "RGBA":
            raise AssetCatalogIdentityError(f"{label}: original soft-mask transparency must be preserved.")
        if source.get("crop_points") is not None:
            raise AssetCatalogSchemaError(f"{label}: an uncropped embedded image cannot declare a page crop.")
        if method == "embedded-image-cleaned":
            cleanup = source.get("cleanup_pixel_bounds")
            if (
                not isinstance(cleanup, list)
                or len(cleanup) != 4
                or any(type(number) is not int for number in cleanup)
                or not (0 <= cleanup[0] < cleanup[2] < entry["width"])
                or not (0 <= cleanup[1] < cleanup[3] < entry["height"])
            ):
                raise AssetCatalogSchemaError(f"{label}: invalid documented cleanup pixel bounds.")
            _text(source.get("cleanup_reason"), f"{label}.provenance.cleanup_reason")
    elif method == "isolated-vector-map":
        if kind != "artwork" or entry.get("name") != "region_map" or page != 3:
            raise AssetCatalogIdentityError(f"{label}: vector isolation is approved only for the page 3 region map.")
        if entry["mode"] != "RGBA":
            raise AssetCatalogIdentityError(f"{label}: the isolated map must have a transparent background.")
        _rect(source.get("crop_points"), f"{label}.provenance.crop_points")
        sequences = source.get("vector_sequences")
        if sequences != list(range(23, 74, 2)) + list(range(134, 145, 2)):
            raise AssetCatalogIdentityError(f"{label}: expected the reviewed 32 county paths, not a slide crop.")
        shadows = source.get("shadow_images")
        if (
            not isinstance(shadows, list)
            or len(shadows) != 2
            or any(not isinstance(shadow, dict) for shadow in shadows)
            or [(shadow.get("xref"), shadow.get("smask_xref")) for shadow in shadows] != [(47, 48), (57, 58)]
        ):
            raise AssetCatalogIdentityError(f"{label}: incorrect map shadow image/mask provenance.")
    else:
        raise AssetCatalogSchemaError(f"{label}: unrecognized extraction method {method!r}.")
    return entry


def _identity_fingerprint(document: dict) -> str:
    identities = []
    for entry in document["packshots"]:
        source = entry["provenance"]
        identities.append([
            "packshot", entry["canonical_sku"], entry["aliases"], entry["pixel_sha256"],
            source["page"], source["xref"], source["smask_xref"],
        ])
    for entry in document["artwork"]:
        source = entry["provenance"]
        identities.append([
            "artwork", entry["name"], entry["pixel_sha256"],
            source["page"], source["xref"], source["smask_xref"],
        ])
    identities.append(["core_range", document["core_range_reference"]["rows"]])
    payload = json.dumps(identities, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _build_catalog(document: dict) -> tuple[dict[str, dict], dict[str, dict], dict[str, Path]]:
    if type(document.get("schema_version")) is not int or document["schema_version"] != 1:
        raise AssetCatalogSchemaError("Unsupported asset manifest schema_version; expected 1.")
    if document.get("catalog_id") != "client-impulse-w37":
        raise AssetCatalogIdentityError("Asset catalog identity must be client-impulse-w37.")
    source = _object(document.get("source_document"), "source_document")
    if source.get("sha256") != SOURCE_SHA256 or source.get("page_count") != 25:
        raise AssetCatalogIdentityError("Asset source must be the SHA-256-approved, 25-page W37 reference PDF.")
    if source.get("file_name") != "Client_Impulse_Scorecard_W37.pdf":
        raise AssetCatalogIdentityError("Unexpected source-document filename in the W37 catalog.")
    review = _object(document.get("review"), "review")
    if review.get("status") != "reviewed" or review.get("unresolved_packshots") != []:
        raise AssetCatalogIdentityError("Asset catalog is not fully reviewed or contains unresolved packshot identities.")
    if review.get("sport_duplicate") != {"retained_source_page": 9, "omitted_source_page": 10}:
        raise AssetCatalogIdentityError("Sport packshots must consistently use retained source page 9, not page 10.")
    _text(review.get("method"), "review.method")

    root = CATALOG_PATH.parent.resolve()
    asset_paths: dict[str, Path] = {}
    entries = document.get("packshots")
    if not isinstance(entries, list) or len(entries) != 34:
        raise AssetCatalogSchemaError("W37 packshots must contain all 34 reviewed SKU entries.")
    sku_index: dict[str, dict] = {}
    used_paths: dict[Path, str] = {}
    used_pixels: dict[str, str] = {}
    used_rows: set[tuple[int, int]] = set()
    used_xrefs: set[int] = set()
    canonical_skus: set[str] = set()
    for number, entry in enumerate(entries):
        entry = _check_entry(entry, f"packshots[{number}]", "packshots")
        canonical = _text(entry.get("canonical_sku"), f"packshots[{number}].canonical_sku")
        label = f"SKU {canonical!r}"
        aliases = entry.get("aliases")
        if not isinstance(aliases, list):
            raise AssetCatalogSchemaError(f"{label}.aliases must be an explicit list, including when empty.")
        source = entry["provenance"]
        if source.get("chart_title") != canonical:
            raise AssetCatalogIdentityError(f"{label}: canonical SKU differs from its reference chart title.")
        if source["method"] != "embedded-image" or not 6 <= source["page"] <= 19 or source["page"] == 10:
            raise AssetCatalogIdentityError(f"{label}: packshot provenance must be an embedded chart-row image, excluding p10.")
        if source["smask_xref"] == 0 or entry["mode"] != "RGBA":
            raise AssetCatalogIdentityError(f"{label}: the original soft-mask transparency must be preserved.")
        _rect(source.get("chart_title_bounds"), f"{label}.provenance.chart_title_bounds")
        row = _integer(source.get("row"), f"{label}.provenance.row")
        if row > 3 or (source["page"], row) in used_rows or source["xref"] in used_xrefs:
            raise AssetCatalogIdentityError(f"{label}: duplicate or invalid reference chart-row/image identity.")
        used_rows.add((source["page"], row))
        used_xrefs.add(source["xref"])
        for identity in [canonical, *aliases]:
            identity = _text(identity, f"{label}.alias")
            key = normalize_sku_key(identity)
            if not key:
                raise AssetCatalogSchemaError(f"{label}: SKU/alias cannot consist only of punctuation.")
            if key in sku_index:
                raise AssetCatalogIdentityError(
                    f"Duplicate or conflicting SKU/alias {identity!r}: {canonical!r} and "
                    f"{sku_index[key]['canonical_sku']!r}."
                )
            sku_index[key] = entry
        path = _asset_path(entry, label, "packshots", root=root)
        if path in used_paths or entry["pixel_sha256"] in used_pixels:
            raise AssetCatalogIdentityError(f"{label}: a different SKU already owns this packshot file/pixel identity.")
        used_paths[path] = label
        asset_paths[entry["file"]] = path
        used_pixels[entry["pixel_sha256"]] = canonical
        canonical_skus.add(canonical)
        _text(entry.get("identity_review"), f"{label}.identity_review")

    entries = document.get("artwork")
    if not isinstance(entries, list) or len(entries) != len(_ARTWORK_NAMES):
        raise AssetCatalogSchemaError(f"W37 artwork must contain the {len(_ARTWORK_NAMES)} reviewed entries.")
    artwork_index: dict[str, dict] = {}
    for number, entry in enumerate(entries):
        entry = _check_entry(entry, f"artwork[{number}]", "artwork")
        name = _text(entry.get("name"), f"artwork[{number}].name")
        if name not in _ARTWORK_NAMES or name in artwork_index:
            raise AssetCatalogIdentityError(f"Unknown or duplicate artwork identity: {name!r}.")
        path = _asset_path(entry, f"Artwork {name!r}", "artwork", root=root)
        if path in used_paths:
            raise AssetCatalogIdentityError(f"Artwork {name!r}: file already belongs to {used_paths[path]}.")
        used_paths[path] = f"Artwork {name!r}"
        asset_paths[entry["file"]] = path
        _text(entry.get("cleanliness"), f"artwork[{number}].cleanliness")
        artwork_index[name] = entry
    if artwork_index.keys() != _ARTWORK_NAMES:
        raise AssetCatalogIdentityError("W37 artwork inventory is incomplete.")
    aliases = _object(document.get("artwork_aliases"), "artwork_aliases")
    if aliases != _ARTWORK_ALIASES:
        raise AssetCatalogIdentityError("Artwork aliases must resolve to their exact reviewed source artwork.")
    for name, reference_pages in (("background", list(range(3, 22))), ("summary_background", [2, 22, 24])):
        if artwork_index[name]["provenance"].get("reference_pages") != reference_pages:
            raise AssetCatalogIdentityError(f"Background master {name!r} has incorrect reference page assignments.")

    core = _object(document.get("core_range_reference"), "core_range_reference")
    if core.get("page") != 20 or core.get("xref") != 1353:
        raise AssetCatalogIdentityError("Core-range identity transcription must cite page 20, image xref 1353.")
    rows = _object(core.get("rows"), "core_range_reference.rows")
    if set(rows) != {"8ft", "12ft", "16ft+"}:
        raise AssetCatalogSchemaError("Core-range transcription must contain 8ft, 12ft and 16ft+ groups.")
    core_skus = []
    for size, expected in (("8ft", (7, 7)), ("12ft", (6, 5)), ("16ft+", (3, 3))):
        group = rows[size]
        if (
            not isinstance(group, list)
            or len(group) != 2
            or any(not isinstance(row, list) for row in group)
            or tuple(len(row) for row in group) != expected
            or any(not isinstance(sku, str) for row in group for sku in row)
        ):
            raise AssetCatalogSchemaError(f"Core-range {size} must contain reviewed row lengths {expected}.")
        core_skus.extend(sku for row in group for sku in row)
    if len(set(core_skus)) != 31 or set(core_skus) != {sku for sku in canonical_skus if not sku.startswith("BRANDD ")}:
        raise AssetCatalogIdentityError("Core-range identities must be the 31 distinct W37 non-BRANDD packshots.")
    if artwork_index["region_map"]["provenance"]["method"] != "isolated-vector-map":
        raise AssetCatalogIdentityError("The region map must contain isolated geography, never a metric-slide crop.")
    if _identity_fingerprint(document) != _REVIEWED_IDENTITY_SHA256:
        raise AssetCatalogIdentityError(
            "Reviewed asset identity fingerprint mismatch: SKU/artwork labels, allowed aliases, "
            "decoded pixels, source references or core-range ordering changed. "
            "Restore the approved catalog or perform a new explicit pixel/identity review."
        )
    return sku_index, artwork_index, asset_paths


def _stat_signature(info: object) -> tuple:
    fields = (
        "st_mode", "st_dev", "st_ino", "st_nlink", "st_size",
        "st_mtime_ns", "st_ctime_ns", "st_birthtime_ns",
        "st_file_attributes", "st_reparse_tag",
    )
    reparse = getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    if stat.S_ISDIR(getattr(info, "st_mode", 0)) and not reparse:
        # Unrelated directory contents do not change its path identity.
        fields = ("st_mode", "st_dev", "st_ino", "st_birthtime_ns", "st_file_attributes", "st_reparse_tag")
    return tuple(getattr(info, field, None) for field in fields)


def _file_signature(path: Path) -> tuple:
    try:
        info = path.stat(follow_symlinks=False)
    except (OSError, ValueError) as exc:
        return _filesystem_error_signature(exc)
    signature = _stat_signature(info)
    reparse = getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    if not (stat.S_ISLNK(info.st_mode) or reparse):
        return signature, None
    try:
        target = str(path.readlink())
    except (OSError, ValueError) as exc:
        target = _filesystem_error_signature(exc)
    try:
        target_signature = _stat_signature(path.stat())
    except (OSError, ValueError) as exc:
        target_signature = _filesystem_error_signature(exc)
    return signature, target_signature, target


def _filesystem_error_signature(exc: Exception) -> tuple:
    return ("unreadable", type(exc).__name__, getattr(exc, "errno", None), getattr(exc, "winerror", None))


def _filesystem_signature(paths: tuple[Path, ...]) -> tuple:
    return tuple(_file_signature(path) for path in paths)


def _watched_paths(document: dict) -> tuple[Path, ...]:
    # Parent/junction identities matter even when a linked file keeps its bytes.
    root = CATALOG_PATH.parent
    paths = [CATALOG_PATH, *CATALOG_PATH.parents, root / "packshots", root / "artwork"]
    for kind, count in (("packshots", 34), ("artwork", len(_ARTWORK_NAMES))):
        entries = document.get(kind)
        if not isinstance(entries, list) or len(entries) != count:
            raise AssetCatalogSchemaError(f"W37 {kind} must contain the {count} reviewed entries.")
        for number, entry in enumerate(entries):
            label = f"{kind}[{number}]"
            relative = _relative_asset_path(_object(entry, label), label, kind)
            paths.append(root.joinpath(*relative.parts))
    return tuple(dict.fromkeys(paths))


def _catalog() -> _CatalogCache:
    global _CATALOG_CACHE
    with _CATALOG_LOCK:
        raw = _read_manifest_bytes()
        cached = _CATALOG_CACHE
        if (
            cached is not None
            and cached.catalog_path == CATALOG_PATH
            and cached.manifest_bytes == raw
            and cached.filesystem_signature == _filesystem_signature(cached.watched_paths)
        ):
            return cached
        _CATALOG_CACHE = None
        document = _object(_read_manifest_document(raw), "Asset manifest")
        watched = _watched_paths(document)
        before = _filesystem_signature(watched)
        sku_index, artwork_index, asset_paths = _build_catalog(document)
        after = _filesystem_signature(watched)
        if before != after or raw != _read_manifest_bytes():
            raise AssetCatalogFileError("Reviewed asset files or manifest changed during validation; retry the lookup.")
        cached = _CatalogCache(
            CATALOG_PATH, raw, document, sku_index, artwork_index, asset_paths, watched, after,
        )
        _CATALOG_CACHE = cached
        return cached


def _validated_path(entry: dict, label: str, kind: str, path: Path) -> Path:
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise AssetCatalogFileError(f"{label}: registered asset is missing or unreadable: {path}. {exc}") from exc
    if hashlib.sha256(data).hexdigest() != entry["sha256"]:
        raise AssetCatalogHashError(
            f"{label}: SHA-256 mismatch for {path}; the reviewed asset was modified or replaced. "
            "Restore it with scripts\\extract_w37_assets.py using the approved reference PDF."
        )
    try:
        with Image.open(BytesIO(data)) as image:
            image.load()
            actual_format, actual_mode, actual_size = image.format, image.mode, image.size
            pixels = hashlib.sha256(image.tobytes()).hexdigest()
            alpha = image.getchannel("A").getextrema() if image.mode == "RGBA" else None
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise AssetCatalogFileError(f"{label}: registered file is not a valid PNG image: {path}.") from exc
    if actual_format != "PNG" or actual_mode != entry["mode"] or actual_size != (entry["width"], entry["height"]):
        raise AssetCatalogFileError(
            f"{label}: declared image format/mode/dimensions do not match {path}; "
            f"got {actual_format}/{actual_mode}/{actual_size}, expected PNG/{entry['mode']}/"
            f"({entry['width']}, {entry['height']})."
        )
    if pixels != entry["pixel_sha256"]:
        raise AssetCatalogHashError(f"{label}: decoded pixel SHA-256 mismatch for {path}.")
    if kind == "packshots" and (alpha is None or alpha[0] != 0 or alpha[1] == 0):
        raise AssetCatalogFileError(f"{label}: expected visible packshot pixels with transparent surroundings: {path}.")
    return path


def canonical_sku_name(sku: str) -> str | None:
    """Return the reviewed chart-title identity for an exact SKU or allowed alias."""
    catalog = _catalog()
    entry = catalog.sku_index.get(normalize_sku_key(sku))
    return entry["canonical_sku"] if entry is not None else None


def resolve_packshot_path(sku: str) -> Path | None:
    """Resolve an exact reviewed identity; never substitute another flavor/size."""
    catalog = _catalog()
    entry = catalog.sku_index.get(normalize_sku_key(sku))
    if entry is None:
        return None
    return _validated_path(entry, f"SKU {entry['canonical_sku']!r}", "packshots", catalog.asset_paths[entry["file"]])


def artwork_path(name: str) -> Path | None:
    """Resolve reusable artwork, including exact icons and separate PDF masters.

    ``icon_coverage``, ``icon_space``, ``icon_distribution`` and ``icon_cases``
    are explicit aliases; the original ``coverage_icon``-style names still work.
    ``background_summary`` (also ``summary_background``) is the full corner-powder
    master from source pages 2/22/24. ``background`` is the separate edge-artwork
    master from source pages 3-21. Neither contains report titles or numbers.
    """
    if not isinstance(name, str):
        raise TypeError("Artwork identity must be a string.")
    catalog = _catalog()
    key = name.strip().casefold()
    entry = catalog.artwork_index.get(_ARTWORK_ALIASES.get(key, key))
    if entry is None:
        return None
    return _validated_path(entry, f"Artwork {entry['name']!r}", "artwork", catalog.asset_paths[entry["file"]])


def validate_catalog() -> None:
    """Validate schema, explicit identities, provenance, all hashes and pixels."""
    catalog = _catalog()
    for entry in catalog.document["packshots"]:
        _validated_path(entry, f"SKU {entry['canonical_sku']!r}", "packshots", catalog.asset_paths[entry["file"]])
    for entry in catalog.document["artwork"]:
        _validated_path(entry, f"Artwork {entry['name']!r}", "artwork", catalog.asset_paths[entry["file"]])
