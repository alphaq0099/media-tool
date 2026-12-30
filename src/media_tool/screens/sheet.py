"""In-window sheet used for plan previews, engine lists and short messages.

It is an overlay rather than a second window so the current tab keeps its
geometry, and the scrim makes the "nothing is written yet" preview read as a
review step instead of a dialog noise.
"""
from __future__ import annotations

from typing import Callable, Sequence

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QKeySequence, QPainter, QShortcut
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ..design.primitives import Button, IconButton, PrimaryRunButton, label
from ..design.tokens import Theme

SCRIM_DARK = QColor(6, 8, 10, 150)
SCRIM_LIGHT = QColor(22, 27, 32, 70)


class SheetOverlay(QWidget):
    """A full-window scrim plus a centred card."""

    def __init__(self, parent: QWidget, theme: Theme):
        super().__init__(parent)
        self.theme = theme
        self.setObjectName("SheetOverlay")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.hide()
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._escape = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        self._escape.setContext(Qt.ShortcutContext.WindowShortcut)
        self._escape.setEnabled(False)
        self._escape.activated.connect(self.close_sheet)

        self.card = QFrame(self)
        self.card.setObjectName("SheetCard")
        outer = QVBoxLayout(self.card)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        head = QWidget()
        head.setObjectName("SheetHead")
        head_row = QHBoxLayout(head)
        head_row.setContentsMargins(18, 16, 14, 14)
        head_row.setSpacing(10)
        titles = QVBoxLayout()
        titles.setContentsMargins(0, 0, 0, 0)
        titles.setSpacing(2)
        self.title = label("", size=15, weight=650, color=self.theme.text, name="SheetTitle")
        self.subtitle = label("", size=11.5, color=self.theme.text_3, name="SheetSub")
        titles.addWidget(self.title)
        titles.addWidget(self.subtitle)
        head_row.addLayout(titles, 1)
        close = IconButton(self.theme, "x", size=14, box=28, tooltip="Close")
        close.clicked.connect(self.close_sheet)
        head_row.addWidget(close)
        outer.addWidget(head)

        self.scroll = QScrollArea()
        self.scroll.setObjectName("SheetScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._body_host = QWidget()
        self._body_host.setObjectName("SheetBody")
        self._body_layout = QVBoxLayout(self._body_host)
        self._body_layout.setContentsMargins(18, 16, 18, 16)
        self._body_layout.setSpacing(12)
        self.scroll.setWidget(self._body_host)
        outer.addWidget(self.scroll, 1)

        self.foot = QWidget()
        self.foot.setObjectName("SheetFoot")
        self._foot_row = QHBoxLayout(self.foot)
        self._foot_row.setContentsMargins(18, 12, 18, 14)
        self._foot_row.setSpacing(10)
        self.foot_note = label("", size=11, color=self.theme.text_3, name="SheetFootNote")
        self.foot_note.setWordWrap(True)
        self._foot_row.addWidget(self.foot_note, 1)
        self._actions: list[QWidget] = []
        self._compact = False
        outer.addWidget(self.foot)

    # -- presentation ----------------------------------------------------
    def present(self, title: str, subtitle: str, content: QWidget,
                note: str = "", actions: Sequence[tuple[str, Callable, bool]] = (),
                *, compact: bool = False) -> None:
        self._compact = bool(compact)
        self.title.setText(title)
        self.subtitle.setText(subtitle)
        self.subtitle.setVisible(bool(subtitle))
        self._replace(self._body_layout, content)
        self.foot_note.setText(note)
        self.foot_note.setVisible(bool(note))
        for widget in self._actions:
            widget.hide()
            widget.setParent(None)
            widget.deleteLater()
        self._actions = []
        for text, callback, primary in actions:
            if primary:
                button = Button(self.theme, text, variant="primary")
            else:
                button = Button(self.theme, text, variant="ghost")
            button.clicked.connect(callback)
            self._foot_row.addWidget(button)
            self._actions.append(button)
        parent = self.parentWidget()
        if parent is not None:
            self.setGeometry(parent.rect())
        self._place()
        self.show()
        self.raise_()
        self._escape.setEnabled(True)
        self.setFocus(Qt.FocusReason.OtherFocusReason)

    def _replace(self, layout, widget: QWidget) -> None:
        while layout.count():
            item = layout.takeAt(0)
            old = item.widget()
            if old is not None:
                old.hide()
                old.setParent(None)
                old.deleteLater()
        layout.addWidget(widget)

    def close_sheet(self) -> None:
        self._escape.setEnabled(False)
        self.hide()
        for widget in self._actions:
            widget.hide()
            widget.setParent(None)
            widget.deleteLater()
        self._actions = []
        while self._body_layout.count():
            item = self._body_layout.takeAt(0)
            old = item.widget()
            if old is not None:
                old.hide()
                old.setParent(None)
                old.deleteLater()

    # -- geometry --------------------------------------------------------
    def _place(self) -> None:
        if getattr(self, "_compact", False):
            width = min(420, max(320, self.width() - 80))
            hint_h = self.card.sizeHint().height()
            height = min(230, max(168, hint_h))
        else:
            width = min(680, max(360, self.width() - 80))
            height = min(620, max(280, self.height() - 100))
        self.card.setGeometry(
            (self.width() - width) // 2,
            (self.height() - height) // 2,
            width,
            height,
        )

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._place()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if not self.card.geometry().contains(event.position().toPoint()):
            self.close_sheet()

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Escape:
            self.close_sheet()
            return
        super().keyPressEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.fillRect(self.rect(),
                         SCRIM_DARK if self.theme.name == "dark" else SCRIM_LIGHT)


def text_sheet(theme: Theme, message: str) -> QWidget:
    """A small body used by notifications and engine lists."""
    page = QWidget()
    column = QVBoxLayout(page)
    column.setContentsMargins(0, 0, 0, 0)
    body = label(message, size=12.5, color=theme.text_2, wrap=True)
    column.addWidget(body)
    column.addStretch(1)
    return page
