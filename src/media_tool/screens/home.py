"""Home: the rail's landing page, not a session.

It answers the three questions a multi-session tool has to answer at a glance:
what is open, what is running, and how do I start the next thing without
hunting through tabs.
"""
from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ..design import icons
from ..design.primitives import Button, Chip, label
from ..design.tokens import Theme
from .base import IMAGE_FILTER

if TYPE_CHECKING:  # pragma: no cover - typing only
    from ..sessions.window import SessionShell, SessionWindow


class HomeScreen(QWidget):
    def __init__(self, shell: "SessionShell", window: "SessionWindow", theme: Theme):
        super().__init__()
        self.shell = shell
        self.window = window
        self.theme = theme
        self._session_rows: QVBoxLayout | None = None
        self.setObjectName("HomeScreen")
        self._build()

    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        head = QFrame()
        head.setObjectName("SessionHead")
        head.setFixedHeight(59)
        row = QHBoxLayout(head)
        row.setContentsMargins(18, 0, 18, 0)
        row.setSpacing(12)
        row.addWidget(label("Home", size=13, color=self.theme.text_3, name="Crumb"))
        row.addWidget(label("/", size=13, color=self.theme.text_3, name="CrumbSep"))
        row.addWidget(label("Start something", size=14.5, weight=600,
                            color=self.theme.text, name="CrumbStrong"))
        row.addStretch(1)
        open_files = Button(self.theme, "Open files", icon="plus")
        open_files.clicked.connect(self.open_files)
        row.addWidget(open_files)
        clipboard = Button(self.theme, "From clipboard", variant="ghost", icon="download")
        clipboard.clicked.connect(self.shell.open_from_clipboard)
        row.addWidget(clipboard)
        root.addWidget(head)

        scroll = QScrollArea()
        scroll.setObjectName("HomeScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        page = QWidget()
        page.setObjectName("HomeBody")
        column = QVBoxLayout(page)
        column.setContentsMargins(20, 18, 20, 24)
        column.setSpacing(16)

        column.addWidget(self._hero())
        column.addWidget(size_text("OPEN SESSIONS", self.theme))
        self._sessions = QVBoxLayout()
        self._sessions.setContentsMargins(0, 0, 0, 0)
        self._sessions.setSpacing(6)
        column.addLayout(self._sessions)
        column.addSpacing(4)
        column.addWidget(size_text("ENGINES", self.theme))
        column.addWidget(self._engines())
        column.addStretch(1)
        scroll.setWidget(page)
        root.addWidget(scroll, 1)
        self.refresh()

    def _hero(self) -> QWidget:
        hero = QFrame()
        hero.setObjectName("HomeHero")
        row = QHBoxLayout(hero)
        row.setContentsMargins(20, 18, 20, 18)
        row.setSpacing(20)
        text = QVBoxLayout()
        text.setContentsMargins(0, 0, 0, 0)
        text.setSpacing(5)
        text.addWidget(label("Every tab runs on its own lane.", size=20, weight=650,
                             color=self.theme.text, name="HomeTitle"))
        note = label(
            "Start a job in one tab and keep working in another. There is no global "
            "queue, no hidden cap and no pause when a window is in the background.",
            size=12, color=self.theme.text_2, wrap=True,
        )
        note.setMaximumWidth(620)
        text.addWidget(note)
        row.addLayout(text, 1)

        stats = QVBoxLayout()
        stats.setContentsMargins(0, 0, 0, 0)
        stats.setSpacing(4)
        self.stat_sessions = label("", size=18, weight=650, color=self.theme.text,
                                   name="HomeStat")
        self.stat_running = label("", size=11.5, color=self.theme.text_3)
        stats.addWidget(self.stat_sessions)
        stats.addWidget(self.stat_running)
        row.addLayout(stats)
        new = Button(self.theme, "New Images session", icon="plus")
        new.clicked.connect(lambda: self.open_engine("images"))
        row.addWidget(new)
        return hero

    def _engines(self) -> QWidget:
        card = QWidget()
        grid = QGridLayout(card)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(12)
        engines = [engine_id for engine_id in self.shell.engine_order()
                   if engine_id in ("images", "video", "audio", "documents",
                                    "archives", "folders", "rename")]
        for position, engine_id in enumerate(engines):
            grid.addWidget(self._engine_card(engine_id), position // 3, position % 3)
        for column in range(3):
            grid.setColumnStretch(column, 1)
        return card

    def _engine_card(self, engine_id: str) -> QWidget:
        card = QFrame()
        card.setObjectName("HomeCard")
        column = QVBoxLayout(card)
        column.setContentsMargins(14, 13, 14, 12)
        column.setSpacing(4)
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(8)
        glyph = label("", size=12)
        glyph.setPixmap(icons.pixmap(self.shell.engine_icon(engine_id),
                                     self.theme.accent, 16))
        glyph.setFixedSize(16, 16)
        top.addWidget(glyph)
        top.addWidget(label(self.shell.engine_name(engine_id), size=12.5, weight=600,
                            color=self.theme.text))
        top.addStretch(1)
        if self.shell.engine_id_exists(engine_id):
            top.addWidget(Chip(self.theme, "built in"))
        column.addLayout(top)
        blurb = label(self.shell.engine_blurb(engine_id), size=11,
                      color=self.theme.text_3, wrap=True)
        blurb.setMinimumHeight(30)
        column.addWidget(blurb)
        open_button = Button(self.theme, "Open", variant="ghost", small=True)
        open_button.clicked.connect(lambda _=False, key=engine_id: self.open_engine(key))
        column.addWidget(open_button, 0, Qt.AlignmentFlag.AlignLeft)
        return card

    # -- actions ---------------------------------------------------------
    def open_engine(self, engine_id: str) -> None:
        self.window.show_stage()
        self.shell.open(engine_id, window=self.window)

    def open_files(self) -> None:
        paths, _filter = QFileDialog.getOpenFileNames(
            self, "Open files", "", "All files (*);;" + IMAGE_FILTER)
        if not paths:
            return
        self.window.show_stage()
        self.shell.open_paths(paths, window=self.window)

    def refresh(self) -> None:
        if self._sessions is None:
            return
        while self._sessions.count():
            item = self._sessions.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()
        activity = self.shell.activity()
        self.stat_sessions.setText(f"{len(self.shell.views)} open")
        busy = activity.running
        queued = activity.queued
        self.stat_running.setText(
            f"{busy} running · {queued} waiting" if busy or queued else "all idle")
        sessions = [state for state in self.shell.workspace.sessions()]
        if not sessions:
            self._sessions.addWidget(label("No sessions are open. Pick an engine below.",
                                           size=12, color=self.theme.text_3))
            return
        for state in sessions[:6]:
            row = QFrame()
            row.setObjectName("HomeSessionRow")
            line = QHBoxLayout(row)
            line.setContentsMargins(12, 8, 12, 8)
            line.setSpacing(10)
            glyph = label("", size=12)
            glyph.setPixmap(icons.pixmap(self.shell.engine_icon(state.engine_id),
                                         self.theme.text_2, 14))
            glyph.setFixedSize(14, 14)
            line.addWidget(glyph)
            line.addWidget(label(state.label, size=12.5, weight=600, color=self.theme.text))
            line.addWidget(label(
                f"{len(state.inputs)} input{'s' if len(state.inputs) != 1 else ''}",
                size=11, color=self.theme.text_3))
            line.addStretch(1)
            status = next((entry.status for entry in activity.entries
                           if entry.session_id == state.id), None)
            if status is not None and status.busy:
                text = (f"{round(status.progress * 100)}% · {status.running_title}"
                        if status.running else f"{status.queued} waiting")
            elif status is not None and status.done:
                text = f"{status.done} done"
            elif status is not None and status.failed:
                text = f"{status.failed} failed"
            else:
                text = "idle"
            line.addWidget(label(text, size=11, color=self.theme.text_3))
            reveal = Button(self.theme, "Show", variant="ghost", small=True)
            reveal.clicked.connect(lambda _=False, sid=state.id: self.shell.reveal(sid))
            line.addWidget(reveal)
            self._sessions.addWidget(row)
        if len(sessions) > 6:
            self._sessions.addWidget(label(f"and {len(sessions) - 6} more tabs",
                                           size=11, color=self.theme.text_3))


def size_text(text: str, theme: Theme):
    return label(text, size=10.5, weight=700, color=theme.text_3, spacing=0.6,
                 name="HomeSection")
