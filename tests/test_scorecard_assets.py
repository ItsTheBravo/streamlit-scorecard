from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from pathlib import Path, PureWindowsPath
import stat
from types import SimpleNamespace
from unittest.mock import Mock

from PIL import Image
import pytest

import scorecard_assets as assets


MANIFEST = json.loads(assets.CATALOG_PATH.read_text(encoding="utf-8"))
ALL_ENTRIES = [
    (kind, entry)
    for kind in ("packshots", "artwork")
    for entry in MANIFEST[kind]
]
ALIASES = (
    ("BRANDA ZERO MANDRIN 500ML", "BRANDA ZERO MANDARIN 500ML", "zero-mandarin-500ml.png"),
    ("BRANDA ZERO ORIGINAL 380ML 380ML", "BRANDA ZERO ORIGINAL 380ML", "zero-original-380ml.png"),
    ("BRANDA ZERO ORIGINAL 380ML380ML", "BRANDA ZERO ORIGINAL 380ML", "zero-original-380ml.png"),
)


@pytest.fixture(autouse=True)
def isolated_catalog_cache():
    assets._clear_catalog_cache()
    yield
    assets._clear_catalog_cache()


@pytest.fixture
def manifest(monkeypatch):
    document = deepcopy(MANIFEST)
    original_read = Path.read_bytes

    def read_bytes(self):
        if self == assets.CATALOG_PATH:
            return json.dumps(document, ensure_ascii=False).encode("utf-8")
        return original_read(self)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    return document


def entry_path(entry: dict) -> Path:
    return assets.CATALOG_PATH.parent.joinpath(*PureWindowsPath(entry["file"]).parts)


def inject_file_bytes(monkeypatch, path: Path, data: bytes) -> None:
    original_read = Path.read_bytes

    def read_bytes(self: Path) -> bytes:
        return data if self == path else original_read(self)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)


def test_complete_catalog_validates_without_the_reference_pdf_or_data_modules():
    assert assets.validate_catalog() is None
    assert len(MANIFEST["packshots"]) == 34
    assert len(MANIFEST["artwork"]) == 16
    assert MANIFEST["source_document"]["sha256"] == (
        "b466cd4f751b8d8064f56ad65d6f6430ff73bdefc219ad6f053de541fbbee5fe"
    )
    assert MANIFEST["review"]["unresolved_packshots"] == []


@pytest.mark.parametrize(
    ("kind", "entry"), ALL_ENTRIES,
    ids=[entry.get("canonical_sku", entry.get("name")) for _, entry in ALL_ENTRIES],
)
def test_every_registered_asset_matches_its_hash_dimensions_and_exact_resolver(kind, entry):
    path = entry_path(entry)
    assert hashlib.sha256(path.read_bytes()).hexdigest() == entry["sha256"]
    with Image.open(path) as image:
        image.load()
        assert image.format == "PNG"
        assert image.size == (entry["width"], entry["height"])
        assert image.mode == entry["mode"]
        assert hashlib.sha256(image.tobytes()).hexdigest() == entry["pixel_sha256"]
        if kind == "packshots":
            assert image.mode == "RGBA"
            # The actual PDF masks are 82% opaque; only Cherry uses full opacity.
            maximum_alpha = 255 if entry["canonical_sku"] == "BRANDA ENERGY CHERRY 500ML" else 209
            assert image.getchannel("A").getextrema() == (0, maximum_alpha)
            assert max(image.size) <= 480
            assert path.stat().st_size < 150_000
    if kind == "packshots":
        assert assets.resolve_packshot_path(entry["canonical_sku"]) == path
        assert assets.canonical_sku_name(entry["canonical_sku"]) == entry["canonical_sku"]
    else:
        assert assets.artwork_path(entry["name"]) == path


def test_pixel_reviewed_sku_mapping_cannot_drift_with_manifest_filename_changes():
    identities = "\n".join(
        f"{entry['canonical_sku']}|{entry['pixel_sha256']}|"
        f"{entry['provenance']['page']}|{entry['provenance']['xref']}|{entry['provenance']['smask_xref']}"
        for entry in MANIFEST["packshots"]
    )
    assert hashlib.sha256(identities.encode("utf-8")).hexdigest() == (
        "ee1c903a3cc4cd90cdfd8aeaef20f48770f962a808dc96620d183e2e68ab6102"
    ), "Reviewed SKU-to-pixel mapping changed; inspect the labelled source contact sheets."


def test_pixel_reviewed_artwork_and_photo_order_cannot_drift():
    identities = "\n".join(f"{entry['name']}|{entry['pixel_sha256']}" for entry in MANIFEST["artwork"])
    assert hashlib.sha256(identities.encode("utf-8")).hexdigest() == (
        "4361aa3d70da63b9140624547a40e7d241311b9b5a14c0818309c71a95cb8c57"
    )


@pytest.mark.parametrize(("alias", "canonical", "xref", "side", "pixel_hash"), (
    ("icon_coverage", "coverage_icon", 25, 259, "a6163fecb181e1f32ea75472a01a74e2fcd53e0454d633f8af5883f00f976a50"),
    ("icon_space", "space_icon", 27, 250, "02cb99904090a0893a082f7b76021b9d63d849c23ca8842edbd35df54bf8785c"),
    ("icon_distribution", "distribution_icon", 29, 236, "fe375ecaf5ff5edc99829f083a158568ee3436b8a3a681b6013a44e9c0b15b4a"),
    ("icon_cases", "cases_icon", 31, 206, "72749746188e3c6d4308bdf3562d491f665bc95e40fcff6e363e8e8206f11846"),
))
def test_summary_icon_names_resolve_exact_page_2_images_without_metric_text(alias, canonical, xref, side, pixel_hash):
    path = assets.artwork_path(alias)
    assert path == assets.artwork_path(canonical)
    assert MANIFEST["artwork_aliases"][alias] == canonical
    entry = next(entry for entry in MANIFEST["artwork"] if entry["name"] == canonical)
    assert entry["provenance"]["page"] == 2
    assert entry["provenance"]["xref"] == xref
    assert entry["provenance"]["smask_xref"] == xref + 1
    assert entry["provenance"]["method"] == "embedded-image"
    assert entry["provenance"]["crop_points"] is None
    with Image.open(path) as image:
        assert image.mode == "RGBA"
        assert image.size == (side, side)
        assert image.getchannel("A").getextrema() == (0, 255)
        assert hashlib.sha256(image.tobytes()).hexdigest() == pixel_hash


def test_summary_icon_alias_cannot_be_redirected_to_another_icon(manifest):
    manifest["artwork_aliases"]["icon_coverage"] = "space_icon"
    with pytest.raises(assets.AssetCatalogIdentityError, match="exact reviewed source artwork"):
        assets.artwork_path("icon_coverage")


def test_summary_icon_alias_reports_missing_original_instead_of_falling_back(manifest):
    entry = next(entry for entry in manifest["artwork"] if entry["name"] == "coverage_icon")
    entry["file"] = "artwork\\missing-reviewed-coverage-icon.png"
    with pytest.raises(assets.AssetCatalogFileError, match="registered asset is missing"):
        assets.artwork_path("icon_coverage")


@pytest.mark.parametrize(("alias", "canonical", "filename"), ALIASES)
def test_only_explicit_source_name_aliases_resolve_to_the_reviewed_image(alias, canonical, filename):
    assert assets.canonical_sku_name(alias) == canonical
    assert assets.resolve_packshot_path(alias) == assets.resolve_packshot_path(canonical)
    assert assets.resolve_packshot_path(alias).name == filename


def test_alias_inventory_is_explicit_and_reviewed():
    actual = {
        (alias, entry["canonical_sku"])
        for entry in MANIFEST["packshots"]
        for alias in entry["aliases"]
    }
    assert actual == {(alias, canonical) for alias, canonical, _ in ALIASES}


def test_normalization_changes_only_punctuation_case_and_presentation():
    assert assets.normalize_sku_key("  BrandX—Mango / Lemonade [355ML] ") == "brand_x mango lemonade 355ml"
    assert assets.resolve_packshot_path(" brand_x—mango-lemonade [355ML] ") == (
        assets.resolve_packshot_path("BRAND_X MANGO LEMONADE 355ML")
    )
    assert assets.normalize_sku_key("BRANDA ZERO MANDRIN 500ML") != (
        assets.normalize_sku_key("BRANDA ZERO MANDARIN 500ML")
    )
    assert assets.normalize_sku_key("BRANDA ZERO ORIGINAL 380ML380ML") != (
        assets.normalize_sku_key("BRANDA ZERO ORIGINAL 380ML")
    )


@pytest.mark.parametrize("sku", (
    "",
    "BRANDA ENERGY ORANGE 330ML",
    "BRANDA ENERGY ORANGE 500ML",
    "BRANDA ENERGY ORIGINAL CAN 380ML (PMP/NON FLASHED)",
    "BRANDA SPORT FRUIT PUNCH 500ML",
    "BRANDA SPORT ORANGE 750ML",
    "BRANDA ZERO MANDARIN 380ML",
    "BRANDA ZERO GRAFRUITY 500ML",
    "BRANDA ZERO ORIGINAL 500ML500ML",
    "BRANDB BLACKCURRANT 250ML",
    "BRANDB BLACKCURRANT TETRA CARTON 500ML",
    "BRANDB PINEAPPLE 500ML",
    "BRAND_X MANGO LEMONADE 330ML",
    "BRAND_X RASPBERRY PEACH 355ML MULTIPACK",
    "BRANDD ORANGE 330ML",
    "BRANDD LEMON 500ML",
    "BRANDA WILD BERRY 500ML NON FLASHED",
))
def test_unknown_flavor_size_container_or_unreviewed_alias_never_falls_back(sku):
    assert assets.resolve_packshot_path(sku) is None
    assert assets.canonical_sku_name(sku) is None


@pytest.mark.parametrize(("sku", "filename"), (
    ("BRANDA ENERGY ORANGE 500ML (PMP/NON FLASHED)", "energy-orange-500ml.png"),
    ("BRANDA ENERGY ORIGINAL 380ML", "energy-original-380ml.png"),
    ("BRANDA ENERGY ORIGINAL CAN 330ML (PMP/NON FLASHED)", "energy-original-can-330ml.png"),
    ("BRANDA SPORT ORANGE 750ML PMP \u20ac2.50", "sport-orange-750ml.png"),
    ("BRANDB BLACKCURRANT TETRA CARTON 250ML", "brandb-blackcurrant-carton-250ml.png"),
    ("BRANDA ENERGY CHERRY 500ML", "energy-cherry-500ml.png"),
))
def test_previously_mislabeled_or_missing_skus_use_reviewed_pdf_pixels(sku, filename):
    path = assets.resolve_packshot_path(sku)
    assert path.name == filename
    assert path.parent == assets.CATALOG_PATH.parent / "packshots"
    assert "Digital Assets" not in str(path)


def test_sport_uses_one_consistent_set_from_retained_page_9():
    entries = [entry for entry in MANIFEST["packshots"] if entry["provenance"]["page"] in (9, 10)]
    assert [entry["provenance"]["xref"] for entry in entries] == [479, 481]
    assert all(entry["provenance"]["page"] == 9 for entry in entries)
    assert MANIFEST["review"]["sport_duplicate"] == {"retained_source_page": 9, "omitted_source_page": 10}


def test_region_map_is_transparent_isolated_geography_not_a_frozen_metric_slide():
    entry = next(entry for entry in MANIFEST["artwork"] if entry["name"] == "region_map")
    source = entry["provenance"]
    assert source["method"] == "isolated-vector-map"
    assert source["page"] == 3
    assert len(source["vector_sequences"]) == 32
    assert source["crop_points"] == [325, 123, 685, 488]
    with Image.open(assets.artwork_path("region_map")) as image:
        assert image.size == (1080, 1095)
        assert image.mode == "RGBA"
        alpha = image.getchannel("A")
        assert alpha.getextrema() == (0, 255)
        assert all(alpha.getpixel(point) == 0 for point in (
            (0, 0), (image.width - 1, 0), (0, image.height - 1), (image.width - 1, image.height - 1),
        ))


def test_background_removes_unused_template_placeholders_without_touching_edges():
    entry = next(entry for entry in MANIFEST["artwork"] if entry["name"] == "background")
    assert entry["provenance"]["method"] == "embedded-image-cleaned"
    with Image.open(assets.artwork_path("background")) as image:
        sample = image.getpixel(tuple(entry["provenance"]["fill_sample_pixel"]))
        cleaned = image.crop(tuple(entry["provenance"]["cleanup_pixel_bounds"]))
        assert cleaned.getextrema() == tuple((channel, channel) for channel in sample)
        assert image.getpixel((image.width - 1, 900)) != sample


@pytest.mark.parametrize(("lookup", "canonical", "xref", "pages", "size", "pixel_hash"), (
    (
        "background_summary", "summary_background", 19, [2, 22, 24], (1536, 864),
        "50b3065047ccc8f255343e353dc261d4ee1dd6ac2d1d5065990b620b2c454a13",
    ),
    (
        "background", "background", 42, list(range(3, 22)), (2666, 1499),
        "c5e6a61c6c3a6b6aca024f42dcd8a68c928c87888665a85709499acb3a0acb93",
    ),
))
def test_background_variants_match_their_exact_clean_pdf_masters(lookup, canonical, xref, pages, size, pixel_hash):
    path = assets.artwork_path(lookup)
    assert path == assets.artwork_path(canonical)
    entry = next(entry for entry in MANIFEST["artwork"] if entry["name"] == canonical)
    assert entry["provenance"]["xref"] == xref
    assert entry["provenance"]["reference_pages"] == pages
    assert entry["provenance"]["crop_points"] is None
    assert entry["provenance"]["method"] in ("embedded-image", "embedded-image-cleaned")
    with Image.open(path) as image:
        assert image.size == size
        assert hashlib.sha256(image.tobytes()).hexdigest() == pixel_hash


def test_summary_and_trend_backgrounds_are_not_one_shared_approximation():
    summary = assets.artwork_path("background_summary")
    trend = assets.artwork_path("background")
    assert summary != trend
    assert hashlib.sha256(summary.read_bytes()).hexdigest() != hashlib.sha256(trend.read_bytes()).hexdigest()


def test_summary_background_alias_cannot_be_redirected_to_the_edge_master(manifest):
    manifest["artwork_aliases"]["background_summary"] = "background"
    with pytest.raises(assets.AssetCatalogIdentityError, match="exact reviewed source artwork"):
        assets.artwork_path("background_summary")


def test_missing_summary_master_never_falls_back_to_the_trend_background(manifest):
    entry = next(entry for entry in manifest["artwork"] if entry["name"] == "summary_background")
    entry["file"] = "artwork\\missing-reviewed-summary-master.png"
    with pytest.raises(assets.AssetCatalogFileError, match="registered asset is missing"):
        assets.artwork_path("background_summary")


def test_background_master_source_page_assignments_are_validated(manifest):
    entry = next(entry for entry in manifest["artwork"] if entry["name"] == "summary_background")
    entry["provenance"]["reference_pages"] = [3, 5, 6]
    with pytest.raises(assets.AssetCatalogIdentityError, match="incorrect reference page assignments"):
        assets.validate_catalog()


def test_photos_are_original_individual_images_in_reference_row_major_order():
    entries = [entry for entry in MANIFEST["artwork"] if entry["name"].startswith("activation_photo_")]
    assert [entry["provenance"]["xref"] for entry in entries] == [1474, 1480, 1481, 1493, 1477, 1492, 1484, 1487]
    assert [(entry["provenance"]["row"], entry["provenance"]["column"]) for entry in entries] == [
        (row, column) for row in (1, 2) for column in (1, 2, 3, 4)
    ]
    assert all(entry["provenance"]["page"] == 23 for entry in entries)
    assert all(entry["provenance"]["method"] == "embedded-image" for entry in entries)
    assert all(entry["height"] == 511 for entry in entries)
    assert [entry["width"] for entry in entries] == [400, 400, 400, 400, 400, 400, 333, 400]
    assert all(entry["provenance"]["xref"] != 1353 for _, entry in ALL_ENTRIES)


def test_core_range_transcription_is_cumulative_14_plus_11_plus_6():
    rows = MANIFEST["core_range_reference"]["rows"]
    assert [sum(map(len, rows[size])) for size in ("8ft", "12ft", "16ft+")] == [14, 11, 6]
    assert rows["12ft"][0][-2:] == ["BRAND_X RASPBERRY PEACH 355ML", "BRAND_X MANGO LEMONADE 355ML"]
    assert rows["12ft"][1][0] == "BRAND_X STRAWBERRY WATERMELON 355ML"
    assert rows["12ft"][1][-2:] == ["BRAND_X KIWI GUAVA 355ML", "BRANDA ENERGY CHERRY 500ML"]
    names = [sku for group in rows.values() for row in group for sku in row]
    assert len(set(names)) == 31


def test_registered_missing_packshot_raises_instead_of_falling_back(manifest):
    entry = manifest["packshots"][0]
    entry["file"] = "packshots\\missing-reviewed-packshot.png"
    with pytest.raises(assets.AssetCatalogFileError, match="registered asset is missing"):
        assets.resolve_packshot_path(entry["canonical_sku"])


def test_registered_missing_artwork_raises_instead_of_returning_none(manifest):
    manifest["artwork"][0]["file"] = "artwork\\missing-reviewed-background.png"
    with pytest.raises(assets.AssetCatalogFileError, match="registered asset is missing"):
        assets.artwork_path("background")


@pytest.mark.parametrize("kind", ("packshots", "artwork"))
def test_file_modified_after_a_successful_lookup_is_not_hidden_by_caching(monkeypatch, kind):
    entry = MANIFEST[kind][0]
    identity = entry["canonical_sku"] if kind == "packshots" else entry["name"]
    resolver = assets.resolve_packshot_path if kind == "packshots" else assets.artwork_path
    path = resolver(identity)
    inject_file_bytes(monkeypatch, path, path.read_bytes() + b"changed after lookup")
    with pytest.raises(assets.AssetCatalogHashError, match="SHA-256 mismatch"):
        resolver(identity)
    with pytest.raises(assets.AssetCatalogHashError, match="SHA-256 mismatch"):
        assets.validate_catalog()


def test_corrupt_file_is_rejected_even_when_its_declared_file_hash_is_updated(monkeypatch, manifest):
    entry = manifest["packshots"][0]
    data = b"not a PNG image"
    entry["sha256"] = hashlib.sha256(data).hexdigest()
    inject_file_bytes(monkeypatch, entry_path(entry), data)
    with pytest.raises(assets.AssetCatalogFileError, match="not a valid PNG"):
        assets.resolve_packshot_path(entry["canonical_sku"])


@pytest.mark.parametrize(("field", "change"), (("width", 1), ("height", 1), ("mode", "RGBA")))
def test_dimensions_and_mode_are_validated_against_the_decoded_file(manifest, field, change):
    entry = manifest["artwork"][0]
    entry[field] = entry[field] + change if isinstance(change, int) else change
    with pytest.raises(assets.AssetCatalogFileError, match="format/mode/dimensions"):
        assets.artwork_path("background")


def test_unreviewed_alias_for_another_size_fails_identity_validation(manifest):
    entry = next(entry for entry in manifest["packshots"] if entry["aliases"])
    entry["aliases"].append("BRANDA ZERO MANDARIN 380ML")
    with pytest.raises(assets.AssetCatalogIdentityError, match="identity fingerprint mismatch"):
        assets.validate_catalog()


def test_relabeling_and_rehashing_a_wrong_flavor_cannot_bypass_the_review(manifest):
    first, second = manifest["packshots"][:2]
    for field in ("file", "sha256", "pixel_sha256", "width", "height"):
        first[field], second[field] = second[field], first[field]
    with pytest.raises(assets.AssetCatalogIdentityError, match="identity fingerprint mismatch"):
        assets.validate_catalog()


def test_two_skus_cannot_claim_the_same_packshot(manifest):
    first, second = manifest["packshots"][:2]
    second["file"] = first["file"]
    second["pixel_sha256"] = first["pixel_sha256"]
    with pytest.raises(assets.AssetCatalogIdentityError, match="already owns this packshot"):
        assets.validate_catalog()


def test_punctuation_case_alias_collisions_are_reported(manifest):
    first, second = manifest["packshots"][:2]
    second["aliases"].append(first["canonical_sku"].lower().replace(" ", "-"))
    with pytest.raises(assets.AssetCatalogIdentityError, match="conflicting SKU/alias"):
        assets.validate_catalog()


@pytest.mark.parametrize("mutation", ("chart_title", "source_hash", "review_status", "page_10", "alpha", "duplicate_xref"))
def test_inconsistent_identity_provenance_is_rejected(manifest, mutation):
    entry = manifest["packshots"][0]
    if mutation == "chart_title":
        entry["provenance"]["chart_title"] = "Different product"
    elif mutation == "source_hash":
        manifest["source_document"]["sha256"] = "0" * 64
    elif mutation == "review_status":
        manifest["review"]["status"] = "pending"
    elif mutation == "page_10":
        entry["provenance"]["page"] = 10
    elif mutation == "alpha":
        entry["mode"] = "RGB"
    elif mutation == "duplicate_xref":
        manifest["packshots"][1]["provenance"]["xref"] = entry["provenance"]["xref"]
    with pytest.raises(assets.AssetCatalogIdentityError):
        assets.validate_catalog()


@pytest.mark.parametrize("mutation", ("schema_version", "missing_sku", "missing_artwork", "bad_hash", "bad_dimensions", "bad_aliases"))
def test_malformed_or_incomplete_manifest_is_rejected(manifest, mutation):
    if mutation == "schema_version":
        manifest["schema_version"] = 2
    elif mutation == "missing_sku":
        manifest["packshots"].pop()
    elif mutation == "missing_artwork":
        manifest["artwork"].pop()
    elif mutation == "bad_hash":
        manifest["packshots"][0]["sha256"] = "not a hash"
    elif mutation == "bad_dimensions":
        manifest["packshots"][0]["height"] = 0
    elif mutation == "bad_aliases":
        manifest["packshots"][0]["aliases"] = "not a list"
    with pytest.raises(assets.AssetCatalogSchemaError):
        assets.validate_catalog()


@pytest.mark.parametrize("relative", (
    "..\\..\\export_pdf.py",
    "packshots\\..\\other.png",
    "C:\\outside\\image.png",
    "\\\\server\\share\\image.png",
    "packshots\\image.png:alternate",
    "packshots\\image.jpg",
))
def test_catalog_file_paths_cannot_escape_or_reference_unreviewed_formats(manifest, relative):
    manifest["packshots"][0]["file"] = relative
    with pytest.raises(assets.AssetCatalogSchemaError, match="PNG directly inside"):
        assets.validate_catalog()


@pytest.mark.parametrize("payload", (b"{invalid json}", b"\xff", b'{"schema_version":1,"schema_version":2}'))
def test_invalid_or_duplicate_key_json_is_reported(monkeypatch, payload):
    inject_file_bytes(monkeypatch, assets.CATALOG_PATH, payload)
    with pytest.raises(assets.AssetCatalogSchemaError):
        assets.validate_catalog()


def test_missing_manifest_is_an_error_not_an_empty_catalog(monkeypatch):
    monkeypatch.setattr(assets, "CATALOG_PATH", assets.CATALOG_PATH.with_name("missing-manifest-for-test.json"))
    with pytest.raises(assets.AssetCatalogFileError, match="Cannot read reviewed asset manifest"):
        assets.resolve_packshot_path("BRANDA ENERGY ORANGE 380ML")


def test_lookup_is_relative_to_the_canonical_module_not_the_process_directory(monkeypatch):
    expected = assets.resolve_packshot_path("BRANDA ENERGY ORANGE 380ML")
    monkeypatch.chdir(assets.CATALOG_PATH.parent)
    assert assets.resolve_packshot_path("BRANDA ENERGY ORANGE 380ML") == expected


def test_unknown_artwork_has_no_slide_or_nearest_name_fallback():
    assert assets.artwork_path("activation_photo_9") is None
    assert assets.artwork_path("weekly_summary_slide") is None
    assert assets.artwork_path("core_range_slide") is None
    assert assets.artwork_path("BACKGROUND") == assets.artwork_path("background")


@pytest.mark.parametrize("invalid", (None, 123, ["BRAND_X MANGO LEMONADE 355ML"]))
def test_non_string_identities_are_explicit_errors(invalid):
    with pytest.raises(TypeError, match="SKU identity must be a string"):
        assets.resolve_packshot_path(invalid)
    with pytest.raises(TypeError, match="Artwork identity must be a string"):
        assets.artwork_path(invalid)


def test_78_warm_lookups_do_not_revalidate_or_resolve_the_catalog(monkeypatch):
    builds = Mock(wraps=assets._build_catalog)
    parses = Mock(wraps=assets._read_manifest_document)
    checks = Mock(wraps=assets._check_entry)
    paths = Mock(wraps=assets._asset_path)
    monkeypatch.setattr(assets, "_build_catalog", builds)
    monkeypatch.setattr(assets, "_read_manifest_document", parses)
    monkeypatch.setattr(assets, "_check_entry", checks)
    monkeypatch.setattr(assets, "_asset_path", paths)
    original_resolve = Path.resolve
    counts = {"resolve": 0, "asset_reads": 0}

    def resolve(self, *args, **kwargs):
        counts["resolve"] += 1
        return original_resolve(self, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", resolve)
    assets.validate_catalog()
    assert builds.call_count == parses.call_count == 1
    assert checks.call_count == paths.call_count == 50
    assert counts["resolve"] == 51
    for spy in (builds, parses, checks, paths):
        spy.reset_mock()
    counts["resolve"] = 0
    original_read = Path.read_bytes

    def read_bytes(self):
        if self.suffix == ".png":
            counts["asset_reads"] += 1
        return original_read(self)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    requests = [
        (kind, entry["canonical_sku"] if kind == "packshots" else entry["name"])
        for kind, entry in ALL_ENTRIES
    ]
    for kind, identity in (requests * 2)[:78]:
        resolver = assets.resolve_packshot_path if kind == "packshots" else assets.artwork_path
        assert resolver(identity) is not None
    assert builds.call_count == parses.call_count == checks.call_count == paths.call_count == 0
    assert counts == {"resolve": 0, "asset_reads": 78}


@pytest.mark.parametrize("changed", ("manifest", "asset", "directory", "ancestor"))
def test_filesystem_signature_change_revalidates_the_index_once(monkeypatch, changed):
    target = {
        "manifest": assets.CATALOG_PATH,
        "asset": entry_path(MANIFEST["packshots"][-1]),
        "directory": assets.CATALOG_PATH.parent / "packshots",
        "ancestor": assets.CATALOG_PATH.parent.parent,
    }[changed]
    original_signature = assets._file_signature
    epoch = [0]

    def signature(path):
        result = original_signature(path)
        return (result, epoch[0]) if path == target else result

    monkeypatch.setattr(assets, "_file_signature", signature)
    builds = Mock(wraps=assets._build_catalog)
    monkeypatch.setattr(assets, "_build_catalog", builds)
    sku = MANIFEST["packshots"][0]["canonical_sku"]
    expected = assets.resolve_packshot_path(sku)
    assert builds.call_count == 1
    epoch[0] = 1
    assert assets.resolve_packshot_path(sku) == expected
    assert builds.call_count == 2
    for _ in range(4):
        assert assets.resolve_packshot_path(sku) == expected
    assert builds.call_count == 2


def test_cached_relabel_and_rehash_is_rejected_even_with_unchanged_filesystem_signatures(manifest):
    first, second = manifest["packshots"][:2]
    expected = assets.resolve_packshot_path(first["canonical_sku"])
    watched = assets._CATALOG_CACHE.watched_paths
    signature = assets._filesystem_signature(watched)
    for field in ("file", "sha256", "pixel_sha256", "width", "height"):
        first[field], second[field] = second[field], first[field]
    assert assets._filesystem_signature(watched) == signature
    with pytest.raises(assets.AssetCatalogIdentityError, match="identity fingerprint mismatch"):
        assets.resolve_packshot_path(first["canonical_sku"])
    assert assets._CATALOG_CACHE is None
    for field in ("file", "sha256", "pixel_sha256", "width", "height"):
        first[field], second[field] = second[field], first[field]
    assert assets.resolve_packshot_path(first["canonical_sku"]) == expected


def test_cached_asset_still_hashes_same_size_modified_bytes(monkeypatch):
    sku = MANIFEST["packshots"][0]["canonical_sku"]
    path = assets.resolve_packshot_path(sku)
    signature = assets._filesystem_signature(assets._CATALOG_CACHE.watched_paths)
    original = path.read_bytes()
    modified = original[:-1] + bytes([original[-1] ^ 1])
    assert len(modified) == len(original)
    inject_file_bytes(monkeypatch, path, modified)
    assert assets._filesystem_signature(assets._CATALOG_CACHE.watched_paths) == signature
    with pytest.raises(assets.AssetCatalogHashError, match="SHA-256 mismatch"):
        assets.resolve_packshot_path(sku)


def test_cached_asset_still_reports_a_missing_file_on_read(monkeypatch):
    path = assets.artwork_path("background_summary")
    original_read = Path.read_bytes

    def read_bytes(self):
        if self == path:
            raise FileNotFoundError("Removed after the cached filesystem check")
        return original_read(self)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    with pytest.raises(assets.AssetCatalogFileError, match="registered asset is missing"):
        assets.artwork_path("background_summary")


def test_changed_unrequested_asset_path_is_rechecked_for_catalog_escape(monkeypatch):
    sku = MANIFEST["packshots"][0]["canonical_sku"]
    assets.resolve_packshot_path(sku)
    target = entry_path(MANIFEST["packshots"][-1])
    original_signature = assets._file_signature

    def signature(path):
        result = original_signature(path)
        return (result, "retargeted") if path == target else result

    monkeypatch.setattr(assets, "_file_signature", signature)
    original_resolve = Path.resolve

    def resolve(self, *args, **kwargs):
        if self == target:
            return assets.CATALOG_PATH.parent.parent / "outside-reviewed-catalog.png"
        return original_resolve(self, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", resolve)
    with pytest.raises(assets.AssetCatalogSchemaError, match="escapes the reviewed catalog"):
        assets.resolve_packshot_path(sku)


def test_filesystem_change_during_validation_does_not_populate_the_cache(monkeypatch):
    target = entry_path(MANIFEST["packshots"][0])
    original_signature = assets._file_signature
    epoch = [0]

    def signature(path):
        result = original_signature(path)
        return (result, epoch[0]) if path == target else result

    monkeypatch.setattr(assets, "_file_signature", signature)
    original_build = assets._build_catalog

    def build(document):
        result = original_build(document)
        if epoch[0] == 0:
            epoch[0] = 1
        return result

    monkeypatch.setattr(assets, "_build_catalog", build)
    with pytest.raises(assets.AssetCatalogFileError, match="changed during validation"):
        assets.resolve_packshot_path(MANIFEST["packshots"][0]["canonical_sku"])
    assert assets._CATALOG_CACHE is None
    assert assets.resolve_packshot_path(MANIFEST["packshots"][0]["canonical_sku"]) == target


@pytest.mark.parametrize(("mode", "attributes"), (
    (stat.S_IFLNK, 0),
    (stat.S_IFDIR, stat.FILE_ATTRIBUTE_REPARSE_POINT),
))
def test_link_target_text_is_part_of_the_signature_even_with_identical_stat_metadata(monkeypatch, mode, attributes):
    path = assets.CATALOG_PATH.parent / "packshots" / "signature-only-link.png"
    link_info = SimpleNamespace(st_mode=mode, st_file_attributes=attributes, st_ino=100, st_mtime_ns=10)
    target_info = SimpleNamespace(st_mode=stat.S_IFREG, st_file_attributes=0, st_ino=101, st_mtime_ns=10)
    target = [Path("original-target.png")]
    original_stat = Path.stat
    original_readlink = Path.readlink

    def file_stat(self, *, follow_symlinks=True):
        if self == path:
            return target_info if follow_symlinks else link_info
        return original_stat(self, follow_symlinks=follow_symlinks)

    def readlink(self):
        return target[0] if self == path else original_readlink(self)

    monkeypatch.setattr(Path, "stat", file_stat)
    monkeypatch.setattr(Path, "readlink", readlink)
    before = assets._file_signature(path)
    target[0] = Path("retargeted-with-preserved-timestamps.png")
    after = assets._file_signature(path)
    assert before[:2] == after[:2]
    assert before != after


def test_dangling_link_signature_preserves_link_identity_and_target(monkeypatch):
    path = assets.CATALOG_PATH.parent / "packshots" / "signature-only-missing.png"
    link_info = SimpleNamespace(st_mode=stat.S_IFLNK, st_file_attributes=0, st_ino=100, st_mtime_ns=10)
    state = {"exists": False, "target": Path("missing-inside.png")}
    original_stat = Path.stat
    original_readlink = Path.readlink

    def file_stat(self, *, follow_symlinks=True):
        if self == path:
            if state["exists"] and not follow_symlinks:
                return link_info
            raise FileNotFoundError(2, "Missing signature target")
        return original_stat(self, follow_symlinks=follow_symlinks)

    def readlink(self):
        return state["target"] if self == path else original_readlink(self)

    monkeypatch.setattr(Path, "stat", file_stat)
    monkeypatch.setattr(Path, "readlink", readlink)
    missing = assets._file_signature(path)
    state["exists"] = True
    dangling = assets._file_signature(path)
    assert dangling != missing
    state["target"] = Path("..\\..\\missing-outside.png")
    assert assets._file_signature(path) != dangling
