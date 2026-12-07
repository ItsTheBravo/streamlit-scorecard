from __future__ import annotations

from copy import deepcopy
from typing import Any

ThemeConfig = dict[str, Any]

DEFAULT_THEME: ThemeConfig = {
    "background": "#0B0F14",
    "surface": "#121821",
    "surface_soft": "#0F151E",
    "accent": "#52C4DA",
    "accent_alt": "#8DE3F0",
    "accent_subtle": "rgba(82, 196, 218, 0.18)",
    "line_fill_gradient_start": "rgba(82, 196, 218, 0.30)",
    "line_fill_gradient_end": "rgba(82, 196, 218, 0.02)",
    "text": "#FFFFFF",
    "muted_text": "#A9B4C2",
    "grid": "#253142",
    "delta_positive": "#00C864",
    "delta_negative": "#DC3232",
    "delta_flat": "#A9B4C2",
    "series_palette": ["#52C4DA", "#8DE3F0", "#60A5FA", "#F97316", "#A78BFA", "#F43F5E"],
    "font_family": "Inter, Segoe UI, Arial, sans-serif",
    "transparent": "rgba(0, 0, 0, 0)",
    "paper": "#FFFFFF",
    "paper_text": "#0C1112",
    "agency_blue": "#1E7DBD",
    "agency_green": "#6BD22D",
    "agency_red": "#E4051F",
    "region_colors": {
        "West": "#E4051F", "South": "#1E7DBD", "Midlands": "#F5A623", "Dublin": "#6BD22D",
    },
    # Activation photo captions: banner name colour (as in the supplied photo-bank style), else the accent.
    "badge_colors": {
        "RETAILERB": "#F0505F", "RETAILERC": "#5FA8E6", "BANNERJ": "#3FAE49", "BANNERG": "#3FAE49",
        "BANNERM": "#F7941D", "BANNERF": "#FFC20E", "BANNERK": "#E5007E", "BANNERL": "#B07CFF",
        "BANNERH": "#9BD94A", "BANNERQ": "#FF7A59", "BANNERO": "#4F7DF0",
    },
    "photo_caption_fade": "rgba(0, 0, 0, 0.88)",
    "prior_series": "#808080",
    "report_profiles": {
        "impulse-w37": {
            "background": "#000000",
            "surface": "#14201F",
            "surface_soft": "#223A40",
            "muted_text": "#9AA4B0",
            "grid": "#333333",
            "delta_negative": "#F73648",
            "font_family": "Arial, sans-serif",
            "panel_gradient": "linear-gradient(110deg, #0C1112, #223A40)",
            "line_fill_gradient_start": "rgba(82, 196, 218, 0.30)",
            "line_fill_gradient_end": "rgba(82, 196, 218, 0.00)",
            "summary_font_family": "Mulish, Arial, sans-serif",
            "summary_muted_text": "#A0A0A0",
            "range_header": "#1C6182",
        },
    },
}
# The Grocery deck is drawn in the same Agency deck style as the Impulse W37 deck.
DEFAULT_THEME["report_profiles"]["grocery-w39"] = dict(DEFAULT_THEME["report_profiles"]["impulse-w37"])


def theme_for_profile(profile_id: str | None = None) -> ThemeConfig:
    theme = deepcopy(DEFAULT_THEME)
    theme.update(theme.pop("report_profiles").get(profile_id, {}))
    return theme
