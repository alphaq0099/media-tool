"""Design tokens for the v2 shell.

Pure data plus a small colour parser. QSS is generated from these values in
`qss.py`; widgets read the same Theme object for custom painting, so the two
never drift.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from PySide6.QtGui import QColor

_RGBA = re.compile(r"rgba\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\)")


@dataclass(frozen=True)
class Theme:
    name: str
    bg: str
    surface: str
    surface_2: str
    surface_3: str
    border: str
    border_2: str
    text: str
    text_2: str
    text_3: str
    accent: str
    accent_ink: str
    accent_soft: str
    accent_line: str
    danger: str
    warn: str
    ok: str
    info: str
    slider_track: str
    slider_edge: str
    mark_a: str
    mark_b: str
    mark_ink: str

    def color(self, token: str) -> QColor:
        return qcolor(getattr(self, token))


DARK = Theme(
    name="dark",
    bg="#0f1114",
    surface="#171a1e",
    surface_2="#1d2126",
    surface_3="#252a31",
    border="#282e35",
    border_2="#39414a",
    text="#e9edf2",
    text_2="#a2adba",
    text_3="#6d7885",
    accent="#2dd4bf",
    accent_ink="#04211e",
    accent_soft="rgba(45, 212, 191, 31)",
    accent_line="rgba(45, 212, 191, 89)",
    danger="#f87171",
    warn="#fbbf24",
    ok="#34d399",
    info="#60a5fa",
    slider_track="#3b3b3b",
    slider_edge="#858585",
    mark_a="#2dd4bf",
    mark_b="#0e7490",
    mark_ink="#04211e",
)

LIGHT = Theme(
    name="light",
    bg="#eef1f5",
    surface="#ffffff",
    surface_2="#f3f6f9",
    surface_3="#e8edf2",
    border="#e0e6ec",
    border_2="#cbd4de",
    text="#12161b",
    text_2="#59636f",
    text_3="#8b96a3",
    accent="#0f766e",
    accent_ink="#ffffff",
    accent_soft="rgba(13, 148, 136, 26)",
    accent_line="rgba(13, 148, 136, 77)",
    danger="#dc2626",
    warn="#b45309",
    ok="#059669",
    info="#2563eb",
    slider_track="#efefef",
    slider_edge="#b2b2b2",
    mark_a="#14b8a6",
    mark_b="#0f766e",
    mark_ink="#ffffff",
)

THEMES = {"dark": DARK, "light": LIGHT}

SPACE = {"xs": 4, "sm": 8, "md": 12, "lg": 16, "xl": 24, "xxl": 32}

RADIUS = {"sm": 6, "md": 8, "lg": 10, "xl": 12, "win": 14}

SIZES = {
    "titlebar": 48,
    "rail": 52,
    "session_head": 59,
    "session_head_compact": 53,
    "dropzone": 74,
    "dropzone_compact": 62,
    "dropzone_stacked": 136,
    "dropzone_stacked_compact": 124,
    "inspector": 312,
    "inspector_compact": 278,
    "runbar": 54,
    "activity": 38,
    "row": 34,
    "table_header": 30,
    "control": 32,
}

MOTION = {"hover": 120, "expand": 180, "sheet": 220}

TYPE = {
    "title": 15,
    "body": 13,
    "small": 11,
    "label": 11,
    "mono": 11,
    "badge": 10,
}


def qcolor(value: str) -> QColor:
    """Parse `#rrggbb` or the `rgba(r, g, b, a)` form used by the tokens."""
    match = _RGBA.fullmatch(value.strip())
    if match:
        red, green, blue, alpha = (int(part) for part in match.groups())
        return QColor(red, green, blue, alpha)
    return QColor(value)
