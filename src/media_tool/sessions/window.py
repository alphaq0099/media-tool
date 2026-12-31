"""The M2 workspace window: real tabs, real lanes, real detach.

A native frame with browser-style tabs, a per-session job lane and a
data-driven Activity strip. A tab is a workspace: it starts on Home and can
hold one session per engine, each with its own draft and lane, so switching
from Images to Video never throws work away. Tabs detach into their own
windows and share one job store.

Nothing here polls. Lanes wake on submit and stop when their queue drains, the
strip repaints only when a lane reports an event, and a hidden tab keeps its
state without a timer.
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Iterable

from PySide6.QtCore import QByteArray, QObject, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QFontMetrics, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ..design import icons
from ..design.fonts import ensure_fonts, font
from ..design.primitives import (
    Button,
    LiveChip,
    Segmented,
    label,
)
from ..design.qss import build_qss
from ..design.shell import JobRow, Rail, Tab, TabStrip, TitleBar
from ..design.tokens import SIZES, THEMES, Theme
from ..engines import EngineLoader
from ..jobs import Store
from ..screens import make_screen
from ..screens.palette import PaletteOverlay
from ..screens.sheet import SheetOverlay, text_sheet
from ..services import ScanWorker
from .hub import Activity, ActivityHub
from .lane import JobLane, LaneEvent
from .service import ServiceEvent, WatcherLane
from .state import SessionState
from .workspace import ENGINE_ORDER, MAIN, Workspace, engine_for_paths

ENGINE_ICONS = {
    "images": "image",
    "video": "film",
    "audio": "play",
    "documents": "list",
    "archives": "archive",
    "live_archive": "archive",
    "folders": "folder",
    "rename": "sliders",
    "misc": "sliders",
    "workflow": "zap",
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
        "misc": "Rename batches or flatten folder trees from one workspace.",
        "workflow": "Chain Images, Video, Audio, Documents, Archive and Rename steps.",
    }.get(engine_id, "This engine has no description yet.")


class LaneBridge(QObject):
    """Marshals lane-thread events onto the GUI thread."""

    event = Signal(object)
    service = Signal(object)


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

    def service_event(self, event) -> None:
        if hasattr(self.screen, "service_event"):
            self.screen.service_event(event)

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
    "documents": frozenset({"Document", "Image"}),
    # Archives can take every file kind as well as a whole folder.
    "archives": None,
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
        self.watcher = self._make_watcher()
        self.status = ""
        self._tasks: set[QThread] = set()
        self._scans: set[ScanWorker] = set()
        self._job_sources: dict[str, list[str]] = {}
        self.scan_messages: list[str] = []
        self.pane = self._make_pane()
        self.bridge.event.connect(self._apply)
        self.bridge.service.connect(self._apply_service)
        shell.hub.register(self.lane, state.label, engine_icon(state.engine_id),
                           watcher=self.watcher, engine_id=state.engine_id)

    def _make_pane(self) -> SessionPane:
        return SessionPane(self)

    def _make_watcher(self):
        registry = getattr(self.shell, "registry", None)
        record = registry.get(self.state.engine_id) if registry is not None else None
        if record is None or getattr(record.kind, "value", "") != "watcher":
            return None
        loader = getattr(self.shell, "engine_loader", None)

        def factory():
            if loader is None:
                raise RuntimeError("This window was started without an engine registry.")
            return loader.get(self.state.engine_id)

        return WatcherLane(self.state.id, self.shell.store.directory,
                           engine_factory=factory, on_event=self._post_service)

    def _post_service(self, event: ServiceEvent) -> None:
        self.bridge.service.emit(event)

    def _apply_service(self, event: ServiceEvent) -> None:
        if event.kind == "state":
            self.status = event.state
        elif event.kind == "error":
            self.status = "error"
        shell = self.shell
        shell.hub.update(self.lane, watcher=self.watcher)
        shell.refresh()
        self.pane.service_event(event)

    # -- watcher ---------------------------------------------------------
    def watcher_snapshot(self) -> dict:
        return self.watcher.snapshot() if self.watcher is not None else {}

    def watcher_recent(self, limit: int = 100):
        return self.watcher.recent(limit) if self.watcher is not None else ()

    def watcher_clear_journal(self) -> None:
        if self.watcher is not None:
            self.watcher.clear_journal()

    def start_watcher(self, settings) -> None:
        if self.watcher is None:
            raise RuntimeError("This session is not a watcher.")
        self.watcher.start(settings)
        self.persist()

    def pause_watcher(self) -> None:
        if self.watcher is not None:
            self.watcher.pause()

    def resume_watcher(self) -> None:
        if self.watcher is not None:
            self.watcher.resume()

    def stop_watcher(self) -> None:
        if self.watcher is not None:
            self.watcher.stop()

    def _post(self, event: LaneEvent) -> None:
        self.bridge.event.emit(event)

    def _apply(self, event: LaneEvent) -> None:
        status = event.state
        if event.kind == "progress":
            status = f"{round(event.progress * 100)}%"
        elif event.kind in ("finished", "failed", "cancelled"):
            status = event.kind
            self.shell.hub.record_finished(
                self.state.id, event.title or self.state.title, event.state,
                event.message)
            if event.kind == "finished":
                sources = self._job_sources.pop(event.job_id, ())
                if sources:
                    import os
                    dropped = {os.path.normcase(os.path.abspath(str(p))) for p in sources}
                    kept = tuple(
                        p for p in self.state.inputs
                        if os.path.normcase(os.path.abspath(str(p))) not in dropped
                    )
                    kept_sel = tuple(
                        p for p in self.state.selected
                        if os.path.normcase(os.path.abspath(str(p))) not in dropped
                    )
                    if len(kept) != len(self.state.inputs):
                        self.remember(inputs=kept, selected=kept_sel)
                        self.persist()
            else:
                self._job_sources.pop(event.job_id, None)
            # A rename changes this session's own inputs; let the current pane
            # adopt committed names once, without polling the store.
            self.changed.emit()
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
        if self.state.engine_id == "folders":
            # Folders takes the folder itself as its one root. A recursive scan
            # would add every descendant folder as an input for no benefit.
            if folders:
                self.remember(inputs=(folders[0],))
                self.persist()
                if len(folders) > 1:
                    self.notify("One root per tab",
                                f"Using {Path(folders[0]).name}; drop another "
                                "folder to switch roots.")
            elif files:
                self.notify("Folders works on folders",
                            "Drop a folder; its direct children move up one level.")
            return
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
        for spec in specs:
            if isinstance(spec, dict):
                out = spec.get("output") or spec.get("destination") or spec.get("target")
                if out:
                    p = Path(str(out))
                    folder = p if p.is_dir() else p.parent
                    if folder:
                        self.shell.remember_output_dir(self.state.id, str(folder))
                        break
        if adapter not in ("rename", "flatten", "folders"):
            sources: list[str] = []
            for spec in specs:
                if not isinstance(spec, dict):
                    continue
                if spec.get("source"):
                    sources.append(str(spec["source"]))
                if isinstance(spec.get("sources"), (list, tuple)):
                    sources.extend(str(s) for s in spec["sources"] if s)
                manifest = spec.get("manifest")
                if isinstance(manifest, dict) and isinstance(manifest.get("entries"), list):
                    for entry in manifest["entries"]:
                        if isinstance(entry, dict) and entry.get("source"):
                            sources.append(str(entry["source"]))
            if sources:
                self._job_sources[job_id] = sources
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
                   note: str = "", actions=(), *, compact: bool = False) -> None:
        window = self.shell.window_with_session(self.state.id)
        if window is not None:
            window.show_sheet(title, subtitle, content, note, actions, compact=compact)

    def close_sheet(self) -> None:
        window = self.shell.window_with_session(self.state.id)
        if window is not None:
            window.sheet.close_sheet()

    def notify(self, title: str, message: str) -> None:
        self.show_sheet(title, "", text_sheet(self.shell.theme, message), "",
                        [("Close", self.close_sheet, False)], compact=True)

    def stop(self) -> None:
        if self.watcher is not None:
            self.watcher.stop()
        self.lane.stop()
        for task in list(self._tasks):
            try:
                if hasattr(task, "cancel"):
                    task.cancel()
            except RuntimeError:
                pass
        for worker in list(self._scans):
            try:
                worker.requestInterruption()
            except RuntimeError:
                pass
        for task in list(self._tasks):
            try:
                if task.wait(3000):
                    task.deleteLater()
            except RuntimeError:
                pass
        for worker in list(self._scans):
            try:
                if worker.wait(3000):
                    worker.deleteLater()
            except RuntimeError:
                pass
        self._scans.clear()
        self._tasks.clear()


class ActivityStrip(QFrame):
    """The expandable activity drawer: active, queued and recently finished work.

    Collapsed it is one quiet row of live chips. Expanded it lists one row per
    task, filtered by engine, and keeps a finished task for a few seconds so its
    result is visible. Idle windows have no timer: the expiry timer is armed
    only while a finished row is waiting to disappear.
    """

    sessionActivated = Signal(str)
    openOutputRequested = Signal(str)
    expired = Signal()
    clearRequested = Signal()

    FILTERS = (
        ("All", ""),
        ("Images", "images"),
        ("Video", "video"),
        ("Audio", "audio"),
        ("Documents", "documents"),
        ("Archives", "archives"),
        ("Live archive", "live_archive"),
        ("Folders", "folders"),
        ("Rename", "rename"),
    )

    def __init__(self, theme: Theme):
        super().__init__()
        self.theme = theme
        self._expanded = False
        self._filter = ""
        self._chips: list[LiveChip] = []
        self._chip_shape: tuple | None = None
        self._activity: Activity | None = None
        self._rows: list[JobRow] = []
        self._row_shape: tuple | None = None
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
        self._title = label("ACTIVITY", size=11, weight=700, name="ActivityTitle",
                            color=theme.text_2, spacing=0.6)
        self._title.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        toggle_row.addWidget(self._title)
        self._chevron = QLabel()
        self._chevron.setFixedSize(14, 14)
        self._chevron.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        toggle_row.addWidget(self._chevron)
        metrics = QFontMetrics(self._title.font())
        self.toggle.setFixedWidth(
            8 + metrics.horizontalAdvance("ACTIVITY") + 7 + 14 + 8)
        self.toggle.clicked.connect(self.toggle_expanded)
        row.addWidget(self.toggle)

        self.chips = QHBoxLayout()
        self.chips.setContentsMargins(0, 0, 0, 0)
        self.chips.setSpacing(6)
        row.addLayout(self.chips, 1)

        self.summary = label("Nothing running", size=11.5, color=theme.text_3)
        self.summary.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(self.summary)

        self.clear_button = Button(theme, "Clear finished", variant="ghost", small=True)
        self.clear_button.setVisible(False)
        self.clear_button.clicked.connect(self.clearRequested.emit)
        row.addWidget(self.clear_button)
        column.addWidget(head)

        self.body = QWidget()
        body_column = QVBoxLayout(self.body)
        body_column.setContentsMargins(14, 0, 14, 10)
        body_column.setSpacing(6)
        self.filters = Segmented(
            theme, [text for text, _value in self.FILTERS], index=0,
            on_change=self._filter_changed)
        filter_scroll = QScrollArea()
        filter_scroll.setObjectName("ActivityFilterScroll")
        filter_scroll.setWidgetResizable(False)
        filter_scroll.setFrameShape(QFrame.Shape.NoFrame)
        filter_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        filter_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        filter_scroll.setFixedHeight(32)
        filter_scroll.setAutoFillBackground(False)
        filter_scroll.viewport().setAutoFillBackground(False)
        filter_scroll.viewport().setStyleSheet("background: transparent;")
        filter_scroll.setStyleSheet("QScrollArea#ActivityFilterScroll { background: transparent; border: none; }")
        self.filters.setAutoFillBackground(False)
        filter_scroll.setWidget(self.filters)
        self.filters.adjustSize()
        body_column.addWidget(filter_scroll)

        self.scroll = QScrollArea()
        self.scroll.setObjectName("ActivityRows")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.rows_host = QWidget()
        self.rows_host.setObjectName("ActivityRowsBody")
        self.rows_layout = QVBoxLayout(self.rows_host)
        self.rows_layout.setContentsMargins(0, 0, 0, 0)
        self.rows_layout.setSpacing(6)
        self.scroll.setWidget(self.rows_host)
        body_column.addWidget(self.scroll)
        self.body.setVisible(False)
        column.addWidget(self.body)

        self._expiry = QTimer(self)
        self._expiry.setSingleShot(True)
        self._expiry.timeout.connect(self._on_expiry)
        self._sync()

    # -- expansion -----------------------------------------------------
    def toggle_expanded(self) -> None:
        self.set_expanded(not self._expanded)

    def set_expanded(self, expanded: bool) -> None:
        expanded = bool(expanded)
        if expanded == self._expanded:
            self._sync()
            return
        self._expanded = expanded
        self._sync()
        if expanded and self._activity is not None:
            self._row_shape = None
            self._render_rows(self._activity)

    def _sync(self) -> None:
        self._chevron.setPixmap(
            icons.pixmap("chev", self.theme.text_2, 14)
            if self._expanded
            else icons.rotated("chev", self.theme.text_2, 14, 180))
        for index in range(self.chips.count()):
            widget = self.chips.itemAt(index).widget()
            if widget is not None:
                widget.setVisible(not self._expanded)
        self.clear_button.setVisible(self._expanded)
        self.body.setVisible(self._expanded)
        self.updateGeometry()
        self.layout().invalidate()
        self.setMinimumHeight(self._expanded_height() if self._expanded else 0)

    def _expanded_height(self) -> int:
        # header + divider + filter row + spacing + scrollable rows + bottom margin
        return SIZES["activity"] + 1 + 30 + 6 + self.scroll.height() + 10

    # -- data ----------------------------------------------------------
    def refresh(self, activity: Activity) -> None:
        self._activity = activity
        self.summary.setText(activity.summary())
        self.clear_button.setEnabled(bool(activity.finished))
        visible = [entry for entry in activity.entries if entry.status.busy][:3]
        shape = tuple((entry.session_id, entry.label, entry.icon,
                       entry.status.running is not None, entry.status.queued,
                       entry.status.live_state, entry.engine_id)
                      for entry in visible)
        if shape != self._chip_shape:
            self._chip_shape = shape
            self._rebuild_chips(visible)
        for chip, entry in zip(self._chips, visible):
            if entry.status.live_state:
                chip.set_progress(None)
                chip.set_state(entry.status.live_state)
            elif entry.status.running:
                chip.set_progress(entry.status.progress)
                chip.set_state("running")
            else:
                chip.set_progress(None)
                chip.set_state(f"{entry.status.queued} waiting")
        if self._expanded:
            self._render_rows(activity)
        self._schedule_expiry(activity)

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
                progress=(entry.status.progress
                          if entry.status.running and not entry.status.live_state else None),
                state=(entry.status.live_state or
                       ("running" if entry.status.running else f"{entry.status.queued} waiting")),
            )
            chip.clicked.connect(
                lambda _=False, session_id=entry.session_id, engine_id=entry.engine_id:
                self._activate(session_id, engine_id))
            chip.setVisible(not self._expanded)
            self.chips.addWidget(chip)
            self._chips.append(chip)
        if not entries:
            empty = label("No active jobs", size=11.5, color=self.theme.text_3)
            empty.setVisible(not self._expanded)
            self.chips.addWidget(empty)
        self.chips.addStretch(1)

    def _activate(self, session_id: str, engine_id: str) -> None:
        """A chip is a shortcut: open its drawer and bring its tab forward."""
        self.set_expanded(True)
        self._select_filter(engine_id)
        self.sessionActivated.emit(session_id)

    def _select_filter(self, engine_id: str) -> None:
        index = next((position for position, (_text, value)
                      in enumerate(self.FILTERS) if value == engine_id), 0)
        if index != self.filters.current():
            self.filters.set_index(index)
        else:
            self._filter_changed(index)

    def _filter_changed(self, index: int) -> None:
        self._filter = self.FILTERS[index][1] if 0 <= index < len(self.FILTERS) else ""
        if self._expanded and self._activity is not None:
            self._row_shape = None
            self._render_rows(self._activity)

    # -- rows ----------------------------------------------------------
    def _allowed(self, engine_id: str) -> bool:
        if not self._filter:
            return True
        if engine_id == self._filter:
            return True
        # The watcher is an Archives door, so it belongs in that filter too.
        return self._filter == "archives" and engine_id == "live_archive"

    def _specs(self, activity: Activity) -> list[dict]:
        specs: list[dict] = []
        for entry in activity.entries:
            status = entry.status
            if not status.busy or not self._allowed(entry.engine_id):
                continue
            if status.live_state in ("watching", "paused"):
                watching = status.live_state == "watching"
                specs.append({
                    "key": f"live:{entry.session_id}",
                    "kind": "live",
                    "session_id": entry.session_id,
                    "icon": entry.icon or "archive",
                    "title": entry.label or "Live archive",
                    "subtitle": f"{entry.label or 'Live archive'} · "
                                f"{status.live_done} archived",
                    "progress_text": f"{status.live_done} archived",
                    "percent": "idle",
                    "value": 1.0 if watching else 0.0,
                    "state": "Watching" if watching else "Paused",
                    "tone": "live" if watching else "warn",
                    "running": True,
                    "dim_bar": True,
                })
                continue
            if status.running:
                percent = round(status.progress * 100)
                specs.append({
                    "key": f"run:{entry.session_id}",
                    "kind": "running",
                    "session_id": entry.session_id,
                    "icon": entry.icon or "grid",
                    "title": status.running_title or entry.label,
                    "subtitle": f"{entry.label} · running",
                    "progress_text": f"{percent}% complete",
                    "percent": f"{percent}%",
                    "value": status.progress,
                    "state": "Running",
                    "tone": "live",
                    "running": True,
                    "dim_bar": False,
                })
            queued = list(status.queued_titles)
            if not queued and status.queued:
                queued = [status.next_title or entry.label]
            for position, title in enumerate(queued):
                specs.append({
                    "key": f"queue:{entry.session_id}:{position}:{title}",
                    "kind": "queued",
                    "session_id": entry.session_id,
                    "icon": entry.icon or "grid",
                    "title": title or entry.label,
                    "subtitle": f"{entry.label} · queued",
                    "progress_text": "waiting for start",
                    "percent": "—",
                    "value": 0.0,
                    "state": "Queued",
                    "tone": "warn",
                    "running": False,
                    "dim_bar": False,
                })
        for task in activity.finished:
            if not self._allowed(task.engine_id):
                continue
            passed = task.state in ("succeeded", "completed with skips", "finished")
            specs.append({
                "key": f"done:{task.session_id}:{task.at}:{task.title}",
                "kind": "finished",
                "session_id": task.session_id,
                "icon": task.icon or "grid",
                "title": task.title,
                "subtitle": f"{task.label} · finished {task.when}",
                "progress_text": "completed" if passed else task.state,
                "percent": "100%" if passed else "—",
                "value": 1.0 if passed else 0.0,
                "state": "Done" if passed else task.state.title(),
                "tone": "ok" if passed else "err",
                "running": False,
                "dim_bar": False,
            })
        return specs

    def _render_rows(self, activity: Activity) -> None:
        specs = self._specs(activity)
        shape = tuple((spec["key"], spec["title"], spec["subtitle"],
                       spec["state"], spec["tone"]) for spec in specs)
        if shape != self._row_shape:
            self._row_shape = shape
            self._rebuild_rows(specs)
            return
        for spec, row in zip(specs, self._rows):
            if spec["kind"] in ("running", "live"):
                row.set_progress(spec["value"], spec["percent"],
                                 spec["progress_text"], spec["state"])

    def _rebuild_rows(self, specs: list[dict]) -> None:
        self._clear_layout(self.rows_layout)
        self._rows = []
        for spec in specs:
            row = JobRow(
                self.theme,
                icon=spec["icon"],
                title=spec["title"],
                subtitle=spec["subtitle"],
                progress_text=spec["progress_text"],
                percent=spec["percent"],
                value=spec["value"],
                state=spec["state"],
                tone=spec["tone"],
                running=spec["running"],
                dim_bar=spec["dim_bar"],
                show_actions=False,
                clickable=True,
            )
            row.clicked.connect(
                lambda _=False, session_id=spec["session_id"]:
                self.sessionActivated.emit(session_id))
            row.openRequested.connect(
                lambda _=False, session_id=spec["session_id"]:
                self.openOutputRequested.emit(session_id))
            self.rows_layout.addWidget(row)
            self._rows.append(row)
        if not specs:
            self.rows_layout.addWidget(label(
                "No tasks for this filter.", size=11.5, color=self.theme.text_3))
        self.rows_layout.addStretch(1)
        height = 40 if not specs else min(260, len(specs) * 56 + 4)
        self.scroll.setFixedHeight(height)
        self.updateGeometry()
        if self._expanded:
            self.setMinimumHeight(self._expanded_height())

    # -- finished rows -------------------------------------------------
    def _schedule_expiry(self, activity: Activity) -> None:
        if not activity.finished:
            self._expiry.stop()
            return
        remaining = min(task.expires_at - time.monotonic()
                        for task in activity.finished)
        if remaining <= 0:
            QTimer.singleShot(0, self.expired.emit)
            return
        self._expiry.start(max(50, int(remaining * 1000) + 50))

    def _on_expiry(self) -> None:
        self.expired.emit()



class TabPage(QWidget):
    """One tab's pages: its Home chooser and one pane per engine session."""

    def __init__(self, window: "SessionWindow", tab_id: str, theme: Theme):
        super().__init__()
        self.window = window
        self.tab_id = tab_id
        self.theme = theme
        self.setObjectName("TabPage")
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        self.pages = QStackedWidget()
        self.pages.setObjectName("Stage")
        column.addWidget(self.pages)
        self.home = self._make_home()
        self.pages.addWidget(self.home)
        self.session_pages: dict[str, QWidget] = {}

    def _make_home(self):
        from ..screens.home import HomeScreen

        return HomeScreen(self.window.shell, self.window, self.theme, self.tab_id)

    def rebind(self, window: "SessionWindow", theme: Theme) -> None:
        """Move this tab to another window (detach) and refresh its Home page."""
        self.window = window
        self.retheme(theme)

    def add_session(self, view: "SessionView", activate: bool = True) -> None:
        session_id = view.state.id
        if session_id in self.session_pages:
            if activate:
                self.show_session(session_id)
            return
        self.pages.addWidget(view.pane)
        self.session_pages[session_id] = view.pane
        if activate:
            self.show_session(session_id)

    def remove_session(self, session_id: str) -> None:
        pane = self.session_pages.pop(session_id, None)
        if pane is None:
            return
        if self.pages.currentWidget() is pane:
            self.show_home()
        self.pages.removeWidget(pane)
        pane.hide()
        pane.setParent(None)
        pane.deleteLater()

    def show_session(self, session_id: str) -> bool:
        pane = self.session_pages.get(session_id)
        if pane is None:
            return False
        self.pages.setCurrentWidget(pane)
        pane.show()
        return True

    def show_home(self) -> None:
        self.pages.setCurrentWidget(self.home)
        if hasattr(self.home, "refresh"):
            self.home.refresh()

    def current_session(self) -> str:
        current = self.pages.currentWidget()
        for session_id, pane in self.session_pages.items():
            if pane is current:
                return session_id
        return ""

    def replace_pane(self, view: "SessionView", old: QWidget) -> None:
        session_id = view.state.id
        if session_id not in self.session_pages:
            return
        index = self.pages.indexOf(old)
        if index < 0:
            return
        was_current = self.pages.currentWidget() is old
        self.pages.removeWidget(old)
        self.pages.insertWidget(index, view.pane)
        self.session_pages[session_id] = view.pane
        if was_current:
            self.pages.setCurrentWidget(view.pane)
        old.hide()
        old.setParent(None)
        old.deleteLater()

    def retheme(self, theme: Theme) -> None:
        self.theme = theme
        old = self.home
        index = self.pages.indexOf(old)
        was_current = self.pages.currentWidget() is old
        self.home = self._make_home()
        self.pages.insertWidget(max(0, index), self.home)
        self.pages.removeWidget(old)
        old.hide()
        old.setParent(None)
        old.deleteLater()
        if was_current:
            self.pages.setCurrentWidget(self.home)


class SessionWindow(QMainWindow):
    """Native window holding browser-style tabs; each tab can hold many engines."""

    def __init__(self, shell: "SessionShell", window_key: str = MAIN):
        super().__init__()
        self.shell = shell
        self.window_key = window_key
        self.theme = shell.theme
        self.tabs: list[str] = []
        self.pages: dict[str, TabPage] = {}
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
        self.tabbar = self.titlebar.tabs
        self.tabbar.tabSelected.connect(self._select)
        self.tabbar.tabClosed.connect(lambda tab_id: self.shell.request_close_tab(tab_id, self))
        self.tabbar.addRequested.connect(self._new_tab)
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
            for engine_id in self.shell.rail_engines()
        ]
        self.rail = Rail(self.theme, entries, active="home")
        self.rail.selected.connect(self._rail_selected)
        self.rail.enginesRequested.connect(lambda: self.shell.show_engines(self))
        self.rail.settingsRequested.connect(lambda: self.shell.show_settings(self))
        workspace_row.addWidget(self.rail)

        self.stage = QStackedWidget()
        self.stage.setObjectName("Stage")
        workspace_row.addWidget(self.stage, 1)
        root.addWidget(workspace, 1)

        self.activity = ActivityStrip(self.theme)
        self.activity.sessionActivated.connect(self.shell.reveal)
        self.activity.openOutputRequested.connect(self.shell.open_session_output)
        self.activity.expired.connect(self.shell.refresh)
        self.activity.clearRequested.connect(self.shell.clear_finished)
        root.addWidget(self.activity)
        self.root = root
        self.setCentralWidget(central)

        self.sheet = SheetOverlay(central, self.theme)
        self.palette = PaletteOverlay(central, self.theme)
        self._shortcuts()

    def _shortcuts(self) -> None:
        QShortcut(QKeySequence("Ctrl+K"), self, activated=lambda: self.shell.show_palette(self))
        QShortcut(QKeySequence("Ctrl+T"), self, activated=self._new_tab)
        QShortcut(QKeySequence("Ctrl+W"), self, activated=self._close_current)
        QShortcut(QKeySequence("Ctrl+Shift+D"), self, activated=self._detach_current)
        QShortcut(QKeySequence("Ctrl+H"), self, activated=self.show_home)

    def _restore_geometry(self) -> None:
        saved = self.shell.store.window_state().get(self.window_key)
        if saved:
            self.restoreGeometry(QByteArray.fromBase64(saved.encode("ascii", "ignore")))
        return

    # -- tabs ------------------------------------------------------------
    def current_tab(self) -> str:
        current = self.stage.currentWidget()
        for tab_id, page in self.pages.items():
            if page is current:
                return tab_id
        return self.tabs[0] if self.tabs else ""

    def current_session(self) -> str:
        tab_id = self.current_tab()
        tab = self.shell.workspace.tab(tab_id) if tab_id else None
        return tab.active if tab is not None else ""

    def current_id(self) -> str:
        return self.current_session()

    @property
    def views(self) -> list[str]:
        """Every session in this window, tab by tab (a tab holds many)."""
        ordered: list[str] = []
        for tab_id in self.tabs:
            tab = self.shell.workspace.tab(tab_id)
            if tab is not None:
                ordered.extend(tab.sessions)
        return ordered

    def add_tab(self, tab_id: str, activate: bool = True) -> None:
        tab = self.shell.workspace.tab(tab_id)
        if tab is None:
            return
        page = self.pages.get(tab_id)
        if page is None:
            page = TabPage(self, tab_id, self.theme)
            self.pages[tab_id] = page
            self.stage.addWidget(page)
        for session_id in tab.sessions:
            view = self.shell.views.get(session_id)
            if view is not None:
                page.add_session(view, activate=False)
        if tab.active and page.show_session(tab.active):
            pass
        else:
            page.show_home()
        if tab_id not in self.tabs:
            self.tabs.append(tab_id)
        if activate:
            self.select_tab(tab_id)

    def adopt(self, tab_id: str, page: TabPage) -> None:
        """Take a page built in another window (detach or reveal from background)."""
        page.rebind(self, self.theme)
        self.pages[tab_id] = page
        self.stage.addWidget(page)
        if tab_id not in self.tabs:
            self.tabs.append(tab_id)
        tab = self.shell.workspace.tab(tab_id)
        if tab is not None:
            for session_id in tab.sessions:
                view = self.shell.views.get(session_id)
                if view is not None:
                    page.add_session(view, activate=False)
        page.hide()

    def add_session(self, tab_id: str, view: "SessionView",
                    activate: bool = True) -> None:
        page = self.pages.get(tab_id)
        if page is None:
            self.add_tab(tab_id, activate=False)
            page = self.pages[tab_id]
        page.add_session(view, activate=False)
        if activate:
            self.shell.workspace.activate(tab_id, view.state.id)
            self.select_tab(tab_id)
            page.show_session(view.state.id)

    def take_page(self, tab_id: str) -> TabPage | None:
        """Remove a tab's widgets without destroying its sessions."""
        page = self.pages.pop(tab_id, None)
        was_current = page is not None and self.stage.currentWidget() is page
        index = self.tabs.index(tab_id) if tab_id in self.tabs else -1
        if index >= 0:
            self.tabs.pop(index)
        if page is not None:
            self.stage.removeWidget(page)
            page.hide()
            page.setParent(None)
        if was_current and self.tabs:
            self.select_tab(self.tabs[min(max(index, 0), len(self.tabs) - 1)])
        self.refresh_tabs()
        return page

    def delete_page(self, tab_id: str) -> None:
        page = self.pages.pop(tab_id, None)
        was_current = page is not None and self.stage.currentWidget() is page
        index = self.tabs.index(tab_id) if tab_id in self.tabs else -1
        if index >= 0:
            self.tabs.pop(index)
        if page is not None:
            self.stage.removeWidget(page)
            page.hide()
            page.setParent(None)
            page.deleteLater()
        if was_current and self.tabs:
            self.select_tab(self.tabs[min(max(index, 0), len(self.tabs) - 1)])
        self.refresh_tabs()

    def select_tab(self, tab_id: str) -> None:
        if tab_id not in self.tabs or tab_id not in self.pages:
            self.refresh_tabs()
            return
        page = self.pages[tab_id]
        self.stage.setCurrentWidget(page)
        page.show()
        tab = self.shell.workspace.tab(tab_id)
        active = tab.active if tab is not None else ""
        if not (active and page.show_session(active)):
            page.show_home()
        self.refresh_tabs()

    def show_home(self, tab_id: str = "") -> None:
        tab_id = tab_id or self.current_tab()
        if not tab_id:
            return
        self.shell.workspace.home(tab_id)
        page = self.pages.get(tab_id)
        if page is not None:
            page.show_home()
        self.select_tab(tab_id)

    def show_stage(self) -> None:
        tab_id = self.current_tab()
        if tab_id:
            self.select_tab(tab_id)

    def _rail_selected(self, key: str) -> None:
        if key == "home":
            self.show_home()
            return
        tab_id = self.current_tab()
        if not tab_id:
            self.shell.new_tab(self)
            tab_id = self.current_tab()
        if tab_id:
            self.shell.open_in_tab(tab_id, key)
            self.refresh_tabs()

    def _close_current(self) -> None:
        tab_id = self.current_tab()
        if tab_id:
            self.shell.request_close_tab(tab_id, self)

    def _new_tab(self) -> None:
        self.shell.new_tab(self)

    def show_sheet(self, title: str, subtitle: str, content: QWidget,
                   note: str = "", actions=(), *, compact: bool = False) -> None:
        self.sheet.setGeometry(self.centralWidget().rect())
        self.sheet.present(title, subtitle, content, note, actions, compact=compact)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        width = event.size().width()
        compact = width < 940
        inspector = SIZES["inspector_compact"] if compact else SIZES["inspector"]
        for page in self.pages.values():
            for session_id in list(page.session_pages):
                view = self.shell.views.get(session_id)
                if view is not None:
                    view.pane.apply_responsive(compact, inspector)
        for overlay in (getattr(self, "sheet", None), getattr(self, "palette", None)):
            if overlay is not None:
                overlay.setGeometry(self.centralWidget().rect())

    def save_geometry(self) -> None:
        data = bytes(self.saveGeometry().toBase64()).decode("ascii")
        self.shell.store.save_window(self.window_key, data)

    def refresh_rail(self) -> None:
        entries = [("home", "grid", "Home")] + [
            (engine_id, engine_icon(engine_id), self.shell.engine_name(engine_id))
            for engine_id in self.shell.rail_engines()
        ]
        self.rail.set_entries(entries)

    def refresh_tabs(self) -> None:
        rows: list[Tab] = []
        active_tab = self.current_tab()
        rail_key = "home"
        for tab_id in self.tabs:
            tab = self.shell.workspace.tab(tab_id)
            if tab is None:
                continue
            view = self.shell.views.get(tab.active) if tab.active else None
            statuses = [(session_id, self.shell.views[session_id].lane.status())
                        for session_id in tab.sessions
                        if session_id in self.shell.views]
            jobs = sum(status.active for _session_id, status in statuses)
            running = any(status.running for _session_id, status in statuses)
            queued = any(status.queued for _session_id, status in statuses)
            progress = max((status.progress for _session_id, status in statuses
                            if status.running), default=0.0)
            badge = str(jobs) if jobs else None
            # At 100% the worker is between the last progress callback and its
            # finish event; a numeric badge there would say "1" for a job that
            # has no work left to report.
            if badge and running and not queued and progress >= 1.0:
                badge = None
            hidden_busy = any(status.busy for session_id, status in statuses
                              if session_id != tab.active)
            label = view.state.label if view is not None else (
                "Home" if tab.sessions else "New tab")
            rows.append(Tab(
                id=tab_id,
                label=label,
                icon=engine_icon(view.state.engine_id) if view is not None else "grid",
                badge=badge,
                dot=hidden_busy,
                running=running,
                progress=progress,
            ))
            if tab_id == active_tab and view is not None:
                rail_key = ("misc" if view.state.engine_id in ("rename", "folders")
                            else view.state.engine_id)
        self.tabbar.set_tabs(rows, active_tab)
        self.rail.set_active(rail_key)
        if view_is_home(self, active_tab):
            self.setWindowTitle("Media Tool")
        elif rows:
            label = next((tab.label for tab in rows if tab.id == active_tab), "")
            self.setWindowTitle(f"{label} — Media Tool" if label else "Media Tool")
        else:
            self.setWindowTitle("Media Tool")

    def _select(self, tab_id: str) -> None:
        if tab_id not in self.tabs:
            return
        self.select_tab(tab_id)
        view = self.shell.views.get(self.current_session())
        if view is not None:
            view.pane.setFocus()

    def _detach_current(self) -> None:
        tab_id = self.current_tab()
        if tab_id:
            self.shell.detach_tab(tab_id, self)

    def closeEvent(self, event) -> None:  # noqa: N802
        if not self.shell.window_closing(self):
            event.ignore()
            return
        event.accept()

    def apply_theme(self, theme: Theme) -> None:
        self.theme = theme
        self.setStyleSheet(build_qss(theme))
        self.titlebar.set_theme(theme)
        self.rail.set_theme(theme)
        # Preserve drawer expansion and active filter across theme rebuilds.
        was_expanded = self.activity._expanded
        prev_filter = self.activity._filter
        old = self.activity
        self.activity = ActivityStrip(theme)
        self.activity.sessionActivated.connect(self.shell.reveal)
        self.activity.openOutputRequested.connect(self.shell.open_session_output)
        self.activity.expired.connect(self.shell.refresh)
        self.activity.clearRequested.connect(self.shell.clear_finished)
        self.root.replaceWidget(old, self.activity)
        old.deleteLater()
        self.activity._filter = prev_filter
        if was_expanded:
            self.activity.set_expanded(True)
        for page in self.pages.values():
            page.retheme(theme)
        self.activity.refresh(self.shell.activity())
        for overlay in (self.sheet, self.palette):
            overlay.hide()
            overlay.setParent(None)
            overlay.deleteLater()
        self.sheet = SheetOverlay(self.centralWidget(), theme)
        self.palette = PaletteOverlay(self.centralWidget(), theme)
        self.refresh_tabs()
        compact = self.width() < 940
        inspector = max(250, min(312, int(self.width() * 0.28))) if compact else 312
        for tab_id in self.tabs:
            tab = self.shell.workspace.tab(tab_id)
            if tab is None:
                continue
            for session_id in tab.sessions:
                view = self.shell.views.get(session_id)
                if view is not None and view.pane is not None:
                    view.pane.apply_responsive(compact, inspector)


def view_is_home(window: SessionWindow, tab_id: str) -> bool:
    """True when a tab is showing its Home page, so the title stays generic."""
    tab = window.shell.workspace.tab(tab_id) if tab_id else None
    return tab is None or not tab.active


class SessionShell(QObject):
    """Owns the store, the sessions, the lanes and every window."""

    def __init__(self, store: Store, registry: Any = None, theme: str = "dark",
                 preferences: Any = None):
        super().__init__()
        self.store = store
        self.registry = registry
        self.preferences = preferences
        self.theme: Theme = THEMES[theme]
        self.workspace = Workspace(store, registry)
        self.engine_loader = EngineLoader(registry) if registry is not None else None
        self.hub = ActivityHub()
        self.views: dict[str, SessionView] = {}
        self.windows: dict[str, SessionWindow] = {}
        # Backgrounded tabs keep their pages alive but hidden. A tab id, not a
        # session id: hiding one engine must not park its siblings.
        self.parked: dict[str, TabPage] = {}
        self.background: set[str] = set()
        self.main: SessionWindow | None = None
        self.closing = False
        self._closing_windows: set[str] = set()

    # -- naming ----------------------------------------------------------
    def engine_name(self, engine_id: str) -> str:
        if engine_id == "misc":
            return "Misc"
        if engine_id == "workflow":
            return "Workflow"
        return self.workspace.engine_name(engine_id)

    def engine_icon(self, engine_id: str) -> str:
        return engine_icon(engine_id)

    def engine_blurb(self, engine_id: str) -> str:
        blurb = engine_blurb(engine_id)
        record = self.registry.get(engine_id) if self.registry is not None else None
        if record is not None and blurb == engine_blurb(""):
            count = len(record.settings)
            return (f"{record.name}: a {record.runtime} {record.kind.value} engine with "
                    f"{count} setting{'s' if count != 1 else ''}; opens a form built "
                    "from its manifest.")
        return blurb

    def engine_id_exists(self, engine_id: str) -> bool:
        return self.registry is None or self.registry.get(engine_id) is not None

    def engine_badge(self, engine_id: str) -> str:
        """A short kind label for Home cards: built in, script or broken."""
        record = self.registry.get(engine_id) if self.registry is not None else None
        if record is None:
            return "built in"
        if record.status == "broken":
            return "broken"
        if record.status == "disabled":
            return "off"
        return "built in" if record.runtime == "native" else record.runtime

    def engine_order(self) -> tuple[str, ...]:
        """Enabled engines, built-ins first, extras in manifest order."""
        if self.registry is None:
            return ENGINE_ORDER
        usable = [record for record in self.registry.records() if record.usable]
        available = {record.id for record in usable}
        known = [engine_id for engine_id in ENGINE_ORDER if engine_id in available]
        extra = [record.id for record in usable if record.id not in ENGINE_ORDER]
        return tuple(known + extra)

    def rail_engines(self) -> tuple[str, ...]:
        """Rail entries: core media engines, combined Misc (Rename+Folders), Workflow."""
        order = set(self.engine_order())
        items = [e for e in ENGINE_ORDER if e in order and e not in ("folders", "rename")]
        if "rename" in order or "folders" in order:
            items.append("misc")
        items.append("workflow")
        return tuple(items)

    def all_engine_ids(self) -> tuple[str, ...]:
        """Every discovered id, including disabled and broken ones."""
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

    # -- engine manager --------------------------------------------------
    def set_engine_enabled(self, engine_id: str, enabled: bool) -> None:
        """Persist one toggle, then rebuild the registry in place."""
        if self.preferences is not None:
            self.preferences.set_disabled(engine_id, not enabled)
        self._apply_preferences()

    def add_engine_root(self, path: str) -> None:
        if self.preferences is None or self.registry is None:
            return
        self.preferences.add_root(path)
        self.registry.add_root(Path(path))
        self._refresh_engine_lists()

    def remove_engine_root(self, path: str) -> None:
        if self.preferences is None or self.registry is None:
            return
        self.preferences.remove_root(path)
        self.registry.remove_root(Path(path))
        self._refresh_engine_lists()

    def reload_engines(self) -> None:
        self._apply_preferences()

    def _apply_preferences(self) -> bool:
        if self.registry is None:
            return False
        disabled = self.preferences.disabled if self.preferences is not None else ()
        self.registry.set_disabled(disabled)
        self._refresh_engine_lists()
        return True

    def _refresh_engine_lists(self) -> None:
        """Rebuild rail entries and Home grids after the registry changed."""
        for window in list(self.windows.values()):
            refresh = getattr(window, "refresh_rail", None)
            if refresh is not None:
                refresh()
            for page in window.pages.values():
                refresh_engines = getattr(page.home, "refresh_engines", None)
                if refresh_engines is not None:
                    refresh_engines()

    # -- windows ---------------------------------------------------------
    def start(self, restore: bool = True) -> SessionWindow:
        self.main = SessionWindow(self, MAIN)
        self.windows[MAIN] = self.main
        tabs = list(self.workspace.restore_tabs()) if restore else []
        if restore and not tabs:
            tabs = []
        for state in self.workspace.sessions():
            if state.id not in self.views:
                self._create_view(state)
        for tab in tabs:
            window = self.main if tab.window == MAIN else self._window_for(tab.window,
                                                                           show=False)
            window.add_tab(tab.id, activate=False)
        if self.main.tabs:
            self.main.select_tab(self.main.tabs[-1])
        else:
            self.new_tab(self.main)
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

    def _window_with_tab(self, tab_id: str) -> SessionWindow | None:
        for window in self.windows.values():
            if tab_id in window.tabs:
                return window
        return None

    def _window_with(self, session_id: str) -> SessionWindow | None:
        tab = self.workspace.tab_for_session(session_id)
        return self._window_with_tab(tab.id) if tab is not None else None

    def window_with_session(self, session_id: str) -> SessionWindow | None:
        window = self._window_with(session_id)
        if window is None and self.workspace.tab_for_session(session_id) is not None:
            # The tab is parked while its job keeps running; a sheet still
            # needs a surface, and the main window is the one that survives.
            return self.main
        return window

    def window_with_tab(self, tab_id: str) -> SessionWindow | None:
        return self._window_with_tab(tab_id)

    def _tab_busy(self, tab_id: str) -> int:
        tab = self.workspace.tab(tab_id)
        if tab is None:
            return 0
        return sum(1 for session_id in tab.sessions
                   if session_id in self.views and self.views[session_id].lane.busy)

    def window_closing(self, window: SessionWindow) -> bool:
        """Return True when the window may close, honouring the close policy.

        Closing the main window is quitting the app, so tabs are kept in the
        store and come back next launch. Closing a detached window is an
        explicit close and forgets the sessions it showed (or parks them if the
        user chooses to keep their jobs running).
        """
        key = window.window_key
        if key in self._closing_windows:
            return True
        self._closing_windows.add(key)
        try:
            return self._window_closing(window)
        finally:
            self._closing_windows.discard(key)

    def _window_closing(self, window: SessionWindow) -> bool:
        if window.window_key in self.windows:
            window.save_geometry()
        quitting = window is self.main and not self.closing
        if self.closing or quitting:
            for tab_id in list(window.tabs):
                self._stop_tab(tab_id, keep=True)
            self.windows.pop(window.window_key, None)
            if quitting:
                self.closing = True
                for other in list(self.windows.values()):
                    other.close()
            return True

        busy = [tab_id for tab_id in list(window.tabs) if self._tab_busy(tab_id)]
        choice = CLOSE_CANCEL
        if busy:
            answer = self._ask_close(len(busy))
            if answer is None:
                return False
            choice = answer
        for tab_id in list(window.tabs):
            self._close_tab(tab_id, window,
                            choice if tab_id in busy else CLOSE_CANCEL)
        self.windows.pop(window.window_key, None)
        return True

    def _ask_close(self, busy: int, parent: QWidget | None = None) -> str | None:
        box = QMessageBox(parent or self.main)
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

    # -- sessions and tabs -----------------------------------------------
    def _create_view(self, state: SessionState) -> SessionView:
        view = SessionView(self, state)
        self.views[state.id] = view
        return view

    def _ensure_attached(self, tab_id: str, window: SessionWindow) -> None:
        if tab_id in window.pages:
            return
        page = self.parked.pop(tab_id, None)
        if page is not None:
            window.adopt(tab_id, page)
        else:
            window.add_tab(tab_id, activate=False)

    def new_tab(self, window: SessionWindow | None = None) -> str:
        """Open a new tab on its Home page."""
        target = window or self.main
        tab = self.workspace.open_tab(window=target.window_key)
        target.add_tab(tab.id)
        target.show_home(tab.id)
        self.refresh()
        return tab.id

    def open(self, engine_id: str, inputs: Iterable[str] = (),
             window: SessionWindow | None = None,
             tab: str = "") -> SessionView:
        """Open an engine in a new tab (or in ``tab`` when one is given)."""
        target = window or self.main
        tab_id = tab
        if not tab_id:
            tab_state = self.workspace.open_tab(window=target.window_key)
            tab_id = tab_state.id
            target.add_tab(tab_id, activate=False)
        else:
            if self.workspace.tab(tab_id) is None:
                raise KeyError(tab_id)
            self._ensure_attached(tab_id, target)
        state = self.workspace.open(engine_id, inputs=inputs,
                                    window=target.window_key, tab=tab_id)
        view = self._create_view(state)
        target.add_session(tab_id, view)
        target.select_tab(tab_id)
        self.refresh()
        return view

    def open_in_tab(self, tab_id: str, engine_id: str,
                    inputs: Iterable[str] = ()) -> SessionView:
        """Switch a tab to an engine, keeping every other engine's draft alive."""
        tab = self.workspace.tab(tab_id)
        if tab is None:
            raise KeyError(tab_id)
        existing = next(
            (session_id for session_id in tab.sessions
             if session_id in self.views
             and self.views[session_id].state.engine_id == engine_id),
            "",
        )
        if existing:
            view = self.views[existing]
            if inputs:
                view.add_inputs(inputs, persist=True)
            self.workspace.activate(tab_id, existing)
            window = self._window_with_tab(tab_id)
            if window is None:
                window = self.main
                self.workspace.attach(tab_id, window.window_key)
            self._ensure_attached(tab_id, window)
            self.background.discard(tab_id)
            window.select_tab(tab_id)
            self.refresh()
            return view
        window = self._window_with_tab(tab_id)
        if window is None:
            window = self._window_for(tab.window or MAIN)
            self.workspace.attach(tab_id, window.window_key)
            self._ensure_attached(tab_id, window)
        state = self.workspace.open(engine_id, inputs=inputs,
                                    window=window.window_key, tab=tab_id)
        view = self._create_view(state)
        window.add_session(tab_id, view)
        window.select_tab(tab_id)
        self.background.discard(tab_id)
        self.refresh()
        return view

    def open_paths(self, paths: Iterable[str],
                   window: SessionWindow | None = None) -> SessionView | None:
        entries = tuple(str(path) for path in paths if str(path).strip())
        if not entries:
            return None
        target = window or self.main
        tab_id = target.current_tab()
        tab = self.workspace.tab(tab_id) if tab_id else None
        if tab is not None and not tab.active:
            # A tab still on Home takes the files; it becomes the matching
            # engine's page. A tab already showing an engine is not disturbed.
            return self.open_in_tab(tab.id, engine_for_paths(entries), inputs=entries)
        return self.open(engine_for_paths(entries), inputs=entries, window=target)

    def open_from_clipboard(self) -> None:
        from PySide6.QtWidgets import QApplication

        text = QApplication.clipboard().text()
        candidates = [line.strip().strip('"') for line in text.splitlines() if line.strip()]
        if candidates:
            self.open_paths(candidates)

    def _reveal_tab(self, tab_id: str) -> SessionWindow | None:
        tab = self.workspace.tab(tab_id)
        if tab is None:
            return None
        window = self._window_with_tab(tab_id)
        if window is None:
            window = self.windows.get(tab.window) or self.main
            if window is None:
                return None
            self.workspace.attach(tab_id, window.window_key)
            self._ensure_attached(tab_id, window)
        self.background.discard(tab_id)
        window.select_tab(tab_id)
        return window

    def remember_output_dir(self, session_id: str, folder: str) -> None:
        if not hasattr(self, "_last_output_dirs"):
            self._last_output_dirs: dict[str, str] = {}
        self._last_output_dirs[session_id] = folder

    def open_session_output(self, session_id: str) -> None:
        """Open the session's output folder in the OS file manager."""
        import os
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices

        candidates: list[str] = []
        last_dirs = getattr(self, "_last_output_dirs", {})
        if session_id in last_dirs:
            candidates.append(last_dirs[session_id])
        view = self.views.get(session_id)
        if view is not None:
            dest = str(view.state.settings.get("destination") or "").strip()
            if dest:
                candidates.append(dest)
            if view.state.inputs:
                candidates.append(str(Path(view.state.inputs[0]).parent))
        for raw in candidates:
            target = Path(raw)
            if target.is_file():
                target = target.parent
            if target.is_dir():
                if hasattr(os, "startfile"):
                    try:
                        os.startfile(str(target))
                        return
                    except OSError:
                        pass
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))
                return
        self.reveal(session_id)

    def reveal(self, session_id: str) -> None:
        """Bring a session forward from a chip, the drawer, or a forwarded path."""
        view = self.views.get(session_id)
        tab = self.workspace.tab_for_session(session_id)
        if view is None or tab is None:
            return
        window = self._reveal_tab(tab.id)
        if window is None:
            return
        self.workspace.activate(tab.id, session_id)
        window.select_tab(tab.id)
        window.show()
        window.raise_()
        window.activateWindow()
        self.refresh()

    def reveal_tab(self, tab_id: str) -> None:
        window = self._reveal_tab(tab_id)
        if window is None:
            return
        window.show()
        window.raise_()
        window.activateWindow()
        self.refresh()

    def detach(self, session_id: str, source: SessionWindow | None = None) -> SessionWindow | None:
        tab = self.workspace.tab_for_session(session_id)
        return self.detach_tab(tab.id, source) if tab is not None else None

    def detach_tab(self, tab_id: str,
                   source: SessionWindow | None = None) -> SessionWindow | None:
        """Move a whole tab, with every engine it holds, to its own window."""
        tab = self.workspace.tab(tab_id)
        if tab is None:
            return None
        source = source or self._window_with_tab(tab_id)
        key = self.workspace.detach(tab_id)
        if source is not None and source.window_key == key:
            return source
        page = source.take_page(tab_id) if source is not None else self.parked.pop(tab_id, None)
        window = self._window_for(key)
        if page is not None:
            window.adopt(tab_id, page)
        else:
            window.add_tab(tab_id, activate=False)
        window.select_tab(tab_id)
        window.show()
        window.raise_()
        window.activateWindow()
        if source is not None and not source.tabs and source is not self.main:
            source.close()
        self._ensure_window_tab(source)
        self.refresh()
        return window

    def request_close_tab(self, tab_id: str,
                          window: SessionWindow | None = None) -> None:
        tab = self.workspace.tab(tab_id)
        if tab is None:
            return
        window = window or self._window_with_tab(tab_id)
        choice = CLOSE_CANCEL
        if self._tab_busy(tab_id):
            answer = self._ask_close(1)
            if answer is None:
                return
            choice = answer
        self._close_tab(tab_id, window, choice)

    def request_close(self, session_id: str, window: SessionWindow) -> None:
        """Closing a session closes the tab that owns it (a tab is the unit)."""
        tab = self.workspace.tab_for_session(session_id)
        if tab is not None:
            self.request_close_tab(tab.id, window)

    def _stop_tab(self, tab_id: str, *, keep: bool) -> None:
        tab = self.workspace.tab(tab_id)
        if tab is None:
            return
        for session_id in tab.sessions:
            view = self.views.pop(session_id, None)
            if view is None:
                continue
            view.stop()
            if hasattr(view.lane, "close"):
                view.lane.close()
            self.hub.unregister(session_id)
            view.deleteLater()
            if keep:
                self.workspace.keep(session_id)
        if keep:
            self.workspace.save_tab(tab_id)

    def _close_tab(self, tab_id: str, window: SessionWindow | None, policy: str) -> None:
        tab = self.workspace.tab(tab_id)
        if tab is None:
            return
        if policy == CLOSE_BACKGROUND and self._tab_busy(tab_id):
            if window is not None:
                page = window.take_page(tab_id)
                if page is not None:
                    page.hide()
                    page.setParent(None)
                    self.parked[tab_id] = page
            self.background.add(tab_id)
            self._ensure_window_tab(window)
            self.refresh()
            return
        self._stop_tab(tab_id, keep=False)
        if window is not None:
            window.delete_page(tab_id)
        parked = self.parked.pop(tab_id, None)
        if parked is not None:
            parked.deleteLater()
        self.workspace.close_tab(tab_id)
        self.background.discard(tab_id)
        self._ensure_window_tab(window)
        self.refresh()

    def _ensure_window_tab(self, window: SessionWindow | None) -> None:
        if window is None or window.window_key not in self.windows:
            return
        if window.tabs or window.window_key in self._closing_windows:
            return
        if window is self.main:
            self.new_tab(window)
        else:
            window.close()

    def close_session(self, session_id: str, policy: str = CLOSE_CANCEL) -> None:
        """Close the tab that owns a session; used by menus and tests."""
        tab = self.workspace.tab_for_session(session_id)
        if tab is not None:
            self._close_tab(tab.id, self._window_with_tab(tab.id) or self.parked_window(), policy)

    def parked_window(self) -> SessionWindow | None:
        return self.main

    # -- activity --------------------------------------------------------
    def refresh(self) -> None:
        for session_id, view in self.views.items():
            self.hub.update(view.lane)
        for window in list(self.windows.values()):
            window.refresh_tabs()
            window.activity.refresh(self.hub.snapshot())
            for page in window.pages.values():
                if page.home.isVisible():
                    page.home.refresh()

    def activity(self) -> Activity:
        return self.hub.snapshot()

    def clear_finished(self) -> None:
        """Drop the just-finished rows; the job store keeps the real history."""
        self.hub.clear_finished()
        self.refresh()

    # -- theme -----------------------------------------------------------
    def swap_pane(self, view: SessionView, old: SessionPane) -> None:
        """Put a rebuilt pane where the old one was, if any."""
        tab_id = view.state.tab
        for window in list(self.windows.values()):
            page = window.pages.get(tab_id)
            if page is not None and old in page.session_pages.values():
                page.replace_pane(view, old)
                return
        page = self.parked.get(tab_id)
        if page is not None and old in page.session_pages.values():
            page.replace_pane(view, old)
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
    def _active_window(self, window: SessionWindow | None) -> SessionWindow | None:
        if window is not None:
            return window
        for candidate in self.windows.values():
            if candidate.current_tab():
                return candidate
        return self.main

    def current_tab_id(self) -> str:
        for window in self.windows.values():
            tab_id = window.current_tab()
            if tab_id:
                return tab_id
        return ""

    def current_id(self) -> str:
        for window in self.windows.values():
            session_id = window.current_session()
            if session_id:
                return session_id
        return ""

    def show_palette(self, window: SessionWindow | None = None) -> None:
        target = self._active_window(window)
        if target is None:
            return
        if target.palette.isVisible():
            target.palette.close_palette()
            return
        actions = []
        seen: set[str] = set()
        for session_id, view in self.views.items():
            if session_id in seen:
                continue
            seen.add(session_id)
            actions.append((
                f"Switch to {view.state.label}",
                f"{self.engine_name(view.state.engine_id)} · "
                f"{len(view.state.inputs)} inputs",
                lambda sid=session_id: self.reveal(sid),
            ))
        current_tab = target.current_tab()
        for engine_id in self.engine_order():
            actions.append((
                f"Open {self.engine_name(engine_id)} in this tab",
                "keep the tab's other engines",
                lambda engine=engine_id, tab=current_tab:
                self.open_in_tab(tab, engine) if tab else self.open(engine, window=target),
            ))
        actions.extend([
            ("New tab", "start on Home", lambda: self.new_tab(target)),
            ("Show home", "this tab's start page", target.show_home),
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
            "detach and restart. Every tab holds its own engines: switching from Images "
            "to Video leaves the Images draft and job running. Jobs are per session, "
            "with no global cap.\n\n"
            "Ctrl+K  command palette\n"
            "Ctrl+T  new tab\n"
            "Ctrl+W  close tab\n"
            "Ctrl+Shift+D  detach tab to a window\n"
            "Ctrl+H  tab home",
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
        from ..screens.engines import EngineManager

        if self.registry is None:
            body = text_sheet(self.theme, "No engine registry is attached to this window.")
            subtitle = "No registry"
        else:
            body = EngineManager(self, target)
            installed = len(self.registry.records())
            subtitle = (f"{len(self.engine_order())} enabled · "
                        f"{installed} installed")
        target.show_sheet(
            "Engines & plugins", subtitle, body,
            "Enabling an engine only shows it on Home. A script engine runs only "
            "after you preview its plan, and its password never leaves this process.",
            [("Close", target.sheet.close_sheet, False)],
        )
