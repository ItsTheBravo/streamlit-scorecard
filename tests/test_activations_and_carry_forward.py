from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import carry_forward
import data_layer
import sql_source
from data_layer import DashboardFilters, PowerBIConfig

CONFIG = PowerBIConfig(workspace_id="workspace", core_dataset_id="distribution", reference_profile="impulse-w37")
WEEK_PERIODS = {f"W{week} 2026": ("P9 2026" if week <= 37 else "P10 2026") for week in range(30, 46)}
NEW_MODEL = data_layer.availability_source.DEFAULT_AVAILABILITY_DATASET_ID


@pytest.fixture
def calendar(monkeypatch):
    monkeypatch.setattr(data_layer, "_current_week_label", lambda: "W41 2026")
    monkeypatch.setattr(data_layer, "_report_week_periods", lambda **kwargs: dict(WEEK_PERIODS))


# --- activations: campaign POS installs ---------------------------------------------------------

FEATURES = pd.DataFrame([
    {"Activation Code": code, "Type": kind, "Feature": feature, "Year": "2026"}
    for code, kind, feature in (
        ("CEL022", "BRAND_X", "FSDU"), ("CEL023", "BRAND_X", "LAMA"), ("CEL024", "BRAND_X", "BOLLARD COVER"),
        ("POS013", "BRAND_X AMR", "FSDU"), ("ENE010", "BRANDA ZERO", "LAMA"),
    )
])
LEGACY_ACTIVATIONS = pd.DataFrame([
    {"tier": "BOLLARD", "value": 140.0, "target_value": 176.0},
    {"tier": "FSDU", "value": 122.0, "target_value": 172.0},
    {"tier": "LAMA", "value": 110.0, "target_value": 204.0},
])


def _installs() -> pd.DataFrame:
    rows = [
        ("i1", "A", "BANNERJ", date(2026, 9, 18), "CEL022 BRAND_X FSDU", "New", 1.0),           # W38: legacy counts it
        ("i2", "A", "BANNERJ", date(2026, 9, 22), "CEL022 BRAND_X FSDU", "New", 2.0),
        ("i3", "B", "RETAILERC", date(2026, 9, 23), "CEL023 BRAND_X LAMA", "New", 1.0),
        ("i4", "B", "RETAILERC", date(2026, 9, 30), "CEL022 BRAND_X FSDU", "Maintained", 1.0),  # already counted
        ("i5", "C", "RETAILER_A", date(2026, 9, 30), "CEL024 BRAND_X BOLLARD COVER", "New", 1.0),  # Grocery store
        ("i6", "A", "BANNERJ", date(2026, 10, 1), "ENE010 BRANDA ZERO LAMA", "New", 1.0),     # another campaign
        ("i7", "D", "BANNERL", date(2026, 10, 6), "CEL024 BRAND_X BOLLARD COVER", "New", 1.0),  # after the report week
        ("i8", "D", "BANNERL", date(2026, 10, 2), "CEL024 BRAND_X BOLLARD COVER", None, 1.0),   # no flag: an install
    ]
    names = {
        "A": "BANNERJ BROOKFIELD , MAIN STREET , WICKLOW", "B": "RETAILERC ASHGROVE , CORK",
        "C": "RETAILER_A STORES ALDERFORD , DUBLIN", "D": "BANNERL QUILL'S BEECHMONT , HARBOUR ST , CORK",
    }
    return pd.DataFrame([
        {"visit_id": visit, "store_id": store, "store": names[store], "badge": badge, "lr_code": "NA",
         "start_datetime": pd.Timestamp(day), "visit_date": day, "compliance_id": f"c-{visit}", "item": item,
         "code": sql_source.pos_item_code(item), "new_maintained": flag, "installed": count,
         "photo_link": f"https://rm.blob.core.windows.net/photos/{visit}.jpg"}
        for visit, store, badge, day, item, flag, count in rows
    ])


def _activation_rows(monkeypatch, week: str = "W40 2026") -> tuple[pd.DataFrame, list[DashboardFilters]]:
    legacy_calls: list[DashboardFilters] = []

    def legacy(**kwargs):
        legacy_calls.append(kwargs["filters"])
        return LEGACY_ACTIVATIONS.copy()

    monkeypatch.setattr(data_layer, "_activations_rows", legacy)
    monkeypatch.setattr(data_layer, "_execute_metadata_query", lambda **kwargs: FEATURES.copy())
    monkeypatch.setattr(sql_source, "load_pos_placements", lambda *args, **kwargs: _installs())
    monkeypatch.setattr(data_layer, "_legacy_activation_photos", lambda **kwargs: pd.DataFrame({
        "code": ["CEL022", "CEL024"], "date": [date(2026, 9, 1), date(2026, 9, 10)],
        "url": ["https://legacy.blob.core.windows.net/a/l1.jpg", "https://legacy.blob.core.windows.net/a/l2.jpg"],
        "store_id": ["S0001IMPULSE", "S0002IMPULSE"],
    }))
    # Legacy photo captions come from the journey plan (PFS ref = legacy store key minus the team).
    monkeypatch.setattr(data_layer, "_universe_store_names", lambda config, channel: {
        "S0001": ("RetailerB", "RETAILERB MILLBROOK"), "S0002": ("RetailerC", "RETAILERC CASTLEBROOK , MAIN ST"),
    })
    monkeypatch.setattr(data_layer, "_activation_photo_path", lambda url: Path("cache") / url.rsplit("/", 1)[-1])
    rows = data_layer._hybrid_activations_rows(
        access_token="t", config=CONFIG, filters=DashboardFilters(week=(week,)), channel_name="Convenience",
    )
    return rows, legacy_calls


def test_pos_item_codes_come_from_the_item_name() -> None:
    assert sql_source.pos_item_code("CEL022 BRAND_X FSDU") == "CEL022"
    assert sql_source.pos_item_code("ENE003 Energy Stacker Impulse") == "ENE003"
    assert sql_source.pos_item_code("BrandX Totem") is None
    assert "'POS Placement (ROI)'" in sql_source.pos_placements_sql()
    assert "f_POSPlacements" in sql_source.dataflow_sql("f_POSPlacements")


def test_activations_are_campaign_to_date_legacy_then_field_system_new_installs(monkeypatch, calendar) -> None:
    rows, legacy_calls = _activation_rows(monkeypatch)
    # Legacy W1-W38, then Field System W39-W40 new installs: Maintained, Grocery, other campaigns and
    # installs after the report week are not counted.
    assert dict(zip(rows["tier"], rows["value"])) == {"BOLLARD": 141.0, "FSDU": 124.0, "LAMA": 111.0}
    assert dict(zip(rows["tier"], rows["target_value"])) == {"BOLLARD": 176.0, "FSDU": 172.0, "LAMA": 204.0}
    assert legacy_calls[0].week == tuple(f"W{week} 2026" for week in range(1, 39)) and legacy_calls[0].period == ()
    assert set(rows["window_label"]) == {"Campaign to date (W36\u2013W40)"}
    assert set(rows["campaign"]) == {"BRAND_X"} and set(rows["period"]) == {"W40 2026"}
    assert "POS Placement (ROI) new installs" in rows["source"].iloc[0]
    # Newest first, taking turns across types; legacy photos top up the bank.
    assert rows["photo_paths"].iloc[0].split("|") == [
        str(Path("cache") / name) for name in ("i8.jpg", "i3.jpg", "i2.jpg", "l2.jpg", "l1.jpg")
    ]
    # Each photo is captioned with the store's banner and place (legacy stores via the journey plan).
    assert rows["photo_labels"].iloc[0].split("|") == [
        "BANNERL\tQuill's Beechmont", "RETAILERC\tAshgrove", "BANNERJ\tBrookfield", "RETAILERC\tCastlebrook", "RETAILERB\tMillbrook",
    ]
    codes = [item["code"] for item in rows.attrs["source_diagnostics"]]
    assert codes == ["activations-field-system-installs", "activation-photos-partial"]
    assert "4 new units" in rows.attrs["source_diagnostics"][0]["message"]
    assert "1 maintained" in rows.attrs["source_diagnostics"][0]["message"]


def test_activations_before_the_cutover_are_legacy_campaign_to_date(monkeypatch, calendar) -> None:
    def no_sql(*args, **kwargs):
        raise AssertionError("weeks before the cutover must not read Field System installs")

    _, legacy_calls = _activation_rows(monkeypatch, week="W37 2026")
    assert legacy_calls[0].week == tuple(f"W{week} 2026" for week in range(1, 38))
    monkeypatch.setattr(sql_source, "load_pos_placements", no_sql)
    rows = data_layer._hybrid_activations_rows(
        access_token="t", config=CONFIG, filters=DashboardFilters(week=("W37 2026",)), channel_name="Convenience",
    )
    assert dict(zip(rows["tier"], rows["value"])) == {"BOLLARD": 140.0, "FSDU": 122.0, "LAMA": 110.0}
    assert set(rows["window_label"]) == {"Campaign to date (W36\u2013W37)"}
    assert "Field System" not in rows["source"].iloc[0]


def test_activation_photo_downloads_are_limited_to_blob_storage(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(data_layer, "ACTIVATION_PHOTO_CACHE_DIR", tmp_path)
    monkeypatch.setattr(data_layer.requests, "get", lambda *args, **kwargs: pytest.fail("no download expected"))
    assert data_layer._activation_photo_path("http://rm.blob.core.windows.net/photos/a.jpg") is None
    assert data_layer._activation_photo_path("https://example.com/photos/a.jpg") is None


def test_activation_page_shows_the_photo_bank_beside_the_campaign_cards(monkeypatch, calendar) -> None:
    from jinja2 import Template

    from layout_engine import compute_layout
    from scorecard_theme import theme_for_profile
    from w37_fixture import reference_frame
    from w37_rendering import W37_MACROS, special_payload

    rows, _ = _activation_rows(monkeypatch)
    payload = special_payload(rows, {"render_mode": "activation_story", "chart_type": "kpi_number", "as_of_label": "W40 2026"},
                              embed=lambda path, limit: f"data:image/jpeg;base64,{Path(path).stem}")
    assert [card["label"] for card in payload["cards"]] == ["Bollard Cover", "LAMA", "FSDU"]
    assert [(card["count"], card["target"]) for card in payload["cards"]] == [("141", "176"), ("111", "204"), ("124", "172")]
    assert payload["total"] == "376" and payload["total_rate"] == "68.1%"
    uris = [f"data:image/jpeg;base64,{name}" for name in ("i8", "i3", "i2", "l2", "l1")]
    assert [photo["uri"] for photo in payload["photos"]] == uris
    assert [(photo["banner"], photo["place"]) for photo in payload["photos"]] == [
        ("BANNERL", "Quill's Beechmont"), ("RETAILERC", "Ashgrove"), ("BANNERJ", "Brookfield"), ("RETAILERC", "Castlebrook"),
        ("RETAILERB", "Millbrook"),
    ]
    # Four stepped columns; the newest four photos run along the top.
    assert [[photo["uri"] for photo in column] for column in payload["photo_columns"]] == [
        [uris[0], uris[4]], [uris[1]], [uris[2]], [uris[3]],
    ]
    assert payload["photo_note"] == "Campaign to date (W36\u2013W40) \u00b7 Photos: latest installations"
    assert not payload["issues"]
    theme = theme_for_profile("impulse-w37")
    html = Template(W37_MACROS + "{{ activation_page(chart, theme) }}").render(chart=payload, theme=theme)
    assert html.count("<img") == 5 and html.count('class="photo-column"') == 4
    assert "of 176 target" in html and "Total Activations" in html
    assert f'style="color: {theme["badge_colors"]["RETAILERB"]}">RETAILERB<' in html and ">Millbrook<" in html
    assert f'style="color: {theme["badge_colors"]["BANNERL"]}">BANNERL<' in html
    assert "Additional Features" not in html and "W37 reference" not in html

    frame = reference_frame()
    frame = pd.concat([frame[frame["chart_group"] != "activations_type"], rows.assign(period="W37 2026")],
                      ignore_index=True)
    frame.attrs.update(reference_frame().attrs)
    pages = compute_layout(frame, selected_channel="Convenience", active_filters={"week": ["W37 2026"]},
                           reference_profile="impulse-w37")
    assert next(page for page in pages if page["kind"] == "activations")["title"] == "Activations BRAND_X"


def test_activation_page_falls_back_to_the_reference_photos_without_live_photos() -> None:
    from w37_rendering import special_payload

    rows = LEGACY_ACTIVATIONS.assign(metric="Activations Count", chart_group="activations_type")
    payload = special_payload(rows, {"render_mode": "activation_story", "chart_type": "kpi_number", "as_of_label": "W37 2026"},
                              embed=lambda path, limit: "data:image/png;base64,")
    assert len(payload["photos"]) == 8
    assert all(not photo["banner"] and not photo["place"] for photo in payload["photos"])
    assert payload["photo_note"].endswith("Campaign photographs: W37 reference (no installation photos available)")


def test_photo_captions_drop_the_banner_from_the_store_name() -> None:
    assert data_layer._photo_caption("RetailerB", "RETAILERB GLENVALE , MAIN STREET , WEXFORD") == ("RETAILERB", "Glenvale")
    assert data_layer._photo_caption("Bannere", "BANNERE BALLYMUN , DUBLIN 11") == ("BANNERE", "Ballymun")
    assert data_layer._photo_caption("Bannerk", "ASHBYS GLENVALE") == ("BANNERK", "Ashbys Glenvale")
    assert data_layer._photo_caption(None, None) == ("", "")
    assert data_layer._photo_caption(float("nan"), pd.NA) == ("", "")
    assert data_layer._photo_caption("NA", "QUILLS GLENVALE , MAIN ST") == ("", "Quills Glenvale")
    assert data_layer._pfs_ref_from_legacy_store("s0001085541IMPULSE ") == "S0001085541"
    assert data_layer._pfs_ref_from_legacy_store("S0001085541GROCERY") == "S0001085541"


def test_photo_captions_are_left_blank_when_the_labels_do_not_line_up() -> None:
    from w37_rendering import _live_activation_photos

    frame = pd.DataFrame({"photo_paths": ["a.jpg|b.jpg"], "photo_labels": ["BANNERJ\tBrookfield"]})
    assert _live_activation_photos(frame) == [("a.jpg", "", ""), ("b.jpg", "", "")]
    frame = pd.DataFrame({"photo_paths": ["a.jpg|b.jpg"], "photo_labels": ["BANNERJ\tBrookfield|\t"]})
    assert _live_activation_photos(frame) == [("a.jpg", "BANNERJ", "Brookfield"), ("b.jpg", "", "")]
    assert _live_activation_photos(pd.DataFrame({"photo_paths": ["a.jpg"]})) == [("a.jpg", "", "")]


