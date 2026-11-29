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

from PySide6.QtCore import QByteArray, QObject, Qt, QThread, Signal
from PySide6.QtGui import QFontMetrics, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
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
from ..design.shell import Rail, Tab, TabStrip, TitleBar
from ..design.tokens import SIZES, THEMES, Theme
from ..engines import EngineLoader
from ..jobs import Store
from ..screens import make_screen
from ..screens.palette import PaletteOverlay
from ..screens.sheet import SheetOverlay, text_sheet
from ..services import ScanWorker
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
    """One engine screen inside a tab, rebuilt on theme and reset."""

    def __init__(self, view: "SessionView"):
        super().__init__()
        self.view = view
        self.theme = view.shell.theme
        self.session = view.state
        self.setObjectName("SessionPane")
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        self.screen = make_screen(view)
        column.addWidget(self.screen)
        view.changed.connect(self.refresh)

    def refresh(self) -> None:
        self.session = self.view.state
        if hasattr(self.screen, "refresh"):
            self.screen.refresh()

    def apply_responsive(self, compact: bool, inspector_width: int) -> None:
        if hasattr(self.screen, "set_compact"):
            self.screen.set_compact(compact)
        inspector = getattr(self.screen, "inspector", None)
        if inspector is not None:
            inspector.setFixedWidth(inspector_width)


ACCEPTS = {
    "images": frozenset({"Image"}),
    "video": frozenset({"Video"}),
    "audio": frozenset({"Audio", "Video"}),
    "documents": frozenset({"Document"}),
    "archives": frozenset({"Archive"}),
    "folders": frozenset({"Folder"}),
}


class SessionView(QObject):
    """One open session: its pane, its lane and its Qt bridge."""

    changed = Signal()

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
        self._tasks: set[QThread] = set()
        self._scans: set[ScanWorker] = set()
        self.scan_messages: list[str] = []

    def _make_pane(self) -> SessionPane:
        return SessionPane(self)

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

    def rebuild_pane(self) -> None:
        self.retheme(self.shell.theme)

    # -- state -----------------------------------------------------------
    def remember(self, **changes) -> None:
        self.state = self.shell.workspace.update(
            self.state.id, save=False, **changes)
        self.changed.emit()

    def persist(self) -> None:
        self.shell.workspace.save(self.state.id)

    def add_inputs(self, paths: Iterable[str], *, persist: bool = False) -> None:
        merged = list(self.state.inputs)
        seen = set(merged)
        for raw in paths:
            text = str(raw)
            if text and text not in seen:
                seen.add(text)
                merged.append(text)
        if len(merged) == len(self.state.inputs):
            return
        self.remember(inputs=tuple(merged))
        if persist:
            self.persist()

    def remove_inputs(self, paths: Iterable[str], **changes) -> None:
        dropped = {str(path) for path in paths}
        kept = tuple(path for path in self.state.inputs if path not in dropped)
        self.remember(inputs=kept, **changes)

    def add_paths(self, paths: Iterable[str]) -> None:
        files: list[str] = []
        folders: list[str] = []
        for raw in paths:
            path = Path(str(raw))
            if path.is_dir():
                folders.append(str(path))
            elif path.is_file():
                files.append(str(path))
        if files:
            self.add_inputs(files, persist=True)
        if folders:
            self._scan(folders)

    def _accepts(self, record) -> bool:
        allowed = ACCEPTS.get(self.state.engine_id)
        return allowed is None or record.kind in allowed

    def _scan(self, folders: Iterable[str]) -> None:
        worker = ScanWorker(tuple(folders), recursive=True)
        self._scans.add(worker)
        worker.records.connect(self._scanned)
        worker.summary.connect(self._scan_summary)
        worker.issue.connect(self.scan_messages.append)
        worker.finished.connect(lambda task=worker: self._scan_finished(task))
        worker.start()

    def _scanned(self, records) -> None:
        self.add_inputs([record.path for record in records if self._accepts(record)])

    def _scan_summary(self, count: int, cancelled: bool) -> None:
        self.persist()

    def _scan_finished(self, worker: ScanWorker) -> None:
        self._scans.discard(worker)
        worker.deleteLater()

    # -- jobs ------------------------------------------------------------
    def start_job(self, title: str, adapter: str, specs) -> str:
        job_id = self.shell.store.enqueue(
            title, adapter, specs, session_id=self.state.id)
        self.lane.submit(job_id, title)
        self.persist()
        return job_id

    def simulate(self) -> None:
        self.start_job("Simulate 2 s job", "sample",
                       [{"name": self.state.label, "seconds": 2}])

    def track(self, task: QThread) -> None:
        self._tasks.add(task)
        task.finished.connect(lambda task=task: self._forget(task))

    def _forget(self, task: QThread) -> None:
        self._tasks.discard(task)
        task.deleteLater()

    def show_sheet(self, title: str, subtitle: str, content: QWidget,
                   note: str = "", actions=()) -> None:
        window = self.shell.window_with_session(self.state.id)
        if window is not None:
            window.show_sheet(title, subtitle, content, note, actions)

    def close_sheet(self) -> None:
        window = self.shell.window_with_session(self.state.id)
        if window is not None:
            window.sheet.close_sheet()

    def notify(self, title: str, message: str) -> None:
        self.show_sheet(title, "", text_sheet(self.shell.theme, message), "",
                        [("Close", self.close_sheet, False)])

    def stop(self) -> None:
        self.lane.stop()
        for task in list(self._tasks):
            task.cancel()
        for worker in list(self._scans):
            worker.requestInterruption()
        for task in list(self._tasks):
            task.wait(3000)
        for worker in list(self._scans):
            worker.wait(3000)
            worker.deleteLater()
        self._scans.clear()
        self._tasks.clear()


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

        self.titlebar = TitleBar(self.theme)
        self.tabs = self.titlebar.tabs
        self.tabs.tabSelected.connect(self._select)
        self.tabs.tabClosed.connect(lambda tab_id: self.shell.request_close(tab_id, self))
        self.tabs.addRequested.connect(self._add_menu)
        self.titlebar.paletteRequested.connect(lambda: self.shell.show_palette(self))
        self.titlebar.detachRequested.connect(self._detach_current)
        self.titlebar.themeToggle.connect(self.shell.toggle_theme)
        self.titlebar.settingsRequested.connect(lambda: self.shell.show_settings(self))
        root.addWidget(self.titlebar)

        workspace = QWidget()
        workspace.setObjectName("Workspace")
        workspace_row = QHBoxLayout(workspace)
        workspace_row.setContentsMargins(0, 0, 0, 0)
        workspace_row.setSpacing(0)
        entries = [("home", "grid", "Home")] + [
            (engine_id, engine_icon(engine_id), self.shell.engine_name(engine_id))
            for engine_id in self.shell.engine_order()
        ]
        self.rail = Rail(self.theme, entries, active="home")
        self.rail.selected.connect(self._rail_selected)
        self.rail.enginesRequested.connect(lambda: self.shell.show_engines(self))
        self.rail.settingsRequested.connect(lambda: self.shell.show_settings(self))
        workspace_row.addWidget(self.rail)

        self.content = QStackedWidget()
        self.content.setObjectName("Stage")
        self.home = self._make_home()
        self.content.addWidget(self.home)
        self.stage = QStackedWidget()
        self.stage.setObjectName("Stage")
        self.content.addWidget(self.stage)
        workspace_row.addWidget(self.content, 1)
        root.addWidget(workspace, 1)

        self.activity = ActivityStrip(self.theme)
        self.activity.sessionActivated.connect(self.shell.reveal)
        root.addWidget(self.activity)
        self.root = root
        self.setCentralWidget(central)

        self.sheet = SheetOverlay(central, self.theme)
        self.palette = PaletteOverlay(central, self.theme)
        self._shortcuts()

    def _make_home(self):
        from ..screens.home import HomeScreen

        return HomeScreen(self.shell, self, self.theme)

    def _shortcuts(self) -> None:
        QShortcut(QKeySequence("Ctrl+K"), self, activated=lambda: self.shell.show_palette(self))
        QShortcut(QKeySequence("Ctrl+T"), self, activated=self._add_menu)
        QShortcut(QKeySequence("Ctrl+W"), self, activated=self._close_current)
        QShortcut(QKeySequence("Ctrl+Shift+D"), self, activated=self._detach_current)
        QShortcut(QKeySequence("Ctrl+H"), self, activated=self.show_home)

    def _restore_geometry(self) -> None:
        saved = self.shell.store.window_state().get(self.window_key)
        if saved:
            self.restoreGeometry(QByteArray.fromBase64(saved.encode("ascii", "ignore")))
        return

    # -- pages -----------------------------------------------------------
    def show_home(self) -> None:
        self.content.setCurrentWidget(self.home)
        if hasattr(self.home, "refresh"):
            self.home.refresh()
        self.rail.set_active("home")

    def show_stage(self) -> None:
        self.content.setCurrentWidget(self.stage)
        session_id = self.current_id()
        view = self.shell.views.get(session_id) if session_id else None
        self.rail.set_active(view.state.engine_id if view is not None else "home")

    def _rail_selected(self, key: str) -> None:
        if key == "home":
            self.show_home()
            return
        self.show_stage()
        for session_id in self.views:
            view = self.shell.views.get(session_id)
            if view is not None and view.state.engine_id == key:
                self._select(session_id)
                return
        self.shell.open(key, window=self)
        self.refresh_tabs()

    def _close_current(self) -> None:
        session_id = self.current_id()
        if session_id:
            self.shell.request_close(session_id, self)

    def show_sheet(self, title: str, subtitle: str, content: QWidget,
                   note: str = "", actions=()) -> None:
        self.sheet.setGeometry(self.centralWidget().rect())
        self.sheet.present(title, subtitle, content, note, actions)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        width = event.size().width()
        compact = width < 940
        inspector = SIZES["inspector_compact"] if compact else SIZES["inspector"]
        for session_id in self.views:
            view = self.shell.views.get(session_id)
            if view is not None:
                view.pane.apply_responsive(compact, inspector)
        for overlay in (getattr(self, "sheet", None), getattr(self, "palette", None)):
            if overlay is not None:
                overlay.setGeometry(self.centralWidget().rect())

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
        view.pane.apply_responsive(self.width() < 940,
                                   SIZES["inspector_compact"] if self.width() < 940
                                   else SIZES["inspector"])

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
            # At 100% the worker is between the last progress callback and its
            # finish event; a numeric badge there would say "1" for a job that
            # has no work left to report.
            badge = str(status.active) if status.active else None
            if badge and status.running and not status.queued and status.progress >= 1.0:
                badge = None
            tabs.append(Tab(
                id=session_id,
                label=view.state.label,
                icon=engine_icon(view.state.engine_id),
                badge=badge,
                running=bool(status.running),
                progress=status.progress,
            ))
        order = [tab.id for tab in tabs]
        active = self.current_id()
        if active not in order:
            active = order[self.stage.currentIndex()] if 0 <= self.stage.currentIndex() < len(order) else (
                order[0] if order else "")
        self.tabs.set_tabs(tabs, active)
        if self.content.currentWidget() is self.home:
            self.setWindowTitle("Media Tool")
        elif active:
            self.setWindowTitle(f"{next(tab.label for tab in tabs if tab.id == active)} — Media Tool")
        else:
            self.setWindowTitle("Media Tool")

    def _select(self, session_id: str) -> None:
        if session_id in self.views:
            self.content.setCurrentWidget(self.stage)
            self.stage.setCurrentWidget(self.shell.views[session_id].pane)
            self.tabs.set_active(session_id)
            self.refresh_tabs()
            view = self.shell.views.get(session_id)
            if view is not None:
                self.rail.set_active(view.state.engine_id)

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
        self.titlebar.set_theme(theme)
        self.rail.theme = theme
        self.rail.update()
        # The strip builds coloured labels and chips once; rebuilding it is
        # cheaper than walking every child and is the only thing that cannot
        # be re-tinted through the stylesheet.
        old = self.activity
        self.activity = ActivityStrip(theme)
        self.activity.sessionActivated.connect(self.shell.reveal)
        self.root.replaceWidget(old, self.activity)
        old.deleteLater()
        previous_home = self.content.widget(0)
        showing_home = self.content.currentWidget() is previous_home
        self.home = self._make_home()
        self.content.insertWidget(0, self.home)
        if previous_home is not None:
            self.content.removeWidget(previous_home)
            previous_home.hide()
            previous_home.setParent(None)
            previous_home.deleteLater()
        if showing_home:
            self.content.setCurrentWidget(self.home)
        self.activity.refresh(self.shell.activity())
        for overlay in (self.sheet, self.palette):
            overlay.hide()
            overlay.setParent(None)
            overlay.deleteLater()
        self.sheet = SheetOverlay(self.centralWidget(), theme)
        self.palette = PaletteOverlay(self.centralWidget(), theme)
        self.refresh_tabs()


class SessionShell(QObject):
    """Owns the store, the sessions, the lanes and every window."""

    def __init__(self, store: Store, registry: Any = None, theme: str = "dark"):
        super().__init__()
        self.store = store
        self.registry = registry
        self.theme: Theme = THEMES[theme]
        self.workspace = Workspace(store, registry)
        self.engine_loader = EngineLoader(registry) if registry is not None else None
        self.hub = ActivityHub()
        self.views: dict[str, SessionView] = {}
        self.windows: dict[str, SessionWindow] = {}
        self.background: set[str] = set()
        self.main: SessionWindow | None = None
        self.closing = False

    # -- naming ----------------------------------------------------------
    def engine_name(self, engine_id: str) -> str:
        return self.workspace.engine_name(engine_id)

    def engine_icon(self, engine_id: str) -> str:
        return engine_icon(engine_id)

    def engine_blurb(self, engine_id: str) -> str:
        return engine_blurb(engine_id)

    def engine_id_exists(self, engine_id: str) -> bool:
        return self.registry is None or self.registry.get(engine_id) is not None

    def engine_order(self) -> tuple[str, ...]:
        if self.registry is None:
            return ENGINE_ORDER
        available = {record.id for record in self.registry.records()}
        known = [engine_id for engine_id in ENGINE_ORDER if engine_id in available]
        extra = [record.id for record in self.registry.records()
                 if record.id not in ENGINE_ORDER]
        return tuple(known + extra)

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
        if restored:
            self.main.show_stage()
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
        target.show_stage()
        self.refresh()
        return view

    def open_paths(self, paths: Iterable[str], window: SessionWindow | None = None) -> SessionView:
        target = window or self.main
        state = self.workspace.open_paths(paths, window=target.window_key)
        view = self._create_view(state)
        target.add_view(state.id)
        target.show_stage()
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
            if window.home.isVisible():
                window.home.refresh()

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

    def toggle_theme(self) -> None:
        self.set_theme("light" if self.theme.name == "dark" else "dark")

    # -- overlays --------------------------------------------------------
    def window_with_session(self, session_id: str) -> SessionWindow | None:
        return self._window_with(session_id)

    def _active_window(self, window: SessionWindow | None) -> SessionWindow | None:
        return window or self._window_with(self.current_id()) or self.main

    def current_id(self) -> str:
        for window in self.windows.values():
            session_id = window.current_id()
            if session_id:
                return session_id
        return ""

    def show_palette(self, window: SessionWindow | None = None) -> None:
        target = self._active_window(window)
        if target is None:
            return
        actions = []
        for session_id in target.views:
            view = self.views.get(session_id)
            if view is None:
                continue
            actions.append((
                f"Switch to {view.state.label}",
                f"{self.engine_name(view.state.engine_id)} · "
                f"{len(view.state.inputs)} inputs",
                lambda sid=session_id: self.reveal(sid),
            ))
        for engine_id in self.engine_order():
            actions.append((
                f"New {self.engine_name(engine_id)} session",
                "open a tab",
                lambda engine=engine_id: self.open(engine, window=target),
            ))
        actions.extend([
            ("Show home", "overview", target.show_home),
            ("Open paths from clipboard", "intake", self.open_from_clipboard),
            ("Toggle theme", self.theme.name, self.toggle_theme),
            ("Engines & plugins", "manifests", lambda: self.show_engines(target)),
            ("Settings", "shortcuts and themes", lambda: self.show_settings(target)),
        ])
        target.palette.present(actions)

    def show_settings(self, window: SessionWindow | None = None) -> None:
        target = self._active_window(window)
        if target is None:
            return
        body = text_sheet(
            self.theme,
            "Sessions keep their settings, inputs and selection across theme switches, "
            "detach and restart. Jobs are per-tab: every tab runs its own queue with no "
            "global cap.\n\n"
            "Ctrl+K  command palette\n"
            "Ctrl+T  new tab\n"
            "Ctrl+W  close tab\n"
            "Ctrl+Shift+D  detach tab to a window\n"
            "Ctrl+H  home",
        )
        target.show_sheet(
            "Settings", "Appearance and shortcuts", body, "",
            [("Toggle theme", self.toggle_theme, True),
             ("Close", target.sheet.close_sheet, False)],
        )

    def show_engines(self, window: SessionWindow | None = None) -> None:
        target = self._active_window(window)
        if target is None:
            return
        if self.registry is None:
            body = text_sheet(self.theme, "No engine registry is attached to this window.")
        else:
            records = {record.id: record for record in self.registry.records()}
            order = [engine_id for engine_id in self.engine_order() if engine_id in records]
            lines = [f"{records[engine_id].name} · {records[engine_id].id} · "
                     f"{records[engine_id].version} · {records[engine_id].status}"
                     for engine_id in order]
            problems = self.registry.problems
            if problems:
                lines.append("")
                lines.extend(f"· {problem}" for problem in problems)
            body = text_sheet(self.theme, "\n".join(lines) or "No engines found.")
        target.show_sheet(
            "Engines & plugins", f"{len(self.engine_order())} built in", body, "",
            [("Close", target.sheet.close_sheet, False)],
        )
