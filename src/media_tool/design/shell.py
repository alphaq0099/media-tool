"""Shell pieces: title bar, tabs, rail, input table, inspector, run bar, activity."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Sequence

from PySide6.QtCore import QEvent, QPoint, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QFontMetrics,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpacerItem,
    QVBoxLayout,
    QWidget,
)

from . import icons
from .fonts import font
from .settings import Slot, anchored_scroll, slot_for_title
from .primitives import (
    Button,
    CheckBox,
    Chip,
    Dot,
    ElidedLabel,
    IconButton,
    LiveChip,
    Mark,
    PrimaryRunButton,
    ProgressBar,
    RangeField,
    Segmented,
    SelectField,
    SwitchRow,
    TextField,
    label,
    repolish,
    tint,
)
from .tokens import SIZES, Theme, qcolor


# --------------------------------------------------------------------------- tabs
@dataclass
class Tab:
    id: str
    label: str
    icon: str
    badge: str | None = None
    dot: bool = False
    running: bool = False
    progress: float = 0.0


class TabStrip(QWidget):
    tabSelected = Signal(str)
    tabClosed = Signal(str)
    addRequested = Signal()

    ARROW = 22.0

    def __init__(self, theme: Theme):
        super().__init__()
        self.theme = theme
        self._tabs: list[Tab] = []
        self._active = ""
        self._hover: str | None = None
        self._hover_close: str | None = None
        self._hover_add = False
        self._hover_arrow: str | None = None
        self._rects: dict[str, QRectF] = {}
        self._close_rects: dict[str, QRectF] = {}
        self._add_rect = QRectF()
        self._arrow_left = QRectF()
        self._arrow_right = QRectF()
        # Tabs beyond the strip stay reachable: the wheel scrolls them into
        # view and painted chevrons sit at either end while the row overflows.
        self._scroll = 0.0
        self.setMouseTracking(True)
        self.setFixedHeight(48)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_tabs(self, tabs: Sequence[Tab], active: str) -> None:
        self._tabs = list(tabs)
        self._active = active
        self._reveal(active)
        self.update()

    def set_active(self, tab_id: str) -> None:
        self._active = tab_id
        self._reveal(tab_id)
        self.update()

    def set_progress(self, tab_id: str, progress: float) -> None:
        for tab in self._tabs:
            if tab.id == tab_id:
                tab.progress = progress
                tab.running = progress > 0.0
        self.update()

    def _tab_width(self, tab: Tab) -> float:
        metrics = QFontMetrics(font(12.5, 500))
        width = 10 + 14 + 7 + metrics.horizontalAdvance(tab.label) + 9
        if tab.badge is not None:
            badge_metrics = QFontMetrics(font(10.5, 600, mono=True))
            width += 6 + max(20, badge_metrics.horizontalAdvance(tab.badge) + 10)
        if tab.dot:
            width += 6 + 6
        width += 6 + 16 + 9
        return min(190.0, width)

    def _tabs_width(self) -> float:
        return sum(self._tab_width(tab) + 4 for tab in self._tabs)

    def _overflows(self) -> bool:
        return self._tabs_width() + 30 > max(1.0, self.width() - 4)

    def _viewport(self) -> tuple[float, float]:
        if not self._overflows():
            return 2.0, max(2.0, self.width() - 2.0)
        # Chevrons at both ends of the scrolling row, then the pinned New-tab
        # button at the far right; tabs scroll between the chevrons.
        return (2.0 + self.ARROW,
                max(2.0 + self.ARROW, self.width() - 34.0 - self.ARROW - 2.0))

    def _max_scroll(self) -> float:
        left, right = self._viewport()
        return min(0.0, (right - left) - self._tabs_width())

    def _scroll_by(self, delta: float) -> None:
        self._scroll = min(0.0, max(self._max_scroll(), self._scroll + delta))
        self._layout()
        self.update()

    def _reveal(self, tab_id: str) -> None:
        """Scroll just enough to keep the chosen tab inside the strip."""
        if not self._tabs:
            self._scroll = 0.0
            self._layout()
            return
        self._layout()
        rect = self._rects.get(tab_id)
        if rect is None:
            self._layout()
            return
        left, right = self._viewport()
        if rect.left() < left:
            self._scroll += left - rect.left()
        elif rect.right() > right:
            self._scroll -= rect.right() - right
        self._scroll = min(0.0, max(self._max_scroll(), self._scroll))
        self._layout()

    def _layout(self) -> None:
        self._rects.clear()
        self._close_rects.clear()
        overflow = self._overflows()
        left, right = self._viewport()
        self._scroll = min(0.0, max(self._max_scroll(), self._scroll))
        x = left + self._scroll
        top = (self.height() - 32) / 2
        for tab in self._tabs:
            width = self._tab_width(tab)
            rect = QRectF(x, top, width, 32)
            self._rects[tab.id] = rect
            self._close_rects[tab.id] = QRectF(rect.right() - 9 - 16, top + 8, 16, 16)
            x += width + 4
        middle = (self.height() - 30) / 2
        if overflow:
            self._add_rect = QRectF(self.width() - 34, middle, 30, 30)
            self._arrow_left = QRectF(2, middle, self.ARROW - 2, 30)
            self._arrow_right = QRectF(self.width() - 34 - self.ARROW, middle,
                                       self.ARROW - 2, 30)
        else:
            self._add_rect = QRectF(x, middle, 30, 30)
            self._arrow_left = QRectF()
            self._arrow_right = QRectF()

    def _hit(self, point) -> tuple[str | None, bool]:
        left, right = self._viewport()
        if point.x() < left or point.x() > right:
            return None, False
        for tab_id, rect in self._rects.items():
            if rect.contains(point):
                return tab_id, self._close_rects[tab_id].contains(point)
        return None, False

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        point = event.position()
        arrow = None
        if self._overflows():
            if self._arrow_left.contains(point) and self._scroll < 0:
                arrow = "left"
            elif (self._arrow_right.contains(point)
                  and self._scroll > self._max_scroll()):
                arrow = "right"
        tab_id, close = (None, False) if arrow else self._hit(point)
        add = not arrow and self._add_rect.contains(point)
        changed = (tab_id, close, add, arrow) != (
            self._hover, self._hover_close, self._hover_add, self._hover_arrow)
        self._hover = tab_id
        self._hover_close = tab_id if close else None
        self._hover_add = add
        self._hover_arrow = arrow
        if close or add or arrow:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        elif tab_id:
            self.setCursor(Qt.CursorShape.ArrowCursor)
        else:
            self.unsetCursor()
        if changed:
            self.update()

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hover = None
        self._hover_close = None
        self._hover_add = False
        self._hover_arrow = None
        self.unsetCursor()
        self.update()

    def wheelEvent(self, event) -> None:  # noqa: N802
        if not self._overflows():
            event.ignore()
            return
        delta = event.angleDelta().y() or event.angleDelta().x()
        if not delta:
            event.ignore()
            return
        # Wheel down (negative) walks toward the right-hand tabs.
        self._scroll_by(delta / 120 * 96)
        event.accept()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._reveal(self._active)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() != Qt.MouseButton.LeftButton:
            return
        point = event.position()
        if self._overflows():
            if self._arrow_left.contains(point) and self._scroll < 0:
                self._scroll_by(max(120.0, self._viewport()[1] - self._viewport()[0] - 40))
                return
            if (self._arrow_right.contains(point)
                    and self._scroll > self._max_scroll()):
                self._scroll_by(-max(120.0, self._viewport()[1] - self._viewport()[0] - 40))
                return
        if self._add_rect.contains(point):
            self.addRequested.emit()
            return
        tab_id, close = self._hit(point)
        if tab_id is None:
            return
        if close:
            self.tabClosed.emit(tab_id)
        else:
            self.tabSelected.emit(tab_id)

    def paintEvent(self, event) -> None:  # noqa: N802
        self._layout()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        left, right = self._viewport()
        painter.save()
        painter.setClipRect(QRectF(left, 0, max(0.0, right - left), self.height()))
        for tab in self._tabs:
            rect = self._rects[tab.id]
            active = tab.id == self._active
            hover = tab.id == self._hover and not active
            if active:
                painter.setPen(qcolor(self.theme.border))
                painter.setBrush(qcolor(self.theme.surface_3))
                painter.drawRoundedRect(rect, 8, 8)
            elif hover:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(qcolor(self.theme.surface_2))
                painter.drawRoundedRect(rect, 8, 8)

            icon_colour = self.theme.accent if active else self.theme.text_3
            painter.drawPixmap(int(rect.x() + 10), int(rect.y() + 9), icons.pixmap(tab.icon, icon_colour, 14))
            text_colour = self.theme.text if active else self.theme.text_2
            painter.setPen(qcolor(text_colour))
            painter.setFont(font(12.5, 500))
            text_x = rect.x() + 10 + 14 + 7
            badge_width = 0.0
            if tab.badge is not None:
                badge_metrics = QFontMetrics(font(10.5, 600, mono=True))
                badge_width = max(20, badge_metrics.horizontalAdvance(tab.badge) + 10)
            dot_width = 12.0 if tab.dot else 0.0
            close_width = 16 + 6
            text_width = rect.width() - (text_x - rect.x()) - badge_width - dot_width - close_width - 9
            metrics = QFontMetrics(font(12.5, 500))
            text = metrics.elidedText(tab.label, Qt.TextElideMode.ElideRight, int(max(0, text_width)))
            painter.drawText(
                QRectF(text_x, rect.y(), text_width, rect.height()),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                text,
            )
            cursor = text_x + min(text_width, metrics.horizontalAdvance(text)) + 6
            if tab.badge is not None:
                badge_rect = QRectF(cursor, rect.y() + 8, badge_width, 16)
                if active:
                    painter.setPen(qcolor(self.theme.accent_line))
                    painter.setBrush(qcolor(self.theme.accent_soft))
                else:
                    painter.setPen(qcolor(self.theme.border))
                    painter.setBrush(qcolor(self.theme.surface))
                painter.drawRoundedRect(badge_rect, 5, 5)
                painter.setFont(font(10.5, 600, mono=True))
                painter.setPen(qcolor(self.theme.accent if active else self.theme.text_2))
                painter.drawText(badge_rect, Qt.AlignmentFlag.AlignCenter, tab.badge)
                cursor += badge_width + 6
            if tab.dot:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(qcolor(self.theme.accent))
                painter.drawEllipse(QRectF(cursor, rect.y() + 13, 6, 6))

            close_rect = self._close_rects[tab.id]
            if self._hover_close == tab.id:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(qcolor(self.theme.border_2))
                painter.drawRoundedRect(close_rect, 4, 4)
            painter.setPen(QPen(qcolor(self.theme.text if self._hover_close == tab.id else self.theme.text_3), 1.4))
            painter.drawLine(
                close_rect.x() + 5, close_rect.y() + 5,
                close_rect.right() - 5, close_rect.bottom() - 5,
            )
            painter.drawLine(
                close_rect.right() - 5, close_rect.y() + 5,
                close_rect.x() + 5, close_rect.bottom() - 5,
            )

            if tab.running:
                line = QRectF(rect.x() + 9, rect.bottom() - 4, (rect.width() - 18) * tab.progress, 2)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(qcolor(self.theme.accent))
                painter.drawRoundedRect(line, 1, 1)
        painter.restore()

        if self._hover_add:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(qcolor(self.theme.surface_2))
            painter.drawRoundedRect(self._add_rect, 8, 8)
        painter.drawPixmap(
            int(self._add_rect.x() + 7),
            int(self._add_rect.y() + 7),
            icons.pixmap("plus", self.theme.text if self._hover_add else self.theme.text_3, 16),
        )

        if self._overflows():
            for name, rect, enabled, angle in (
                ("left", self._arrow_left, self._scroll < 0, 90),
                ("right", self._arrow_right, self._scroll > self._max_scroll(), -90),
            ):
                if self._hover_arrow == name and enabled:
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.setBrush(qcolor(self.theme.surface_2))
                    painter.drawRoundedRect(rect, 7, 7)
                colour = (self.theme.text if self._hover_arrow == name
                          else self.theme.text_2 if enabled else self.theme.text_3)
                pixmap = icons.rotated("chev", colour, 14, angle)
                painter.drawPixmap(
                    int(rect.center().x() - 7), int(rect.center().y() - 7), pixmap)
        painter.end()


class TitleBar(QFrame):
    themeToggle = Signal()
    paletteRequested = Signal()
    detachRequested = Signal()
    settingsRequested = Signal()

    def __init__(self, theme: Theme):
        super().__init__()
        self.theme = theme
        self.setObjectName("TitleBar")
        self.setFixedHeight(SIZES["titlebar"])
        row = QHBoxLayout(self)
        row.setContentsMargins(12, 0, 10, 0)
        row.setSpacing(10)

        brand = QWidget()
        brand_row = QHBoxLayout(brand)
        brand_row.setContentsMargins(0, 0, 6, 0)
        brand_row.setSpacing(8)
        brand_row.addWidget(Mark(theme))
        brand_row.addWidget(label("Media Tool", size=13, weight=650, name="BrandName", color=theme.text))
        row.addWidget(brand)

        self.tabs = TabStrip(theme)
        row.addWidget(self.tabs, 1)

        actions = QHBoxLayout()
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(2)
        self.search_button = IconButton(theme, "search", tooltip="Command palette — Ctrl+K")
        self.search_button.clicked.connect(self.paletteRequested)
        self.detach_button = IconButton(theme, "detach",
                                        tooltip="Detach current tab to a window")
        self.detach_button.clicked.connect(self.detachRequested)
        self.theme_button = IconButton(
            theme,
            "sun" if theme.name == "dark" else "moon",
            tooltip="Toggle theme",
        )
        self.theme_button.clicked.connect(self.themeToggle)
        self.settings_button = IconButton(theme, "settings", tooltip="Settings")
        self.settings_button.clicked.connect(self.settingsRequested)
        for button in (self.search_button, self.detach_button,
                       self.theme_button, self.settings_button):
            actions.addWidget(button)
        row.addLayout(actions)

    def set_theme(self, theme: Theme) -> None:
        """Re-tint the icons in place; the frame itself follows the stylesheet."""
        self.theme = theme
        self.search_button.setIcon(icons.icon("search", theme.text_2, 16))
        self.detach_button.setIcon(icons.icon("detach", theme.text_2, 16))
        self.theme_button.setIcon(icons.icon(
            "sun" if theme.name == "dark" else "moon", theme.text_2, 16))
        self.settings_button.setIcon(icons.icon("settings", theme.text_2, 16))
        self.tabs.theme = theme
        self.tabs.update()


# --------------------------------------------------------------------------- rail
class RailButton(QAbstractButton):
    def __init__(self, theme: Theme, name: str, tooltip: str, active: bool = False):
        super().__init__()
        self.theme = theme
        self.name = name
        self._active = active
        self._hover = False
        self.setFixedSize(34, 34)
        self.setToolTip(tooltip)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_active(self, value: bool) -> None:
        self._active = value
        self.update()

    def enterEvent(self, event) -> None:  # noqa: N802
        self._hover = True
        self.update()

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hover = False
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self._active:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(qcolor(self.theme.accent_soft))
            painter.drawRoundedRect(QRectF(0, 0, 34, 34), 9, 9)
        elif self._hover:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(qcolor(self.theme.surface_2))
            painter.drawRoundedRect(QRectF(0, 0, 34, 34), 9, 9)
        colour = self.theme.accent if self._active else (
            self.theme.text if self._hover else self.theme.text_3
        )
        painter.drawPixmap(9, 9, icons.pixmap(self.name, colour, 16))
        painter.end()


DEFAULT_RAIL = (
    ("home", "grid", "Home"),
    ("images", "image", "Images"),
    ("video", "film", "Video"),
    ("audio", "sliders", "Audio"),
    ("documents", "folder", "Documents"),
    ("archives", "archive", "Archives"),
)


class Rail(QFrame):
    selected = Signal(str)
    enginesRequested = Signal()
    settingsRequested = Signal()

    def __init__(self, theme: Theme, entries: Sequence[tuple[str, str, str]] | None = None,
                 active: str = "images"):
        super().__init__()
        self.theme = theme
        self.setObjectName("Rail")
        self.setFixedWidth(SIZES["rail"])
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 10, 0, 10)
        column.setSpacing(4)
        column.setAlignment(Qt.AlignmentFlag.AlignHCenter)

        self._buttons: list[RailButton] = []
        self._by_key: dict[str, RailButton] = {}
        self._active = active
        for key, icon, tooltip in (entries or DEFAULT_RAIL):
            button = RailButton(theme, icon, tooltip, key == active)
            button.clicked.connect(lambda _=False, value=key: self._select(value))
            column.addWidget(button, 0, Qt.AlignmentFlag.AlignHCenter)
            self._buttons.append(button)
            self._by_key[key] = button

        separator = QFrame()
        separator.setObjectName("RailSep")
        separator.setFixedSize(22, 1)
        column.addWidget(separator, 0, Qt.AlignmentFlag.AlignHCenter)
        column.addSpacing(2)

        engines = RailButton(theme, "bolt", "Engines & plugins")
        engines.clicked.connect(self.enginesRequested)
        column.addWidget(engines, 0, Qt.AlignmentFlag.AlignHCenter)
        column.addStretch(1)
        settings = RailButton(theme, "settings", "Settings")
        settings.clicked.connect(self.settingsRequested)
        column.addWidget(settings, 0, Qt.AlignmentFlag.AlignHCenter)

    def _select(self, key: str) -> None:
        self.set_active(key)
        self.selected.emit(key)

    def set_entries(self, entries: Sequence[tuple[str, str, str]]) -> None:
        """Rebuild the engine buttons after a registry reload.

        The Home button keeps its position, the separator and the two fixed
        buttons at the bottom are untouched, so the rail does not jump.
        """
        column = self.layout()
        for button in self._buttons:
            column.removeWidget(button)
            button.hide()
            button.deleteLater()
        self._buttons = []
        self._by_key = {}
        for position, (key, icon, tooltip) in enumerate(entries):
            button = RailButton(self.theme, icon, tooltip, key == self._active)
            button.clicked.connect(lambda _=False, value=key: self._select(value))
            column.insertWidget(position, button, 0, Qt.AlignmentFlag.AlignHCenter)
            self._buttons.append(button)
            self._by_key[key] = button
        self.set_active(self._active)

    def set_active(self, key: str) -> None:
        self._active = key
        for button in self._buttons:
            button.set_active(False)
        if key in self._by_key:
            self._by_key[key].set_active(True)
        self.update()

    @property
    def active_key(self) -> str:
        return self._active

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        for button in self._buttons:
            if button._active:
                centre = button.geometry().center().y()
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(qcolor(self.theme.accent))
                painter.drawRoundedRect(QRectF(0, centre - 9, 2, 18), 1, 1)
                break
        painter.end()


# --------------------------------------------------------------------------- drop zone
class DropZone(QFrame):
    def __init__(
        self,
        theme: Theme,
        title: str,
        subtitle: str,
        actions: Sequence[QWidget],
        *,
        stacked: bool = False,
    ):
        super().__init__()
        self.theme = theme
        self._hover = False
        self._stacked = stacked
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        if stacked:
            self._build_stacked(title, subtitle, actions)
        else:
            self._build_row(title, subtitle, actions)

    def _build_row(
        self, title: str, subtitle: str, actions: Sequence[QWidget]
    ) -> None:
        self.setFixedHeight(SIZES["dropzone"])
        row = QHBoxLayout(self)
        row.setContentsMargins(16, 16, 16, 16)
        row.setSpacing(14)
        self._row = row

        icon_box = QFrame()
        icon_box.setObjectName("DzIcon")
        icon_box.setFixedSize(40, 40)
        self._icon_box = icon_box
        icon_layout = QVBoxLayout(icon_box)
        icon_layout.setContentsMargins(0, 0, 0, 0)
        self._icon = icons_pixmap_label(self.theme, "upload", 20, self.theme.accent)
        icon_layout.addWidget(self._icon, 0, Qt.AlignmentFlag.AlignCenter)
        row.addWidget(icon_box)

        text = QVBoxLayout()
        text.setContentsMargins(0, 0, 0, 0)
        text.setSpacing(2)
        text.addWidget(label(title, size=13, weight=600, name="DzTitle", color=self.theme.text))
        self._subtitle = label(subtitle, size=11.5, name="DzSub", color=self.theme.text_3)
        text.addWidget(self._subtitle)
        row.addLayout(text)
        row.addStretch(1)

        action_row = QHBoxLayout()
        action_row.setContentsMargins(0, 0, 0, 0)
        action_row.setSpacing(8)
        for widget in actions:
            action_row.addWidget(widget)
        row.addLayout(action_row)

    def _build_stacked(
        self, title: str, subtitle: str, actions: Sequence[QWidget]
    ) -> None:
        """A compact vertical card for the narrow inspector column."""
        self.setFixedHeight(SIZES["dropzone_stacked"])
        column = QVBoxLayout(self)
        column.setContentsMargins(12, 12, 12, 12)
        column.setSpacing(8)
        self._row = column

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(9)
        icon_box = QFrame()
        icon_box.setObjectName("DzIcon")
        icon_box.setFixedSize(30, 30)
        self._icon_box = icon_box
        icon_layout = QVBoxLayout(icon_box)
        icon_layout.setContentsMargins(0, 0, 0, 0)
        self._icon = icons_pixmap_label(self.theme, "upload", 16, self.theme.accent)
        icon_layout.addWidget(self._icon, 0, Qt.AlignmentFlag.AlignCenter)
        top.addWidget(icon_box, 0, Qt.AlignmentFlag.AlignTop)

        text = QVBoxLayout()
        text.setContentsMargins(0, 0, 0, 0)
        text.setSpacing(2)
        text.addWidget(
            label(title, size=12, weight=600, name="DzTitle",
                  color=self.theme.text, wrap=True)
        )
        self._subtitle = label(
            subtitle, size=10.5, name="DzSub", color=self.theme.text_3, wrap=True)
        text.addWidget(self._subtitle)
        top.addLayout(text, 1)
        column.addLayout(top)

        action_row = QHBoxLayout()
        action_row.setContentsMargins(0, 0, 0, 0)
        action_row.setSpacing(8)
        action_row.addStretch(1)
        for widget in actions:
            action_row.addWidget(widget)
        column.addLayout(action_row)

    def set_compact(self, compact: bool) -> None:
        """Short windows use the prototype's max-height:800px spacing."""
        if self._stacked:
            self.setFixedHeight(
                SIZES["dropzone_stacked_compact" if compact else "dropzone_stacked"])
            margin = 10 if compact else 12
            self._row.setContentsMargins(margin, margin, margin, margin)
            side = 26 if compact else 30
            self._icon_box.setFixedSize(side, side)
            glyph = 14 if compact else 16
            self._icon.setPixmap(icons.pixmap("upload", self.theme.accent, glyph))
            self._icon.setFixedSize(glyph, glyph)
            return
        self.setFixedHeight(SIZES["dropzone_compact" if compact else "dropzone"])
        margin = 11 if compact else 16
        self._row.setContentsMargins(14, margin, 14, margin)
        side = 34 if compact else 40
        self._icon_box.setFixedSize(side, side)
        glyph = 18 if compact else 20
        self._icon.setPixmap(icons.pixmap("upload", self.theme.accent, glyph))
        self._icon.setFixedSize(glyph, glyph)

    def set_subtitle(self, text: str) -> None:
        self._subtitle.setText(text)

    def enterEvent(self, event) -> None:  # noqa: N802
        self._hover = True
        self.update()

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hover = False
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        path = QPainterPath()
        path.addRoundedRect(QRectF(0.75, 0.75, self.width() - 1.5, self.height() - 1.5), 14, 14)
        # The prototype's radial is an ellipse anchored at the top-left corner;
        # a circle sized to the zone height is the closest cheap equivalent.
        gradient = QRadialGradient(0, 0, max(self.height() * 1.4, 1))
        gradient.setColorAt(0.0, qcolor(self.theme.accent_soft))
        transparent = qcolor(self.theme.accent_soft)
        transparent.setAlpha(0)
        gradient.setColorAt(0.55, transparent)
        painter.fillPath(path, gradient)
        pen = QPen(qcolor(self.theme.accent_line if self._hover else self.theme.border_2), 1.5)
        pen.setStyle(Qt.PenStyle.DashLine)
        pen.setDashPattern([4, 3])
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(path)
        painter.end()


def icons_pixmap_label(theme: Theme, name: str, size: int, color: str) -> QLabel:
    widget = QLabel()
    widget.setPixmap(icons.pixmap(name, color, size))
    widget.setFixedSize(size, size)
    return widget


# --------------------------------------------------------------------------- table
class FileRow(QWidget):
    toggled = Signal(bool)

    def __init__(
        self,
        theme: Theme,
        *,
        name: str,
        extension: str,
        size: str,
        detail: str,
        selected: bool = False,
        note: str = "",
        on_remove: Callable[[], None] | None = None,
        on_toggle: Callable[[bool], None] | None = None,
    ):
        super().__init__()
        self.setObjectName("FileRow")
        self.setProperty("selected", selected)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setFixedHeight(SIZES["row"])
        self._selected = bool(selected)
        self._on_toggle = on_toggle
        grid = QGridLayout(self)
        grid.setContentsMargins(12, 0, 12, 0)
        grid.setSpacing(10)
        grid.setColumnMinimumWidth(0, 22)
        grid.setColumnMinimumWidth(2, 84)
        grid.setColumnMinimumWidth(3, 96)
        grid.setColumnMinimumWidth(4, 26)
        grid.setColumnStretch(1, 1)

        self.check = CheckBox(theme, selected)
        grid.addWidget(self.check, 0, 0,
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

        identity = QHBoxLayout()
        identity.setContentsMargins(0, 0, 0, 0)
        identity.setSpacing(9)
        badge = label(
            extension.upper(),
            size=8.5,
            weight=700,
            mono=True,
            name="ExtBadge",
            color=theme.text_2,
            align=Qt.AlignmentFlag.AlignCenter,
        )
        badge.setFixedSize(22, 22)
        identity.addWidget(badge)
        name_row = QHBoxLayout()
        name_row.setContentsMargins(0, 0, 0, 0)
        name_row.setSpacing(6)
        name_row.addWidget(ElidedLabel(name, theme, size=12.5), 0)
        if note:
            name_row.addWidget(label(note, size=12.5, name="FileNote", color=theme.text_3))
        name_row.addStretch(1)
        identity.addLayout(name_row, 1)
        grid.addLayout(identity, 0, 1)

        grid.addWidget(
            label(size, size=11.5, mono=True, name="Cell", color=theme.text_3,
                  align=Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
            0, 2,
        )
        grid.addWidget(
            label(detail, size=11.5, mono=True, name="Cell", color=theme.text_3,
                  align=Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
            0, 3,
        )
        # A row without a remove handler (a folder parent, not an input) must
        # not show an inert X on hover.
        self._remove = None
        if on_remove is not None:
            self._remove = IconButton(theme, "x", size=14, box=22)
            self._remove.setVisible(False)
            self._remove.clicked.connect(on_remove)
            grid.addWidget(self._remove, 0, 4, Qt.AlignmentFlag.AlignCenter)

    def set_selected(self, selected: bool) -> None:
        self._selected = bool(selected)
        self.setProperty("selected", self._selected)
        self.check.setChecked(self._selected)
        repolish(self)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if (event.button() == Qt.MouseButton.LeftButton
                and event.position().x() <= 40):
            self.set_selected(not self._selected)
            if self._on_toggle is not None:
                self._on_toggle(self._selected)
            self.toggled.emit(self._selected)

    def enterEvent(self, event) -> None:  # noqa: N802
        if self._remove is not None:
            self._remove.setVisible(True)

    def leaveEvent(self, event) -> None:  # noqa: N802
        if self._remove is not None:
            self._remove.setVisible(False)


class FileTable(QFrame):
    def __init__(
        self,
        theme: Theme,
        columns: Sequence[str],
        rows: Sequence[dict],
        *,
        padding: int = 0,
    ):
        super().__init__()
        self.theme = theme
        self.columns = tuple(columns)
        self._rows: list[FileRow] = []
        self.setObjectName("TableCard")
        column = QVBoxLayout(self)
        column.setContentsMargins(padding, padding, padding, padding)
        column.setSpacing(0)

        header = QWidget()
        header.setObjectName("TableHeader")
        header.setFixedHeight(SIZES["table_header"])
        head = QGridLayout(header)
        head.setContentsMargins(12, 0, 12, 0)
        head.setSpacing(10)
        head.setColumnMinimumWidth(0, 32)
        head.setColumnMinimumWidth(2, 84)
        head.setColumnMinimumWidth(3, 96)
        head.setColumnMinimumWidth(4, 26)
        head.setColumnStretch(1, 1)
        for position, text in enumerate(columns):
            alignment = (
                Qt.AlignmentFlag.AlignLeft
                if position == 0
                else Qt.AlignmentFlag.AlignRight
            )
            head.addWidget(
                label(
                    text.upper(),
                    size=10.5,
                    weight=700,
                    name="HeaderCell",
                    color=theme.text_3,
                    spacing=0.5,
                    align=alignment | Qt.AlignmentFlag.AlignVCenter,
                ),
                0,
                1 + position,
            )
        column.addWidget(header)

        scroll = QScrollArea()
        scroll.setObjectName("TableScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body = QWidget()
        body.setObjectName("TableBody")
        self.body_column = QVBoxLayout(body)
        self.body_column.setContentsMargins(0, 0, 0, 0)
        self.body_column.setSpacing(0)
        self.body_column.addStretch(1)
        scroll.setWidget(body)
        self.scroll = scroll
        column.addWidget(scroll, 1)
        self.set_rows(rows)

    def set_rows(self, rows: Sequence[dict]) -> None:
        """Replace every row, keeping the scroll area and its stretch spacer."""
        for row_widget in self._rows:
            row_widget.hide()
            row_widget.setParent(None)
            row_widget.deleteLater()
        self._rows = []
        position = 0
        for row in rows:
            widget = FileRow(self.theme, **row)
            self.body_column.insertWidget(position, widget)
            position += 1
            self._rows.append(widget)


# --------------------------------------------------------------------------- inspector
class GroupHeader(QWidget):
    clicked = Signal()

    def __init__(self, theme: Theme, title: str):
        super().__init__()
        self.theme = theme
        self._collapsed = False
        self.setFixedHeight(29)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 2, 0, 10)
        row.setSpacing(6)
        row.addWidget(label(title, size=12, weight=600, name="GroupTitle", color=theme.text))
        row.addStretch(1)
        # An elided label keeps a long summary (a destination path, a codec
        # triple) from widening the inspector past its viewport.
        self.summary_label = ElidedLabel(
            "", theme, size=10.5, color=theme.text_3, name="GroupSummary")
        self.summary_label.setVisible(False)
        # The summary may shrink to nothing before it reaches the chevron; it
        # must never paint beneath it.
        self.summary_label.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        row.addWidget(self.summary_label)
        row.addSpacing(2)
        self._chevron = QLabel()
        self._chevron.setPixmap(icons.pixmap("chev", theme.text_3, 14))
        self._chevron.setFixedSize(14, 14)
        row.addWidget(self._chevron)

    def set_collapsed(self, collapsed: bool) -> None:
        self._collapsed = collapsed
        self._chevron.setPixmap(
            icons.rotated("chev", self.theme.text_3, 14, -90)
            if collapsed
            else icons.pixmap("chev", self.theme.text_3, 14)
        )

    def set_summary(self, text: str) -> None:
        self.summary_label.setText(text)
        self.summary_label.setVisible(bool(text))

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()


class Group(QWidget):
    def __init__(self, theme: Theme, title: str, *, collapsed: bool = False):
        super().__init__()
        self.setObjectName("Group")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 10, 0, 10)
        column.setSpacing(0)
        self.header = GroupHeader(theme, title)
        column.addWidget(self.header)
        self.body = QWidget()
        self.body_layout = QVBoxLayout(self.body)
        self.body_layout.setContentsMargins(0, 0, 0, 0)
        self.body_layout.setSpacing(0)
        column.addWidget(self.body)
        # The gap under a field belongs to that field. When a coupling rule
        # hides it (an office note, an unused resize row) the gap goes too,
        # instead of leaving a hole between the visible rows.
        self._gaps: dict[QWidget, tuple[QSpacerItem, int]] = {}
        self._summary = ""
        self._forced = False
        self._user_collapsed = False
        self.header.clicked.connect(self.toggle)
        if collapsed:
            self.set_collapsed(True)

    def set_summary(self, text: str) -> None:
        """Keep a short value in the header so a collapsed group still reads."""
        self._summary = text
        self.header.set_summary(text)

    def set_available(self, available: bool, *, reason: str = "") -> None:
        """Collapse the section to its header when nothing in it applies.

        Expanding again restores the state the user last chose; a programmatic
        sync must not reopen a section they closed on purpose.
        """
        if available:
            if self._forced:
                self._forced = False
                self.set_collapsed(self._user_collapsed)
            self.header.set_summary(self._summary)
        else:
            if not self._forced:
                self._user_collapsed = self.header._collapsed
                self._forced = True
            self.set_collapsed(True)
            self.header.set_summary(reason)
        self.header.setProperty("unavailable", not available)
        repolish(self.header)

    def toggle(self) -> None:
        self.set_collapsed(not self.header._collapsed)

    def set_collapsed(self, collapsed: bool) -> None:
        self.header.set_collapsed(collapsed)
        self.body.setVisible(not collapsed)

    def add(self, widget: QWidget, *, gap: int = 12) -> None:
        self.body_layout.addWidget(widget)
        if not gap:
            return
        spacer = QSpacerItem(
            0, gap, QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        self.body_layout.addItem(spacer)
        self._gaps[widget] = (spacer, gap)
        widget.installEventFilter(self)
        self._sync_gaps()

    def _set_gap(self, widget: QWidget, height: int) -> None:
        record = self._gaps.get(widget)
        if record is None:
            return
        spacer, _gap = record
        if spacer.sizeHint().height() == height:
            return
        spacer.changeSize(0, height, QSizePolicy.Policy.Minimum,
                          QSizePolicy.Policy.Fixed)
        self.body_layout.invalidate()

    def _sync_gaps(self) -> None:
        """Give the trailing field the prototype's 2 px margin.

        Hidden fields lose their gap entirely, and only the last visible
        widget keeps a short gap (`.field:last-child`); any widget with its
        own trailing widget after it keeps its full gap.
        """
        last_visible: QWidget | None = None
        for index in range(self.body_layout.count()):
            item = self.body_layout.itemAt(index)
            widget = item.widget() if item is not None else None
            if widget is not None and not widget.isHidden():
                last_visible = widget
        for widget, (_spacer, gap) in self._gaps.items():
            if widget.isHidden():
                self._set_gap(widget, 0)
            elif widget is last_visible:
                self._set_gap(widget, 2)
            else:
                self._set_gap(widget, gap)

    def eventFilter(self, watched, event) -> bool:  # noqa: N802
        if (isinstance(watched, QWidget)
                and watched in self._gaps
                and event.type() in (QEvent.Type.Show, QEvent.Type.Hide)):
            self._sync_gaps()
        return super().eventFilter(watched, event)


class Inspector(QFrame):
    def __init__(self, theme: Theme):
        super().__init__()
        self.theme = theme
        self.setObjectName("Inspector")
        self.setFixedWidth(SIZES["inspector"])
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        scroll = QScrollArea()
        scroll.setObjectName("InspectorScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        # The prototype's inspector is overflow:auto. A long Video/Audio form
        # must never hide its Output group with no way to reach it.
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.scroll = scroll

        body = QWidget()
        body.setObjectName("InspectorBody")
        self.body = body
        self.column = QVBoxLayout(body)
        self.column.setContentsMargins(16, 14, 16, 20)
        self.column.setSpacing(4)

        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 13)
        head.addWidget(
            label("SETTINGS", size=11, weight=700, name="SectionLabel", color=theme.text_3, spacing=0.6)
        )
        head.addStretch(1)
        self.reset_button = IconButton(
            theme, "refresh", size=14, box=26, tooltip="Reset to defaults")
        head.addWidget(self.reset_button)
        self.column.addLayout(head)
        self.column.addSpacing(2)

        scroll.setWidget(body)
        outer.addWidget(scroll)
        self._slot_cursor = -1

    def add_group(
        self,
        title: str,
        *,
        slot: Slot | str | None = None,
        collapsed: bool = False,
    ) -> Group:
        if slot is None:
            rank = slot_for_title(title)
        elif isinstance(slot, str):
            rank = Slot[slot.strip().upper().replace(" ", "_")]
        else:
            rank = Slot(slot)
        if rank < self._slot_cursor:
            previous = Slot(self._slot_cursor).name
            raise ValueError(
                f"{title!r} ({rank.name}) cannot follow a {previous} group; "
                "keep Task, Source, Format, Options, Security, Output, After, "
                "Contents, Advanced in that order")
        self._slot_cursor = int(rank)
        group = Group(self.theme, title, collapsed=collapsed)
        group.slot = rank
        self.column.addWidget(group)
        return group

    def anchor_scroll(self, widget: QWidget | None):
        """Hold ``widget`` at its on-screen offset across a programmatic rebuild."""
        return anchored_scroll(self, widget)


# --------------------------------------------------------------------------- run bar
class RunBar(QFrame):
    def __init__(
        self,
        theme: Theme,
        *,
        summary: Sequence[tuple[str, str]],
        estimate: str,
        primary: str,
        secondary: str | None = "Save preset",
    ):
        super().__init__()
        self.theme = theme
        self.setObjectName("RunBar")
        self.setFixedHeight(SIZES["runbar"])
        row = QHBoxLayout(self)
        row.setContentsMargins(18, 0, 18, 0)
        row.setSpacing(14)

        summary_row = QHBoxLayout()
        summary_row.setContentsMargins(0, 0, 0, 0)
        summary_row.setSpacing(9)
        self._summary_labels: list[tuple[QLabel, str]] = []
        for text, role in summary:
            name = "RunSep" if role == "sep" else ("RunStrong" if role == "strong" else "RunSummary")
            colour = theme.text_3 if role == "sep" else (theme.text if role == "strong" else theme.text_2)
            if role == "normal":
                # The detail is the flexible part of the sentence. Eliding it
                # keeps a long destination or codec list from pushing the
                # primary button off the run bar at narrow widths.
                widget = ElidedLabel(text, theme, size=12, color=colour, name=name)
            else:
                widget = label(text, size=12, weight=600 if role == "strong" else 400,
                               name=name, color=colour)
            summary_row.addWidget(widget)
            self._summary_labels.append((widget, role))
        self.estimate_label = label(estimate, size=11, mono=True, name="RunEst", color=theme.text_3)
        summary_row.addWidget(self.estimate_label)
        row.addLayout(summary_row)
        row.addStretch(1)

        actions = QHBoxLayout()
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(8)
        self.secondary = None
        if secondary:
            self.secondary = Button(theme, secondary, variant="ghost")
            actions.addWidget(self.secondary)
        self.primary = PrimaryRunButton(theme, primary)
        actions.addWidget(self.primary)
        row.addLayout(actions)

    def set_summary(self, summary: Sequence[tuple[str, str]], estimate: str = "") -> None:
        """Update the live sentence without rebuilding the bar (keeps focus)."""
        for (widget, _role), (text, _new_role) in zip(self._summary_labels, summary):
            widget.setText(text)
        self.estimate_label.setText(estimate)


# --------------------------------------------------------------------------- activity
class JobRow(QFrame):
    clicked = Signal()

    def __init__(
        self,
        theme: Theme,
        *,
        icon: str,
        title: str,
        subtitle: str,
        progress_text: str,
        percent: str,
        value: float,
        state: str,
        tone: str = "live",
        running: bool = False,
        dim_bar: bool = False,
        show_actions: bool = True,
        clickable: bool = False,
    ):
        super().__init__()
        self.theme = theme
        self._dim_bar = dim_bar
        self._clickable = clickable
        self.setObjectName("JobRow")
        self.setMinimumHeight(50)
        if clickable:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        grid = QGridLayout(self)
        grid.setContentsMargins(12, 8, 12, 8)
        grid.setSpacing(12)
        grid.setColumnMinimumWidth(0, 26)
        grid.setColumnMinimumWidth(2, 150)
        grid.setColumnMinimumWidth(3, 90)
        grid.setColumnMinimumWidth(4, 66)
        grid.setColumnStretch(1, 1)

        icon_box = QFrame()
        icon_box.setObjectName("JobIcon")
        icon_box.setProperty("running", running)
        icon_box.setFixedSize(26, 26)
        icon_layout = QVBoxLayout(icon_box)
        icon_layout.setContentsMargins(0, 0, 0, 0)
        icon_layout.addWidget(
            icons_pixmap_label(theme, icon, 14, theme.accent if running else theme.text_2),
            0,
            Qt.AlignmentFlag.AlignCenter,
        )
        grid.addWidget(icon_box, 0, 0, Qt.AlignmentFlag.AlignVCenter)

        main = QVBoxLayout()
        main.setContentsMargins(0, 0, 0, 0)
        main.setSpacing(0)
        self._title_label = label(title, size=12.5, weight=600, name="JobTitle", color=theme.text)
        self._subtitle_label = label(subtitle, size=11, name="JobSub", color=theme.text_3)
        main.addWidget(self._title_label)
        main.addWidget(self._subtitle_label)
        grid.addLayout(main, 0, 1)

        progress = QVBoxLayout()
        progress.setContentsMargins(0, 0, 0, 0)
        progress.setSpacing(5)
        line = QHBoxLayout()
        line.setContentsMargins(0, 0, 0, 0)
        self._progress_text_label = label(
            progress_text, size=10.5, mono=True, name="JobProgressText", color=theme.text_3
        )
        self._percent_label = label(
            percent, size=10.5, mono=True, name="JobProgressText", color=theme.text_3
        )
        line.addWidget(self._progress_text_label)
        line.addStretch(1)
        line.addWidget(self._percent_label)
        progress.addLayout(line)
        self._bar = ProgressBar(theme)
        self._bar.set_value(value, 90 if dim_bar else 255)
        progress.addWidget(self._bar)
        grid.addLayout(progress, 0, 2)

        state_row = QHBoxLayout()
        state_row.setContentsMargins(0, 0, 0, 0)
        state_row.setSpacing(6)
        state_row.addStretch(1)
        tone_colour = {
            "live": theme.accent,
            "ok": theme.ok,
            "warn": theme.warn,
            "err": theme.danger,
        }.get(tone, theme.text_3)
        state_row.addWidget(Dot(tone_colour), 0, Qt.AlignmentFlag.AlignVCenter)
        self._state_label = label(
            state, size=11.5, name="JobState", color=theme.ok if tone == "ok" else theme.text_2
        )
        state_row.addWidget(self._state_label)
        grid.addLayout(state_row, 0, 3)

        actions = QHBoxLayout()
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(2)
        actions.addStretch(1)
        if show_actions:
            actions.addWidget(IconButton(theme, "pause" if running else "play", size=13, box=24))
            actions.addWidget(IconButton(theme, "x", size=13, box=24))
        elif clickable:
            open_button = IconButton(theme, "external", size=13, box=24, tooltip="Open")
            open_button.clicked.connect(self.clicked.emit)
            actions.addWidget(open_button)
        grid.addLayout(actions, 0, 4)

    def set_progress(self, value: float, percent: str | None = None,
                     progress_text: str | None = None, state: str | None = None) -> None:
        """Update a live row in place so progress does not rebuild the strip."""
        self._bar.set_value(max(0.0, min(1.0, value)), 90 if self._dim_bar else 255)
        if percent is not None:
            self._percent_label.setText(percent)
        if progress_text is not None:
            self._progress_text_label.setText(progress_text)
        if state is not None:
            self._state_label.setText(state)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if self._clickable and event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()


class ActivityBar(QFrame):
    def __init__(self, theme: Theme):
        super().__init__()
        self.theme = theme
        self._expanded = False
        self.setObjectName("ActivityBar")
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)

        head = QWidget()
        head.setFixedHeight(SIZES["activity"])
        row = QHBoxLayout(head)
        row.setContentsMargins(14, 0, 14, 0)
        row.setSpacing(10)

        self.toggle = QPushButton()
        self.toggle.setObjectName("ActivityToggle")
        self.toggle.setFixedHeight(28)
        self.toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        toggle_row = QHBoxLayout(self.toggle)
        toggle_row.setContentsMargins(8, 0, 8, 0)
        toggle_row.setSpacing(7)
        self._title = label(
            "ACTIVITY", size=11, weight=700, name="ActivityTitle", color=theme.text_2, spacing=0.6
        )
        self._title.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        toggle_row.addWidget(self._title)
        self._chevron = QLabel()
        self._chevron.setFixedSize(14, 14)
        self._chevron.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        toggle_row.addWidget(self._chevron)
        metrics = QFontMetrics(self._title.font())
        self.toggle.setFixedWidth(8 + metrics.horizontalAdvance("ACTIVITY") + 7 + 14 + 8)
        self.toggle.clicked.connect(self.toggle_expanded)
        row.addWidget(self.toggle)

        self.live_row = QHBoxLayout()
        self.live_row.setContentsMargins(0, 0, 0, 0)
        self.live_row.setSpacing(6)
        self.live_row.addWidget(
            LiveChip(theme, "Images", "image", progress=0.58, percent="58%")
        )
        self.live_row.addWidget(LiveChip(theme, "Video", "film", state="queued"))
        self.live_row.addWidget(LiveChip(theme, "Archive", "archive", state="live"))
        self.live_row.addStretch(1)
        row.addLayout(self.live_row, 1)

        self.summary = QHBoxLayout()
        self.summary.setContentsMargins(0, 0, 0, 0)
        self.summary.setSpacing(14)
        for colour, text in ((theme.accent, "1 running"), (theme.text_3, "2 waiting"), (theme.ok, "12 done")):
            stat = QHBoxLayout()
            stat.setContentsMargins(0, 0, 0, 0)
            stat.setSpacing(6)
            stat.addWidget(Dot(colour), 0, Qt.AlignmentFlag.AlignVCenter)
            stat.addWidget(label(text, size=11.5, color=theme.text_3))
            self.summary.addLayout(stat)
        self.summary.addStretch(1)
        row.addLayout(self.summary, 1)
        self.summary_widgets = []
        for index in range(self.summary.count()):
            item = self.summary.itemAt(index)
            if item.widget():
                self.summary_widgets.append(item.widget())
        # Keep the summary hidden until expanded; the live strip is the collapsed view.
        for index in range(self.summary.count()):
            item = self.summary.itemAt(index)
            if item.layout():
                for child in range(item.layout().count()):
                    widget = item.layout().itemAt(child).widget()
                    if widget:
                        widget.setVisible(False)

        self.right = QHBoxLayout()
        self.right.setContentsMargins(0, 0, 0, 0)
        self.right.setSpacing(6)
        self.clear_button = Button(theme, "Clear finished", variant="ghost", small=True)
        self.clear_button.setVisible(False)
        self.history_button = Button(theme, "Open full history", variant="ghost", small=True)
        self.history_button.clicked.connect(self.toggle_expanded)
        self.right.addWidget(self.clear_button)
        self.right.addWidget(self.history_button)
        row.addLayout(self.right)
        column.addWidget(head)

        self.body = QWidget()
        body_column = QVBoxLayout(self.body)
        body_column.setContentsMargins(14, 0, 14, 12)
        body_column.setSpacing(6)
        body_column.addWidget(
            JobRow(
                theme,
                icon="image",
                title="Convert 24 images to WebP",
                subtitle="Images tab · C:\\Out\\WebP",
                progress_text="14 / 24 files",
                percent="58%",
                value=0.58,
                state="Running",
                tone="live",
                running=True,
            )
        )
        body_column.addWidget(
            JobRow(
                theme,
                icon="film",
                title="Encode 3 videos · H.264 CRF 23",
                subtitle="Video tab · D:\\Export",
                progress_text="waiting for start",
                percent="—",
                value=0.0,
                state="Queued",
                tone="warn",
            )
        )
        body_column.addWidget(
            JobRow(
                theme,
                icon="archive",
                title="Live Archive · D:\\Drop",
                subtitle="Service · 128 items archived",
                progress_text="watching",
                percent="idle",
                value=1.0,
                state="Watching",
                tone="live",
                dim_bar=True,
            )
        )
        self.body.setVisible(False)
        column.addWidget(self.body)
        self._sync()

    def _sync(self) -> None:
        self._chevron.setPixmap(
            icons.pixmap("chev", self.theme.text_2, 14)
            if self._expanded
            else icons.rotated("chev", self.theme.text_2, 14, 180)
        )
        # Hide the live chips as a group by hiding their container widgets.
        for index in range(self.live_row.count()):
            widget = self.live_row.itemAt(index).widget()
            if widget:
                widget.setVisible(not self._expanded)
        for index in range(self.summary.count()):
            item = self.summary.itemAt(index)
            if item.layout():
                for child in range(item.layout().count()):
                    widget = item.layout().itemAt(child).widget()
                    if widget:
                        widget.setVisible(self._expanded)
        self.clear_button.setVisible(self._expanded)

    def toggle_expanded(self) -> None:
        self._expanded = not self._expanded
        self.body.setVisible(self._expanded)
        self._sync()

    def set_expanded(self, expanded: bool) -> None:
        if expanded != self._expanded:
            self.toggle_expanded()
