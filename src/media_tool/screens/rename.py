"""Rename: the sixth real engine screen.

The layout is the same head / canvas / inspector / run bar as the other engine
screens. Rename is the first screen whose job changes the session's own inputs
instead of writing new files: the frozen preview names are staged, journaled and
committed by the legacy executor, and the tab adopts the new paths when the job
finishes. Until a preview exists the "New name" column stays an honest em dash,
because only the planner knows about collisions, patterns and ordering.

The naming rules mirror the legacy form: a sequence prefix, random names or
clean separators; an optional input pattern; and a conflict policy. Contents,
extension and folder never change, so the matching switches are shown disabled
rather than left out — the same device Archives uses for "Keep originals".
"""
from __future__ import annotations

import json
import os
import re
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

from ..design.primitives import Button, Chip, IconButton, SelectField, SwitchRow, TextField, label
from ..design.settings import set_available
from ..design.shell import DropZone, FileTable, Inspector, RunBar
from ..design.tokens import SIZES
from .base import PlanTask, ordered_selection, readable_size, without_ui_keys

if TYPE_CHECKING:  # pragma: no cover - typing only
    from ..sessions.window import SessionView


DEFAULTS: dict[str, Any] = {
    "rename_style": "sequence",
    "prefix": "File_",
    "start": 1,
    "padding": 4,
    "separator": " ",
    "pattern": "",
    "seed": "",
    "collision": "unique",
}

STYLES = ("sequence", "random", "clean")
STYLE_LABELS = ("Sequential prefix", "Random names", "Clean separators")
STYLE_SHORT = ("Sequential prefix", "Random names", "Clean separators")
PADDINGS = (1, 2, 3, 4)
PADDING_LABELS = ("1 digit", "2 digits", "3 digits", "4 digits")
SEPARATORS = (" ", "_", "-")
SEPARATOR_LABELS = ("Space", "Underscore", "Hyphen")
SEPARATOR_SHORT = {" ": "space", "_": "underscore", "-": "hyphen"}
COLLISIONS = ("unique", "skip")
COLLISION_LABELS = ("Use a unique name", "Skip the file")
MAX_SHEET_ROWS = 300
FINISHED_STATES = frozenset({
    "succeeded", "completed with skips", "failed", "interrupted", "cancelled",
    "blocked",
})

STATUS_TONES = {
    "planned": "ok",
    "ready": "ok",
    "unchanged": "muted",
    "skipped": "warn",
    "invalid": "danger",
    "incompatible": "danger",
    "conflict": "danger",
    "sample": "muted",
}


def _whole(text: str, default: int) -> int:
    try:
        return int(str(text).strip())
    except (TypeError, ValueError):
        return default


def _clamp(value: int, minimum: int, maximum: int) -> int:
    return max(minimum, min(maximum, value))


def _norm(path: str) -> str:
    try:
        return os.path.normcase(os.path.abspath(str(path)))
    except (OSError, ValueError):
        return os.path.normcase(str(path))


class RenameScreen(QWidget):
    def __init__(self, view: "SessionView"):
        super().__init__()
        self.view = view
        self.theme = view.shell.theme
        self.session = view.state
        self.settings = dict(DEFAULTS)
        self.settings.update({key: value for key, value in self.session.settings.items()
                              if key in DEFAULTS or key == "_selection_known"})
        selected = set(self.session.selected)
        if not selected and not self.settings.get("_selection_known"):
            selected = set(self.session.inputs)
        self._selected = selected
        self._preview: dict[str, tuple[str, str]] = {}
        self._plan: Any = None
        self._plan_task: PlanTask | None = None
        self._start_when_planned = False
        self._started_job = ""
        self._updating = True
        self._build()
        self._updating = False
        self._sync_controls()
        self.settings.update(self._ui_settings())
        self._refresh()

    # -- construction ----------------------------------------------------
    def _build(self) -> None:
        self.setObjectName("RenameScreen")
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
            primary="Start renaming",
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
        row.addWidget(label("Rename", size=13, color=self.theme.text_3, name="Crumb"))
        row.addWidget(label("/", size=13, color=self.theme.text_3, name="CrumbSep"))
        self.style_crumb = label("Sequential prefix", size=14.5, weight=600,
                                 color=self.theme.text, name="CrumbStrong")
        row.addWidget(self.style_crumb)
        row.addStretch(1)
        self.files_chip = Chip(self.theme, "0 files", num="0 B", icon="sliders")
        row.addWidget(self.files_chip)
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
            "Drop files to rename",
            "or browse — names change in place; contents and folders never move",
            (
                Button(self.theme, "Add files", icon="plus"),
                IconButton(self.theme, "folder", box=32, tooltip="Add a folder's files"),
            ),
        )
        add_button = self.drop_zone.findChildren(Button)
        if add_button:
            add_button[0].clicked.connect(self.add_files)
        folder_button = self.drop_zone.findChildren(IconButton)
        if folder_button:
            folder_button[0].clicked.connect(self.add_folder)
        column.addWidget(self.drop_zone)

        list_head = QWidget()
        head_row = QHBoxLayout(list_head)
        head_row.setContentsMargins(0, 0, 0, 0)
        head_row.setSpacing(8)
        head_row.addWidget(label("INPUTS", size=11, weight=700, name="ListTitle",
                                 color=self.theme.text_3, spacing=0.6))
        self.selected_chip = Chip(self.theme, "selected", num="0", accent=True, num_first=True)
        head_row.addWidget(self.selected_chip)
        head_row.addStretch(1)
        self.style_chip = Chip(self.theme, "Sequential prefix", icon="sliders")
        head_row.addWidget(self.style_chip)
        list_head.setFixedHeight(30)
        column.addWidget(list_head)

        self.table = FileTable(self.theme, ("File", "Size", "New name"), ())
        column.addWidget(self.table, 1)

        foot = QWidget()
        foot_row = QHBoxLayout(foot)
        foot_row.setContentsMargins(2, 8, 2, 12)
        foot_row.setSpacing(4)
        self.ready_label = label("0", size=11.5, weight=600, name="ListFootStrong",
                                 color=self.theme.text_2)
        foot_row.addWidget(self.ready_label)
        foot_row.addWidget(label("ready", size=11.5, name="ListFoot",
                                 color=self.theme.text_3))
        foot_row.addSpacing(6)
        self.separator_label = label("·", size=11.5, name="ListFoot", color=self.theme.text_3)
        foot_row.addWidget(self.separator_label)
        foot_row.addSpacing(6)
        self.attention_label = label("", size=11.5, name="ListFootWarn", color=self.theme.warn)
        foot_row.addWidget(self.attention_label)
        foot_row.addStretch(1)
        foot_row.addWidget(label("In place →", size=11.5, name="ListFoot", color=self.theme.text_3))
        self.location_label = label("", size=11.5, mono=True, name="MonoValue",
                                    color=self.theme.text_2)
        foot_row.addWidget(self.location_label)
        foot.setVisible(False)
        column.addWidget(foot)
        column.addSpacing(14)
        return canvas

    def _inspector(self) -> Inspector:
        inspector = Inspector(self.theme)
        inspector.reset_button.clicked.connect(self.reset)

        naming = inspector.add_group("Naming")
        self.naming_group = naming
        style = str(self.settings.get("rename_style", "sequence"))
        self.style_select = SelectField(
            self.theme, "Style", STYLE_LABELS,
            index=STYLES.index(style) if style in STYLES else 0)
        self.style_select.select.currentIndexChanged.connect(self._style_changed)
        naming.add(self.style_select)

        self.prefix = TextField(
            self.theme, "Prefix", value=str(self.settings.get("prefix", "File_")), mono=True)
        self.prefix.edit.setPlaceholderText("File_")
        self.prefix.edit.textChanged.connect(self._changed)
        naming.add(self.prefix)

        self.start_at = TextField(
            self.theme, "Start at",
            value=str(self.settings.get("start", 1)), mono=True)
        self.start_at.edit.setPlaceholderText("1")
        self.start_at.edit.textChanged.connect(self._changed)
        naming.add(self.start_at)

        padding = self.settings.get("padding", 4)
        padding_index = PADDINGS.index(padding) if padding in PADDINGS else PADDINGS.index(4)
        self.padding = SelectField(self.theme, "Numbering", PADDING_LABELS, index=padding_index)
        self.padding.select.currentIndexChanged.connect(self._changed)
        naming.add(self.padding)

        self.separator = SelectField(
            self.theme, "Replace separators with", SEPARATOR_LABELS,
            index=SEPARATORS.index(str(self.settings.get("separator", " ")))
            if str(self.settings.get("separator", " ")) in SEPARATORS else 0)
        self.separator.select.currentIndexChanged.connect(self._changed)
        naming.add(self.separator)

        self.pattern = TextField(
            self.theme, "Only names matching",
            value=str(self.settings.get("pattern", "")), mono=True)
        self.pattern.edit.setPlaceholderText("All files if blank; e.g. *.jpg")
        self.pattern.edit.textChanged.connect(self._changed)
        naming.add(self.pattern)
        naming.add(label(
            "An input filter, not the new name. Others are skipped; wildcards are "
            "case-insensitive.",
            size=10.5, color=self.theme.text_3, wrap=True))

        self.example_label = label("", size=11, mono=True, name="MonoValue",
                                   color=self.theme.text_3, wrap=True)
        naming.add(self.example_label, gap=2)

        conflicts = inspector.add_group("Conflicts")
        self.conflicts_group = conflicts
        self.collision = SelectField(
            self.theme, "If the new name exists", COLLISION_LABELS,
            index=COLLISIONS.index(str(self.settings.get("collision", "unique")))
            if str(self.settings.get("collision", "unique")) in COLLISIONS else 0)
        self.collision.select.currentIndexChanged.connect(self._changed)
        conflicts.add(self.collision)
        conflicts.add(label(
            "A unique name adds a number before the extension. Skip leaves that "
            "file with its current name.",
            size=10.5, color=self.theme.text_3, wrap=True))

        safety = inspector.add_group("Safety")
        self.safety_group = safety
        self.contents = SwitchRow(
            self.theme, "Contents unchanged",
            note="Only the filename changes",
            checked=True)
        self.contents.setEnabled(False)
        safety.add(self.contents)
        self.same_folder = SwitchRow(
            self.theme, "Same folder",
            note="Files never move between folders",
            checked=True)
        self.same_folder.setEnabled(False)
        safety.add(self.same_folder, gap=2)
        safety.add(label(
            "Start applies the previewed names as one journaled batch. Completed "
            "batches can be undone from Results.",
            size=10.5, color=self.theme.text_3, wrap=True), gap=4)

        return inspector

    # -- state -----------------------------------------------------------
    def _style(self) -> str:
        return STYLES[_clamp(self.style_select.select.currentIndex(), 0, len(STYLES) - 1)]

    def _padding(self) -> int:
        return PADDINGS[_clamp(self.padding.select.currentIndex(), 0, len(PADDINGS) - 1)]

    def _separator(self) -> str:
        return SEPARATORS[_clamp(self.separator.select.currentIndex(), 0, len(SEPARATORS) - 1)]

    def _collision(self) -> str:
        return COLLISIONS[_clamp(self.collision.select.currentIndex(), 0, len(COLLISIONS) - 1)]

    def _start_number(self) -> int:
        return _clamp(_whole(self.start_at.edit.text(), 1), 1, 999_999_999)

    def _paths(self) -> tuple[str, ...]:
        return tuple(self.session.inputs)

    def _plan_paths(self) -> tuple[str, ...]:
        return tuple(path for path in self._paths() if path in self._selected)

    def _supported(self, path: str) -> bool:
        try:
            return Path(path).is_file()
        except OSError:
            return False

    def _ui_settings(self) -> dict[str, Any]:
        return {
            "rename_style": self._style(),
            "prefix": self.prefix.edit.text(),
            "start": self._start_number(),
            "padding": self._padding(),
            "separator": self._separator(),
            "pattern": self.pattern.edit.text().strip(),
            "seed": str(self.settings.get("seed", "")),
            "collision": self._collision(),
            "_selection_known": True,
        }

    def _engine_settings(self) -> dict[str, Any]:
        return without_ui_keys(self._ui_settings())

    def _remember(self, **changes: Any) -> None:
        self.view.remember(**changes)
        self.session = self.view.state

    def _selection(self) -> tuple[str, ...]:
        return ordered_selection(self._selected, self.view.state.inputs)

    def _sync_settings(self) -> None:
        self.settings.update(self._ui_settings())
        self.settings["_selection_known"] = True
        self._remember(settings=dict(self.settings), selected=self._selection())

    def _changed(self, *_args) -> None:
        if self._updating or not hasattr(self, "prefix"):
            return
        self._sync_settings()
        self._update_example()
        self._update_summary()

    # -- coupling --------------------------------------------------------
    def _style_changed(self, *_args) -> None:
        if self._updating:
            return
        with self.inspector.anchor_scroll(self.style_select):
            self._sync_controls()
            self._changed()

    def _sync_controls(self) -> None:
        if not hasattr(self, "style_select"):
            return
        style = self._style()
        sequence = style == "sequence"
        clean = style == "clean"
        # Option A: every naming field stays mounted. Only the one the style
        # does not read is disabled, so the group below never jumps.
        self.prefix.setVisible(not clean)
        set_available(self.prefix, not clean, "Clean separators keeps the stem")
        self.start_at.setVisible(sequence)
        set_available(self.start_at, sequence, "Sequential names only")
        self.padding.setVisible(sequence)
        set_available(self.padding, sequence, "Sequential names only")
        self.separator.setVisible(clean)
        set_available(self.separator, clean, "Clean separators only")

        self.style_crumb.setText(STYLE_SHORT[STYLES.index(style)])
        self.style_chip.set_values(STYLE_SHORT[STYLES.index(style)])
        self.naming_group.set_summary(STYLE_SHORT[STYLES.index(style)])
        self.conflicts_group.set_summary(
            "Unique name" if self._collision() == "unique" else "Skip")
        self.safety_group.set_summary("Names only")
        self._update_example()

    def _update_example(self) -> None:
        if not hasattr(self, "example_label"):
            return
        style = self._style()
        prefix = self.prefix.edit.text()
        if style == "sequence":
            name = f"{prefix}{str(self._start_number()).zfill(self._padding())}.jpg"
        elif style == "random":
            name = f"{prefix}9f2c41a0b7d8e3c5.jpg"
        else:
            stem = "shoot notes.v2"
            name = re.sub(r"[\s_.-]+", self._separator(), stem).strip(" _.-") + ".jpg"
        self.example_label.setText(f"Example: {name}")

    # -- rows ------------------------------------------------------------
    def _refresh(self) -> None:
        self.session = self.view.state
        paths = self._paths()
        self._shown = paths
        known = set(paths)
        self._selected &= known
        rows = []
        ready = issues = 0
        total = 0
        for path in paths:
            item = Path(path)
            try:
                size = item.stat().st_size
                exists = item.is_file()
            except OSError:
                size = 0
                exists = False
            total += size if exists else 0
            if exists and self._supported(path):
                ready += 1
            else:
                issues += 1
            note = "" if exists else "· missing"
            name, status = self._preview.get(_norm(path), ("—", ""))
            if exists and status in ("invalid", "incompatible", "conflict"):
                note = f"· {status}"
            rows.append(dict(
                name=item.name or path,
                extension=(item.suffix.lstrip(".") or "file")[:5],
                size=readable_size(size) if exists else "—",
                detail=name,
                selected=path in self._selected,
                note=note,
                on_remove=lambda _checked=False, value=path: self.remove(value),
                on_toggle=lambda value, key=path: self.toggle(key, value),
            ))
        self.table.set_rows(rows)
        self.files_chip.set_values(f"{len(paths)} files", readable_size(total))
        self.selected_chip.set_values(num=str(len(self._selected)))
        self.ready_label.setText(str(ready))
        if not paths:
            self.attention_label.setText("add files to begin")
        else:
            self.attention_label.setText(
                f"{issues} need attention" if issues else "all supported")
        self.separator_label.setVisible(bool(issues))
        self.location_label.setText(self._location(paths))
        self._update_summary()

    def _location(self, paths: tuple[str, ...]) -> str:
        parents = {str(Path(path).parent) for path in paths}
        if not parents:
            return ""
        if len(parents) == 1:
            return Path(next(iter(parents))).name or next(iter(parents))
        return "each file's folder"

    def _summary(self) -> tuple[tuple[str, str], ...]:
        count = len(self._selected)
        settings = self._ui_settings() if hasattr(self, "prefix") else self.settings
        style = str(settings.get("rename_style", "sequence"))
        if style == "sequence":
            digits = int(settings.get("padding", 4) or 4)
            start = int(settings.get("start", 1) or 1)
            detail = (f"Sequential prefix · "
                      f"{str(settings.get('prefix', 'File_'))}{str(start).zfill(digits)}…")
        elif style == "random":
            detail = "Random names · 16 characters"
        else:
            detail = f"Clean separators · {SEPARATOR_SHORT.get(settings.get('separator', ' '), 'space')}"
        return (
            (f"{count} file{'s' if count != 1 else ''}", "strong"),
            ("→", "sep"),
            (detail, "normal"),
            ("·", "sep"),
            ("Output → In place", "normal"),
        )

    def _estimate(self) -> str:
        total = 0
        for path in self._plan_paths():
            try:
                item = Path(path)
                if item.is_file():
                    total += item.stat().st_size
            except OSError:
                pass
        return f"{readable_size(total)} in" if total else "nothing selected"

    def _update_summary(self) -> None:
        if hasattr(self, "runbar"):
            self.runbar.set_summary(self._summary(), self._estimate())

    def toggle(self, path: str, selected: bool) -> None:
        if selected:
            self._selected.add(path)
        else:
            self._selected.discard(path)
        self.settings["_selection_known"] = True
        self._remember(selected=self._selection(), settings=dict(self.settings))
        self._refresh()

    def remove(self, path: str) -> None:
        self._selected.discard(path)
        self.settings["_selection_known"] = True
        self.view.remove_inputs((path,), selected=self._selection(),
                                settings=dict(self.settings))
        self.session = self.view.state
        self._refresh()

    # -- inputs ----------------------------------------------------------
    def add_files(self) -> None:
        paths, _filter = QFileDialog.getOpenFileNames(
            self, "Add files", "", "All files (*)")
        if paths:
            self._add(paths)

    def add_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Add a folder's files")
        if folder:
            self._add([folder])

    def _add(self, paths) -> None:
        existing = [str(path) for path in paths if Path(str(path)).exists()]
        if existing:
            # A folder is scanned into files, exactly as the legacy Rename form
            # did; renaming never takes a folder itself.
            self.view.add_paths(existing)

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:  # noqa: N802
        paths = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
        if paths:
            self._add(paths)
            event.acceptProposedAction()

    def refresh(self) -> None:
        """Called when inputs changed, including by this tab's finished job."""
        self._adopt()
        self.session = self.view.state
        paths = tuple(self.session.inputs)
        if paths != getattr(self, "_shown", ()):
            previous = set(getattr(self, "_shown", ()))
            if not (previous - set(paths)):
                self._selected.update(path for path in paths if path not in previous)
            self._selected &= set(paths)
            self._refresh()

    def _adopt(self) -> None:
        """Take the committed names of this tab's rename batch as the new inputs.

        The executor records one item per file; only ``succeeded`` items moved,
        so a rolled back or skipped batch leaves its paths untouched.
        """
        job_id = self._started_job
        if not job_id:
            return
        store = self.view.shell.store
        try:
            state = next((str(job.get("state") or "") for job in store.jobs()
                          if job.get("id") == job_id), "")
        except Exception:
            return
        # A draft refresh can fire while the batch is still queued; keep the id
        # for the finished event instead of consuming it early.
        if state not in FINISHED_STATES:
            return
        self._started_job = ""
        try:
            rows = store.items(job_id)
        except Exception:
            return
        mapping: dict[str, str] = {}
        for row in rows:
            if row.get("state") != "succeeded":
                continue
            try:
                spec = json.loads(row.get("spec") or "{}")
            except (TypeError, ValueError):
                continue
            source = str(spec.get("source") or "")
            output = str(spec.get("output") or "")
            if source and output and source != output:
                mapping[_norm(source)] = output
        if not mapping:
            return
        inputs = tuple(mapping.get(_norm(path), path) for path in self.view.state.inputs)
        selected = tuple(mapping.get(_norm(path), path) for path in self.view.state.selected)
        self.view.remember(inputs=inputs, selected=selected)
        self.view.persist()
        self.session = self.view.state
        self._selected = set(selected)

    # -- planning --------------------------------------------------------
    def _engine(self):
        loader = getattr(self.view.shell, "engine_loader", None)
        if loader is None:
            self.view.notify(
                "Rename engine unavailable",
                "This window was started without an engine registry. Launch Media Tool "
                "normally to rename files.",
            )
            return None
        try:
            return loader.get("rename")
        except Exception as error:
            self.view.notify("Rename engine unavailable", str(error))
            return None

    def _busy(self, busy: bool) -> None:
        self.preview_button.setEnabled(not busy)
        self.runbar.primary.setEnabled(not busy)
        if busy:
            self.runbar.set_summary(self._summary(), "planning…")

    def preview(self, *_args) -> None:
        self._start_when_planned = False
        self._plan_now()

    def start(self, *_args) -> None:
        self._sync_settings()
        engine = self._engine()
        if engine is None:
            return
        if self._plan is not None and self._plan_matches():
            self._start_plan(self._plan)
            return
        self._start_when_planned = True
        self._plan_now()

    def _plan_matches(self) -> bool:
        return getattr(self, "_plan_key", None) == (self._plan_paths(), tuple(sorted(
            self._engine_settings().items())))

    def _plan_now(self) -> None:
        if self._plan_task is not None and self._plan_task.isRunning():
            return
        paths = self._plan_paths()
        if not paths:
            self.view.notify("Nothing to plan",
                             "Add files, and keep at least one selected.")
            return
        engine = self._engine()
        if engine is None:
            return
        self._sync_settings()
        self._busy(True)
        task = PlanTask(self.view, engine, paths, self._engine_settings(),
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
        self._plan_key = (self._plan_paths(), tuple(sorted(self._engine_settings().items())))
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
            if data.get("batch") == "rename":
                return [dict(entry) for entry in data.get("preview") or ()
                        if isinstance(entry, dict)]
        return []

    def _learn_preview(self, plan) -> None:
        self._preview = {}
        for entry in self._preview_entries(plan):
            source = str(entry.get("source") or "")
            if not source:
                continue
            target = entry.get("target")
            name = Path(str(target)).name if target else "—"
            self._preview[_norm(source)] = (name, str(entry.get("status") or "").casefold())

    def _start_plan(self, plan) -> None:
        data = plan.items[0].data if plan.items and isinstance(plan.items[0].data, dict) else {}
        specs = [dict(spec) for spec in data.get("specs") or () if isinstance(spec, dict)]
        if not specs:
            self._show_plan(plan)
            return
        title = str(data.get("title") or "Rename files")
        self._started_job = self.view.start_job(title, "rename", specs)
        self._remember(plan_summary=plan.summary)
        self.view.persist()
        self._plan = None
        self.view.close_sheet()

    # -- preview sheet ---------------------------------------------------
    def _show_plan(self, plan) -> None:
        entries = self._preview_entries(plan)
        data = plan.items[0].data if plan.items and isinstance(plan.items[0].data, dict) else {}
        specs = list(data.get("specs") or ())
        planned = sum(1 for entry in entries if entry.get("status") == "Planned")
        actions = [("Close", self.view.close_sheet, False)]
        if specs:
            actions.append((f"Rename {planned} file{'s' if planned != 1 else ''}",
                            lambda: self._start_plan(plan), True))
        subtitle = (f"{planned} of {len(entries)} names · "
                    f"{readable_size(plan.estimated_bytes)} in"
                    if specs else "Nothing runnable — review the issues")
        self.view.show_sheet(
            "Plan preview",
            subtitle,
            self._plan_content(plan, entries),
            "Nothing has been renamed yet. The batch is journaled and can be undone.",
            actions,
        )

    def _plan_content(self, plan, entries: list[dict]) -> QWidget:
        page = QWidget()
        column = QVBoxLayout(page)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(12)
        summary = label(plan.summary or "No plan items.", size=12, color=self.theme.text_2)
        summary.setWordWrap(True)
        column.addWidget(summary)

        errors = [issue for issue in plan.issues if issue.severity.value == "error"]
        notes = [issue for issue in plan.issues if issue.severity.value != "error"]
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
            source_name = Path(str(entry.get("source") or "")).name
            target = entry.get("target")
            status = str(entry.get("status") or "")
            row = QFrame()
            row.setObjectName("SheetRow")
            line = QHBoxLayout(row)
            line.setContentsMargins(10, 8, 10, 8)
            line.setSpacing(10)
            source = label(source_name, size=12, color=self.theme.text)
            source.setMinimumWidth(120)
            line.addWidget(source, 1)
            line.addWidget(label("→", size=12, color=self.theme.text_3))
            target_name = Path(str(target)).name if target else "—"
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
            rows.addWidget(label(f"… and {len(entries) - MAX_SHEET_ROWS} more names",
                                 size=11, color=self.theme.text_3))
        rows.addStretch(1)
        scroll.setWidget(body)
        column.addWidget(scroll, 1)

        if notes:
            column.addWidget(label(notes[0].message, size=11, color=self.theme.text_3, wrap=True))
        return page

    # -- reset / compact -------------------------------------------------
    def reset(self) -> None:
        self.settings = dict(DEFAULTS)
        self.settings["_selection_known"] = True
        self._preview = {}
        self._started_job = ""
        self.view.remember(settings=dict(self.settings), selected=self._selection())
        self.view.rebuild_pane()

    def set_compact(self, compact: bool) -> None:
        if hasattr(self, "_head_frame"):
            self._head_frame.setFixedHeight(
                SIZES["session_head_compact" if compact else "session_head"])
        if hasattr(self, "drop_zone"):
            self.drop_zone.set_compact(compact)
            self.drop_zone.set_subtitle(
                "or browse — names change in place" if compact else
                "or browse — names change in place; contents and folders never move")

    def theme_changed(self, theme) -> None:
        """The pane is rebuilt on a theme switch; this hook exists for parity."""
        return None
