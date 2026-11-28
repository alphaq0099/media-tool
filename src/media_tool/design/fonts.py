"""Font resolution and small type helpers for the v2 shell.

Qt has no CSS font stack, so the first installed family wins. Sizes are given in
CSS pixels (the unit used by the prototype) and converted to points, which keeps
13 px text at 13 px on a 96 DPI logical screen and scales correctly elsewhere.
"""
from __future__ import annotations

import os
import sys
from functools import lru_cache
from pathlib import Path

from PySide6.QtGui import QFont, QFontDatabase

UI_FAMILIES = (
    "Segoe UI Variable Text",
    "Segoe UI",
    "Inter",
    "Noto Sans",
    "DejaVu Sans",
)
MONO_FAMILIES = (
    "Cascadia Code",
    "JetBrains Mono",
    "Consolas",
    "DejaVu Sans Mono",
    "Courier New",
)


@lru_cache(maxsize=1)
def ui_family() -> str:
    installed = set(QFontDatabase.families())
    for family in UI_FAMILIES:
        if family in installed:
            return family
    return QFont().defaultFamily()


_FONTS_READY = False


def ensure_fonts() -> None:
    """Register system fonts when the platform plugin exposes none.

    The offscreen QPA plugin on Windows starts with an empty font database,
    which renders every glyph as a box. Loading the same system files keeps
    screenshot tests readable and deterministic. No-op on a normal desktop.
    """
    global _FONTS_READY
    if _FONTS_READY:
        return
    _FONTS_READY = True
    if QFontDatabase.families():
        return

    if sys.platform == "win32":
        root = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
        names = (
            "segoeui.ttf",
            "seguisb.ttf",
            "segoeuib.ttf",
            "segoeuii.ttf",
            "seguisli.ttf",
            "seguili.ttf",
            "consola.ttf",
            "consolab.ttf",
        )
        candidates = [root / name for name in names]
    else:
        candidates = [
            Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
            Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
            Path("/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"),
        ]
    for path in candidates:
        if path.is_file():
            QFontDatabase.addApplicationFont(str(path))
    ui_family.cache_clear()
    mono_family.cache_clear()


@lru_cache(maxsize=1)
def mono_family() -> str:
    installed = set(QFontDatabase.families())
    for family in MONO_FAMILIES:
        if family in installed:
            return family
    return QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont).family()


def _weight(value: int) -> QFont.Weight:
    if value >= 800:
        return QFont.Weight.ExtraBold
    if value >= 700:
        return QFont.Weight.Bold
    if value >= 600:
        return QFont.Weight.DemiBold
    if value >= 500:
        return QFont.Weight.Medium
    if value >= 400:
        return QFont.Weight.Normal
    return QFont.Weight.Light


def font(
    px: float,
    weight: int = 400,
    *,
    mono: bool = False,
    spacing: float = 0.0,
    italic: bool = False,
) -> QFont:
    """Build a QFont from a CSS pixel size.

    `spacing` is absolute letter spacing in pixels (QSS cannot express it).
    """
    value = QFont(mono_family() if mono else ui_family())
    # The design is specified in CSS pixels. Setting a fractional point size
    # makes Qt's font engine round the pixel size up (14.5 px becomes 15 px,
    # which inflates every string by ~3%), so snap to whole pixels instead.
    value.setPixelSize(max(1, int(px + 0.5)))
    value.setWeight(_weight(weight))
    value.setItalic(italic)
    if spacing:
        value.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, spacing)
    return value
