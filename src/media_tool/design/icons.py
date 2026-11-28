"""Stroke icons for the v2 shell.

The path data is the same set used by the HTML prototype: a 24x24 view box,
1.7 px stroke, round caps. Icons are rendered on demand and tinted from design
tokens, so a theme switch needs no second icon set.
"""
from __future__ import annotations

from functools import lru_cache

from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap, QTransform
from PySide6.QtSvg import QSvgRenderer

PATHS: dict[str, str] = {
    "image": '<rect x="3" y="3" width="18" height="18" rx="2.5"/>'
    '<circle cx="8.5" cy="8.5" r="1.5"/><path d="M21 15l-5-5L5 21"/>',
    "film": '<rect x="2.5" y="4" width="19" height="16" rx="2.5"/>'
    '<path d="M7 4v16M17 4v16M2.5 9h4.5M2.5 15h4.5M17 9h4.5M17 15h4.5"/>',
    "archive": '<rect x="3" y="4" width="18" height="4.5" rx="1.4"/>'
    '<path d="M5 8.5V19a1.5 1.5 0 001.5 1.5h11A1.5 1.5 0 0019 19V8.5"/>'
    '<path d="M10 12h4"/>',
    "folder": '<path d="M3 7.5A1.5 1.5 0 014.5 6h4l2 2.5h9A1.5 1.5 0 0121 10v7.5a1.5 1.5 0 01-1.5 1.5h-15A1.5 1.5 0 013 17.5z"/>',
    "plus": '<path d="M12 5v14M5 12h14"/>',
    "search": '<circle cx="10.5" cy="10.5" r="6.5"/><path d="M20 20l-4.6-4.6"/>',
    "detach": '<rect x="3" y="8" width="13" height="12" rx="2"/>'
    '<path d="M8 8V5.5A1.5 1.5 0 019.5 4H19a1.5 1.5 0 011.5 1.5V14a1.5 1.5 0 01-1.5 1.5h-2.5"/>',
    "moon": '<path d="M20 14.5A8.5 8.5 0 019.5 4a7 7 0 108.5 10.5z"/>',
    "sun": '<circle cx="12" cy="12" r="4"/>'
    '<path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>',
    "settings": '<circle cx="12" cy="12" r="3"/>'
    '<path d="M19.4 15a1.6 1.6 0 00.3 1.8l.1.1a2 2 0 11-2.8 2.8l-.1-.1a1.6 1.6 0 00-1.8-.3 1.6 1.6 0 00-1 1.5V21a2 2 0 11-4 0v-.1a1.6 1.6 0 00-1-1.5 1.6 1.6 0 00-1.8.3l-.1.1a2 2 0 11-2.8-2.8l.1-.1a1.6 1.6 0 00.3-1.8 1.6 1.6 0 00-1.5-1H3a2 2 0 110-4h.1a1.6 1.6 0 001.5-1 1.6 1.6 0 00-.3-1.8l-.1-.1a2 2 0 112.8-2.8l.1.1a1.6 1.6 0 001.8.3H9a1.6 1.6 0 001-1.5V3a2 2 0 114 0v.1a1.6 1.6 0 001 1.5 1.6 1.6 0 001.8-.3l.1-.1a2 2 0 112.8 2.8l-.1.1a1.6 1.6 0 00-.3 1.8V9a1.6 1.6 0 001.5 1H21a2 2 0 110 4h-.1a1.6 1.6 0 00-1.5 1z"/>',
    "chev": '<path d="M6 9l6 6 6-6"/>',
    "check": '<path d="M20 6L9 17l-5-5"/>',
    "x": '<path d="M18 6L6 18M6 6l12 12"/>',
    "play": '<path d="M7 4.5l12 7.5-12 7.5z" fill="currentColor" stroke="none"/>',
    "pause": '<rect x="7" y="5" width="3.5" height="14" rx="1" fill="currentColor" stroke="none"/>'
    '<rect x="13.5" y="5" width="3.5" height="14" rx="1" fill="currentColor" stroke="none"/>',
    "stop": '<rect x="6" y="6" width="12" height="12" rx="2" fill="currentColor" stroke="none"/>',
    "upload": '<path d="M12 16V4M7 9l5-5 5 5"/>'
    '<path d="M4 16v2.5A1.5 1.5 0 005.5 20h13a1.5 1.5 0 001.5-1.5V16"/>',
    "clock": '<circle cx="12" cy="12" r="9"/><path d="M12 7v5.2l3.2 2"/>',
    "alert": '<path d="M12 3.5L22 20H2z"/><path d="M12 9.5v4.5M12 17.2v.1"/>',
    "refresh": '<path d="M20 11a8 8 0 10-2.3 6.3"/><path d="M20 4v7h-7"/>',
    "external": '<path d="M14 4h6v6M20 4l-8.5 8.5"/>'
    '<path d="M18 14v5.5A1.5 1.5 0 0116.5 21h-11A1.5 1.5 0 014 19.5v-11A1.5 1.5 0 015.5 7H11"/>',
    "zap": '<path d="M13 2.5L4.5 13.5H11l-1 8 8.5-11H12z"/>',
    "shield": '<path d="M12 2.8l8 3v6c0 5-3.4 8.2-8 9.4-4.6-1.2-8-4.4-8-9.4v-6z"/>'
    '<path d="M8.8 12l2.2 2.2 4.2-4.4"/>',
    "eye": '<path d="M2.5 12S6 5.5 12 5.5 21.5 12 21.5 12 18 18.5 12 18.5 2.5 12 2.5 12z"/>'
    '<circle cx="12" cy="12" r="2.8"/>',
    "trash": '<path d="M4 7h16M9.5 7V4.5h5V7M6 7l1 13h10l1-13"/>',
    "more": '<circle cx="5.5" cy="12" r="1.2" fill="currentColor"/>'
    '<circle cx="12" cy="12" r="1.2" fill="currentColor"/>'
    '<circle cx="18.5" cy="12" r="1.2" fill="currentColor"/>',
    "grid": '<rect x="3.5" y="3.5" width="7" height="7" rx="1.5"/>'
    '<rect x="13.5" y="3.5" width="7" height="7" rx="1.5"/>'
    '<rect x="3.5" y="13.5" width="7" height="7" rx="1.5"/>'
    '<rect x="13.5" y="13.5" width="7" height="7" rx="1.5"/>',
    "list": '<path d="M8 6h13M8 12h13M8 18h13M3.5 6h.1M3.5 12h.1M3.5 18h.1"/>',
    "download": '<path d="M12 4v12M7 11l5 5 5-5"/><path d="M4 20h16"/>',
    "sliders": '<path d="M4 6h9M17 6h3M4 12h3M11 12h9M4 18h9M17 18h3"/>'
    '<circle cx="15" cy="6" r="2"/><circle cx="9" cy="12" r="2"/><circle cx="15" cy="18" r="2"/>',
    "bolt": '<path d="M13 2.5L4.5 13.5H11l-1 8 8.5-11H12z"/>',
}


def svg(name: str, color: str, size: float = 24, stroke: float = 1.7) -> str:
    body = PATHS[name].replace("currentColor", color)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{size}" height="{size}" '
        f'viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="{stroke}" '
        f'stroke-linecap="round" stroke-linejoin="round">{body}</svg>'
    )


@lru_cache(maxsize=512)
def pixmap(name: str, color: str, size: int = 16, dpr: float = 1.0) -> QPixmap:
    """Render one tinted icon. Call after QApplication exists."""
    if name not in PATHS:
        raise KeyError(f"unknown icon {name!r}")
    device = max(1, round(size * dpr))
    canvas = QPixmap(device, device)
    canvas.setDevicePixelRatio(dpr)
    canvas.fill(Qt.GlobalColor.transparent)
    painter = QPainter(canvas)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    renderer = QSvgRenderer(QByteArray(svg(name, color, size).encode("utf-8")))
    renderer.render(painter, QRectF(0, 0, size, size))
    painter.end()
    return canvas


def icon(name: str, color: str, size: int = 16, active: str | None = None) -> QIcon:
    """QIcon with a hover (Active) tint when `active` is provided."""
    value = QIcon(pixmap(name, color, size))
    if active:
        value.addPixmap(pixmap(name, active, size), QIcon.Mode.Active)
    return value


def rotated(name: str, color: str, size: int, degrees: int) -> QPixmap:
    """Rotate an icon, for collapsed disclosure chevrons."""
    base = pixmap(name, color, size)
    result = QPixmap(base.size())
    result.setDevicePixelRatio(base.devicePixelRatio())
    result.fill(Qt.GlobalColor.transparent)
    painter = QPainter(result)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    centre = result.width() / 2
    painter.translate(centre, centre)
    painter.rotate(degrees)
    painter.translate(-centre, -centre)
    painter.drawPixmap(0, 0, base)
    painter.end()
    return result
