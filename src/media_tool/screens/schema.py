"""A generic screen driven by an engine manifest's settings schema.

Built-in engines have hand-written screens that are denser than a form. A
script engine does not: it declares fields and the host draws exactly those.
The screen follows the same layout as the built-ins (head, canvas, inspector,
run bar), so it does not feel like a separate product.
"""
from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any, Mapping

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ..design.primitives import (
    Button,
    Chip,
    IconButton,
    RangeField,
    SelectField,
    SwitchRow,
    TextField,
    label,
)
from ..design.shell import DropZone, FileTable, Inspector, RunBar
from ..design.tokens import SIZES
from ..engines.schema import (
    coerce_value,
    default_settings,
    default_value,
    normalize,
    setting_label,
)
from ..private_values import remember as remember_secret
from .base import PlanTask, readable_size, without_ui_keys

if TYPE_CHECKING:  # pragma: no cover - typing only
    from ..sessions.window import SessionView

MAX_SHEET_ROWS = 300


class SchemaScreen(QWidget):
    def __init__(self, view: "SessionView"):
        super().__init__()
        self.view = view
        self.theme = view.shell.theme
        self.session = view.state
        self.record = self._record()
        self.engine_name = view.shell.engine_name(self.session.engine_id)
        self.settings = self._initial_settings()
        self._fields: dict[str, tuple[str, Any]] = {}
        self._plan: Any = None
        self._plan_task: PlanTask | None = None
        self._start_when_planned = False
        self._build()

    # -- setup -----------------------------------------------------------
    def _record(self):
        registry = getattr(self.view.shell, "registry", None)
        return registry.get(self.session.engine_id) if registry is not None else None

    def _initial_settings(self) -> dict[str, Any]:
        if self.record is None:
            return dict(self.session.settings)
        values = default_settings(self.record)
        preferences = getattr(self.view.shell, "preferences", None)
        if preferences is not None and not self.session.settings:
            values.update(preferences.settings_for(self.session.engine_id))
        values.update({name: value for name, value in self.session.settings.items()
                       if name in values or not name.startswith("_")})
        return normalize(self.record, values)

    # -- construction ----------------------------------------------------
    def _build(self) -> None:
        self.setObjectName("SchemaScreen")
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
            primary="Start",
            secondary=None,
        )
        self.runbar.primary.clicked.connect(self.start)
        column.addWidget(self.runbar)
        self._refresh()

    def _head(self) -> QWidget:
        head = QFrame()
        head.setObjectName("SessionHead")
        head.setFixedHeight(SIZES["session_head"])
        self._head_frame = head
        row = QHBoxLayout(head)
        row.setContentsMargins(18, 0, 18, 0)
        row.setSpacing(12)
        row.addWidget(label(self.engine_name, size=13, color=self.theme.text_3, name="Crumb"))
        row.addWidget(label("/", size=13, color=self.theme.text_3, name="CrumbSep"))
        row.addWidget(label(self._operation(), size=14.5, weight=600,
                            color=self.theme.text, name="CrumbStrong"))
        row.addStretch(1)
        self.files_chip = Chip(self.theme, "0 files", num="0 B", icon="folder")
        row.addWidget(self.files_chip)
        self.preview_button = Button(self.theme, "Preview plan", icon="eye")
        self.preview_button.clicked.connect(self.preview)
        row.addWidget(self.preview_button)
        return head

    def _operation(self) -> str:
        kind = getattr(self.record, "kind", None)
        runtime = getattr(self.record, "runtime", "")
        if runtime == "script":
            return "Script engine"
        return "Run" if kind is not None else "Engine"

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
            f"Drop files for {self.engine_name}",
            "or browse — the script decides what it can do with each input",
            (
                Button(self.theme, "Add files", icon="plus"),
                IconButton(self.theme, "folder", box=32, tooltip="Add folder"),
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
        self.count_chip = Chip(self.theme, "selected", num="0", accent=True, num_first=True)
        head_row.addWidget(self.count_chip)
        head_row.addStretch(1)
        list_head.setFixedHeight(30)
        column.addWidget(list_head)

        self.table = FileTable(self.theme, ("File", "Size", "Type"), ())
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
        foot_row.addStretch(1)
        foot_row.addWidget(label(f"{self.engine_name} manifest →", size=11.5,
                                 name="ListFoot", color=self.theme.text_3))
        self.manifest_label = label(
            Path(self.record.manifest_path).name if self.record else "—",
            size=11.5, mono=True, name="MonoValue", color=self.theme.text_2)
        foot_row.addWidget(self.manifest_label)
        foot.setVisible(False)
        column.addWidget(foot)
        column.addSpacing(14)
        return canvas

    def _inspector(self) -> Inspector:
        inspector = Inspector(self.theme)
        inspector.reset_button.clicked.connect(self.reset)
        group = inspector.add_group("Options")
        if self.record is None:
            group.add(label("No engine manifest is attached to this tab.", size=12,
                            color=self.theme.text_3, wrap=True))
            return inspector
        for name, spec in self.record.settings.items():
            widget = self._field(name, spec)
            if widget is None:
                continue
            group.add(widget)
            help_text = str(getattr(spec, "help", "") or "")
            if help_text:
                group.add(label(help_text, size=10.5, color=self.theme.text_3,
                                wrap=True, name="FieldHelp"), gap=12)
        if not self.record.settings:
            group.add(label("This engine declares no settings.", size=12,
                            color=self.theme.text_3, wrap=True))
        return inspector

    def _field(self, name: str, spec: Any):
        kind = str(getattr(spec, "type", "text"))
        value = self.settings.get(name, default_value(spec))
        title = setting_label(name)
        if kind == "boolean":
            row = SwitchRow(self.theme, title, checked=bool(value),
                            on_change=lambda checked, key=name: self._set(key, checked))
            self._fields[name] = (kind, row)
            return row
        if kind == "choice":
            options = tuple(getattr(spec, "options", ()) or ())
            index = options.index(value) if value in options else 0
            field = SelectField(self.theme, title, options or (str(value),), index=index)
            field.select.currentTextChanged.connect(
                lambda text, key=name: self._set(key, text))
            self._fields[name] = (kind, field)
            return field
        if kind == "number":
            minimum = getattr(spec, "minimum", None)
            maximum = getattr(spec, "maximum", None)
            if (minimum is not None and maximum is not None
                    and maximum - minimum <= 500 and isinstance(minimum, int)
                    and isinstance(maximum, int)):
                field = RangeField(self.theme, title, minimum=int(minimum),
                                   maximum=int(maximum), value=int(float(value or minimum)))
                field.slider.valueChanged.connect(
                    lambda number, key=name: self._set(key, number))
                self._fields[name] = ("number-range", field)
                return field
            field = TextField(self.theme, title, value=str(value), mono=True)
            field.edit.editingFinished.connect(
                lambda key=name, editor=field.edit: self._set_number(key, editor))
            self._fields[name] = ("number-text", field)
            return field

        field = TextField(self.theme, title, value="" if kind == "password" else str(value))
        if kind == "password":
            field.edit.setEchoMode(QLineEdit.EchoMode.Password)
            field.edit.setPlaceholderText(
                "Saved for this session" if value else "Not set")
            field.edit.editingFinished.connect(
                lambda key=name, editor=field.edit: self._store_secret(key, editor))
        else:
            field.edit.textChanged.connect(
                lambda text, key=name: self._set(key, text, persist=False))
            field.edit.editingFinished.connect(self._save_preferences)
        if kind in ("folder", "file"):
            browse = IconButton(self.theme, "folder", size=14, box=26,
                                tooltip="Choose a folder" if kind == "folder"
                                else "Choose a file")
            browse.clicked.connect(
                lambda _checked=False, key=name, what=kind: self._browse(key, what))
            field.layout().itemAt(1).layout().addWidget(browse)
        self._fields[name] = (kind, field)
        return field

    def _browse(self, key: str, kind: str) -> None:
        current = str(self.settings.get(key) or "")
        if kind == "folder":
            chosen = QFileDialog.getExistingDirectory(self, setting_label(key), current)
        else:
            chosen, _filter = QFileDialog.getOpenFileName(self, setting_label(key), current)
        if chosen:
            self._set(key, chosen)
            entry = self._fields.get(key)
            if entry and hasattr(entry[1], "edit"):
                entry[1].edit.setText(chosen)

    # -- drafts ----------------------------------------------------------
    def _set(self, name: str, value: Any, *, persist: bool = True) -> None:
        spec = self.record.settings.get(name) if self.record else None
        if spec is not None:
            try:
                value = coerce_value(spec, value, name)
            except ValueError:
                return
        self.settings[name] = value
        self._remember(persist=persist)
        self._update_summary()

    def _set_number(self, name: str, editor: QLineEdit) -> None:
        self._set(name, editor.text())
        spec = self.record.settings.get(name) if self.record else None
        if spec is not None:
            editor.setText(str(self.settings.get(name, default_value(spec))))

    def _store_secret(self, name: str, editor: QLineEdit) -> None:
        text = editor.text()
        if not text:
            return
        try:
            token = remember_secret(text)
        except ValueError as error:
            self.view.notify("Password not stored", str(error))
            editor.clear()
            return
        self.settings[name] = token
        editor.clear()
        editor.setPlaceholderText("Saved for this session")
        self._remember()

    def _remember(self, persist: bool = True) -> None:
        self.view.remember(settings=dict(self.settings))
        if persist:
            self._save_preferences()

    def _save_preferences(self) -> None:
        preferences = getattr(self.view.shell, "preferences", None)
        if preferences is not None:
            preferences.save_settings(self.session.engine_id, self.settings)

    def _sync_settings(self) -> None:
        for name, (kind, widget) in self._fields.items():
            if kind in ("number-range",):
                self.settings[name] = widget.slider.value()
            elif kind in ("number-text",):
                try:
                    self._set(name, widget.edit.text())
                except Exception:
                    pass
            elif kind == "text":
                self.settings[name] = widget.edit.text()
            elif kind in ("folder", "file", "password"):
                if kind != "password":
                    self.settings[name] = widget.edit.text()
            elif kind == "choice":
                self.settings[name] = widget.select.currentText()
            elif kind == "boolean":
                self.settings[name] = widget.switch.isChecked()

    # -- inputs ----------------------------------------------------------
    def _paths(self) -> tuple[str, ...]:
        return tuple(self.session.inputs)

    def _supported(self, path: str) -> bool:
        try:
            return Path(path).exists()
        except OSError:
            return False

    def _refresh(self) -> None:
        paths = self._paths()
        rows = []
        total = 0
        ready = 0
        for raw in paths:
            path = Path(raw)
            try:
                size = path.stat().st_size
                exists = True
            except OSError:
                size = 0
                exists = False
            total += size
            if exists:
                ready += 1
            rows.append(dict(
                name=path.name or raw,
                extension=(path.suffix.lstrip(".") or ("folder" if path.is_dir() else "file"))[:5],
                size=readable_size(size) if exists else "—",
                detail="folder" if path.is_dir() else "file",
                selected=True,
                note="" if exists else "· missing",
                on_remove=lambda _checked=False, value=raw: self.remove(value),
            ))
        self.table.set_rows(rows)
        self.files_chip.set_values(
            f"{len(paths)} file{'s' if len(paths) != 1 else ''}", readable_size(total))
        self.count_chip.set_values(num=str(len(paths)))
        self.ready_label.setText(str(ready))
        self._update_summary()

    def _summary(self) -> tuple[tuple[str, str], ...]:
        count = len(self._paths())
        dest = str(self.settings.get("destination") or "").strip() or "Beside each source"
        return (
            (f"{count} file{'s' if count != 1 else ''}", "strong"),
            ("→", "sep"),
            (f"{self.engine_name} · {len(self.record.settings) if self.record else 0} settings",
             "normal"),
            ("·", "sep"),
            (f"Output → {dest}", "normal"),
        )

    def _estimate(self) -> str:
        total = 0
        for raw in self._paths():
            try:
                total += Path(raw).stat().st_size
            except OSError:
                pass
        return f"{readable_size(total)} in" if total else "nothing added"

    def _update_summary(self) -> None:
        if hasattr(self, "runbar"):
            self.runbar.set_summary(self._summary(), self._estimate())

    def remove(self, path: str) -> None:
        self.view.remove_inputs((path,))
        self.session = self.view.state
        self._refresh()

    def add_files(self) -> None:
        paths, _filter = QFileDialog.getOpenFileNames(
            self, f"Add files for {self.engine_name}", "", "All files (*)")
        if paths:
            self.view.add_paths(paths)
            self.session = self.view.state
            self._refresh()

    def add_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(
            self, f"Add a folder for {self.engine_name}")
        if folder:
            self.view.add_paths([folder])
            self.session = self.view.state
            self._refresh()

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:  # noqa: N802
        paths = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
        if paths:
            self.view.add_paths(paths)
            self.session = self.view.state
            self._refresh()
            event.acceptProposedAction()

    def refresh(self) -> None:
        self.session = self.view.state
        self._refresh()

    # -- planning --------------------------------------------------------
    def _engine(self):
        loader = getattr(self.view.shell, "engine_loader", None)
        if loader is None:
            self.view.notify(
                f"{self.engine_name} unavailable",
                "This window was started without an engine registry.")
            return None
        try:
            return loader.get(self.session.engine_id)
        except Exception as error:
            self.view.notify(f"{self.engine_name} unavailable", str(error))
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
        return getattr(self, "_plan_key", None) == (
            self._paths(), tuple(sorted(without_ui_keys(self.settings).items())))

    def _plan_now(self) -> None:
        if self._plan_task is not None and self._plan_task.isRunning():
            return
        paths = self._paths()
        if not paths:
            self.view.notify("Nothing to plan", "Add at least one input first.")
            return
        engine = self._engine()
        if engine is None:
            return
        self._sync_settings()
        self._remember()
        self._busy(True)
        task = PlanTask(self.view, engine, paths, without_ui_keys(self.settings),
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
        self._plan_key = (self._paths(), tuple(sorted(
            without_ui_keys(self.settings).items())))
        if self._start_when_planned:
            self._start_when_planned = False
            self._start_plan(plan)
            return
        self._show_plan(plan)

    def _specs(self, plan) -> list[dict]:
        specs = []
        for item in plan.items:
            specs.append({
                "engine": self.session.engine_id,
                "manifest": str(self.record.manifest_path) if self.record else "",
                "fingerprint": getattr(self.record, "fingerprint", ""),
                "source": str(item.source),
                "target": str(item.target),
                "size": int(item.size or 0),
                "note": item.note,
                "data": dict(item.data) if isinstance(item.data, Mapping) else {},
                "settings": dict(without_ui_keys(self.settings)),
            })
        return specs

    def _start_plan(self, plan) -> None:
        specs = self._specs(plan)
        if not specs:
            self._show_plan(plan)
            return
        self.view.start_job(f"{self.engine_name}: {len(specs)} items",
                            f"engine:{self.session.engine_id}", specs)
        self._remember()
        self.view.persist()
        self._plan = None
        self.view.close_sheet()

    def _show_plan(self, plan) -> None:
        content = self._plan_content(plan)
        actions = [("Close", self.view.close_sheet, False)]
        if plan.items:
            actions.append((f"Start {len(plan.items)} item"
                            f"{'s' if len(plan.items) != 1 else ''}",
                            lambda: self._start_plan(plan), True))
        self.view.show_sheet(
            "Plan preview",
            f"{len(plan.items)} outputs · {readable_size(plan.estimated_bytes)} input"
            if plan.items else "Nothing runnable — review the issues",
            content,
            "Nothing has been written yet. The script writes only when the job starts.",
            actions,
        )

    def _plan_content(self, plan) -> QWidget:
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
                text = issue.message if not issue.path else f"{Path(issue.path).name}: {issue.message}"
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
        for item in plan.items[:MAX_SHEET_ROWS]:
            row = QFrame()
            row.setObjectName("SheetRow")
            line = QHBoxLayout(row)
            line.setContentsMargins(10, 8, 10, 8)
            line.setSpacing(10)
            source = label(item.source.name, size=12, color=self.theme.text)
            source.setMinimumWidth(120)
            line.addWidget(source, 1)
            line.addWidget(label("→", size=12, color=self.theme.text_3))
            target = label(item.target.name, size=12, mono=True, color=self.theme.text_2)
            target.setMinimumWidth(120)
            target.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            line.addWidget(target, 1)
            note = label(item.note or "planned", size=10.5, color=self.theme.ok)
            note.setFixedWidth(90)
            note.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            line.addWidget(note)
            rows.addWidget(row)
        if len(plan.items) > MAX_SHEET_ROWS:
            rows.addWidget(label(f"… and {len(plan.items) - MAX_SHEET_ROWS} more outputs",
                                 size=11, color=self.theme.text_3))
        rows.addStretch(1)
        scroll.setWidget(body)
        column.addWidget(scroll, 1)

        if notes:
            column.addWidget(label(notes[0].message, size=11, color=self.theme.text_3,
                                   wrap=True))
        return page

    # -- reset / compact -------------------------------------------------
    def reset(self) -> None:
        if self.record is None:
            return
        self.settings = default_settings(self.record)
        self.view.remember(settings=dict(self.settings))
        self.view.rebuild_pane()

    def set_compact(self, compact: bool) -> None:
        if hasattr(self, "_head_frame"):
            self._head_frame.setFixedHeight(
                SIZES["session_head_compact" if compact else "session_head"])
