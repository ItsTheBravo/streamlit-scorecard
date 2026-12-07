from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from export_pdf import PDF_TEMPLATE
from export_pptx import PPT_TEMPLATE


def test_pdf_and_ppt_use_same_runtime_template() -> None:
    assert PPT_TEMPLATE is PDF_TEMPLATE


def test_shared_template_uses_16_by_9_canvas() -> None:
    assert "@page { size: 1600px 900px; margin: 0; }" in PDF_TEMPLATE
    assert "width: 1600px;" in PDF_TEMPLATE
    assert "height: 900px;" in PDF_TEMPLATE
    assert "A4 landscape" not in PDF_TEMPLATE
