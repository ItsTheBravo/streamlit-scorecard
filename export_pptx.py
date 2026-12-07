from __future__ import annotations

from datetime import datetime
from io import BytesIO
from typing import Any

import pandas as pd
from jinja2 import Template
from plotly.offline import get_plotlyjs
from pptx import Presentation
from pptx.util import Inches

from chart_builder import DEFAULT_THEME
from scorecard_theme import theme_for_profile
from export_pdf import (
    EXPORT_RENDER_CHUNK_SIZE,
    PDF_TEMPLATE,
    _build_pdf_pages,
    _chunk_pages,
    _expected_chartjs_chart_count,
    _expected_plotly_chart_count,
    _launch_playwright_browser,
    _set_export_page_content,
    _validate_prepared_pages,
    render_report_html,
)
from export_shared_styles import (
    energy_availability_chartjs_bootstrap_js,
    energy_availability_chartjs_css,
    load_chart_js_source,
    periodic_summary_css,
    shared_chart_container_css,
)

PPT_TEMPLATE = PDF_TEMPLATE
PPT_VIEWPORT_WIDTH = 1700
PPT_VIEWPORT_HEIGHT = 1000
SLIDE_WIDTH = Inches(13.333)
SLIDE_HEIGHT = Inches(7.5)


def _render_page_images(
    *,
    pages: list[dict[str, Any]],
    theme: dict[str, Any],
    generated_at: str,
) -> list[bytes]:
    try:
        from playwright.sync_api import Error as PlaywrightError, sync_playwright
    except ImportError as error:
        raise RuntimeError("Playwright is not installed. Run 'py -m pip install --user playwright'.") from error

    page_chunks = _chunk_pages(pages, chunk_size=EXPORT_RENDER_CHUNK_SIZE)
    render_error: Exception | None = None

    for _ in range(2):
        try:
            with sync_playwright() as playwright:
                browser = _launch_playwright_browser(playwright)
                try:
                    page = browser.new_page(viewport={"width": PPT_VIEWPORT_WIDTH, "height": PPT_VIEWPORT_HEIGHT})
                    rendered_images: list[bytes] = []
                    for chunk in page_chunks:
                        html = render_report_html(
                            pages=chunk,
                            generated_at=generated_at,
                            theme=theme,
                        )
                        _set_export_page_content(
                            page,
                            html=html,
                            expected_plotly_charts=_expected_plotly_chart_count(pages=chunk),
                            expected_chartjs_charts=_expected_chartjs_chart_count(pages=chunk),
                        )
                        section_locator = page.locator(".pdf-page")
                        section_count = section_locator.count()
                        if section_count != len(chunk):
                            raise RuntimeError(
                                f"PPT render mismatch in chunk: expected {len(chunk)} pages, captured {section_count}."
                            )
                        for idx in range(section_count):
                            rendered_images.append(section_locator.nth(idx).screenshot(type="png"))
                finally:
                    browser.close()
            return rendered_images
        except PlaywrightError as error:
            render_error = error

    raise RuntimeError(f"PowerPoint export failed while rendering pages: {render_error}") from render_error


def export_filtered_view_pptx(
    *,
    filtered_df: pd.DataFrame,
    pages: list[dict[str, Any]],
    theme: dict[str, Any] | None = None,
    rendered_pages: list[dict[str, Any]] | None = None,
    generated_at: str | None = None,
) -> bytes:
    if filtered_df.empty:
        raise RuntimeError("Cannot export PowerPoint because the filtered view is empty.")
    if not pages:
        raise RuntimeError("Cannot export PowerPoint because no layout pages were produced.")

    render_theme = theme_for_profile(pages[0].get("reference_profile")) if theme is None else theme
    if rendered_pages is not None:
        _validate_prepared_pages(filtered_df, pages, rendered_pages, render_theme)
    else:
        rendered_pages = _build_pdf_pages(filtered_df=filtered_df, pages=pages, theme=render_theme)
    generated_at = generated_at or datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    rendered_images = _render_page_images(
        pages=rendered_pages,
        theme=render_theme,
        generated_at=generated_at,
    )
    if len(rendered_images) != len(rendered_pages):
        raise RuntimeError(
            f"PowerPoint render mismatch: expected {len(rendered_pages)} pages, captured {len(rendered_images)}."
        )

    presentation = Presentation()
    presentation.slide_width = int(SLIDE_WIDTH)
    presentation.slide_height = int(SLIDE_HEIGHT)
    blank_layout = presentation.slide_layouts[6]

    for image_bytes in rendered_images:
        slide = presentation.slides.add_slide(blank_layout)
        slide.shapes.add_picture(
            BytesIO(image_bytes),
            left=0,
            top=0,
            width=int(SLIDE_WIDTH),
            height=int(SLIDE_HEIGHT),
        )

    out = BytesIO()
    presentation.save(out)
    return out.getvalue()
