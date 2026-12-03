"""Folders: the seventh and last engine screen.

Folders is a one-root workspace: the tab holds a single folder, and the table
lists that folder's immediate children. Those children are the *parents* the
flatten planner can empty; a checkbox therefore selects a parent to flatten,
not an engine input. The engine moves each selected parent's direct entries up
one level, optionally including loose files, and removes the parent afterwards
when it is empty. Planning is the only slow step — it scans the whole tree — so
this screen lists one level cheaply and leaves everything else to Preview.

The table stays honest before a preview: entry counts are a single directory
read, while the "Moves up" column and the run-bar estimate stay em dashes until
the frozen plan says how many entries actually move.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ..design.primitives import Button, Chip, IconButton, SelectField, SwitchRow, label
from ..design.shell import DropZone, FileTable, Inspector, RunBar
from ..design.tokens import SIZES
from ..domain import natural_key
from .base import PlanTask, ordered_selection, readable_size, without_ui_keys

if TYPE_CHECKING:  # pragma: no cover - typing only
    from ..sessions.window import SessionView


DEFAULTS: dict[str, Any] = {
    "root": "",
    "_scope": "all",
    "include_files": False,
    "collision": "skip",
    "remove_empty": True,
}

SCOPES = ("all", "selected")
SCOPE_LABELS = ("All parent folders", "Selected folders")
COLLISIONS = ("skip", "unique")
COLLISION_LABELS = ("Skip", "Generate unique name")
FINISHED_STATES = frozenset({
    "succeeded", "completed with skips", "failed", "interrupted", "cancelled",
    "blocked",
})
MAX_SHEET_ROWS = 300
STATUS_TONES = {
    "ready": "ok",
    "skipped": "warn",
    "conflict": "danger",
}


def _norm(path: str) -> str:
    try:
        return os.path.normcase(os.path.abspath(str(path)))
    except (OSError, ValueError):
        return os.path.normcase(str(path))


class FoldersScreen(QWidget):
    def __init__(self, view: "SessionView"):
        super().__init__()
        self.view = view
        self.theme = view.shell.theme
        self.session = view.state
        self.settings = dict(DEFAULTS)
        self.settings.update({key: value for key, value in self.session.settings.items()
                              if key in DEFAULTS or key == "_selection_known"})
        self._selected: set[str] = set(self.session.selected)
        self._folders: tuple[str, ...] = ()
        self._loose: tuple[str, ...] = ()
        self._entry_counts: dict[str, int | None] = {}
        self._moves: dict[str, int] = {}
        self._scan_error = ""
        self._listed_root = ""
        self._plan: Any = None
        self._plan_task: PlanTask | None = None
        self._start_when_planned = False
        self._started_job = ""
        self._compact = False
        self._skip_seed = False
        self._updating = True
        self._build()
        self._updating = False
        self._rescan()
        self._sync_controls()
        self.settings.update(self._ui_settings())

    # -- construction ----------------------------------------------------
    def _build(self) -> None:
        self.setObjectName("FoldersScreen")
        self.setAcceptDrops(True)
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        column.addWidget(self._head())
        column.addWidget(self._body(), 1)
        self.runbar = RunBar(
            self.theme,
            summary=self._summary(),
            estimate=self._estimate(),
            primary="Start flattening",
            secondary=None,
        )
        self.runbar.primary.clicked.connect(self.start)
        column.addWidget(self.runbar)

    def _head(self) -> QWidget:
        head = QFrame()
        head.setObjectName("SessionHead")
        head.setFixedHeight(SIZES["session_head"])
        self._head_frame = head
        row = QHBoxLayout(head)
        row.setContentsMargins(18, 0, 18, 0)
        row.setSpacing(12)
        row.addWidget(label("Folders", size=13, color=self.theme.text_3, name="Crumb"))
        row.addWidget(label("/", size=13, color=self.theme.text_3, name="CrumbSep"))
        row.addWidget(label("Flatten one level", size=14.5, weight=600,
                            color=self.theme.text, name="CrumbStrong"))
        row.addStretch(1)
        self.root_chip = Chip(self.theme, "0 folders", num="0 loose", icon="folder")
        row.addWidget(self.root_chip)
        self.preview_button = Button(self.theme, "Preview plan", icon="eye")
        self.preview_button.clicked.connect(self.preview)
        row.addWidget(self.preview_button)
        return head

    def _body(self) -> QWidget:
        body = QWidget()
        row = QHBoxLayout(body)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        row.addWidget(self._canvas(), 1)
        self.inspector = self._inspector()
        row.addWidget(self.inspector)
        return body

    def _canvas(self) -> QWidget:
        canvas = QWidget()
        column = QVBoxLayout(canvas)
        column.setContentsMargins(16, 14, 16, 0)
        column.setSpacing(10)

        self.drop_zone = DropZone(
            self.theme,
            "Drop a folder to flatten",
            "or browse — the chosen folder is the root; direct children move up one level",
            (
                Button(self.theme, "Choose folder", icon="folder"),
                IconButton(self.theme, "refresh", box=32, tooltip="Refresh the listing"),
            ),
        )
        buttons = self.drop_zone.findChildren(Button)
        if buttons:
            buttons[0].clicked.connect(self.choose_folder)
        icons = self.drop_zone.findChildren(IconButton)
        if icons:
            icons[0].clicked.connect(self.rescan_explicit)
        column.addWidget(self.drop_zone)

        list_head = QWidget()
        head_row = QHBoxLayout(list_head)
        head_row.setContentsMargins(0, 0, 0, 0)
        head_row.setSpacing(8)
        head_row.addWidget(label("PARENTS", size=11, weight=700, name="ListTitle",
                                 color=self.theme.text_3, spacing=0.6))
        self.selected_chip = Chip(self.theme, "included", num="0", accent=True, num_first=True)
        head_row.addWidget(self.selected_chip)
        head_row.addStretch(1)
        self.scope_chip = Chip(self.theme, "All parents", icon="folder")
        head_row.addWidget(self.scope_chip)
        list_head.setFixedHeight(30)
        column.addWidget(list_head)

        self.table = FileTable(self.theme, ("Folder", "Entries", "Moves up"), ())
        column.addWidget(self.table, 1)

        foot = QWidget()
        foot_row = QHBoxLayout(foot)
        foot_row.setContentsMargins(2, 8, 2, 12)
        foot_row.setSpacing(4)
        self.folders_label = label("0", size=11.5, weight=600, name="ListFootStrong",
                                   color=self.theme.text_2)
        foot_row.addWidget(self.folders_label)
        foot_row.addWidget(label("parents", size=11.5, name="ListFoot",
                                 color=self.theme.text_3))
        foot_row.addSpacing(6)
        self.separator_label = label("·", size=11.5, name="ListFoot", color=self.theme.text_3)
        foot_row.addWidget(self.separator_label)
        foot_row.addSpacing(6)
        self.loose_label = label("", size=11.5, name="ListFoot", color=self.theme.text_3)
        foot_row.addWidget(self.loose_label)
        foot_row.addStretch(1)
        foot_row.addWidget(label("One level up →", size=11.5, name="ListFoot",
                                 color=self.theme.text_3))
        self.root_label = label("", size=11.5, mono=True, name="MonoValue",
                                color=self.theme.text_2)
        foot_row.addWidget(self.root_label)
        column.addWidget(foot)
        return canvas

    def _inspector(self) -> Inspector:
        inspector = Inspector(self.theme)
        inspector.reset_button.clicked.connect(self.reset)

        scope = inspector.add_group("Scope")
        self.scope_group = scope
        initial_scope = str(self.settings.get("_scope", "all"))
        self.scope_select = SelectField(
            self.theme, "What to flatten", SCOPE_LABELS,
            index=SCOPES.index(initial_scope) if initial_scope in SCOPES else 0)
        self.scope_select.select.currentIndexChanged.connect(self._scope_changed)
        scope.add(self.scope_select)
        self.scope_note = label("", size=10.5, color=self.theme.text_3, wrap=True)
        scope.add(self.scope_note, gap=2)

        self.loose = SwitchRow(
            self.theme, "Move loose files too",
            note="Otherwise they stay in their parent",
            checked=bool(self.settings.get("include_files", False)))
        self.loose.switch.toggled.connect(self._changed)
        scope.add(self.loose)
        scope.add(label(
            "Loose files are the files directly inside a flattened parent. Files "
            "already in the root never move.",
            size=10.5, color=self.theme.text_3, wrap=True), gap=4)

        conflicts = inspector.add_group("Conflicts")
        self.conflicts_group = conflicts
        self.collision = SelectField(
            self.theme, "If the destination exists", COLLISION_LABELS,
            index=COLLISIONS.index(str(self.settings.get("collision", "skip")))
            if str(self.settings.get("collision", "skip")) in COLLISIONS else 0)
        self.collision.select.currentIndexChanged.connect(self._changed)
        conflicts.add(self.collision)
        conflicts.add(label(
            "A unique name adds a number before the extension. Skip leaves the "
            "entry in its parent.",
            size=10.5, color=self.theme.text_3, wrap=True))

        cleanup = inspector.add_group("Cleanup")
        self.cleanup_group = cleanup
        self.remove_empty = SwitchRow(
            self.theme, "Remove empty parents",
            note="Any parent still holding entries is kept",
            checked=bool(self.settings.get("remove_empty", True)))
        self.remove_empty.switch.toggled.connect(self._changed)
        cleanup.add(self.remove_empty)
        cleanup.add(label(
            "Only affected parents are considered. Removal is nonrecursive, so "
            "newly arrived content stops it safely.",
            size=10.5, color=self.theme.text_3, wrap=True), gap=4)

        safety = inspector.add_group("Safety")
        self.safety_group = safety
        contents = SwitchRow(
            self.theme, "Contents unchanged",
            note="Moves only; bytes stay",
            checked=True)
        contents.setEnabled(False)
        safety.add(contents)
        volume = SwitchRow(
            self.theme, "Same volume",
            note="Cross-volume moves are refused",
            checked=True)
        volume.setEnabled(False)
        safety.add(volume, gap=2)
        safety.add(label(
            "Start applies the previewed moves as one journaled batch. Completed "
            "batches can be undone from Results.",
            size=10.5, color=self.theme.text_3, wrap=True), gap=4)

        inspector.finish(
            f'<b style="color:{self.theme.text_2}">Runs in this tab.</b> '
            "Each tab has its own folder lane and may inspect another root."
        )
        return inspector

    # -- state -----------------------------------------------------------
    def _root(self) -> str:
        paths = self.view.state.inputs
        return str(paths[0]) if paths else str(self.settings.get("root") or "")

    def _scope(self) -> str:
        return SCOPES[max(0, min(self.scope_select.select.currentIndex(), len(SCOPES) - 1))]

    def _collision(self) -> str:
        return COLLISIONS[max(0, min(self.collision.select.currentIndex(),
                                     len(COLLISIONS) - 1))]

    def _included(self) -> tuple[str, ...]:
        if self._scope() == "all":
            return tuple(self._folders)
        return ordered_selection(self._selected, self._folders)

    def _selection(self) -> tuple[str, ...]:
        return ordered_selection(self._selected, self._folders)

    def _ui_settings(self) -> dict[str, Any]:
        return {
            "root": self._root(),
            "_scope": self._scope(),
            "include_files": self.loose.switch.isChecked(),
            "collision": self._collision(),
            "remove_empty": self.remove_empty.switch.isChecked(),
            "_selection_known": True,
        }

    def _engine_settings(self) -> dict[str, Any]:
        settings = without_ui_keys(self._ui_settings())
        settings["selected"] = (list(self._included())
                                if self._scope() == "selected" else None)
        return settings

    def _remember(self, **changes: Any) -> None:
        self.view.remember(**changes)
        self.session = self.view.state

    def _sync_settings(self) -> None:
        self.settings.update(self._ui_settings())
        self.settings["_selection_known"] = True
        self._remember(settings=dict(self.settings), selected=self._selection())

    def _changed(self, *_args) -> None:
        if self._updating or not hasattr(self, "loose"):
            return
        self._sync_settings()
        self._update_summary()

    def _scope_changed(self, *_args) -> None:
        if self._updating or not hasattr(self, "scope_select"):
            return
        if (self._scope() == "selected" and not self._selected
                and not self._skip_seed):
            self._selected = set(self._folders)
        self._sync_settings()
        self._sync_controls()
        self._refresh()

    def _sync_controls(self) -> None:
        if not hasattr(self, "scope_select"):
            return
        scope = self._scope()
        selected = scope == "selected"
        self.scope_chip.set_values("Selected folders" if selected else "All parents")
        if selected:
            count = len(self._selected)
            self.scope_note.setText(
                f"{count} of {len(self._folders)} parents selected; "
                "check the folders to flatten.")
        else:
            self.scope_note.setText("Every immediate parent folder is flattened.")
        self.scope_group.set_summary("Selected folders" if selected else "All parents")
        self.conflicts_group.set_summary(
            "Unique" if self._collision() == "unique" else "Skip")
        self.cleanup_group.set_summary(
            "Remove empty" if self.remove_empty.switch.isChecked() else "Keep empty")
        self.safety_group.set_summary("Contents unchanged")
        self._update_actions()

    def _update_actions(self) -> None:
        if not hasattr(self, "runbar"):
            return
        ready = bool(self._root()) and (self._scope() == "all" or bool(self._selected))
        self.preview_button.setEnabled(ready)
        self.runbar.primary.setEnabled(ready)

    # -- listing ---------------------------------------------------------
    def _list_children(self, root: str) -> tuple[tuple[str, ...], tuple[str, ...], str]:
        folders: list[str] = []
        loose: list[str] = []
        if not root:
            return (), (), ""
        path = Path(root)
        if not path.is_dir():
            return (), (), "The root folder is missing; choose another folder."
        try:
            with os.scandir(path) as entries:
                for entry in entries:
                    if entry.is_dir(follow_symlinks=False):
                        folders.append(entry.path)
                    else:
                        loose.append(entry.path)
        except OSError as error:
            return (), (), f"The root folder could not be read: {error}"
        folders.sort(key=lambda item: natural_key(Path(item).name))
        loose.sort(key=lambda item: natural_key(Path(item).name))
        counts: dict[str, int | None] = {}
        for folder in folders:
            try:
                with os.scandir(folder) as entries:
                    counts[folder] = sum(1 for _ in entries)
            except OSError:
                counts[folder] = None
        self._entry_counts = counts
        return tuple(folders), tuple(loose), ""

    def _rescan(self, *, persist: bool = False) -> None:
        root = self._root()
        self._listed_root = root
        self._folders, self._loose, self._scan_error = self._list_children(root)
        keep = set(self._folders)
        dropped = self._selected - keep
        self._selected &= keep
        if dropped and persist:
            self._remember(selected=self._selection())
        self._refresh()
        self._sync_controls()

    def _refresh(self) -> None:
        self.session = self.view.state
        folders = self._folders
        scope = self._scope()
        rows = []
        for path in folders:
            count = self._entry_counts.get(path)
            moves = self._moves.get(_norm(path))
            note = "· empty" if count == 0 else ""
            if self._scan_error:
                note = ""
            rows.append(dict(
                name=Path(path).name,
                extension="dir",
                size=str(count) if count is not None else "—",
                detail=str(moves) if moves is not None else "—",
                selected=(scope == "all" or path in self._selected),
                note=note,
                on_remove=None,
                on_toggle=lambda value, key=path: self.toggle(key, value),
            ))
        self.table.set_rows(rows)
        included = len(self._included())
        self.root_chip.set_values(
            f"{len(folders)} folder{'s' if len(folders) != 1 else ''}",
            f"{len(self._loose)} loose")
        self.selected_chip.set_values(num=str(included))
        self.folders_label.setText(str(len(folders)))
        self.separator_label.setVisible(bool(self._loose) or bool(self._scan_error))
        if self._scan_error:
            self.loose_label.setText(self._scan_error)
        elif self._loose:
            self.loose_label.setText(
                f"{len(self._loose)} loose file{'s' if len(self._loose) != 1 else ''}")
        else:
            self.loose_label.setText("no loose files")
        root = self._root()
        self.root_label.setText(Path(root).name if root else "choose a root")
        self._update_subtitle()
        self._update_summary()

    def _update_subtitle(self) -> None:
        if not hasattr(self, "drop_zone"):
            return
        root = self._root()
        if root:
            text = f"root · {Path(root).name}"
            self.drop_zone.setToolTip(root)
        else:
            text = ("or browse — one folder, one level up" if self._compact else
                    "or browse — the chosen folder is the root; direct children "
                    "move up one level")
        self.drop_zone.set_subtitle(text)

    def _summary(self) -> tuple[tuple[str, str], ...]:
        included = len(self._included())
        scope = "selected" if self._scope() == "selected" else "all"
        return (
            (f"{included} folder{'s' if included != 1 else ''}", "strong"),
            ("→", "sep"),
            (f"{'selected' if scope == 'selected' else 'all'} parents", "normal"),
            ("·", "sep"),
            ("one level up", "normal"),
        )

    def _estimate(self) -> str:
        if self._plan is not None and self._plan_matches():
            moves = sum(1 for entry in self._preview_entries(self._plan)
                        if entry.get("status") == "Ready")
            if moves:
                size = readable_size(self._plan.estimated_bytes)
                return (f"{moves} move{'s' if moves != 1 else ''} · {size}"
                        if self._plan.estimated_bytes else
                        f"{moves} move{'s' if moves != 1 else ''}")
            return "nothing to move"
        if not self._root():
            return "no root folder"
        if self._scope() == "selected" and not self._selected:
            return "choose a folder"
        return f"{len(self._included())} to scan"

    def _update_summary(self) -> None:
        if hasattr(self, "runbar"):
            self.runbar.set_summary(self._summary(), self._estimate())
        self._update_actions()

    # -- rows ------------------------------------------------------------
    def toggle(self, path: str, selected: bool) -> None:
        if self._scope() == "all":
            # The row was painted checked; the click means "exclude this one".
            self._selected = {folder for folder in self._folders if folder != path}
            self._skip_seed = True
            try:
                self.scope_select.select.setCurrentIndex(SCOPES.index("selected"))
            finally:
                self._skip_seed = False
        elif selected:
            self._selected.add(path)
        else:
            self._selected.discard(path)
        self.settings["_scope"] = self._scope()
        self._remember(settings=dict(self.settings), selected=self._selection())
        self._sync_controls()
        self._refresh()

    # -- inputs ----------------------------------------------------------
    def choose_folder(self) -> None:
        root = self._root()
        start = root if root and Path(root).is_dir() else ""
        folder = QFileDialog.getExistingDirectory(self, "Choose the folder to flatten", start)
        if folder:
            self._set_root(folder)

    def _set_root(self, folder: str) -> str:
        folder = str(Path(folder))
        self._selected = set()
        self.settings["root"] = folder
        self.settings["_scope"] = "all"
        self._remember(inputs=(folder,), selected=(), settings=dict(self.settings))
        self._updating = True
        try:
            self.scope_select.select.setCurrentIndex(SCOPES.index("all"))
        finally:
            self._updating = False
        self._rescan(persist=True)
        self._sync_controls()
        return folder

    def _add(self, paths) -> None:
        folders = [str(path) for path in paths if Path(str(path)).is_dir()]
        if not folders:
            self.view.notify(
                "Folders works on one folder",
                "Drop the folder itself; its direct children move up one level.",
            )
            return
        if len(folders) > 1:
            self.view.notify(
                "One root per tab",
                f"Using {Path(folders[0]).name}; drop another folder to switch roots.",
            )
        self._set_root(folders[0])

    def rescan_explicit(self) -> None:
        self._rescan(persist=True)
        self._sync_controls()

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:  # noqa: N802
        paths = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
        if paths:
            self._add(paths)
            event.acceptProposedAction()

    def refresh(self) -> None:
        """Rescan only for a changed root or a finished flatten job."""
        self._adopt()
        self.session = self.view.state
        inputs = tuple(self.view.state.inputs)
        if len(inputs) > 1:
            # One root per tab: a multi-folder drop keeps the first folder.
            self.view.remember(inputs=(inputs[0],))
            self.session = self.view.state
        if self._root() != self._listed_root:
            self._rescan()

    def _adopt(self) -> None:
        job_id = self._started_job
        if not job_id:
            return
        store = self.view.shell.store
        try:
            state = next((str(job.get("state") or "") for job in store.jobs()
                          if job.get("id") == job_id), "")
        except Exception:
            return
        if state not in FINISHED_STATES:
            return
        self._started_job = ""
        self._moves = {}
        self._rescan(persist=True)

    # -- planning --------------------------------------------------------
    def _engine(self):
        loader = getattr(self.view.shell, "engine_loader", None)
        if loader is None:
            self.view.notify(
                "Folders engine unavailable",
                "This window was started without an engine registry. Launch Media Tool "
                "normally to flatten folders.",
            )
            return None
        try:
            return loader.get("folders")
        except Exception as error:
            self.view.notify("Folders engine unavailable", str(error))
            return None

    def _busy(self, busy: bool) -> None:
        self.preview_button.setEnabled(not busy)
        self.runbar.primary.setEnabled(not busy)
        if busy:
            self.runbar.set_summary(self._summary(), "planning…")
        else:
            self._update_actions()

    def preview(self, *_args) -> None:
        self._start_when_planned = False
        self._plan_now()

    def start(self, *_args) -> None:
        self._sync_settings()
        engine = self._engine()
        if engine is None:
            return
        if self._scope() == "selected" and not self._selected:
            self.view.notify("Choose at least one folder",
                             "Selected scope needs one or more parents ticked.")
            return
        if self._plan is not None and self._plan_matches():
            self._start_plan(self._plan)
            return
        self._start_when_planned = True
        self._plan_now()

    def _plan_matches(self) -> bool:
        return getattr(self, "_plan_key", None) == (
            self._root(), tuple(self._included()),
            tuple(sorted(self._engine_settings().items())))

    def _plan_now(self) -> None:
        if self._plan_task is not None and self._plan_task.isRunning():
            return
        root = self._root()
        if not root:
            self.view.notify("Nothing to plan", "Choose the folder to flatten first.")
            return
        if self._scope() == "selected" and not self._selected:
            self.view.notify("Choose at least one folder",
                             "Selected scope needs one or more parents ticked.")
            return
        engine = self._engine()
        if engine is None:
            return
        self._sync_settings()
        self._busy(True)
        task = PlanTask(self.view, engine, (root,), self._engine_settings(),
                        self.view.shell.store.directory)
        self._plan_task = task
        task.planned.connect(self._planned)
        task.failed.connect(self._failed)
        task.finishedTask.connect(self._task_done)
        self.view.track(task)
        task.start()

    def _task_done(self, task) -> None:
        if task is self._plan_task:
            self._plan_task = None
            self._busy(False)
            self._update_summary()

    def _failed(self, message: str) -> None:
        self._start_when_planned = False
        self.view.notify("The plan could not be built", message)

    def _planned(self, plan) -> None:
        self._plan = plan
        self._plan_key = (self._root(), tuple(self._included()),
                          tuple(sorted(self._engine_settings().items())))
        self._learn_preview(plan)
        self._refresh()
        if self._start_when_planned:
            self._start_when_planned = False
            self._start_plan(plan)
            return
        self._show_plan(plan)

    def _preview_entries(self, plan) -> list[dict]:
        for item in plan.items:
            data = item.data if isinstance(item.data, dict) else {}
            if data.get("batch") == "flatten":
                return [dict(entry) for entry in data.get("preview") or ()
                        if isinstance(entry, dict)]
        return []

    def _learn_preview(self, plan) -> None:
        self._moves = {}
        for entry in self._preview_entries(plan):
            if entry.get("status") != "Ready":
                continue
            source = str(entry.get("source") or "")
            if not source:
                continue
            parent = _norm(str(Path(source).parent))
            self._moves[parent] = self._moves.get(parent, 0) + 1

    def _start_plan(self, plan) -> None:
        data = plan.items[0].data if plan.items and isinstance(plan.items[0].data, dict) else {}
        specs = [dict(spec) for spec in data.get("specs") or () if isinstance(spec, dict)]
        if not specs:
            self._show_plan(plan)
            return
        title = str(data.get("title") or "Flatten folder")
        self._started_job = self.view.start_job(title, "flatten", specs)
        self._remember(plan_summary=plan.summary)
        self.view.persist()
        self._plan = None
        self.view.close_sheet()

    # -- preview sheet ---------------------------------------------------
    def _relative(self, path: Path) -> str:
        """Show a move as ``Parent/entry`` → ``entry`` relative to the root."""
        root = self._root()
        if root:
            try:
                return path.relative_to(Path(root)).as_posix()
            except ValueError:
                try:
                    rel = os.path.relpath(path, root)
                except (OSError, ValueError):
                    return path.name
                if not rel.startswith(".."):
                    return Path(rel).as_posix()
        return path.name

    def _show_plan(self, plan) -> None:
        entries = self._preview_entries(plan)
        data = plan.items[0].data if plan.items and isinstance(plan.items[0].data, dict) else {}
        specs = list(data.get("specs") or ())
        planned = sum(1 for entry in entries if entry.get("status") == "Ready")
        actions = [("Close", self.view.close_sheet, False)]
        if specs:
            actions.append((f"Flatten {planned} entr{'ies' if planned != 1 else 'y'}",
                            lambda: self._start_plan(plan), True))
        subtitle = (f"{planned} move{'s' if planned != 1 else ''} · one level up"
                    if specs else "Nothing runnable — review the issues")
        self.view.show_sheet(
            "Plan preview",
            subtitle,
            self._plan_content(plan, entries),
            "Nothing has moved yet. The batch is journaled and can be undone.",
            actions,
        )

    def _plan_content(self, plan, entries: list[dict]) -> QWidget:
        page = QWidget()
        column = QVBoxLayout(page)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(12)
        errors = [issue for issue in plan.issues if issue.severity.value == "error"]
        notes = [issue for issue in plan.issues if issue.severity.value != "error"]
        if plan.summary:
            summary_text = plan.summary
        elif errors:
            summary_text = "Nothing runnable — review the issues."
        elif notes:
            summary_text = "Nothing runnable — see the notes below."
        else:
            summary_text = "No plan items."
        summary = label(summary_text, size=12, color=self.theme.text_2)
        summary.setWordWrap(True)
        column.addWidget(summary)
        if errors:
            box = QFrame()
            box.setObjectName("SheetIssueBox")
            rows = QVBoxLayout(box)
            rows.setContentsMargins(12, 10, 12, 10)
            rows.setSpacing(4)
            for issue in errors[:8]:
                text = issue.message if not issue.path else f"{issue.path.name}: {issue.message}"
                rows.addWidget(label(text, size=11.5, color=self.theme.danger, wrap=True))
            if len(errors) > 8:
                rows.addWidget(label(f"… and {len(errors) - 8} more issues", size=11,
                                     color=self.theme.text_3))
            column.addWidget(box)

        scroll = QScrollArea()
        scroll.setObjectName("SheetScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body = QWidget()
        body.setObjectName("SheetList")
        rows = QVBoxLayout(body)
        rows.setContentsMargins(0, 0, 0, 0)
        rows.setSpacing(0)
        for entry in entries[:MAX_SHEET_ROWS]:
            source_path = Path(str(entry.get("source") or ""))
            target = entry.get("target")
            status = str(entry.get("status") or "")
            row = QFrame()
            row.setObjectName("SheetRow")
            line = QHBoxLayout(row)
            line.setContentsMargins(10, 8, 10, 8)
            line.setSpacing(10)
            source = label(self._relative(source_path), size=12, color=self.theme.text)
            source.setMinimumWidth(120)
            line.addWidget(source, 1)
            line.addWidget(label("→", size=12, color=self.theme.text_3))
            target_name = self._relative(Path(str(target))) if target else "—"
            name = label(target_name, size=12, mono=True, color=self.theme.text_2)
            name.setMinimumWidth(120)
            name.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            line.addWidget(name, 1)
            tone = STATUS_TONES.get(status.casefold(), "muted")
            color = {"ok": self.theme.ok, "warn": self.theme.warn,
                     "danger": self.theme.danger}.get(tone, self.theme.text_3)
            state = label(status.casefold() or "—", size=10.5, color=color)
            state.setFixedWidth(84)
            state.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            line.addWidget(state)
            if entry.get("reason"):
                row.setToolTip(str(entry["reason"]))
            rows.addWidget(row)
        if len(entries) > MAX_SHEET_ROWS:
            rows.addWidget(label(f"… and {len(entries) - MAX_SHEET_ROWS} more entries",
                                 size=11, color=self.theme.text_3))
        rows.addStretch(1)
        scroll.setWidget(body)
        column.addWidget(scroll, 1)

        if notes:
            for issue in notes[:4]:
                text = (issue.message if not issue.path
                        else f"{issue.path.name}: {issue.message}")
                column.addWidget(label(text, size=11, color=self.theme.text_3, wrap=True))
            if len(notes) > 4:
                column.addWidget(label(f"… and {len(notes) - 4} more notes",
                                     size=11, color=self.theme.text_3, wrap=True))
        return page

    # -- reset / compact -------------------------------------------------
    def reset(self) -> None:
        root = self._root()
        self.settings = dict(DEFAULTS)
        self.settings["root"] = root
        self.settings["_scope"] = "all"
        self.settings["_selection_known"] = True
        self._selected = set()
        self._moves = {}
        self._started_job = ""
        self.view.remember(settings=dict(self.settings), selected=())
        self.view.rebuild_pane()

    def set_compact(self, compact: bool) -> None:
        self._compact = compact
        if hasattr(self, "_head_frame"):
            self._head_frame.setFixedHeight(
                SIZES["session_head_compact" if compact else "session_head"])
        if hasattr(self, "drop_zone"):
            self.drop_zone.set_compact(compact)
        self._update_subtitle()

    def theme_changed(self, theme) -> None:
        """The pane is rebuilt on a theme switch; this hook exists for parity."""
        return None
