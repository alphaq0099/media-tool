"""Small design-system widgets shared by every session.

Each widget paints with the Theme object or relies on generated QSS, never on
hard-coded colours. That is what makes a theme switch instant and consistent.
"""
from __future__ import annotations

from typing import Callable, Sequence

from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QPoint,
    QPointF,
    QPropertyAnimation,
    QRectF,
    QSize,
    Qt,
    Property,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFontMetrics,
    QIcon,
    QLinearGradient,
    QPainter,
    QPalette,
    QPen,
    QPixmap,
    QRadialGradient,
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QButtonGroup,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListView,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QSlider,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QVBoxLayout,
    QWidget,
)

from . import icons
from .fonts import font
from .tokens import MOTION, Theme, qcolor


def repolish(widget: QWidget) -> None:
    widget.style().unpolish(widget)
    widget.style().polish(widget)
    widget.update()


def tint(widget: QWidget, color: str) -> None:
    """Set text colour through the palette, so QSS rules still win."""
    palette = widget.palette()
    palette.setColor(QPalette.ColorRole.WindowText, qcolor(color))
    widget.setPalette(palette)


def label(
    text: str = "",
    *,
    size: float = 13.0,
    weight: int = 400,
    color: str | None = None,
    mono: bool = False,
    name: str | None = None,
    spacing: float = 0.0,
    wrap: bool = False,
    align: Qt.AlignmentFlag | None = None,
) -> QLabel:
    widget = QLabel(text)
    if name:
        widget.setObjectName(name)
    widget.setFont(font(size, weight, mono=mono, spacing=spacing))
    if color:
        tint(widget, color)
    if wrap:
        widget.setWordWrap(True)
    if align is not None:
        widget.setAlignment(align)
    return widget


def icon_label(theme: Theme, name: str, size: int = 16, color: str | None = None) -> QLabel:
    widget = QLabel()
    widget.setPixmap(icons.pixmap(name, color or theme.text_3, size))
    widget.setFixedSize(size, size)
    return widget


class Mark(QWidget):
    """The 26 px app mark: accent gradient, rounded, letter M."""

    def __init__(self, theme: Theme):
        super().__init__()
        self.theme = theme
        self.setFixedSize(26, 26)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        gradient = QLinearGradient(0, 0, 26, 26)
        gradient.setColorAt(0.0, qcolor(self.theme.mark_a))
        gradient.setColorAt(1.0, qcolor(self.theme.mark_b))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(gradient)
        painter.drawRoundedRect(QRectF(0, 0, 26, 26), 8, 8)
        painter.setPen(qcolor(self.theme.mark_ink))
        painter.setFont(font(13, 800))
        painter.drawText(QRectF(0, 0, 26, 26), Qt.AlignmentFlag.AlignCenter, "M")
        painter.end()


class Dot(QWidget):
    def __init__(self, color: str, size: int = 6):
        super().__init__()
        self._color = color
        self.setFixedSize(size, size)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(qcolor(self._color))
        painter.drawEllipse(QRectF(0, 0, self.width(), self.height()))
        painter.end()


class MiniBar(QWidget):
    """54 x 3 progress used inside collapsed activity chips."""

    def __init__(self, theme: Theme):
        super().__init__()
        self.theme = theme
        self._value = 0.0
        self.setFixedSize(54, 3)

    def set_value(self, value: float) -> None:
        self._value = max(0.0, min(1.0, value))
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(qcolor(self.theme.surface_3))
        painter.drawRoundedRect(QRectF(0, 0, self.width(), 3), 1.5, 1.5)
        if self._value:
            painter.setBrush(qcolor(self.theme.accent))
            painter.drawRoundedRect(QRectF(0, 0, self.width() * self._value, 3), 1.5, 1.5)
        painter.end()


class ProgressBar(QWidget):
    def __init__(self, theme: Theme, height: int = 4):
        super().__init__()
        self.theme = theme
        self._value = 0.0
        self._alpha = 255
        self.setFixedHeight(height)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_value(self, value: float, alpha: int = 255) -> None:
        self._value = max(0.0, min(1.0, value))
        self._alpha = alpha
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(qcolor(self.theme.surface_3))
        painter.drawRoundedRect(QRectF(0, 0, self.width(), self.height()), 2, 2)
        if self._value:
            colour = qcolor(self.theme.accent)
            colour.setAlpha(self._alpha)
            painter.setBrush(colour)
            painter.drawRoundedRect(
                QRectF(0, 0, self.width() * self._value, self.height()), 2, 2
            )
        painter.end()


class ElidedLabel(QWidget):
    """Single-line label that ellipsizes instead of clipping."""

    def __init__(self, text: str, theme: Theme, *, size: float = 12.5, weight: int = 400,
                 color: str | None = None, mono: bool = False,
                 mode: Qt.TextElideMode = Qt.TextElideMode.ElideRight,
                 name: str = ""):
        super().__init__()
        self._text = text
        self._theme = theme
        self._color = color or theme.text
        self._mode = mode
        if name:
            self.setObjectName(name)
        self.setFont(font(size, weight, mono=mono))
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        self.setMinimumWidth(0)

    def setText(self, text: str) -> None:  # noqa: N802
        if text == self._text:
            return
        self._text = text
        # The label's width follows its text. Without this the layout keeps the
        # old size hint and a longer summary paints clipped under its neighbour.
        self.updateGeometry()
        self.update()

    def text(self) -> str:
        return self._text

    def sizeHint(self) -> QSize:  # noqa: N802
        # Ask for a few pixels more than the measured text. At 125–200 % DPI
        # the painter rounds text a little wider than QFontMetrics reports, so
        # an exact-width label would elide its last letters even when the
        # layout had room. The slack also leaves a little air before the
        # group chevron.
        metrics = QFontMetrics(self.font())
        return QSize(metrics.horizontalAdvance(self._text) + 6, metrics.height())

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setFont(self.font())
        painter.setPen(qcolor(self._color))
        metrics = QFontMetrics(self.font())
        text = metrics.elidedText(self._text, self._mode, self.width())
        painter.drawText(self.rect(), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, text)
        painter.end()


class IconButton(QPushButton):
    def __init__(
        self,
        theme: Theme,
        name: str,
        *,
        size: int = 16,
        box: int = 30,
        tooltip: str = "",
        color: str | None = None,
        active_color: str | None = None,
    ):
        super().__init__()
        self.setObjectName("IconButton")
        self.setFixedSize(box, box)
        self.setIconSize(QSize(size, size))
        self.setIcon(
            icons.icon(
                name,
                color or theme.text_2,
                size,
                active=active_color or theme.text,
            )
        )
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        if tooltip:
            self.setToolTip(tooltip)


class Button(QPushButton):
    def __init__(
        self,
        theme: Theme,
        text: str,
        *,
        variant: str = "secondary",
        icon: str | None = None,
        small: bool = False,
    ):
        super().__init__(text)
        names = {"secondary": "Secondary", "ghost": "Ghost", "primary": "Primary",
                 "danger": "Danger"}
        small_names = {"ghost": "GhostSmall", "danger": "DangerSmall"}
        self.setObjectName(small_names.get(variant, names[variant]) if small else names[variant])
        self.setFont(font(11.5 if small else 12.5, 600))
        self.setFixedHeight(27 if small else 32)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        if icon:
            colour = theme.accent_ink if variant == "primary" else {
                "ghost": theme.text_2, "danger": theme.danger,
            }.get(variant, theme.text)
            self.setIcon(icons.icon(icon, colour, 14))
            self.setIconSize(QSize(14, 14))


class PrimaryRunButton(QAbstractButton):
    """Primary action with an inline key hint, as drawn in the prototype."""

    def __init__(self, theme: Theme, text: str, key: str = "⏎"):
        super().__init__()
        self.theme = theme
        self._text = text
        self._key = key
        self._hover = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setFont(font(12.5, 650))
        key_font = font(10, 600, mono=True)
        key_metrics = QFontMetrics(key_font)
        self._key_width = max(18, key_metrics.horizontalAdvance(key) + 10)
        self._fit()

    def _fit(self) -> None:
        metrics = QFontMetrics(self.font())
        self.setFixedSize(
            13 + 14 + 7 + metrics.horizontalAdvance(self._text) + 8 + self._key_width + 12,
            32,
        )

    def setText(self, text: str) -> None:  # noqa: N802
        """Keep the painted label and the button width in step with the action."""
        self._text = text
        super().setText(text)
        self._fit()
        self.update()

    def text(self) -> str:
        return self._text

    def enterEvent(self, event) -> None:  # noqa: N802
        self._hover = True
        self.update()

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hover = False
        self.update()

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if self.isEnabled() and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.click()
            return
        super().keyPressEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        enabled = self.isEnabled()
        if not enabled:
            bg = qcolor(self.theme.surface_3)
            fg = self.theme.text_3
        else:
            bg = qcolor(self.theme.accent)
            if self.isDown():
                bg = bg.darker(108)
            elif self._hover:
                bg = bg.lighter(107)
            fg = self.theme.accent_ink
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(bg)
        painter.drawRoundedRect(QRectF(0, 0, self.width(), self.height()), 8, 8)
        if enabled and self.hasFocus():
            focus_pen = QPen(qcolor(self.theme.text), 1.5)
            painter.setPen(focus_pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(QRectF(1, 1, self.width() - 2, self.height() - 2), 7, 7)

        painter.drawPixmap(13, 9, icons.pixmap("play", fg, 14))
        painter.setPen(qcolor(fg))
        painter.setFont(self.font())
        text_x = 13 + 14 + 7
        painter.drawText(
            QRectF(text_x, 0, self.width() - text_x - self._key_width - 20, self.height()),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            self._text,
        )

        key_rect = QRectF(
            self.width() - 12 - self._key_width,
            (self.height() - 16) / 2,
            self._key_width,
            16,
        )
        ink = qcolor(fg)
        ink.setAlpha(38)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(ink)
        painter.drawRoundedRect(key_rect, 4, 4)

        # Return-key arrow, drawn so it never depends on an installed symbol font.
        pen = QPen(qcolor(fg), 1.3)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        centre = key_rect.center()
        left = centre.x() - 3.5
        right = centre.x() + 3.5
        top = centre.y() - 3.0
        bottom = centre.y() + 2.5
        painter.drawLine(QPointF(right, top), QPointF(right, bottom))
        painter.drawLine(QPointF(right, bottom), QPointF(left + 1, bottom))
        painter.drawLine(QPointF(left + 2.6, bottom - 2.0), QPointF(left, bottom))
        painter.drawLine(QPointF(left + 2.6, bottom + 2.0), QPointF(left, bottom))
        painter.end()


class Chip(QFrame):
    def __init__(
        self,
        theme: Theme,
        text: str,
        *,
        num: str | None = None,
        icon: str | None = None,
        accent: bool = False,
        num_first: bool = False,
    ):
        super().__init__()
        self.setObjectName("Chip")
        self.setProperty("accent", accent)
        self.setFixedHeight(26)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        row = QHBoxLayout(self)
        row.setContentsMargins(9, 0, 9, 0)
        row.setSpacing(6)
        if icon:
            row.addWidget(icon_label(theme, icon, 14, theme.accent if accent else theme.text_2))
        number = None
        if num is not None:
            number = label(
                num,
                size=11,
                weight=600,
                mono=True,
                name="ChipNum",
                color=theme.accent if accent else theme.text,
            )
        if num_first and number is not None:
            row.addWidget(number)
        self._text_label = label(
            text, size=11.5, color=theme.accent if accent else theme.text_2)
        row.addWidget(self._text_label)
        if not num_first and number is not None:
            row.addWidget(number)
        self._num_label = number

    def set_values(self, text: str | None = None, num: str | None = None) -> None:
        """Update a summary chip in place (file count and total size)."""
        if text is not None:
            self._text_label.setText(text)
        if num is not None and self._num_label is not None:
            self._num_label.setText(num)
        self.adjustSize()


class Segmented(QFrame):
    def __init__(
        self,
        theme: Theme,
        items: Sequence[str],
        *,
        index: int = 0,
        full: bool = False,
        on_change: Callable[[int], None] | None = None,
    ):
        super().__init__()
        self.setObjectName("Segment")
        self.setFixedHeight(32 if full else 30)
        row = QHBoxLayout(self)
        row.setContentsMargins(2, 2, 2, 2)
        row.setSpacing(2)
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._buttons: list[QPushButton] = []
        for position, text in enumerate(items):
            button = QPushButton(text)
            button.setObjectName("SegmentButton")
            button.setCheckable(True)
            button.setFixedHeight(26 if full else 24)
            button.setFont(font(11.5, 400))
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            if full:
                button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            button.setProperty("on", position == index)
            self._group.addButton(button, position)
            row.addWidget(button)
            self._buttons.append(button)
        self._buttons[index].setChecked(True)
        self._on_change = on_change
        self._group.idClicked.connect(self._clicked)

    def _clicked(self, position: int) -> None:
        for index, button in enumerate(self._buttons):
            button.setProperty("on", index == position)
            repolish(button)
        if self._on_change:
            self._on_change(position)

    def current(self) -> int:
        return self._group.checkedId()

    def set_index(self, position: int) -> None:
        if not 0 <= position < len(self._buttons):
            return
        if self._group.checkedId() == position:
            return
        self._buttons[position].setChecked(True)
        self._clicked(position)

    def set_item_enabled(self, position: int, enabled: bool) -> None:
        """Disable one choice without hiding it (e.g. VP9 cannot use a size target)."""
        self._buttons[position].setEnabled(enabled)


class Switch(QWidget):
    toggled = Signal(bool)

    def __init__(self, theme: Theme, checked: bool = False):
        super().__init__()
        self.theme = theme
        self._checked = bool(checked)
        self._position = 1.0 if checked else 0.0
        self.setFixedSize(36, 20)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._animation = QPropertyAnimation(self, b"knob", self)
        self._animation.setDuration(MOTION["expand"])
        self._animation.setEasingCurve(QEasingCurve.Type.OutCubic)

    def _get_knob(self) -> float:
        return self._position

    def _set_knob(self, value: float) -> None:
        self._position = value
        self.update()

    knob = Property(float, _get_knob, _set_knob)

    def isChecked(self) -> bool:  # noqa: N802
        return self._checked

    def setChecked(self, value: bool, animate: bool = False) -> None:  # noqa: N802
        value = bool(value)
        if value == self._checked and not animate:
            self._position = 1.0 if value else 0.0
            self.update()
            return
        self._checked = value
        target = 1.0 if value else 0.0
        if animate and self.isVisible():
            self._animation.stop()
            self._animation.setStartValue(self._position)
            self._animation.setEndValue(target)
            self._animation.start()
        else:
            self._animation.stop()
            self._position = target
            self.update()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if not self.isEnabled():
            return
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(
            event.position().toPoint()
        ):
            self.setChecked(not self._checked, animate=True)
            self.toggled.emit(self._checked)

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if not self.isEnabled():
            super().keyPressEvent(event)
            return
        if event.key() in (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.setChecked(not self._checked, animate=True)
            self.toggled.emit(self._checked)
            return
        super().keyPressEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        enabled = self.isEnabled()
        track = QRectF(0.5, 0.5, 35, 19)
        if not enabled:
            painter.setOpacity(0.45)
        painter.setPen(qcolor(self.theme.accent_line if self._checked else self.theme.border_2))
        painter.setBrush(
            qcolor(self.theme.accent_soft if self._checked else self.theme.surface_3)
        )
        painter.drawRoundedRect(track, 9.5, 9.5)
        x = 2 + 16 * self._position
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(qcolor(self.theme.accent if self._checked else self.theme.text_3))
        painter.drawEllipse(QRectF(x, 3, 14, 14))
        if enabled and self.hasFocus():
            painter.setPen(QPen(qcolor(self.theme.accent), 1.5))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(QRectF(0.75, 0.75, 34.5, 18.5), 9.25, 9.25)
        painter.end()


class SwitchRow(QWidget):
    def __init__(
        self,
        theme: Theme,
        title: str,
        *,
        note: str | None = None,
        checked: bool = False,
        on_change: Callable[[bool], None] | None = None,
    ):
        super().__init__()
        self.setFixedHeight(32)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        if note:
            self.setToolTip(note)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(10)
        row.addWidget(label(title, size=12.5, color=theme.text, name="SwitchTitle"))
        row.addStretch(1)
        self.switch = Switch(theme, checked)
        row.addWidget(self.switch)
        if on_change:
            self.switch.toggled.connect(on_change)


class RangeSlider(QSlider):
    """Slider painted like the browser control in the prototype.

    Clicking anywhere on the track jumps straight to that value, and the wheel
    is left to the inspector: scrolling the form must never retune a setting.
    """

    def __init__(self, theme: Theme, orientation: Qt.Orientation = Qt.Orientation.Horizontal):
        super().__init__(orientation)
        self.theme = theme
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(18)

    def _value_at(self, x: float) -> int:
        span = self.maximum() - self.minimum()
        if span <= 0:
            return self.minimum()
        usable = max(1.0, self.width() - 16.0)
        ratio = min(1.0, max(0.0, (x - 8.0) / usable))
        return self.minimum() + int(round(ratio * span))

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return
        self.setValue(self._value_at(event.position().x()))
        self.setSliderDown(True)
        event.accept()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self.isSliderDown():
            self.setValue(self._value_at(event.position().x()))
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if self.isSliderDown() and event.button() == Qt.MouseButton.LeftButton:
            self.setValue(self._value_at(event.position().x()))
            self.setSliderDown(False)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def wheelEvent(self, event) -> None:  # noqa: N802
        event.ignore()

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        height = 8.0
        centre = self.height() / 2
        track = QRectF(0.5, centre - height / 2, self.width() - 1, height)
        span = self.maximum() - self.minimum()
        ratio = (self.value() - self.minimum()) / span if span else 0.0
        handle_x = 8 + (self.width() - 16) * ratio

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(qcolor(self.theme.slider_track))
        painter.drawRoundedRect(track, 4, 4)
        if ratio > 0:
            fill = QRectF(0.5, centre - height / 2, max(height, handle_x), height)
            painter.setBrush(qcolor(self.theme.accent))
            painter.drawRoundedRect(fill, 4, 4)

        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(qcolor(self.theme.slider_edge), 1))
        painter.drawRoundedRect(track.adjusted(0.5, 0.5, -0.5, -0.5), 3.5, 3.5)

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(qcolor(self.theme.accent))
        painter.drawEllipse(QRectF(handle_x - 8, centre - 8, 16, 16))
        painter.end()


class RangeField(QWidget):
    def __init__(
        self,
        theme: Theme,
        title: str,
        *,
        hint: str = "",
        minimum: int = 0,
        maximum: int = 100,
        value: int = 50,
        suffix: str = "",
    ):
        super().__init__()
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(6)

        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.addWidget(label(title, size=11.5, color=theme.text_2, name="FieldLabel"))
        head.addStretch(1)
        self.hint_label = None
        if hint:
            self.hint_label = label(hint, size=10.5, color=theme.text_3, name="FieldHint")
            head.addWidget(self.hint_label)
        column.addLayout(head)

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(10)
        self.slider = RangeSlider(theme)
        self.slider.setRange(minimum, maximum)
        self.slider.setValue(value)
        row.addWidget(self.slider, 1)
        self.value_label = label(
            str(value), size=11.5, weight=600, mono=True, name="RangeValue",
            color=theme.text, align=Qt.AlignmentFlag.AlignCenter,
        )
        self.value_label.setFixedSize(44, 22)
        row.addWidget(self.value_label)
        if suffix:
            row.addWidget(label(suffix, size=11.5, color=theme.text_3, name="FieldSuffix"))
        column.addLayout(row)

        self.slider.valueChanged.connect(self._changed)

    def _changed(self, value: int) -> None:
        self.value_label.setText(str(value))

    def set_hint(self, text: str) -> None:
        if self.hint_label is not None:
            self.hint_label.setText(text)


class TextField(QWidget):
    def __init__(
        self,
        theme: Theme,
        title: str,
        *,
        value: str = "",
        mono: bool = False,
        suffix: str = "",
    ):
        super().__init__()
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(6)
        column.addWidget(label(title, size=11.5, color=theme.text_2, name="FieldLabel"))
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        self.edit = QLineEdit(value)
        self.edit.setObjectName("Input")
        self.edit.setFixedHeight(32)
        self.edit.setFont(font(12 if mono else 12.5, 400, mono=mono))
        row.addWidget(self.edit, 1)
        if suffix:
            row.addWidget(label(suffix, size=11.5, color=theme.text_3, name="FieldSuffix"))
        column.addLayout(row)


class TextAreaField(QWidget):
    """A small multiline input for ranges, lists and other line-oriented drafts."""

    def __init__(
        self,
        theme: Theme,
        title: str,
        *,
        value: str = "",
        placeholder: str = "",
        height: int = 96,
        mono: bool = True,
    ):
        super().__init__()
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(6)
        column.addWidget(label(title, size=11.5, color=theme.text_2, name="FieldLabel"))
        self.edit = QPlainTextEdit(value)
        self.edit.setObjectName("Input")
        self.edit.setFixedHeight(height)
        self.edit.setPlaceholderText(placeholder)
        self.edit.setFont(font(12 if mono else 12.5, 400, mono=mono))
        self.edit.setTabChangesFocus(True)
        column.addWidget(self.edit)


class _SelectItemDelegate(QStyledItemDelegate):
    """Paint the row under the pointer, which the style sheet cannot.

    The list must look the same whatever is selected: a band on the current
    choice made the open menu change shape as the value changed, and a stale
    current row could band the wrong line. Only the row the pointer is about
    to pick is tinted, so every option keeps one uniform surface.
    """

    def __init__(self, theme: Theme):
        super().__init__()
        self.theme = theme
        self.hovered = -1
        self.view = None

    def attach(self, view) -> None:
        self.view = view
        view.setMouseTracking(True)
        view.viewport().setMouseTracking(True)
        view.viewport().installEventFilter(self)

    def _track(self, point: QPoint) -> None:
        index = self.view.indexAt(point) if self.view is not None else None
        row = index.row() if index is not None and index.isValid() else -1
        if row != self.hovered:
            self.hovered = row
            if self.view is not None:
                self.view.viewport().update()

    def eventFilter(self, watched, event) -> bool:  # noqa: N802
        if event.type() == QEvent.Type.MouseMove:
            self._track(event.position().toPoint())
        elif event.type() == QEvent.Type.Leave:
            self.hovered = -1
            if self.view is not None:
                self.view.viewport().update()
        return super().eventFilter(watched, event)

    def paint(self, painter, option, index) -> None:
        if index.row() == self.hovered:
            painter.fillRect(option.rect, qcolor(self.theme.accent_soft))
        # The current row must not paint its own band: the popup is a list of
        # equal choices, and the field above already shows the chosen value.
        clean = QStyleOptionViewItem(option)
        clean.state &= ~QStyle.StateFlag.State_Selected
        super().paint(painter, clean, index)


class _SelectView(QListView):
    """The popup list, held to the field's width without a post-show resize.

    Some platform styles size the popup to its longest item, which can push it
    past the right edge of the window. Resizing the popup window after it is
    shown fixes the width but leaves the view's click mapping behind, so a
    click closes the list without picking the row. Answering the size hint
    before the popup is built keeps geometry and hit-testing in step.
    """

    def __init__(self, owner: "Select"):
        super().__init__()
        self._owner = owner

    def sizeHint(self) -> QSize:  # noqa: N802
        hint = super().sizeHint()
        return QSize(self._owner.width(), hint.height())


class Select(QComboBox):
    def __init__(self, theme: Theme, items: Sequence[str], *, index: int = 0):
        super().__init__()
        self.theme = theme
        self.setObjectName("Select")
        self.addItems(list(items))
        self.setCurrentIndex(index)
        self.setFixedHeight(32)
        self.setFont(font(12.5))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._delegate = _SelectItemDelegate(theme)
        self.setView(_SelectView(self))

    def showPopup(self) -> None:  # noqa: N802
        # Build the popup view only when a list is opened, and give it the
        # delegate that paints the row under the pointer.
        view = self.view()
        if self._delegate.view is not view:
            view.setItemDelegate(self._delegate)
            self._delegate.attach(view)
        # Round the popup window cleanly without wiping the list's own surface.
        popup = view.parentWidget()
        if popup is not None:
            popup.setObjectName("SelectPopupContainer")
            popup.setWindowFlags(
                Qt.WindowType.Popup
                | Qt.WindowType.FramelessWindowHint
                | Qt.WindowType.NoDropShadowWindowHint
            )
            popup.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            popup.setAutoFillBackground(False)
            popup.setStyleSheet("#SelectPopupContainer { background: transparent; border: none; }")
        view.setObjectName("SelectPopup")
        view.setStyleSheet(
            f"QListView#SelectPopup {{"
            f"  background: {self.theme.surface_2};"
            f"  border: 1px solid {self.theme.border_2};"
            f"  border-radius: 8px;"
            f"  padding: 4px;"
            f"  color: {self.theme.text};"
            f"  outline: none;"
            f"}}"
            f"QListView#SelectPopup::item {{"
            f"  min-height: 28px;"
            f"  padding: 0 10px;"
            f"  border-radius: 6px;"
            f"}}"
        )
        # A new list opens with no row under the pointer.
        self._delegate.hovered = -1
        super().showPopup()
        if popup is not None:
            below = self.mapToGlobal(QPoint(0, self.height() + 4))
            screen = self.screen()
            if screen is not None:
                bounds = screen.availableGeometry()
                if below.y() + popup.height() > bounds.bottom():
                    below.setY(max(bounds.top(), self.mapToGlobal(QPoint(0, 0)).y() - popup.height() - 4))
            popup.move(below)

    def set_items(self, items: Sequence[str], *, index: int | None = None) -> None:
        """Replace the choices without announcing a change mid-update."""
        choices = list(items)
        previous = self.currentIndex() if index is None else index
        self.blockSignals(True)
        self.clear()
        self.addItems(choices)
        if choices:
            self.setCurrentIndex(max(0, min(previous, len(choices) - 1)))
        self.blockSignals(False)

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.drawPixmap(
            self.width() - 22,
            (self.height() - 12) // 2,
            icons.pixmap("chev", self.theme.text_3, 12),
        )
        painter.end()

    def wheelEvent(self, event) -> None:  # noqa: N802
        """Scrolling a form must never change a choice by accident.

        A closed select ignores the wheel whether or not it happens to hold
        focus; the page keeps scrolling instead. Opening the list and scrolling
        it still works, because those events go to the popup's own view.
        """
        if self.view().isVisible():
            super().wheelEvent(event)
        else:
            event.ignore()


class SelectField(QWidget):
    def __init__(
        self,
        theme: Theme,
        title: str,
        items: Sequence[str],
        *,
        hint: str = "",
        index: int = 0,
    ):
        super().__init__()
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(6)
        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.addWidget(label(title, size=11.5, color=theme.text_2, name="FieldLabel"))
        head.addStretch(1)
        self.hint_label = None
        if hint:
            self.hint_label = label(hint, size=10.5, color=theme.text_3, name="FieldHint")
            head.addWidget(self.hint_label)
        column.addLayout(head)
        self.select = Select(theme, items, index=index)
        column.addWidget(self.select)

    def set_hint(self, hint: str) -> None:
        if self.hint_label is not None:
            self.hint_label.setText(hint)


class CheckBox(QFrame):
    def __init__(self, theme: Theme, checked: bool = False):
        super().__init__()
        self.setObjectName("CheckBox")
        self.setFixedSize(14, 14)
        self.setProperty("checked", checked)
        self._check = icon_label(theme, "check", 10, theme.accent_ink)
        self._check.setParent(self)
        self._check.move(2, 2)
        self._check.setVisible(checked)

    def setChecked(self, checked: bool) -> None:  # noqa: N802
        self.setProperty("checked", checked)
        self._check.setVisible(checked)
        repolish(self)


class LiveChip(QWidget):
    """One active session in the collapsed activity strip."""

    clicked = Signal()

    def __init__(
        self,
        theme: Theme,
        name: str,
        icon: str,
        *,
        progress: float | None = None,
        state: str = "running",
        percent: str | None = None,
    ):
        super().__init__()
        self.theme = theme
        self._name = name
        self._icon = icon
        self._progress = progress
        self._state = state
        self._percent = percent
        self._hover = False
        self._selected = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(26)
        metrics = QFontMetrics(font(11.5, 600))
        name_width = metrics.horizontalAdvance(name)
        tail = 0
        if progress is not None:
            tail = 8 + 54 + 8 + 38
        elif state in ("live", "watching", "paused"):
            tail = 8 + 6 + 5 + max(24, metrics.horizontalAdvance("paused" if state == "paused" else "live"))
        else:
            tail = 8 + 54 + 8 + metrics.horizontalAdvance(state)
        self.setFixedWidth(9 + 14 + 7 + name_width + tail + 9)
        self.setToolTip(f"{name} — {state}")

    def set_progress(self, progress: float | None, percent: str | None = None) -> None:
        """Update in place so a running lane does not rebuild the strip."""
        self._progress = progress
        self._percent = percent
        self.update()

    def set_state(self, state: str) -> None:
        if state != self._state:
            self._state = state
            self.setToolTip(f"{self._name} — {state}")
            self.update()

    def set_selected(self, selected: bool) -> None:
        if selected != self._selected:
            self._selected = selected
            self.update()

    def enterEvent(self, event) -> None:  # noqa: N802
        self._hover = True
        self.update()

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hover = False
        self.update()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(qcolor(self.theme.accent_line if self._selected
                              else self.theme.border_2 if self._hover
                              else self.theme.border))
        painter.setBrush(qcolor(self.theme.accent_soft if self._selected
                                else self.theme.surface_3 if self._hover
                                else self.theme.surface_2))
        painter.drawRoundedRect(QRectF(0.5, 0.5, self.width() - 1, 25), 7, 7)

        painter.drawPixmap(9, 6, icons.pixmap(self._icon, self.theme.accent, 14))
        painter.setFont(font(11.5, 600))
        painter.setPen(qcolor(self.theme.text))
        name_x = 30
        painter.drawText(
            QRectF(name_x, 0, self.width() - name_x, self.height()),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            self._name,
        )
        metrics = QFontMetrics(font(11.5, 600))
        cursor = name_x + metrics.horizontalAdvance(self._name) + 8

        if self._progress is not None:
            track = QRectF(cursor, 11.5, 54, 3)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(qcolor(self.theme.surface_3))
            painter.drawRoundedRect(track, 1.5, 1.5)
            if self._progress:
                painter.setBrush(qcolor(self.theme.accent))
                painter.drawRoundedRect(
                    QRectF(cursor, 11.5, 54 * self._progress, 3), 1.5, 1.5
                )
            painter.setFont(font(10.5, 400, mono=True))
            painter.setPen(qcolor(self.theme.text_3))
            painter.drawText(
                QRectF(cursor + 62, 0, 38, self.height()),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                self._percent or f"{round((self._progress or 0) * 100)}%",
            )
        elif self._state in ("live", "watching", "paused"):
            paused = self._state == "paused"
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(qcolor(self.theme.warn if paused else self.theme.accent))
            painter.drawEllipse(QRectF(cursor, 10, 6, 6))
            painter.setFont(font(11.5))
            painter.setPen(qcolor(self.theme.text_3))
            painter.drawText(
                QRectF(cursor + 11, 0, 40, self.height()),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                "paused" if paused else "live",
            )
        else:
            track = QRectF(cursor, 11.5, 54, 3)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(qcolor(self.theme.surface_3))
            painter.drawRoundedRect(track, 1.5, 1.5)
            painter.setFont(font(11.5))
            painter.setPen(qcolor(self.theme.text_3))
            painter.drawText(
                QRectF(cursor + 62, 0, self.width() - cursor - 62 - 9, self.height()),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                self._state,
            )
        painter.end()
