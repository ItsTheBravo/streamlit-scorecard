from __future__ import annotations

import base64
import sys
from io import BytesIO
from pathlib import Path

from PIL import Image
import pandas as pd
import plotly.graph_objects as go

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import export_pdf
from export_pdf import (
    MAX_EMBEDDED_IMAGE_DIMENSION_PX,
    _best_packshot_path,
    _apply_pdf_figure_layout,
    _build_pdf_pages,
    _build_periodic_summary_payload,
    _cover_logo_data_uri,
    _chunk_pages,
    _expected_chartjs_chart_count,
    collect_missing_sku_packshots,
    _expected_plotly_chart_count,
    _file_to_data_uri,
)


def test_file_to_data_uri_downscales_large_images(tmp_path: Path) -> None:
    source_path = tmp_path / "large-packshot.png"
    image = Image.new("RGBA", (2200, 2200), (45, 138, 173, 255))
    image.save(source_path, format="PNG")
    raw_encoded_length = len(base64.b64encode(source_path.read_bytes()))
    export_pdf.clear_image_cache()

    data_uri = _file_to_data_uri(str(source_path))
    assert data_uri is not None
    assert data_uri.startswith("data:image/png;base64,")

    encoded = data_uri.split(",", 1)[1]
    assert len(encoded) < raw_encoded_length

    optimized_image_bytes = base64.b64decode(encoded)
    with Image.open(BytesIO(optimized_image_bytes)) as optimized:
        assert max(optimized.size) <= MAX_EMBEDDED_IMAGE_DIMENSION_PX


def test_file_to_data_uri_preserves_large_image_when_max_dimension_disabled(tmp_path: Path) -> None:
    source_path = tmp_path / "large-cover.png"
    image = Image.new("RGBA", (2200, 2200), (12, 27, 45, 255))
    image.save(source_path, format="PNG")
    export_pdf.clear_image_cache()

    data_uri = _file_to_data_uri(str(source_path), max_dimension_px=None)
    assert data_uri is not None
    encoded = data_uri.split(",", 1)[1]
    with Image.open(BytesIO(base64.b64decode(encoded))) as optimized:
        assert optimized.size == (2200, 2200)


def test_packshot_matching_accepts_jpg_candidates(tmp_path: Path, monkeypatch) -> None:
    brandc_dir = tmp_path / "Brandc"
    brandc_dir.mkdir(parents=True, exist_ok=True)
    expected = brandc_dir / "SLSK-14420_F96517_PACKSHOT_Brandc Orange 420ml STD Sleeve.jpg"
    Image.new("RGB", (900, 900), (253, 156, 58)).save(expected, format="JPEG", quality=90)

    monkeypatch.setattr(export_pdf, "DIGITAL_ASSETS_ROOT", tmp_path)
    monkeypatch.setitem(export_pdf.PRODUCT_ASSET_FOLDERS, "Brandc", "Brandc")
    export_pdf._product_packshot_candidates.cache_clear()

    matched = _best_packshot_path("Brandc", "Brandc 420ML")
    assert matched == expected


def test_packshot_matching_requires_exact_size_and_variant(tmp_path: Path, monkeypatch) -> None:
    sport_dir = tmp_path / "Branda Sport"
    sport_dir.mkdir(parents=True, exist_ok=True)
    only_candidate = sport_dir / "F40048 Sport Orange 750ml.png"
    Image.new("RGB", (800, 800), (245, 143, 32)).save(only_candidate, format="PNG")

    monkeypatch.setattr(export_pdf, "DIGITAL_ASSETS_ROOT", tmp_path)
    monkeypatch.setitem(export_pdf.PRODUCT_ASSET_FOLDERS, "Sport", "Branda Sport")
    export_pdf._product_packshot_candidates.cache_clear()

    matched = _best_packshot_path("Sport", "Sport Orange 900ML")
    assert matched is None

    pages = [
        {
            "charts": [
                {
                    "spec": {
                        "chart_type": "line",
                        "product_name": "Sport",
                        "sku_name": "Sport Orange 900ML",
                        "filters": {
                            "chart_groups": ["distribution_sku"],
                            "products": ["Sport"],
                            "skus": ["Sport Orange 900ML"],
                        },
                    }
                }
            ]
        }
    ]
    missing = collect_missing_sku_packshots(pages=pages)
    assert missing == ["Sport | Sport Orange 900ML"]


def test_packshot_matching_ignores_price_tokens_and_pack_count(tmp_path: Path, monkeypatch) -> None:
    energy_dir = tmp_path / "Branda Energy"
    energy_dir.mkdir(parents=True, exist_ok=True)
    expected = energy_dir / "Energy Original 380ml.png"
    Image.new("RGB", (820, 820), (241, 165, 14)).save(expected, format="PNG")

    monkeypatch.setattr(export_pdf, "DIGITAL_ASSETS_ROOT", tmp_path)
    monkeypatch.setitem(export_pdf.PRODUCT_ASSET_FOLDERS, "Energy", "Branda Energy")
    export_pdf._product_packshot_candidates.cache_clear()

    matched = _best_packshot_path("Energy", "Branda Energy Original 4PK 380ML PMP €5.00")
    assert matched == expected


def test_missing_packshot_reaches_pdf_placeholder_path(tmp_path: Path, monkeypatch) -> None:
    sport_dir = tmp_path / "Branda Sport"
    sport_dir.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (800, 800), (245, 143, 32)).save(
        sport_dir / "F40048 Sport Orange 750ml.png",
        format="PNG",
    )

    monkeypatch.setattr(export_pdf, "DIGITAL_ASSETS_ROOT", tmp_path)
    monkeypatch.setitem(export_pdf.PRODUCT_ASSET_FOLDERS, "Sport", "Branda Sport")
    export_pdf._product_packshot_candidates.cache_clear()

    filtered_df = pd.DataFrame(
        [
            {
                "product": "Sport",
                "fascia": "Convenience",
                "period": "W33 2026",
                "period_label": "P8 2026",
                "metric": "Distribution %",
                "value": 0.42,
                "source": "test",
                "chart_group": "distribution_sku",
                "tier": "Tier 1",
                "sku": "Sport Orange 900ML",
                "region": None,
                "wow_delta": None,
                "wow_delta_label": None,
                "target_value": None,
            },
            {
                "product": "Sport",
                "fascia": "Convenience",
                "period": "W34 2026",
                "period_label": "P8 2026",
                "metric": "Distribution %",
                "value": 0.44,
                "source": "test",
                "chart_group": "distribution_sku",
                "tier": "Tier 1",
                "sku": "Sport Orange 900ML",
                "region": None,
                "wow_delta": None,
                "wow_delta_label": None,
                "target_value": None,
            },
        ]
    )
    pages = [
        {
            "page_id": "test-page",
            "page_number": 1,
            "title": "Sport Test",
            "subtitle": "",
            "rows": 1,
            "columns": 1,
            "charts": [
                {
                    "row": 0,
                    "col": 0,
                    "spec": {
                        "id": "sku-trend-test",
                        "title": "Sport Orange 900ML",
                        "chart_type": "line",
                        "metric": "Distribution %",
                        "aggregation": "mean",
                        "x_col": "period",
                        "series_col": None,
                        "filters": {
                            "metrics": ["Distribution %"],
                            "chart_groups": ["distribution_sku"],
                            "products": ["Sport"],
                            "skus": ["Sport Orange 900ML"],
                        },
                    },
                }
            ],
        }
    ]

    built_pages = _build_pdf_pages(filtered_df=filtered_df, pages=pages, theme=export_pdf.DEFAULT_THEME)
    assert built_pages[0]["missing_packshots"] == ["Sport | Sport Orange 900ML"]
    chart_payload = built_pages[0]["charts"][0]
    assert chart_payload["is_sku_card"] is True
    assert chart_payload["packshot_data_uri"] is None


def test_chunk_pages_preserves_order() -> None:
    items = [{"page_number": idx} for idx in range(1, 11)]
    chunks = _chunk_pages(items, chunk_size=4)

    assert [len(chunk) for chunk in chunks] == [4, 4, 2]
    assert [item["page_number"] for chunk in chunks for item in chunk] == list(range(1, 11))


def test_export_figure_layout_remains_responsive_across_pdf_and_ppt() -> None:
    figure = go.Figure()
    figure.update_layout(width=1080, height=650, autosize=False)

    _apply_pdf_figure_layout(figure, width=1080, height=650)

    assert figure.layout.autosize is True
    assert figure.layout.width is None
    assert figure.layout.height is None


def test_expected_plotly_chart_count_ignores_non_plotly_cards() -> None:
    pages = [
        {
            "charts": [
                {"plot_html": "<div class='plotly-graph-div'></div>"},
                {"kpi_html": "<div>summary</div>", "plot_html": ""},
            ]
        },
        {
            "charts": [
                {"plot_html": "<div class='plotly-graph-div'></div>", "chartjs_payload": {"labels": ["W1"], "values": [0.8]}},
                {"plot_html": "   "},
            ]
        },
    ]
    assert _expected_plotly_chart_count(pages=pages) == 2
    assert _expected_chartjs_chart_count(pages=pages) == 1


def test_periodic_summary_payload_uses_four_cards_and_share_for_space_metric() -> None:
    frame = pd.DataFrame(
        [
            {"metric": "Coverage %", "chart_group": "summary", "period": "W35 2026", "value": 0.942, "tier": None},
            {"metric": "Coverage %", "chart_group": "summary", "period": "W36 2026", "value": 0.986, "tier": None},
            {"metric": "Share of Shelf %", "chart_group": "summary", "period": "W35 2026", "value": 0.225, "tier": None},
            {"metric": "Share of Shelf %", "chart_group": "summary", "period": "W36 2026", "value": 0.228, "tier": None},
            {
                "metric": "Space %",
                "chart_group": "distribution_region_snapshot",
                "period": "W36 2026",
                "value": 0.645,
                "tier": None,
            },
            {
                "metric": "Cases Transferred",
                "chart_group": "summary",
                "period": "W35 2026",
                "value": 26179.0,
                "tier": None,
            },
            {
                "metric": "Cases Transferred",
                "chart_group": "summary",
                "period": "W36 2026",
                "value": 24462.0,
                "tier": None,
            },
            {
                "metric": "Distribution %",
                "chart_group": "distribution_tier_trend",
                "period": "W35 2026",
                "value": 0.927,
                "tier": "Tier 1",
            },
            {
                "metric": "Distribution %",
                "chart_group": "distribution_tier_trend",
                "period": "W36 2026",
                "value": 0.936,
                "tier": "Tier 1",
            },
            {
                "metric": "Distribution %",
                "chart_group": "distribution_tier_trend",
                "period": "W35 2026",
                "value": 0.745,
                "tier": "Tier 2",
            },
            {
                "metric": "Distribution %",
                "chart_group": "distribution_tier_trend",
                "period": "W36 2026",
                "value": 0.737,
                "tier": "Tier 2",
            },
            {
                "metric": "Distribution %",
                "chart_group": "distribution_tier_trend",
                "period": "W35 2026",
                "value": 0.502,
                "tier": "Tier 3",
            },
            {
                "metric": "Distribution %",
                "chart_group": "distribution_tier_trend",
                "period": "W36 2026",
                "value": 0.534,
                "tier": "Tier 3",
            },
        ]
    )

    payload = _build_periodic_summary_payload(frame)
    cards = payload["summary_cards"]
    assert len(cards) == 4
    assert [str(card["title"]) for card in cards] == [
        "Coverage",
        "Space",
        "Distribution",
        "Cases Transferred",
    ]

    space_card = cards[1]
    assert space_card["value"] == "22.8%"
    assert space_card["support_text"] == "vs Target: 25%"
    assert space_card["delta_text"] == "▲ +0.3% (prev 22.5%)"

    distribution_card = cards[2]
    assert distribution_card["kind"] == "distribution"
    assert len(distribution_card["tier_rows"]) == 3
    assert [row["value"] for row in distribution_card["tier_rows"]] == ["93.6%", "73.7%", "53.4%"]
    assert distribution_card["tier_rows"][0]["delta_text"] == "▲ +0.9% (prev 92.7%)"
    assert distribution_card["tier_rows"][1]["delta_text"] == "▼ -0.8% (prev 74.5%)"
    assert distribution_card["tier_rows"][2]["delta_text"] == "▲ +3.2% (prev 50.2%)"

    cases_card = cards[3]
    assert cases_card["value"] == "24,462"
    assert cases_card["delta_text"] == "▼ -1,717 (prev 26,179)"
    assert "activation_tiles" not in payload
    assert "call_completion_value" not in payload


def test_periodic_summary_space_excludes_retailer_a_retailer_e_for_impulse() -> None:
    frame = pd.DataFrame(
        [
            {"metric": "Coverage %", "chart_group": "summary", "period": "W35 2026", "value": 0.90, "tier": None, "fascia": "Convenience"},
            {"metric": "Coverage %", "chart_group": "summary", "period": "W36 2026", "value": 0.91, "tier": None, "fascia": "Convenience"},
            {"metric": "Cases Transferred", "chart_group": "summary", "period": "W35 2026", "value": 20000.0, "tier": None, "fascia": "Convenience"},
            {"metric": "Cases Transferred", "chart_group": "summary", "period": "W36 2026", "value": 21000.0, "tier": None, "fascia": "Convenience"},
            {"metric": "Distribution %", "chart_group": "distribution_tier_trend", "period": "W36 2026", "value": 0.90, "tier": "Tier 1", "fascia": "Convenience"},
            {"metric": "Distribution %", "chart_group": "distribution_tier_trend", "period": "W36 2026", "value": 0.80, "tier": "Tier 2", "fascia": "Convenience"},
            {"metric": "Distribution %", "chart_group": "distribution_tier_trend", "period": "W36 2026", "value": 0.70, "tier": "Tier 3", "fascia": "Convenience"},
            {"metric": "Share of Shelf %", "chart_group": "summary", "period": "W35 2026", "value": 0.230, "tier": None, "fascia": "Convenience"},
            {"metric": "Share of Shelf %", "chart_group": "summary", "period": "W36 2026", "value": 0.240, "tier": None, "fascia": "Convenience"},
            {"metric": "Share of Shelf %", "chart_group": "summary", "period": "W35 2026", "value": 0.480, "tier": None, "fascia": "RETAILER_A"},
            {"metric": "Share of Shelf %", "chart_group": "summary", "period": "W36 2026", "value": 0.620, "tier": None, "fascia": "RETAILER_A"},
            {"metric": "Share of Shelf %", "chart_group": "summary", "period": "W35 2026", "value": 0.120, "tier": None, "fascia": "RETAILER_E"},
            {"metric": "Share of Shelf %", "chart_group": "summary", "period": "W36 2026", "value": 0.090, "tier": None, "fascia": "RETAILER_E"},
        ]
    )

    payload = _build_periodic_summary_payload(frame, channel_key="convenience")
    space_card = payload["summary_cards"][1]
    assert space_card["value"] == "24.0%"
    assert space_card["delta_text"] == "▲ +1.0% (prev 23.0%)"


def test_periodic_summary_space_uses_only_retailer_a_retailer_e_for_grocery() -> None:
    frame = pd.DataFrame(
        [
            {"metric": "Coverage %", "chart_group": "summary", "period": "W35 2026", "value": 0.90, "tier": None, "fascia": "Grocery"},
            {"metric": "Coverage %", "chart_group": "summary", "period": "W36 2026", "value": 0.91, "tier": None, "fascia": "Grocery"},
            {"metric": "Cases Transferred", "chart_group": "summary", "period": "W35 2026", "value": 20000.0, "tier": None, "fascia": "Grocery"},
            {"metric": "Cases Transferred", "chart_group": "summary", "period": "W36 2026", "value": 21000.0, "tier": None, "fascia": "Grocery"},
            {"metric": "Distribution %", "chart_group": "distribution_tier_trend", "period": "W36 2026", "value": 0.90, "tier": "Tier 1", "fascia": "Grocery"},
            {"metric": "Distribution %", "chart_group": "distribution_tier_trend", "period": "W36 2026", "value": 0.80, "tier": "Tier 2", "fascia": "Grocery"},
            {"metric": "Distribution %", "chart_group": "distribution_tier_trend", "period": "W36 2026", "value": 0.70, "tier": "Tier 3", "fascia": "Grocery"},
            {"metric": "Share of Shelf %", "chart_group": "summary", "period": "W35 2026", "value": 0.250, "tier": None, "fascia": "RETAILER_A"},
            {"metric": "Share of Shelf %", "chart_group": "summary", "period": "W36 2026", "value": 0.270, "tier": None, "fascia": "RETAILER_A"},
            {"metric": "Share of Shelf %", "chart_group": "summary", "period": "W35 2026", "value": 0.150, "tier": None, "fascia": "RETAILER_E"},
            {"metric": "Share of Shelf %", "chart_group": "summary", "period": "W36 2026", "value": 0.140, "tier": None, "fascia": "RETAILER_E"},
            {"metric": "Share of Shelf %", "chart_group": "summary", "period": "W35 2026", "value": 0.500, "tier": None, "fascia": "Convenience"},
            {"metric": "Share of Shelf %", "chart_group": "summary", "period": "W36 2026", "value": 0.700, "tier": None, "fascia": "Convenience"},
        ]
    )

    payload = _build_periodic_summary_payload(frame, channel_key="grocery")
    space_card = payload["summary_cards"][1]
    assert space_card["value"] == "20.5%"
    assert space_card["delta_text"] == "▲ +0.5% (prev 20.0%)"


def test_periodic_summary_space_uses_grocery_rows_when_retailer_a_retailer_e_absent() -> None:
    frame = pd.DataFrame(
        [
            {"metric": "Coverage %", "chart_group": "summary", "period": "W35 2026", "value": 0.90, "tier": None, "fascia": "Grocery"},
            {"metric": "Coverage %", "chart_group": "summary", "period": "W36 2026", "value": 0.91, "tier": None, "fascia": "Grocery"},
            {"metric": "Cases Transferred", "chart_group": "summary", "period": "W35 2026", "value": 20000.0, "tier": None, "fascia": "Grocery"},
            {"metric": "Cases Transferred", "chart_group": "summary", "period": "W36 2026", "value": 21000.0, "tier": None, "fascia": "Grocery"},
            {"metric": "Distribution %", "chart_group": "distribution_tier_trend", "period": "W36 2026", "value": 0.90, "tier": "Tier 1", "fascia": "Grocery"},
            {"metric": "Distribution %", "chart_group": "distribution_tier_trend", "period": "W36 2026", "value": 0.80, "tier": "Tier 2", "fascia": "Grocery"},
            {"metric": "Distribution %", "chart_group": "distribution_tier_trend", "period": "W36 2026", "value": 0.70, "tier": "Tier 3", "fascia": "Grocery"},
            {"metric": "Share of Shelf %", "chart_group": "summary", "period": "W35 2026", "value": 0.180, "tier": None, "fascia": "Grocery"},
            {"metric": "Share of Shelf %", "chart_group": "summary", "period": "W36 2026", "value": 0.190, "tier": None, "fascia": "Grocery"},
        ]
    )

    payload = _build_periodic_summary_payload(frame, channel_key="grocery")
    space_card = payload["summary_cards"][1]
    assert space_card["value"] == "19.0%"
    assert space_card["delta_text"] == "▲ +1.0% (prev 18.0%)"


def test_channel_key_detection_treats_grocery_fascia_as_grocery() -> None:
    frame = pd.DataFrame([{"fascia": "Grocery"}])
    assert export_pdf._channel_key_from_frame(frame) == "grocery"


def test_build_pdf_pages_uses_chartjs_payload_for_energy_pilot_line() -> None:
    filtered_df = pd.DataFrame(
        [
            {
                "product": "Energy",
                "fascia": "Convenience",
                "period": "W33 2026",
                "period_label": "P8 2026",
                "metric": "Distribution %",
                "value": 0.79,
                "source": "test",
                "chart_group": "distribution_sku",
                "tier": "Tier 1",
                "sku": "BRANDA ENERGY ORANGE 500ML (PMP/NON FLASHED)",
                "region": None,
                "wow_delta": None,
                "wow_delta_label": None,
                "target_value": None,
            },
            {
                "product": "Energy",
                "fascia": "Convenience",
                "period": "W34 2026",
                "period_label": "P8 2026",
                "metric": "Distribution %",
                "value": 0.82,
                "source": "test",
                "chart_group": "distribution_sku",
                "tier": "Tier 1",
                "sku": "BRANDA ENERGY ORANGE 500ML (PMP/NON FLASHED)",
                "region": None,
                "wow_delta": None,
                "wow_delta_label": None,
                "target_value": None,
            },
        ]
    )
    pages = [
        {
            "page_id": "category-energy-1",
            "page_number": 6,
            "title": "Energy Availability",
            "subtitle": "SKU availability trends (part 1/2)",
            "rows": 1,
            "columns": 1,
            "charts": [
                {
                    "row": 0,
                    "col": 0,
                    "spec": {
                        "id": "sku-trend::Energy::BRANDA ENERGY ORANGE 500ML (PMP/NON FLASHED)::1",
                        "title": "Energy Pilot",
                        "chart_type": "line",
                        "render_mode": "chartjs_energy_pilot",
                        "metric": "Distribution %",
                        "aggregation": "mean",
                        "x_col": "period",
                        "series_col": None,
                        "filters": {
                            "products": ["Energy"],
                            "skus": ["BRANDA ENERGY ORANGE 500ML (PMP/NON FLASHED)"],
                            "metrics": ["Distribution %"],
                            "chart_groups": ["distribution_sku"],
                        },
                    },
                }
            ],
        }
    ]

    built_pages = _build_pdf_pages(filtered_df=filtered_df, pages=pages, theme=export_pdf.DEFAULT_THEME)
    chart_payload = built_pages[0]["charts"][0]
    assert chart_payload["is_sku_card"] is True
    assert chart_payload.get("chartjs_payload") is not None
    assert chart_payload.get("plot_html", "") == ""
    assert chart_payload["chartjs_payload"]["labels"] == ["W33", "W34"]
    assert chart_payload["chartjs_payload"]["values"] == [0.79, 0.82]
    assert _expected_plotly_chart_count(pages=built_pages) == 0
    assert _expected_chartjs_chart_count(pages=built_pages) == 1


def test_cover_logo_is_embedded_as_data_uri(tmp_path: Path, monkeypatch) -> None:
    logo_file = tmp_path / "Masterbrand Logo Lockup.png"
    Image.new("RGB", (600, 180), (40, 113, 181)).save(logo_file, format="PNG")

    monkeypatch.setattr(export_pdf, "LOGO_FOLDER", tmp_path)
    export_pdf.clear_image_cache()

    data_uri = _cover_logo_data_uri()
    assert data_uri is not None
    assert data_uri.startswith("data:image/")
    assert "file:" not in data_uri.lower()


def test_build_pdf_pages_renders_closing_logo_card_without_plot_html() -> None:
    pages = [
        {
            "page_id": "closing-page",
            "page_number": 1,
            "title": "Closing",
            "subtitle": "",
            "rows": 1,
            "columns": 1,
            "charts": [
                {
                    "row": 0,
                    "col": 0,
                    "spec": {
                        "id": "closing",
                        "title": "Closing",
                        "chart_type": "closing",
                        "filters": {},
                    },
                }
            ],
        }
    ]

    built_pages = _build_pdf_pages(filtered_df=pd.DataFrame(), pages=pages, theme=export_pdf.DEFAULT_THEME)
    assert len(built_pages) == 1
    assert built_pages[0]["show_header"] is False
    assert built_pages[0]["is_branded_page"] is True
    assert built_pages[0]["charts"][0]["chart_type"] == "closing"
    assert "plot_html" not in built_pages[0]["charts"][0]


def test_build_pdf_pages_uses_agency_template_images_for_cover_and_closing(tmp_path: Path, monkeypatch) -> None:
    impulse_cover = tmp_path / "impulse-cover.png"
    impulse_closing = tmp_path / "impulse-closing.png"
    grocery_cover = tmp_path / "grocery-cover.png"
    grocery_closing = tmp_path / "grocery-closing.png"
    Image.new("RGB", (1920, 1080), (23, 34, 56)).save(impulse_cover, format="PNG")
    Image.new("RGB", (1920, 1080), (63, 19, 45)).save(impulse_closing, format="PNG")
    Image.new("RGB", (1920, 1080), (11, 67, 39)).save(grocery_cover, format="PNG")
    Image.new("RGB", (1920, 1080), (91, 81, 21)).save(grocery_closing, format="PNG")

    monkeypatch.setattr(export_pdf, "AGENCY_SLIDE_TEMPLATE_DIR", tmp_path)
    monkeypatch.setattr(
        export_pdf,
        "Agency_TEMPLATE_COVER_FILE_BY_CHANNEL",
        {"convenience": "impulse-cover.png", "grocery": "grocery-cover.png"},
    )
    monkeypatch.setattr(
        export_pdf,
        "Agency_TEMPLATE_CLOSING_FILE_BY_CHANNEL",
        {"convenience": "impulse-closing.png", "grocery": "grocery-closing.png"},
    )
    export_pdf.clear_image_cache()

    pages = [
        {
            "page_id": "cover-page",
            "page_number": 1,
            "title": "Cover",
            "subtitle": "",
            "rows": 1,
            "columns": 1,
            "charts": [
                {
                    "row": 0,
                    "col": 0,
                    "spec": {"id": "cover", "chart_type": "cover", "filters": {}},
                }
            ],
        },
        {
            "page_id": "closing-page",
            "page_number": 2,
            "title": "Closing",
            "subtitle": "",
            "rows": 1,
            "columns": 1,
            "charts": [
                {
                    "row": 0,
                    "col": 0,
                    "spec": {"id": "closing", "chart_type": "closing", "filters": {}},
                }
            ],
        },
    ]

    convenience_df = pd.DataFrame([{"fascia": "Convenience"}])
    built_convenience = _build_pdf_pages(filtered_df=convenience_df, pages=pages, theme=export_pdf.DEFAULT_THEME)
    assert built_convenience[0]["is_branded_page"] is True
    assert built_convenience[1]["is_branded_page"] is True
    assert built_convenience[0]["charts"][0]["cover_image_data_uri"] == _file_to_data_uri(
        str(impulse_cover),
        max_dimension_px=None,
    )
    assert built_convenience[1]["charts"][0]["closing_image_data_uri"] == _file_to_data_uri(
        str(impulse_closing),
        max_dimension_px=None,
    )

    grocery_df = pd.DataFrame([{"fascia": "RETAILER_A"}])
    built_grocery = _build_pdf_pages(filtered_df=grocery_df, pages=pages, theme=export_pdf.DEFAULT_THEME)
    assert built_grocery[0]["is_branded_page"] is True
    assert built_grocery[1]["is_branded_page"] is True
    assert built_grocery[0]["charts"][0]["cover_image_data_uri"] == _file_to_data_uri(
        str(grocery_cover),
        max_dimension_px=None,
    )
    assert built_grocery[1]["charts"][0]["closing_image_data_uri"] == _file_to_data_uri(
        str(grocery_closing),
        max_dimension_px=None,
    )


def test_build_pdf_pages_embeds_full_page_reference_slide(tmp_path: Path, monkeypatch) -> None:
    reference_image = tmp_path / "reference.png"
    Image.new("RGB", (1600, 900), (17, 29, 41)).save(reference_image, format="PNG")
    monkeypatch.setattr(export_pdf, "REFERENCE_SLIDE_DIR", tmp_path)
    monkeypatch.setattr(
        export_pdf,
        "REFERENCE_SLIDE_FILES",
        {"approved-snapshot": reference_image.name},
    )
    export_pdf.clear_image_cache()
    pages = [
        {
            "page_id": "reference-page",
            "page_number": 1,
            "title": "Reference snapshot",
            "subtitle": "",
            "rows": 1,
            "columns": 1,
            "charts": [
                {
                    "row": 0,
                    "col": 0,
                    "spec": {
                        "id": "reference-page",
                        "title": "Reference snapshot",
                        "chart_type": "reference_slide",
                        "asset_key": "approved-snapshot",
                        "filters": {},
                    },
                }
            ],
        }
    ]

    built_pages = _build_pdf_pages(
        filtered_df=pd.DataFrame([{"fascia": "Convenience"}]),
        pages=pages,
        theme=export_pdf.DEFAULT_THEME,
    )

    assert built_pages[0]["show_header"] is False
    assert built_pages[0]["is_branded_page"] is True
    payload = built_pages[0]["charts"][0]
    assert payload["chart_type"] == "reference_slide"
    assert payload["reference_image_data_uri"] == _file_to_data_uri(
        str(reference_image),
        max_dimension_px=None,
    )
