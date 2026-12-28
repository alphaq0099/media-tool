"""Command palette (Ctrl+K): one search field over tabs, engines and actions."""
from __future__ import annotations

from typing import Callable, Sequence

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..design.fonts import font
from ..design.primitives import label
from ..design.tokens import Theme

Action = tuple[str, str, Callable[[], None]]


class PaletteOverlay(QWidget):
    def __init__(self, parent: QWidget, theme: Theme):
        super().__init__(parent)
        self.theme = theme
        self._actions: list[Action] = []
        self.setObjectName("PaletteOverlay")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.hide()
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        self.card = QFrame(self)
        self.card.setObjectName("PaletteCard")
        column = QVBoxLayout(self.card)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)

        head = QWidget()
        head.setObjectName("PaletteHead")
        head_row = QHBoxLayout(head)
        head_row.setContentsMargins(14, 10, 14, 10)
        head_row.setSpacing(9)
        self.search = QLineEdit()
        self.search.setObjectName("PaletteInput")
        self.search.setPlaceholderText("Search tabs, engines and actions…")
        self.search.setFont(font(13.5))
        self.search.setFixedHeight(34)
        self.search.textChanged.connect(self._filter)
        self.search.returnPressed.connect(self._activate_current)
        self.search.installEventFilter(self)
        head_row.addWidget(self.search, 1)
        head_row.addWidget(label("Esc", size=10, mono=True, color=self.theme.text_3,
                                 name="PaletteHint"))
        column.addWidget(head)

        self.list = QListWidget()
        self.list.setObjectName("PaletteList")
        self.list.setFont(font(12.5))
        self.list.setFrameShape(QFrame.Shape.NoFrame)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.itemActivated.connect(self._activate_item)
        self.list.itemClicked.connect(self._activate_item)
        column.addWidget(self.list, 1)
        self.empty = label("No matching action.", size=12, color=self.theme.text_3,
                           name="PaletteEmpty")
        self.empty.setContentsMargins(16, 8, 16, 14)
        column.addWidget(self.empty)
        self.empty.hide()

    def present(self, actions: Sequence[Action]) -> None:
        self._actions = list(actions)
        self.search.clear()
        self._filter("")
        parent = self.parentWidget()
        if parent is not None:
            self.setGeometry(parent.rect())
        self._place()
        self.show()
        self.raise_()
        self.search.setFocus(Qt.FocusReason.OtherFocusReason)

    def _place(self) -> None:
        width = min(560, max(360, self.width() - 80))
        height = min(430, max(240, self.height() - 160))
        self.card.setGeometry((self.width() - width) // 2, 72, width, height)

    def _filter(self, text: str) -> None:
        needle = text.strip().casefold()
        self.list.clear()
        for label_text, hint, callback in self._actions:
            haystack = f"{label_text} {hint}".casefold()
            if needle and needle not in haystack:
                continue
            item = QListWidgetItem(f"{label_text}    {hint}" if hint else label_text)
            item.setData(Qt.ItemDataRole.UserRole, callback)
            self.list.addItem(item)
        visible = self.list.count()
        self.empty.setVisible(visible == 0)
        if visible:
            self.list.setCurrentRow(0)

    def _activate_current(self) -> None:
        item = self.list.currentItem()
        if item is not None:
            self._activate_item(item)

    def _activate_item(self, item: QListWidgetItem) -> None:
        callback = item.data(Qt.ItemDataRole.UserRole)
        self.close_palette()
        if callable(callback):
            callback()

    def close_palette(self) -> None:
        self.hide()

    def eventFilter(self, watched, event) -> bool:  # noqa: N802
        if watched is self.search and event.type() == QEvent.Type.KeyPress:
            if event.key() == Qt.Key.Key_Escape:
                self.close_palette()
                return True
            if event.key() == Qt.Key.Key_Down and self.list.count():
                self.list.setFocus(Qt.FocusReason.OtherFocusReason)
                self.list.setCurrentRow(0)
                return True
            if event.key() == Qt.Key.Key_Up and self.list.count():
                self.list.setFocus(Qt.FocusReason.OtherFocusReason)
                self.list.setCurrentRow(self.list.count() - 1)
                return True
        return super().eventFilter(watched, event)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._place()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if not self.card.geometry().contains(event.position().toPoint()):
            self.close_palette()

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Escape:
            self.close_palette()
            return
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._activate_current()
            return
        super().keyPressEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(
            6, 8, 10, 120) if self.theme.name == "dark" else QColor(22, 27, 32, 60))
