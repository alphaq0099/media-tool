"""The fallback screen for an engine id that has no real layout.

All seven built-in engines now have their own screens; this remains as the
factory's safe fallback (for example a third-party engine opened by an older
build) and still proves the session contract: this tab has its own inputs,
settings, lane and history.
"""
from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from ..design import icons
from ..design.primitives import Button, label

if TYPE_CHECKING:  # pragma: no cover - typing only
    from ..sessions.window import SessionView


def _inputs_text(inputs) -> str:
    if not inputs:
        return "No inputs yet"
    if len(inputs) == 1:
        return Path(inputs[0]).name
    first = Path(inputs[0]).name
    return f"{len(inputs)} paths · {first} +{len(inputs) - 1}"


def _draft_text(settings) -> str:
    if not settings:
        return "Defaults"
    pairs = ", ".join(f"{key}={value}" for key, value in list(settings.items())[:3])
    return pairs[:90]


class PlaceholderScreen(QWidget):
    def __init__(self, view: "SessionView"):
        super().__init__()
        self.view = view
        self.theme = view.shell.theme
        self.session = view.state
        self.engine_name = view.shell.engine_name(view.state.engine_id)
        self._build()

    def _build(self) -> None:
        self.setObjectName("SessionPane")
        column = QVBoxLayout(self)
        column.setContentsMargins(28, 24, 28, 24)
        column.setSpacing(0)

        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(12)
        icon = QLabel()
        icon.setFixedSize(28, 28)
        icon.setPixmap(icons.pixmap(
            self.view.shell.engine_icon(self.session.engine_id), self.theme.accent, 24))
        icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        head.addWidget(icon, 0, Qt.AlignmentFlag.AlignTop)

        titles = QVBoxLayout()
        titles.setContentsMargins(0, 0, 0, 0)
        titles.setSpacing(3)
        titles.addWidget(label(self.session.label, size=17, weight=650, color=self.theme.text))
        titles.addWidget(label(
            self.view.shell.engine_blurb(self.session.engine_id), size=12, color=self.theme.text_3))
        head.addLayout(titles, 1)
        column.addLayout(head)
        column.addSpacing(22)

        panel = QFrame()
        panel.setObjectName("SessionCard")
        rows = QVBoxLayout(panel)
        rows.setContentsMargins(16, 14, 16, 14)
        rows.setSpacing(9)
        for title, value in (
            ("Engine", f"{self.engine_name} · {self.session.engine_id}"),
            ("Inputs", _inputs_text(self.session.inputs)),
            ("Draft", _draft_text(self.session.settings)),
        ):
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(12)
            key = label(title, size=11.5, weight=600, color=self.theme.text_3)
            key.setFixedWidth(70)
            row.addWidget(key)
            row.addWidget(label(value, size=12, color=self.theme.text_2), 1)
            rows.addLayout(row)
        column.addWidget(panel)
        column.addSpacing(18)

        note = label(
            f"The full {self.engine_name} screen follows the Images layout. This tab already "
            "has its own job lane, so work queued here runs beside every other tab.",
            size=12, color=self.theme.text_3,
        )
        note.setWordWrap(True)
        column.addWidget(note)
        column.addSpacing(14)
        actions = QHBoxLayout()
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(8)
        button = Button(self.theme, "Simulate a 2 s job", variant="ghost", small=True)
        button.setToolTip("Queues a disposable sample job. No files are read or written.")
        button.clicked.connect(self.view.simulate)
        actions.addWidget(button)
        actions.addStretch(1)
        column.addLayout(actions)
        column.addStretch(1)

    def set_compact(self, compact: bool) -> None:
        """Kept for the pane contract; placeholders have no compact layout."""
        return None

    def refresh(self) -> None:
        return None
