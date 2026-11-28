"""The M2 workspace window: real tabs, real lanes, real detach.

This is not the M3 repaint. It is the multi-use skeleton the repaint needs:
a native frame with a tab row, one live session per tab, a per-session job lane,
a data-driven Activity strip, tabs that detach into their own windows, and a
single shared job store. Each tab's screen is a placeholder until the M3 work
lands; the plumbing around it is final.

Nothing here polls. Lanes wake on submit and stop when their queue drains, the
strip repaints only when a lane reports an event, and a hidden tab keeps its
state without a timer.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable

from PySide6.QtCore import QByteArray, QObject, Qt, Signal
from PySide6.QtGui import QFontMetrics
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ..design import icons
from ..design.fonts import ensure_fonts, font
from ..design.primitives import Button, Dot, IconButton, LiveChip, Mark, label
from ..design.qss import build_qss
from ..design.shell import Tab, TabStrip
from ..design.tokens import SIZES, THEMES, Theme
from ..jobs import Store
from .hub import Activity, ActivityHub
from .lane import JobLane, LaneEvent
from .state import SessionState
from .workspace import ENGINE_ORDER, MAIN, Workspace

ENGINE_ICONS = {
    "images": "image",
    "video": "film",
    "audio": "play",
    "documents": "list",
    "archives": "archive",
    "folders": "folder",
    "rename": "sliders",
}
FALLBACK_ICON = "grid"
CLOSE_BACKGROUND = "background"
CLOSE_CANCEL = "cancel"


def engine_icon(engine_id: str) -> str:
    return ENGINE_ICONS.get(engine_id, FALLBACK_ICON)


def engine_blurb(engine_id: str) -> str:
    return {
        "images": "Convert, resize and compress images without touching originals.",
        "video": "Remux or re-encode video with track and size controls.",
        "audio": "Convert, trim, tag and level audio tracks.",
        "documents": "Merge, split, render and optimise PDF and Office files.",
        "archives": "Build verified ZIP, CBZ and 7z archives.",
        "folders": "Flatten one level of a folder tree and clean empty parents.",
        "rename": "Rename a batch with a preview, an undo record and no surprises.",
    }.get(engine_id, "This engine has no description yet.")


class LaneBridge(QObject):
    """Marshals lane-thread events onto the GUI thread."""

    event = Signal(object)


class SessionPane(QWidget):
    """Placeholder screen for one session; M3 replaces the body per engine."""

    simulate = Signal()

    def __init__(self, theme: Theme, session: SessionState, engine_name: str):
        super().__init__()
        self.theme = theme
        self.session = session
        self.engine_name = engine_name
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
        icon.setPixmap(icons.pixmap(engine_icon(self.session.engine_id), self.theme.accent, 24))
        icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        head.addWidget(icon, 0, Qt.AlignmentFlag.AlignTop)

        titles = QVBoxLayout()
        titles.setContentsMargins(0, 0, 0, 0)
        titles.setSpacing(3)
        titles.addWidget(label(self.session.label, size=17, weight=650, color=self.theme.text))
        titles.addWidget(label(engine_blurb(self.session.engine_id), size=12,
                               color=self.theme.text_3))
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
            ("Inputs", _inputs_text(self.session)),
            ("Draft", _draft_text(self.session)),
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
            f"The full {self.engine_name} screen arrives in M3. This tab already has its "
            "own job lane, so work queued here runs beside every other tab.",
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
        button.clicked.connect(self.simulate)
        actions.addWidget(button)
        actions.addStretch(1)
        column.addLayout(actions)
        column.addStretch(1)


def _inputs_text(session: SessionState) -> str:
    if not session.inputs:
        return "No inputs yet"
    if len(session.inputs) == 1:
        return Path(session.inputs[0]).name
    first = Path(session.inputs[0]).name
    return f"{len(session.inputs)} paths · {first} +{len(session.inputs) - 1}"


def _draft_text(session: SessionState) -> str:
    if not session.settings:
        return "Defaults"
    pairs = ", ".join(f"{key}={value}" for key, value in list(session.settings.items())[:3])
    return pairs[:90]


class SessionView(QObject):
    """One open session: its pane, its lane and its Qt bridge."""

    def __init__(self, shell: "SessionShell", state: SessionState):
        super().__init__(shell)
        self.shell = shell
        self.state = state
        self.bridge = LaneBridge(self)
        self.lane = JobLane(state.id, shell.store.directory, on_event=self._post)
        self.pane = self._make_pane()
        self.bridge.event.connect(self._apply)
        shell.hub.register(self.lane, state.label, engine_icon(state.engine_id))
        self.status = ""

    def _make_pane(self) -> SessionPane:
        pane = SessionPane(self.shell.theme, self.state,
                           self.shell.engine_name(self.state.engine_id))
        pane.simulate.connect(self.simulate)
        return pane

    def _post(self, event: LaneEvent) -> None:
        self.bridge.event.emit(event)

    def _apply(self, event: LaneEvent) -> None:
        status = event.state
        if event.kind == "progress":
            status = f"{round(event.progress * 100)}%"
        elif event.kind in ("finished", "failed", "cancelled"):
            status = event.kind
        self.status = status
        self.shell.refresh()

    def retheme(self, theme: Theme) -> None:
        old = self.pane
        self.pane = self._make_pane()
        self.shell.swap_pane(self, old)

    def simulate(self) -> None:
        store = self.shell.store
        with store.db:
            job_id = store.enqueue("Simulate 2 s job", "sample",
                                   [{"name": self.state.label, "seconds": 2}],
                                   session_id=self.state.id)
        self.lane.submit(job_id, "Simulate 2 s job")

    def stop(self) -> None:
        self.lane.stop()


class ActivityStrip(QFrame):
    """Collapsed progress strip plus an expandable per-tab list."""

    sessionActivated = Signal(str)

    def __init__(self, theme: Theme):
        super().__init__()
        self.theme = theme
        self._expanded = False
        self._chips: list[LiveChip] = []
        self._chip_shape: tuple | None = None
        self._body_shape: tuple | None = None
        self._detail: dict[str, QLabel] = {}
        self.setObjectName("ActivityStrip")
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
        title = label("ACTIVITY", size=11, weight=700, name="ActivityTitle",
                      color=theme.text_2, spacing=0.6)
        title.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        toggle_row.addWidget(title)
        chevron = QLabel()
        chevron.setFixedSize(14, 14)
        chevron.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        toggle_row.addWidget(chevron)
        metrics = QFontMetrics(title.font())
        self.toggle.setFixedWidth(8 + metrics.horizontalAdvance("ACTIVITY") + 7 + 14 + 8)
        self.toggle.clicked.connect(self.toggle_expanded)
        row.addWidget(self.toggle)

        self.chips = QHBoxLayout()
        self.chips.setContentsMargins(0, 0, 0, 0)
        self.chips.setSpacing(6)
        row.addLayout(self.chips, 1)

        self.summary = label("Nothing running", size=11.5, color=theme.text_3)
        self.summary.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(self.summary)
        column.addWidget(head)

        self.body = QWidget()
        self.body.setVisible(False)
        self.body_rows = QVBoxLayout(self.body)
        self.body_rows.setContentsMargins(14, 0, 14, 12)
        self.body_rows.setSpacing(6)
        column.addWidget(self.body)

    # -- data ----------------------------------------------------------
    def toggle_expanded(self) -> None:
        self._expanded = not self._expanded
        self.body.setVisible(self._expanded)
        self._body_shape = ()
        self.update()

    def refresh(self, activity: Activity) -> None:
        self.summary.setText(activity.summary())
        visible = [entry for entry in activity.entries if entry.status.busy][:3]
        shape = tuple((entry.session_id, entry.label, entry.icon,
                       entry.status.running is not None, entry.status.queued)
                      for entry in visible)
        if shape != self._chip_shape:
            self._chip_shape = shape
            self._rebuild_chips(visible)
        for chip, entry in zip(self._chips, visible):
            if entry.status.running:
                chip.set_progress(entry.status.progress)
                chip.set_state("running")
            else:
                chip.set_progress(None)
                chip.set_state(f"{entry.status.queued} waiting")
        if self._expanded:
            body_shape = tuple((entry.session_id, entry.label, entry.status.running,
                                entry.status.running_title, entry.status.queued,
                                entry.status.done) for entry in activity.entries)
            if body_shape != self._body_shape:
                self._body_shape = body_shape
                self._build_body(activity)
            for entry in activity.entries:
                detail = self._detail.get(entry.session_id)
                if detail is not None:
                    detail.setText(self._detail_text(entry))

    def _detail_text(self, entry) -> str:
        status = entry.status
        if status.running:
            return f"{round(status.progress * 100)}% · {status.running_title}"
        if status.queued:
            return f"{status.queued} waiting"
        if status.failed and not status.busy:
            return f"{status.failed} failed"
        if status.done:
            return f"{status.done} done"
        return "idle"

    def _clear_layout(self, layout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                # Detach and hide before deleteLater: a queued delete still
                # paints for one frame, which would leave a ghost chip behind.
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()

    def _rebuild_chips(self, entries) -> None:
        self._clear_layout(self.chips)
        self._chips = []
        for entry in entries:
            chip = LiveChip(
                self.theme, entry.label, entry.icon,
                progress=entry.status.progress if entry.status.running else None,
                state="running" if entry.status.running else f"{entry.status.queued} waiting",
            )
            chip.clicked.connect(lambda _=False, session_id=entry.session_id:
                                 self.sessionActivated.emit(session_id))
            self.chips.addWidget(chip)
            self._chips.append(chip)
        if not entries:
            self.chips.addWidget(label("Collapsed — tabs keep running", size=11.5,
                                       color=self.theme.text_3))
        self.chips.addStretch(1)

    def _build_body(self, activity: Activity) -> None:
        self._clear_layout(self.body_rows)
        self._detail = {}
        if not activity.entries:
            self.body_rows.addWidget(label("No sessions are open.", size=11.5,
                                           color=self.theme.text_3))
            return
        for entry in activity.entries:
            status = entry.status
            colour = (self.theme.accent if status.running else
                      self.theme.danger if status.failed and not status.busy else
                      self.theme.ok if status.done and not status.busy else self.theme.text_3)
            row = QFrame()
            row.setObjectName("ActivitySessionRow")
            line = QHBoxLayout(row)
            line.setContentsMargins(10, 6, 10, 6)
            line.setSpacing(10)
            line.addWidget(Dot(colour), 0, Qt.AlignmentFlag.AlignVCenter)
            button = QPushButton(entry.label)
            button.setObjectName("ActivitySessionLink")
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(lambda _=False, sid=entry.session_id:
                                   self.sessionActivated.emit(sid))
            line.addWidget(button)
            line.addStretch(1)
            detail = label(self._detail_text(entry), size=11.5, color=self.theme.text_3)
            self._detail[entry.session_id] = detail
            line.addWidget(detail)
            self.body_rows.addWidget(row)


class SessionWindow(QMainWindow):
    """Native window holding one or more session tabs."""

    def __init__(self, shell: "SessionShell", window_key: str = MAIN):
        super().__init__()
        self.shell = shell
        self.window_key = window_key
        self.theme = shell.theme
        self.views: list[str] = []
        self.setWindowTitle("Media Tool")
        self.setMinimumSize(720, 520)
        self.resize(1180, 760)
        self._build()
        self._restore_geometry()

    def _build(self) -> None:
        ensure_fonts()
        self.setStyleSheet(build_qss(self.theme))
        self.setFont(font(13))
        central = QWidget()
        central.setObjectName("App")
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        top = QWidget()
        top.setObjectName("WindowTabs")
        top.setFixedHeight(48)
        row = QHBoxLayout(top)
        row.setContentsMargins(12, 0, 10, 0)
        row.setSpacing(10)
        self.mark = Mark(self.theme)
        row.addWidget(self.mark)
        self.tabs = TabStrip(self.theme)
        self.tabs.tabSelected.connect(self._select)
        self.tabs.tabClosed.connect(lambda tab_id: self.shell.request_close(tab_id, self))
        self.tabs.addRequested.connect(self._add_menu)
        row.addWidget(self.tabs, 1)
        self.detach_button = IconButton(self.theme, "detach",
                                        tooltip="Detach current tab to a window")
        self.detach_button.clicked.connect(self._detach_current)
        row.addWidget(self.detach_button)
        self.theme_button = IconButton(
            self.theme, "sun" if self.theme.name == "dark" else "moon",
            tooltip="Toggle theme")
        self.theme_button.clicked.connect(lambda: self.shell.set_theme(
            "light" if self.theme.name == "dark" else "dark"))
        row.addWidget(self.theme_button)
        root.addWidget(top)

        self.stage = QStackedWidget()
        self.stage.setObjectName("Stage")
        root.addWidget(self.stage, 1)

        self.activity = ActivityStrip(self.theme)
        self.activity.sessionActivated.connect(self.shell.reveal)
        root.addWidget(self.activity)
        self.root = root
        self.setCentralWidget(central)

    def _restore_geometry(self) -> None:
        saved = self.shell.store.window_state().get(self.window_key)
        if saved:
            self.restoreGeometry(QByteArray.fromBase64(saved.encode("ascii", "ignore")))
        return

    def save_geometry(self) -> None:
        data = bytes(self.saveGeometry().toBase64()).decode("ascii")
        self.shell.store.save_window(self.window_key, data)

    # -- tabs ------------------------------------------------------------
    def current_id(self) -> str:
        index = self.stage.currentIndex()
        return self.views[index] if 0 <= index < len(self.views) else ""

    def add_view(self, session_id: str, index: int | None = None) -> None:
        view = self.shell.views[session_id]
        position = len(self.views) if index is None else max(0, min(index, len(self.views)))
        self.views.insert(position, session_id)
        self.stage.insertWidget(position, view.pane)
        self.refresh_tabs()
        self.stage.setCurrentWidget(view.pane)
        view.pane.setFocus()

    def remove_view(self, session_id: str) -> SessionView | None:
        if session_id not in self.views:
            return None
        view = self.shell.views.get(session_id)
        index = self.views.index(session_id)
        self.views.pop(index)
        pane = view.pane if view is not None else self.stage.widget(index)
        if pane is not None:
            self.stage.removeWidget(pane)
            pane.setParent(None)
        self.refresh_tabs()
        return view

    def replace_pane(self, view: SessionView, old: SessionPane) -> None:
        index = self.stage.indexOf(old)
        self.stage.removeWidget(old)
        old.deleteLater()
        if index >= 0:
            self.stage.insertWidget(index, view.pane)
            self.stage.setCurrentIndex(index)

    def refresh_tabs(self) -> None:
        tabs: list[Tab] = []
        for session_id in self.views:
            view = self.shell.views.get(session_id)
            if view is None:
                continue
            status = view.lane.status()
            tabs.append(Tab(
                id=session_id,
                label=view.state.label,
                icon=engine_icon(view.state.engine_id),
                badge=str(status.active) if status.active else None,
                running=bool(status.running),
                progress=status.progress,
            ))
        order = [tab.id for tab in tabs]
        active = self.current_id()
        if active not in order:
            active = order[self.stage.currentIndex()] if 0 <= self.stage.currentIndex() < len(order) else (
                order[0] if order else "")
        self.tabs.set_tabs(tabs, active)
        if active:
            self.setWindowTitle(f"{next(tab.label for tab in tabs if tab.id == active)} — Media Tool")
        else:
            self.setWindowTitle("Media Tool")

    def _select(self, session_id: str) -> None:
        if session_id in self.views:
            self.stage.setCurrentWidget(self.shell.views[session_id].pane)
            self.tabs.set_active(session_id)
            self.refresh_tabs()

    def _detach_current(self) -> None:
        session_id = self.current_id()
        if session_id:
            self.shell.detach(session_id, self)

    def _add_menu(self) -> None:
        from PySide6.QtWidgets import QMenu

        menu = QMenu(self)
        for engine_id in self.shell.engine_order():
            name = self.shell.engine_name(engine_id)
            action = menu.addAction(name)
            action.setIcon(icons.icon(engine_icon(engine_id), self.theme.text_2, 16))
            action.triggered.connect(lambda _=False, engine=engine_id: self.shell.open(engine, window=self))
        menu.addSeparator()
        clipboard = menu.addAction("Open paths from clipboard…")
        clipboard.triggered.connect(self.shell.open_from_clipboard)
        menu.exec(self.tabs.mapToGlobal(self.tabs.rect().topRight()))

    def closeEvent(self, event) -> None:  # noqa: N802
        if not self.shell.window_closing(self):
            event.ignore()
            return
        event.accept()

    def apply_theme(self, theme: Theme) -> None:
        self.theme = theme
        self.setStyleSheet(build_qss(theme))
        self.mark.theme = theme
        self.mark.update()
        self.tabs.theme = theme
        self.tabs.update()
        # The strip builds coloured labels and chips once; rebuilding it is
        # cheaper than walking every child and is the only thing that cannot
        # be re-tinted through the stylesheet.
        old = self.activity
        self.activity = ActivityStrip(theme)
        self.activity.sessionActivated.connect(self.shell.reveal)
        self.root.replaceWidget(old, self.activity)
        old.deleteLater()
        self.theme_button.setIcon(icons.icon(
            "sun" if theme.name == "dark" else "moon", theme.text_2, 16))
        self.detach_button.setIcon(icons.icon("detach", theme.text_2, 16))


class SessionShell(QObject):
    """Owns the store, the sessions, the lanes and every window."""

    def __init__(self, store: Store, registry: Any = None, theme: str = "dark"):
        super().__init__()
        self.store = store
        self.registry = registry
        self.theme: Theme = THEMES[theme]
        self.workspace = Workspace(store, registry)
        self.hub = ActivityHub()
        self.views: dict[str, SessionView] = {}
        self.windows: dict[str, SessionWindow] = {}
        self.background: set[str] = set()
        self.main: SessionWindow | None = None
        self.closing = False

    # -- naming ----------------------------------------------------------
    def engine_name(self, engine_id: str) -> str:
        return self.workspace.engine_name(engine_id)

    def engine_order(self) -> tuple[str, ...]:
        if self.registry is None:
            return ENGINE_ORDER
        return tuple(record.id for record in self.registry.records())

    def default_engine(self) -> str:
        order = self.engine_order()
        return "images" if "images" in order else (order[0] if order else "images")

    # -- windows ---------------------------------------------------------
    def start(self, restore: bool = True) -> SessionWindow:
        self.main = SessionWindow(self, MAIN)
        self.windows[MAIN] = self.main
        restored = list(self.workspace.restore()) if restore else []
        if not restored:
            restored = [self.workspace.open(self.default_engine())]
        for state in restored:
            self._create_view(state)
            window = self._window_for(state.window or MAIN, show=False)
            window.add_view(state.id)
        self.main.refresh_tabs()
        self.refresh()
        return self.main

    def _window_for(self, key: str, show: bool = True) -> SessionWindow:
        window = self.windows.get(key)
        if window is None:
            window = SessionWindow(self, key)
            self.windows[key] = window
            if show:
                window.show()
        return window

    def show(self) -> None:
        for window in list(self.windows.values()):
            window.show()
            window.raise_()

    def _window_with(self, session_id: str) -> SessionWindow | None:
        for window in self.windows.values():
            if session_id in window.views:
                return window
        return None

    def window_closing(self, window: SessionWindow) -> bool:
        """Return True when the window may close, honouring the close policy.

        Closing the main window is quitting the app, so tabs are kept in the
        store and come back next launch. Closing a tab (or a detached window)
        is an explicit close and forgets its session row.
        """
        if window.window_key in self.windows:
            window.save_geometry()
        quitting = window is self.main and not self.closing
        if self.closing or quitting:
            for session_id in list(window.views):
                if session_id in self.views:
                    self._close_view(session_id, window, CLOSE_CANCEL, keep_row=True)
            self.windows.pop(window.window_key, None)
            if quitting:
                self.closing = True
                for other in list(self.windows.values()):
                    other.close()
            return True

        busy = [session_id for session_id in list(window.views)
                if session_id in self.views and self.views[session_id].lane.busy]
        choice = CLOSE_CANCEL
        if busy:
            answer = self._ask_close(len(busy))
            if answer is None:
                return False
            choice = answer
        for session_id in list(window.views):
            if session_id in self.views:
                self._close_view(session_id, window,
                                 choice if session_id in busy else CLOSE_CANCEL)
        self.windows.pop(window.window_key, None)
        return True

    def _ask_close(self, busy: int) -> str | None:
        box = QMessageBox(self.main)
        box.setWindowTitle("Work is still running")
        box.setIcon(QMessageBox.Icon.Question)
        box.setText(f"{busy} tab{'s' if busy != 1 else ''} still running.")
        keep = box.addButton("Keep running", QMessageBox.ButtonRole.AcceptRole)
        cancel = box.addButton("Cancel jobs", QMessageBox.ButtonRole.DestructiveRole)
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.exec()
        clicked = box.clickedButton()
        if clicked is keep:
            return CLOSE_BACKGROUND
        if clicked is cancel:
            return CLOSE_CANCEL
        return None

    # -- sessions --------------------------------------------------------
    def _create_view(self, state: SessionState) -> SessionView:
        view = SessionView(self, state)
        self.views[state.id] = view
        return view

    def open(self, engine_id: str, inputs: Iterable[str] = (),
             window: SessionWindow | None = None) -> SessionView:
        target = window or self.main
        state = self.workspace.open(engine_id, inputs=inputs, window=target.window_key)
        view = self._create_view(state)
        target.add_view(state.id)
        self.refresh()
        return view

    def open_paths(self, paths: Iterable[str]) -> SessionView:
        state = self.workspace.open_paths(paths, window=self.main.window_key)
        view = self._create_view(state)
        self.main.add_view(state.id)
        self.refresh()
        return view

    def open_from_clipboard(self) -> None:
        from PySide6.QtWidgets import QApplication

        text = QApplication.clipboard().text()
        candidates = [line.strip().strip('"') for line in text.splitlines() if line.strip()]
        if candidates:
            self.open_paths(candidates)

    def reveal(self, session_id: str) -> None:
        """Bring a session forward from a chip, the drawer, or a forwarded path."""
        view = self.views.get(session_id)
        if view is None:
            return
        self.background.discard(session_id)
        for window in self.windows.values():
            if session_id in window.views:
                window.show()
                window.raise_()
                window.activateWindow()
                window._select(session_id)
                return
        target = self.main
        self.workspace.attach(session_id, target.window_key)
        target.add_view(session_id)
        target.show()
        target.raise_()
        target._select(session_id)
        self.refresh()

    def detach(self, session_id: str, source: SessionWindow | None = None) -> SessionWindow | None:
        view = self.views.get(session_id)
        if view is None:
            return None
        source = source or self._window_with(session_id)
        key = self.workspace.detach(session_id)
        if source is not None and source.window_key == key:
            return source
        window = self._window_for(key)
        if source is not None:
            source.remove_view(session_id)
        window.add_view(session_id)
        window.show()
        window.raise_()
        window.activateWindow()
        if source is not None and not source.views and source is not self.main:
            source.close()
        self.refresh()
        return window

    def request_close(self, session_id: str, window: SessionWindow) -> None:
        view = self.views.get(session_id)
        if view is None:
            return
        choice = CLOSE_CANCEL
        if view.lane.busy:
            answer = self._ask_close(1)
            if answer is None:
                return
            choice = answer
        self._close_view(session_id, window, choice)

    def _close_view(self, session_id: str, window: SessionWindow | None, policy: str,
                    keep_row: bool = False) -> None:
        view = self.views.get(session_id)
        if view is None:
            return
        if policy == CLOSE_BACKGROUND and view.lane.busy:
            self.background.add(session_id)
            if window is not None:
                window.remove_view(session_id)
            self.refresh()
            return
        view.stop()
        self.hub.unregister(session_id)
        self.background.discard(session_id)
        if window is not None:
            window.remove_view(session_id)
        self.views.pop(session_id, None)
        if keep_row:
            self.workspace.keep(session_id)
        else:
            self.workspace.close(session_id)
        self.refresh()

    def close_session(self, session_id: str, policy: str = CLOSE_CANCEL) -> None:
        """Close without a dialog; used by menus and tests."""
        self._close_view(session_id, self._window_with(session_id), policy)

    # -- activity --------------------------------------------------------
    def refresh(self) -> None:
        for session_id, view in self.views.items():
            self.hub.update(view.lane)
        for window in list(self.windows.values()):
            window.refresh_tabs()
            window.activity.refresh(self.hub.snapshot())

    def activity(self) -> Activity:
        return self.hub.snapshot()

    # -- theme -----------------------------------------------------------
    def swap_pane(self, view: SessionView, old: SessionPane) -> None:
        """Put a rebuilt pane where the old one was, if any window shows it."""
        for window in list(self.windows.values()):
            if old in window.stage.findChildren(SessionPane):
                window.replace_pane(view, old)
                return
        old.deleteLater()

    def set_theme(self, name: str) -> None:
        theme = THEMES[name]
        if theme.name == self.theme.name:
            return
        self.theme = theme
        for window in list(self.windows.values()):
            window.apply_theme(theme)
        for view in list(self.views.values()):
            view.retheme(theme)
        self.refresh()
