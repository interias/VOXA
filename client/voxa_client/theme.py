"""Colours and fonts from DESIGN.md for the Tk surfaces (light and dark)."""

from __future__ import annotations

LIGHT = {
    "bg": "#F8FAFD", "card": "#FFFFFF", "fg": "#0F1926", "muted": "#5A6573",
    "label": "#4A5868", "border": "#DDE2E6", "primary": "#184470", "primary_fg": "#FAFCFE",
    "ok": "#16865A", "chip": "#ECF1F5", "input": "#FFFFFF", "input_border": "#D8DFE6",
    "rec": "#D93A22", "overlay": "#122E50", "overlay_fg": "#FFFFFF", "overlay_sub": "#B8C7D9",
    "overlay_border": None,
    "spectrum": ("#6A3FE0", "#C23D9A", "#F3562E", "#F9AD26", "#0BA39C"),
    "me": "#6A3FE0", "them": "#0B8C86", "overlay_me": "#B9A4FF", "overlay_them": "#4FD8CC",
}
DARK = {
    "bg": "#10171F", "card": "#17202B", "fg": "#F3F5F8", "muted": "#9CA6B1",
    "label": "#8B96A3", "border": "#2E3640", "primary": "#6FA8E0", "primary_fg": "#0C121A",
    "ok": "#34C98B", "chip": "#242F3D", "input": "#10171F", "input_border": "#343A41",
    "rec": "#FF5A3C", "overlay": "#17202B", "overlay_fg": "#F3F5F8", "overlay_sub": "#9CA6B1",
    # `border` rgba(255,255,255,.10) over the overlay colour
    "overlay_border": "#2E3640",
    "spectrum": ("#B49CFF", "#F472B6", "#FF6A4A", "#FBBF24", "#2DD4BF"),
    "me": "#B49CFF", "them": "#2DD4BF", "overlay_me": "#B49CFF", "overlay_them": "#2DD4BF",
}


def palette(light: bool) -> dict:
    return LIGHT if light else DARK


def font_families(available) -> tuple[str, str]:
    """Geist / Geist Mono when installed, otherwise the Windows system fonts."""
    names = set(available)
    sans = "Geist" if "Geist" in names else "Segoe UI"
    mono = next((name for name in ("Geist Mono", "Cascadia Mono", "Consolas") if name in names), "Courier New")
    return sans, mono
