"""A tab's start page: choose an engine, or return to what this tab already holds.

Home belongs to one tab, not to the window. It is the page a new tab opens on,
and the rail's Home entry brings the current tab back here. Starting another
engine adds it to this tab instead of creating a browser-style second tab;
engines already open in the tab are listed so switching back is one click.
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
from ..design.shell import DropZone
from ..design.tokens import Theme
from ..sessions.workspace import engine_for_paths
from .base import IMAGE_FILTER

if TYPE_CHECKING:  # pragma: no cover - typing only
    from ..sessions.window import SessionShell, SessionWindow


class HomeScreen(QWidget):
    def __init__(self, shell: "SessionShell", window: "SessionWindow", theme: Theme,
                 tab_id: str = ""):
        super().__init__()
        self.shell = shell
        self.window = window
        self.theme = theme
        self.tab_id = tab_id
        self._session_rows: QVBoxLayout | None = None
        self.setObjectName("HomeScreen")
        self.setAcceptDrops(True)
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

        drop = DropZone(
            self.theme,
            "Drop files here",
            "or browse — every file opens in the right engine, in this tab",
            [self._action_button("Add files", self.open_files, primary=True)],
        )
        column.addWidget(drop)

        column.addWidget(size_text("IN THIS TAB", self.theme))
        self._sessions = QVBoxLayout()
        self._sessions.setContentsMargins(0, 0, 0, 0)
        self._sessions.setSpacing(6)
        self._session_rows = self._sessions
        column.addLayout(self._sessions)
        column.addSpacing(4)
        column.addWidget(size_text("ENGINES", self.theme))
        self._engine_grid = QGridLayout()
        self._engine_grid.setContentsMargins(0, 0, 0, 0)
        self._engine_grid.setHorizontalSpacing(12)
        self._engine_grid.setVerticalSpacing(12)
        engine_host = QWidget()
        engine_host.setLayout(self._engine_grid)
        column.addWidget(engine_host)
        column.addStretch(1)
        scroll.setWidget(page)
        root.addWidget(scroll, 1)
        self._fill_engines()
        self.refresh()

    def _action_button(self, text: str, slot, *, primary: bool = False) -> Button:
        button = Button(self.theme, text, variant="primary" if primary else "ghost",
                        small=True)
        button.clicked.connect(slot)
        return button

    def _hero(self) -> QWidget:
        hero = QFrame()
        hero.setObjectName("HomeHero")
        row = QHBoxLayout(hero)
        row.setContentsMargins(20, 18, 20, 18)
        row.setSpacing(20)
        text = QVBoxLayout()
        text.setContentsMargins(0, 0, 0, 0)
        text.setSpacing(5)
        text.addWidget(label("One tab, as many engines as you need.", size=20, weight=650,
                             color=self.theme.text, name="HomeTitle"))
        note = label(
            "Pick an engine below and it joins this tab. Switch back any time — "
            "its inputs and jobs stay here. Open another tab to keep two "
            "workspaces apart.",
            size=12, color=self.theme.text_2, wrap=True,
        )
        note.setMaximumWidth(620)
        text.addWidget(note)
        row.addLayout(text, 1)

        stats = QVBoxLayout()
        stats.setContentsMargins(0, 0, 0, 0)
        stats.setSpacing(4)
        self.stat_sessions = label("", size=15, weight=650, color=self.theme.text,
                                   name="HomeStat")
        self.stat_running = label("", size=11.5, color=self.theme.text_3)
        stats.addWidget(self.stat_sessions)
        stats.addWidget(self.stat_running)
        row.addLayout(stats)
        return hero

    def _fill_engines(self) -> None:
        while self._engine_grid.count():
            item = self._engine_grid.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()
        engines = list(self.shell.engine_order())
        for position, engine_id in enumerate(engines):
            self._engine_grid.addWidget(self._engine_card(engine_id),
                                        position // 3, position % 3)
        for column in range(3):
            self._engine_grid.setColumnStretch(column, 1)
        if not engines:
            self._engine_grid.addWidget(label(
                "No engine is enabled. Open Engines & plugins to turn one on.",
                size=12, color=self.theme.text_3), 0, 0, 1, 3)

    def refresh_engines(self) -> None:
        """Rebuild the grid after the engine manager changed the registry."""
        self._fill_engines()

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
        badge = self.shell.engine_badge(engine_id)
        if badge:
            top.addWidget(Chip(self.theme, badge))
        column.addLayout(top)
        blurb = label(self.shell.engine_blurb(engine_id), size=11,
                      color=self.theme.text_3, wrap=True)
        blurb.setMinimumHeight(30)
        column.addWidget(blurb)
        open_button = Button(self.theme, "Open in this tab", variant="ghost", small=True)
        open_button.clicked.connect(lambda _=False, key=engine_id: self.open_engine(key))
        column.addWidget(open_button, 0, Qt.AlignmentFlag.AlignLeft)
        return card

    # -- actions ---------------------------------------------------------
    def open_engine(self, engine_id: str) -> None:
        self.shell.open_in_tab(self.tab_id, engine_id)

    def open_files(self) -> None:
        paths, _filter = QFileDialog.getOpenFileNames(
            self, "Open files", "", "All files (*);;" + IMAGE_FILTER)
        if paths:
            self._open(paths)

    def _open(self, paths) -> None:
        grouped: dict[str, list[str]] = {}
        for entry in paths:
            text = str(entry)
            if not text.strip():
                continue
            grouped.setdefault(engine_for_paths([text]), []).append(text)
        for engine_id, group in grouped.items():
            self.shell.open_in_tab(self.tab_id, engine_id, inputs=group)

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:  # noqa: N802
        paths = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
        if paths:
            self._open(paths)
            event.acceptProposedAction()

    # -- data ------------------------------------------------------------
    def refresh(self) -> None:
        if self._session_rows is None:
            return
        while self._session_rows.count():
            item = self._session_rows.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()
        activity = self.shell.activity()
        sessions = list(self.shell.workspace.sessions_for_tab(self.tab_id))
        count = len(sessions)
        self.stat_sessions.setText(
            "No engines yet" if not count
            else f"{count} engine{'s' if count != 1 else ''} in this tab")
        self.stat_running.setText(
            f"{activity.running} running · {activity.queued} waiting"
            if activity.running or activity.queued else "all idle")
        if not sessions:
            self._session_rows.addWidget(label(
                "This tab is empty. Pick an engine below — or drop files.",
                size=12, color=self.theme.text_3))
            return
        for state in sessions:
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
            show = Button(self.theme, "Open", variant="ghost", small=True)
            show.clicked.connect(lambda _=False, sid=state.id: self.shell.reveal(sid))
            line.addWidget(show)
            self._session_rows.addWidget(row)


def size_text(text: str, theme: Theme):
    return label(text, size=10.5, weight=700, color=theme.text_3, spacing=0.6,
                 name="HomeSection")
