from __future__ import annotations

from copy import deepcopy
from io import BytesIO

import pandas as pd
from PIL import Image
import pytest

from chart_builder import DEFAULT_THEME
from export_pdf import (
    _build_pdf_pages, _expected_chartjs_chart_count, _expected_plotly_chart_count,
    _file_to_data_uri, _launch_playwright_browser, _set_export_page_content, _validate_prepared_pages, render_report_html,
    export_filtered_view_pdf,
)
from layout_engine import compute_layout
from scorecard_theme import theme_for_profile
from w37_rendering import prepare_eposfeed
from w37_fixture import reference_frame


def _table_spec():
    return [{
        "page_id": "distribution-summary-table", "page_number": 1, "title": "Distribution Summary",
        "rows": 1, "columns": 1, "charts": [{"row": 0, "col": 0, "spec": {
            "id": "distribution-summary-table", "title": "Distribution Summary",
            "chart_type": "table", "table_mode": "distribution_summary",
            "filters": {"chart_groups": ["distribution_brand"]},
        }}],
    }]


def test_legacy_table_has_visible_geometry_and_correct_cell_values(tmp_path) -> None:
    from playwright.sync_api import sync_playwright
    frame = reference_frame()
    pages = _build_pdf_pages(frame, _table_spec(), DEFAULT_THEME)
    html = render_report_html(pages=pages, theme=DEFAULT_THEME, generated_at="2026-09-17 00:00:00")
    with sync_playwright() as playwright:
        browser = _launch_playwright_browser(playwright)
        try:
            page = browser.new_page(viewport={"width": 1600, "height": 1000})
            _set_export_page_content(page, html=html, expected_plotly_charts=1, expected_chartjs_charts=0)
            geometry = page.locator(".table-card").bounding_box()
            assert geometry is not None and geometry["height"] > 300 and geometry["width"] > 1000
            text = page.locator(".table-card").inner_text()
            assert "78.7%" in text and "74.8%" in text and "3.9%" in text
            image = page.locator(".pdf-page").screenshot(path=str(tmp_path / "visible-table.png"))
            with Image.open(BytesIO(image)) as rendered:
                assert rendered.size == (1600, 900)
        finally:
            browser.close()


def test_prepared_pages_cannot_be_reused_with_different_values_or_theme() -> None:
    frame = reference_frame()
    specs = _table_spec()
    pages = _build_pdf_pages(frame, specs, DEFAULT_THEME)
    _validate_prepared_pages(frame, specs, pages, DEFAULT_THEME)
    changed = frame.copy()
    changed.loc[0, "value"] += .01
    with pytest.raises(ValueError, match="do not match"):
        _validate_prepared_pages(changed, specs, pages, DEFAULT_THEME)
    theme = deepcopy(DEFAULT_THEME)
    theme["font_family"] = "Arial"
    with pytest.raises(ValueError, match="do not match"):
        _validate_prepared_pages(frame, specs, pages, theme)


def test_changed_image_is_not_hidden_by_old_encoding_cache(tmp_path) -> None:
    path = tmp_path / "packshot.png"
    Image.new("RGB", (40, 40), (255, 0, 0)).save(path)
    original = _file_to_data_uri(str(path))
    Image.new("RGB", (41, 41), (0, 0, 255)).save(path)
    assert _file_to_data_uri(str(path)) != original


def test_preview_defers_offscreen_charts_but_export_can_force_all() -> None:
    from playwright.sync_api import sync_playwright
    from streamlit_app import _build_deck_preview_html
    pages = [{
        "page_number": number + 1, "title": "Lazy preview", "subtitle": "", "rows": 1, "columns": 1,
        "is_dense": False, "is_branded_page": False, "show_header": True, "table_centered": False,
        "charts": [{
            "chart_type": "line", "is_table": False, "is_sku_card": False,
            "plot_html": (
                f'<div class="plotly-graph-div" id="plot-{number}" style="height:100%"></div>'
                f'<script>Plotly.newPlot("plot-{number}", [], {{}});</script>'
            ),
        }],
    } for number in range(8)]
    stub = "window.__drawn=[];window.Plotly={newPlot:(id)=>{window.__drawn.push(id);return Promise.resolve();}};"
    html = _build_deck_preview_html(pages=pages, generated_at="fixed", plotly_js=stub)
    with sync_playwright() as playwright:
        browser = _launch_playwright_browser(playwright)
        try:
            page = browser.new_page(viewport={"width": 800, "height": 900})
            page.set_content(html, wait_until="domcontentloaded")
            page.wait_for_function("window.__drawn.length > 0")
            assert "plot-7" not in page.evaluate("window.__drawn")
            page.locator(".preview-page-shell").last.scroll_into_view_if_needed()
            page.wait_for_function("window.__drawn.includes('plot-7')")
            page.evaluate("async () => {window.__forceReportRender(); await Promise.all(window.__reportRenderPromises);}")
            assert len(page.evaluate("window.__drawn")) == 8
        finally:
            browser.close()


def test_eposfeed_chart_and_totals_use_same_bounded_latest_week() -> None:
    frame = pd.DataFrame([
        {"metric": metric, "period": f"W{week} 2026", "value": amount}
        for metric, week, amount in (
            ("Eposfeed Qty Current", 1, 10), ("Eposfeed Qty Current", 36, 20),
            ("Eposfeed Qty Current", 38, 900), ("Eposfeed Qty Prior", 1, 8),
            ("Eposfeed Qty Prior", 36, 12), ("Eposfeed Qty Prior", 37, 400),
        )
    ])
    rows, callout = prepare_eposfeed(frame, anchor="W37 2026")
    assert callout["cutoff_week"] == 36
    assert callout["current_total"] == 30 and callout["prior_total"] == 20
    assert callout["title"] == "YTD TOTAL (W01\u2013W36)"
    assert set(rows["period"]) == {"W1 2026", "W36 2026"}


def test_w37_production_layout_matches_independently_extracted_reference_inventory() -> None:
    import json
    from w37_fixture import REFERENCE_PATH
    reference = json.loads(REFERENCE_PATH.read_text(encoding="utf-8"))
    pages = compute_layout(
        reference_frame(), selected_channel="Convenience", active_filters={"week": ["W37 2026"]},
        reference_profile="impulse-w37",
    )
    assert [page["source_slide"] for page in pages] == reference["approved_source_pages"]
    for page in pages:
        if page["kind"] == "sku_trend":
            assert [slot["spec"]["sku_name"] for slot in page["charts"]] == [
                series["title"] for series in reference["series"][str(page["source_slide"])]
            ]


def test_all_six_w37_energy_charts_actually_use_chartjs() -> None:
    frame = reference_frame()
    pages = compute_layout(
        frame, selected_channel="Convenience", active_filters={"week": ["W37 2026"]},
        reference_profile="impulse-w37",
    )
    energy = [page for page in pages if page["page_id"].startswith("category-energy-")]
    payloads = _build_pdf_pages(frame, energy, theme_for_profile("impulse-w37"))
    assert _expected_chartjs_chart_count(pages=payloads) == 6
    assert _expected_plotly_chart_count(pages=payloads) == 0
    for page in payloads:
        for chart in page["charts"]:
            assert chart["chartjs_payload"]["labelStrategy"] == "all"
            assert chart["chartjs_payload"]["showYAxis"] is False


def test_ytd_callout_does_not_expand_to_cover_the_chart() -> None:
    from playwright.sync_api import sync_playwright
    frame = reference_frame()
    pages = compute_layout(
        frame, selected_channel="Convenience", active_filters={"week": ["W37 2026"]},
        reference_profile="impulse-w37",
    )
    pages = [page for page in pages if page["page_id"] == "roi-share-of-shelf"]
    theme = theme_for_profile("impulse-w37")
    payloads = _build_pdf_pages(frame, pages, theme)
    html = render_report_html(pages=payloads, theme=theme, generated_at="fixed")
    with sync_playwright() as playwright:
        browser = _launch_playwright_browser(playwright)
        try:
            page = browser.new_page(viewport={"width": 1600, "height": 1000})
            _set_export_page_content(page, html=html, expected_plotly_charts=1, expected_chartjs_charts=0)
            callout = page.locator(".chart-callout").bounding_box()
            plot = page.locator(".plotly-graph-div").bounding_box()
            assert callout is not None and plot is not None
            assert 180 <= callout["width"] <= 300
            assert 50 <= callout["height"] <= 120
            assert callout["width"] < plot["width"] / 3 and callout["height"] < plot["height"] / 3
            assert "23.2%" in page.locator(".chart-callout").inner_text()
        finally:
            browser.close()


@pytest.mark.parametrize("profile", ["legacy", "w37"])
def test_pdf_has_no_blank_tail_page_after_each_render_chunk(profile: str) -> None:
    from pypdf import PdfReader
    frame = reference_frame()
    pages = [{
        "page_id": f"page-{number}", "page_number": number, "title": f"Page {number}",
        "rows": 1, "columns": 1, "charts": [{"row": 0, "col": 0, "spec": {
            "id": f"chart-{number}", "chart_type": "text", "text": f"Page content {number}",
            "title": f"Chart {number}", "filters": {},
        }}],
    } for number in range(1, 10)]
    if profile == "w37":
        pages = compute_layout(
            frame, selected_channel="Convenience", active_filters={"week": ["W37 2026"]},
            reference_profile="impulse-w37",
        )[:9]
    pdf = PdfReader(BytesIO(export_filtered_view_pdf(filtered_df=frame, pages=pages)))
    assert len(pdf.pages) == 9
    if profile == "legacy":
        for number, page in enumerate(pdf.pages, start=1):
            assert f"Page content {number}" in page.extract_text()
    else:
        assert "Weekly Summary" in pdf.pages[1].extract_text()
        assert "RASPBERRY 500ML" in pdf.pages[8].extract_text()


def test_coverage_card_shows_store_counts_and_completed_over_scheduled_visits() -> None:
    from w37_rendering import coverage_support_lines
    frame = reference_frame()
    pages = compute_layout(
        frame, selected_channel="Convenience", active_filters={"week": ["W37 2026"]},
        reference_profile="impulse-w37",
    )
    summary = [page for page in pages if page["kind"] == "summary"]
    theme = theme_for_profile("impulse-w37")
    card = _build_pdf_pages(frame, summary, theme)[0]["charts"][0]["summary_cards"][0]
    # Legacy weeks have no scheduled-call count, so the reference card keeps "4,043 Visits".
    assert card["support_lines"] == ["1,281 / 1,314 Stores", "4,043 Visits"]

    scheduled = pd.DataFrame([
        {**frame.iloc[0].to_dict(), "metric": "Coverage Scheduled Visits", "chart_group": "summary",
         "period": week, "value": value}
        for week, value in (("W37 2026", 4500.0), ("W36 2026", 4400.0))
    ])
    extended = pd.concat([frame, scheduled], ignore_index=True)
    extended.attrs.update(frame.attrs)
    card = _build_pdf_pages(extended, summary, theme)[0]["charts"][0]["summary_cards"][0]
    assert card["support_lines"] == ["1,281 / 1,314 Stores", "4,043 / 4,500 Visits"]
    assert coverage_support_lines({}) == ["n/a / n/a Stores", "n/a Visits"]


def test_moves_that_round_to_zero_read_flat_not_down() -> None:
    # Regression: a -0.04 pp move showed as a red "▼ -0.0% wk-on-wk" on the BRANDD Grapefruit card.
    from export_pdf import _delta_payload
    from layout_engine import _wow_delta_payload
    from w37_rendering import delta_fields
    assert _delta_payload(-0.0004, is_percent_metric=True) == {"delta_text": "▬ 0.0% week-on-week", "delta_class": "delta-flat"}
    assert _delta_payload(-0.0006, is_percent_metric=True)["delta_text"] == "▼ -0.1% week-on-week"
    assert (delta_fields(-0.0004)["delta_text"], delta_fields(-0.0004)["delta_class"]) == ("▬ +0.0%", "delta-flat")
    assert delta_fields(0.025)["delta_text"] == "▲ +2.5%"
    assert delta_fields(10606, percent=False)["delta_text"] == "▲ +10,606"
    assert _wow_delta_payload(-0.0004) == ("▬ +0.0% wk-on-wk", "flat")
    assert _wow_delta_payload(0.002) == ("▲ +0.2% wk-on-wk", "positive")


def test_figures_compare_the_same_stores_without_a_label_on_any_line() -> None:
    # Agreed 7 October 2026: Prev Wk and every change use the same-store figures while stores move to Field System,
    # but no line carries a "(same stores)" label; one footnote on the Weekly Summary and Distribution Summary says so.
    frame = reference_frame()
    restated = (frame["period"] == "W37 2026") & frame["metric"].isin(["Distribution %", "Distribution Tier 1 %"])
    frame.loc[restated, "lfl_prev_value"] = frame.loc[restated, "value"] - 0.003
    pages = compute_layout(
        frame, selected_channel="Convenience", active_filters={"week": ["W37 2026"]}, reference_profile="impulse-w37",
    )
    theme = theme_for_profile("impulse-w37")
    rendered = _build_pdf_pages(frame, pages, theme)
    charts = [chart for page in rendered for chart in page["charts"]]
    sku_cards = [chart for chart in charts if chart.get("is_sku_card")]
    tier_panels = [chart for chart in charts if chart.get("panel_title")]
    assert len(sku_cards) == 34 and len(tier_panels) == 3
    # Every callout is the same-store change (+0.3 points here), with no label after "wk-on-wk".
    for chart in (*sku_cards, *tier_panels):
        assert chart["wow_delta_text"].endswith("wk-on-wk"), chart["wow_delta_text"]
        assert chart["wow_delta_class"] in {"delta-positive", "positive"}, chart["wow_delta_text"]
    summary = next(chart for chart in charts if chart.get("chart_type") == "periodic_summary")
    assert summary["summary_cards"][2]["tier_rows"][0]["delta_text"] == "\u25b2 +0.3% (prev 93.0%)"
    region = next(chart for chart in charts if chart.get("content_kind") == "region_map")
    assert region["mover"].endswith("+0.3% vs last week")
    html = render_report_html(pages=rendered, theme=theme, generated_at="fixed")
    assert "same stores" not in html
    assert html.count("headline (all stores)") == 2


def test_trend_lines_plot_last_week_on_the_same_basis_as_their_callout(monkeypatch) -> None:
    # Regression (7 October 2026): once the "(same stores)" label went, 19 of the 37 W40 trend callouts disagreed with
    # their own line (Energy Original 380ml plotted 97.0% -> 96.3% under "+0.5% wk-on-wk"): the line plotted last week
    # for all stores, the callout the same stores. Agreed: the line's last-week point is the callout's figure.
    import export_pdf
    from scorecard_content import series_delta, shown_difference

    frame = reference_frame()
    restated = (frame["period"] == "W37 2026") & frame["metric"].isin(["Distribution %", "Distribution Tier 1 %"])
    frame.loc[restated, "lfl_prev_value"] = frame.loc[restated, "value"] - 0.003
    pages = compute_layout(
        frame, selected_channel="Convenience", active_filters={"week": ["W37 2026"]}, reference_profile="impulse-w37",
    )
    plotted: dict[str, tuple[dict, pd.DataFrame]] = {}
    plotly, chartjs = export_pdf.build_figure_from_spec, export_pdf._build_chartjs_energy_payload

    def plot_with_plotly(chart_df, spec, **kwargs):
        plotted[spec["id"]] = (spec, chart_df)
        return plotly(chart_df, spec, **kwargs)

    def plot_with_chartjs(chart_df, *, spec, theme):
        plotted[spec["id"]] = (spec, chart_df)
        return chartjs(chart_df, spec=spec, theme=theme)

    monkeypatch.setattr(export_pdf, "build_figure_from_spec", plot_with_plotly)
    monkeypatch.setattr(export_pdf, "_build_chartjs_energy_payload", plot_with_chartjs)
    rendered = _build_pdf_pages(frame, pages, theme_for_profile("impulse-w37"))
    trends = [
        (spec, chart_df) for spec, chart_df in plotted.values()
        if export_pdf._is_sku_availability_spec(spec)
        or "distribution_tier_trend" in (spec.get("filters", {}).get("chart_groups") or [])
    ]
    assert len(trends) == 37
    for spec, chart_df in trends:
        points = chart_df.assign(value=pd.to_numeric(chart_df["value"])).groupby("period")["value"].mean()
        same_store = pd.to_numeric(chart_df.loc[chart_df["period"] == "W37 2026", "lfl_prev_value"]).mean()
        assert points["W36 2026"] == pytest.approx(same_store), spec["id"]
        assert shown_difference(points["W37 2026"], points["W36 2026"]) == pytest.approx(series_delta(chart_df)), spec["id"]
    # The published figure stays in the Weekly Summary footnote.
    published = frame.loc[
        (frame["chart_group"] == "distribution_tier_trend") & (frame["tier"] == "Tier 1")
        & (frame["period"] == "W36 2026"), "value"
    ].mean()
    summary = next(chart for page in rendered for chart in page["charts"] if chart.get("chart_type") == "periodic_summary")
    assert f"W36 headline (all stores): Tier 1 {published:.1%}" in summary["distribution_note"]


def test_source_issues_reach_the_app_but_are_never_printed_on_a_page() -> None:
    # Agreed 8 October 2026: no red "DRAFT: ..." line at the foot of the client pages. The page payload keeps its issues,
    # so the app still lists the gaps (and asks before a draft export).
    frame = reference_frame()
    issue = "Distribution %: W39 2026, W40 2026 from the Client Availability model. [source-cutover]"
    frame.attrs["source_issues"] = [issue]
    pages = compute_layout(
        frame, selected_channel="Convenience", active_filters={"week": ["W37 2026"]}, reference_profile="impulse-w37",
    )
    theme = theme_for_profile("impulse-w37")
    rendered = _build_pdf_pages(frame, pages, theme)
    assert rendered and all(issue in page["issues"] for page in rendered)
    html = render_report_html(pages=rendered, theme=theme, generated_at="fixed")
    assert "DRAFT" not in html and "report-draft-note" not in html and "[source-cutover]" not in html


def test_summary_footnotes_stack_without_overlapping() -> None:
    # Regression (7 October 2026): the two-line same-store footnote grew upwards over the Coverage footnote.
    from playwright.sync_api import sync_playwright
    import data_layer

    frame = reference_frame()
    tiers = (frame["chart_group"] == "distribution_tier_trend") & (frame["period"] == "W37 2026")
    frame.loc[tiers, "lfl_prev_value"] = frame.loc[tiers, "value"] - 0.003
    frame.loc[frame["metric"] == "Coverage %", "source"] = data_layer.COVERAGE_4WK_SOURCE
    frame.attrs["source_issues"] = ["Distribution %: a source note that is never printed on the page."]
    pages = compute_layout(
        frame, selected_channel="Convenience", active_filters={"week": ["W37 2026"]}, reference_profile="impulse-w37",
    )
    summary = [page for page in pages if page["kind"] == "summary"]
    theme = theme_for_profile("impulse-w37")
    rendered = _build_pdf_pages(frame, summary, theme)
    assert rendered[0]["charts"][0]["summary_cards"][2]["tier_rows"][0]["delta_text"] == "\u25b2 +0.3% (prev 93.0%)"
    html = render_report_html(pages=rendered, theme=theme, generated_at="fixed")
    with sync_playwright() as playwright:
        browser = _launch_playwright_browser(playwright)
        try:
            page = browser.new_page(viewport={"width": 1600, "height": 1000})
            _set_export_page_content(page, html=html, expected_plotly_charts=0, expected_chartjs_charts=0)
            notes = [page.locator(".summary-footnote").nth(index).bounding_box() for index in range(2)]
            deltas = page.locator(".summary-distribution-deltas").bounding_box()
            slide = page.locator("section.pdf-page").first.bounding_box()
            assert "journey-plan stores visited" in page.locator(".summary-footnote").first.inner_text()
            assert "headline (all stores)" in page.locator(".summary-footnote-lfl").inner_text()
            assert notes[0]["y"] + notes[0]["height"] <= notes[1]["y"] + 1, notes
            assert deltas["y"] + deltas["height"] <= notes[0]["y"] + 1, (deltas, notes[0])
            assert notes[1]["y"] + notes[1]["height"] <= slide["y"] + slide["height"] + 1, (notes[1], slide)
        finally:
            browser.close()


def test_activation_page_puts_the_photo_bank_beside_the_cards_and_the_note_inside_the_page() -> None:
    # Regression: the Field System "additional features" variant replaced the campaign photo bank and cards.
    from playwright.sync_api import sync_playwright
    from scorecard_assets import artwork_path
    frame = reference_frame()
    photos = "|".join(str(artwork_path(f"activation_photo_{number}")) for number in range(1, 9))
    activations = frame["chart_group"] == "activations_type"
    frame.loc[activations, "photo_paths"] = photos
    frame.loc[activations, "photo_labels"] = "|".join(
        ["RETAILERB\tMillbrook", "RETAILERC\tCastlebrook", "RETAILERB\tGlenvale", "RETAILERC\tAshgrove"] * 2
    )
    frame.loc[activations, "window_label"] = "Campaign to date (W36\u2013W40)"
    frame.attrs["source_issues"] = ["Activations Count: a source note that is never printed on the page."]
    pages = compute_layout(
        frame, selected_channel="Convenience", active_filters={"week": ["W37 2026"]}, reference_profile="impulse-w37",
    )
    pages = [page for page in pages if page["kind"] == "activations"]
    theme = theme_for_profile("impulse-w37")
    html = render_report_html(pages=_build_pdf_pages(frame, pages, theme), theme=theme, generated_at="fixed")
    with sync_playwright() as playwright:
        browser = _launch_playwright_browser(playwright)
        try:
            page = browser.new_page(viewport={"width": 1600, "height": 1000})
            _set_export_page_content(page, html=html, expected_plotly_charts=0, expected_chartjs_charts=0)
            bank = page.locator(".activation-photos").bounding_box()
            cards = page.locator(".activation-metrics").bounding_box()
            note = page.locator(".campaign-photo-note").bounding_box()
            slide = page.locator("section.pdf-page").first.bounding_box()
            assert bank is not None and cards is not None and note is not None and slide is not None
            assert page.locator(".activation-photos img").count() == 8
            assert page.locator(".activation-card").count() == 4
            assert bank["x"] + bank["width"] <= cards["x"] + 1 and bank["height"] > 300
            # Stepped tiles: equal sizes, alternate columns dropped, every tile inside the bank.
            tiles = [page.locator(".photo-tile").nth(index).bounding_box() for index in range(8)]
            columns = [page.locator(".photo-column").nth(index).bounding_box() for index in range(4)]
            assert len({(round(tile["width"]), round(tile["height"])) for tile in tiles}) == 1, tiles
            tops = [page.locator(".photo-column").nth(index).locator(".photo-tile").first.bounding_box()["y"]
                    for index in range(4)]
            assert tops[1] - tops[0] > 30 and tops[3] - tops[2] > 30 and abs(tops[0] - tops[2]) < 1, tops
            for tile in tiles:
                assert bank["y"] - 1 <= tile["y"] and tile["y"] + tile["height"] <= bank["y"] + bank["height"] + 1
            assert all(column["height"] <= bank["height"] + 1 for column in columns)
            caption = page.locator(".photo-tile figcaption").first.bounding_box()
            first = page.locator(".photo-column").first.locator(".photo-tile").first.bounding_box()
            assert abs((caption["y"] + caption["height"]) - (first["y"] + first["height"])) < 1
            assert page.locator(".photo-banner").first.inner_text() == "RETAILERB"
            assert page.locator(".photo-place").first.inner_text() == "Millbrook"
            banner_color = page.locator(".photo-banner").first.evaluate("node => getComputedStyle(node).color")
            red, green, blue = (int(theme["badge_colors"]["RETAILERB"][i:i + 2], 16) for i in (1, 3, 5))
            assert banner_color == f"rgb({red}, {green}, {blue})"
            assert page.locator(".photo-tile img").first.evaluate("node => getComputedStyle(node).borderTopWidth") == "0px"
            assert note["y"] >= bank["y"] + bank["height"] - 1
            assert note["y"] + note["height"] <= slide["y"] + slide["height"] + 1, (note, slide)
            assert "Photos: latest installations" in page.locator(".campaign-photo-note").inner_text()
        finally:
            browser.close()