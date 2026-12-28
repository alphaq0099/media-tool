"""Images: the first real engine screen.

The layout follows the prototype (head, canvas, inspector, run bar) while the
controls map one-to-one onto the Images manifest. Planning runs through the
wrapped engine adapter, so the preview the sheet shows and the job the lane
runs are the same frozen specifications.
"""
from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ..design.primitives import (
    Button,
    Chip,
    IconButton,
    RangeField,
    Segmented,
    SelectField,
    SwitchRow,
    TextField,
    label,
)
from ..design.settings import FieldSlot, set_available
from ..design.shell import DropZone, FileTable, Inspector, RunBar
from ..design.tokens import SIZES
from .base import (
    IMAGE_FILTER,
    IMAGE_SUFFIXES,
    PlanTask,
    image_dimensions,
    ordered_selection,
    readable_size,
    without_ui_keys,
)

if TYPE_CHECKING:  # pragma: no cover - typing only
    from ..sessions.window import SessionView


DEFAULTS: dict[str, Any] = {
    "destination": "",
    "extension": "webp",
    "image_quality": 85,
    "metadata": "preserve",
    "alpha_background": "#ffffff",
    "resize_mode": "none",
    "resize_width": 2560,
    "resize_height": 2560,
    "resize_percent": 50,
    "resize_aspect": True,
    "resize_no_upscale": True,
    "keep_originals": True,
    "delete_permanently": False,
    "collision": "unique",
}

EXTENSIONS = ("webp", "jpg", "png")
EXTENSION_LABELS = ("WebP", "JPEG", "PNG")
MODES = ("none", "dimensions", "percent")
MODE_LABELS = ("Keep original", "Fit within", "Percent")
FORMAT_NAMES = {"webp": "WebP", "jpg": "JPEG", "png": "PNG"}
MAX_SHEET_ROWS = 300
MAX_DIMENSION_READS = 400


def _whole(text: str, default: int) -> int:
    try:
        return int(str(text).strip())
    except (TypeError, ValueError):
        return default


class ImagesScreen(QWidget):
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
        self._filter = 0
        self._plan: Any = None
        self._plan_task: PlanTask | None = None
        self._start_when_planned = False
        self._dimension_cache: dict[str, str] = {}
        self._build()

    # -- construction ----------------------------------------------------
    def _build(self) -> None:
        self.setObjectName("ImagesScreen")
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
            primary="Start convert",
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
        row.addWidget(label("Images", size=13, color=self.theme.text_3, name="Crumb"))
        row.addWidget(label("/", size=13, color=self.theme.text_3, name="CrumbSep"))
        row.addWidget(label("Convert", size=14.5, weight=600, color=self.theme.text,
                            name="CrumbStrong"))
        row.addStretch(1)
        self.files_chip = Chip(self.theme, "0 files", num="0 B", icon="folder")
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
        self._canvas_column = column

        self.drop_zone = DropZone(
            self.theme,
            "Drop images here",
            "or browse — PNG, JPG, WebP, BMP, TIFF · folders are scanned",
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
        self.selected_chip = Chip(self.theme, "selected", num="0", accent=True, num_first=True)
        head_row.addWidget(self.selected_chip)
        head_row.addStretch(1)
        self.filter_tabs = Segmented(
            self.theme, ("All", "Images", "Issues"), on_change=self._filter_changed)
        head_row.addWidget(self.filter_tabs)
        list_view = IconButton(self.theme, "list", size=14, tooltip="List view")
        list_view.setEnabled(False)
        head_row.addWidget(list_view)
        grid_view = IconButton(self.theme, "grid", size=14, tooltip="Grid view arrives later")
        grid_view.setEnabled(False)
        head_row.addWidget(grid_view)
        list_head.setFixedHeight(30)
        column.addWidget(list_head)

        self.table = FileTable(self.theme, ("File", "Size", "Dimensions"), ())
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
        foot_row.addWidget(label("Output →", size=11.5, name="ListFoot", color=self.theme.text_3))
        self.output_label = label("", size=11.5, mono=True, name="MonoValue",
                                  color=self.theme.text_2)
        foot_row.addWidget(self.output_label)
        column.addWidget(foot)
        return canvas

    def _inspector(self) -> Inspector:
        inspector = Inspector(self.theme)
        inspector.reset_button.clicked.connect(self.reset)

        fmt = inspector.add_group("Format")
        self.format_group = fmt
        self.format_seg = Segmented(
            self.theme, EXTENSION_LABELS,
            index=EXTENSIONS.index(str(self.settings.get("extension", "webp"))),
            full=True, on_change=lambda _index: self._changed())
        fmt.add(self.format_seg)
        self.quality = RangeField(
            self.theme, "Quality", hint="visually lossless", minimum=40, maximum=100,
            value=int(self.settings.get("image_quality", 85)))
        self.quality.slider.valueChanged.connect(self._changed)
        fmt.add(self.quality)

        resize = inspector.add_group("Resize")
        self.resize_group = resize
        mode = str(self.settings.get("resize_mode", "none"))
        self.mode = SelectField(
            self.theme, "Size", MODE_LABELS,
            index=MODES.index(mode) if mode in MODES else 0,
            hint="how to scale")
        self.mode.select.currentIndexChanged.connect(self._mode_changed)
        resize.add(self.mode)
        self.fit = TextField(
            self.theme, "Fit within",
            value=str(self.settings.get("resize_width", 2560)), mono=True, suffix="px")
        self.fit.edit.textChanged.connect(self._changed)
        self.scale = TextField(
            self.theme, "Scale", value=str(self.settings.get("resize_percent", 50)),
            mono=True, suffix="%")
        self.scale.edit.textChanged.connect(self._changed)
        # Fit within and Scale are the same 1-of-N control. One fixed slot
        # reserves the tallest shape, so choosing Percent does not move the
        # switches below it.
        self.size_slot = FieldSlot()
        self.size_slot.hold(self.fit, self.scale)
        resize.add(self.size_slot)
        self.no_upscale = SwitchRow(
            self.theme, "Don’t enlarge", note="Keep originals smaller than the limit",
            checked=bool(self.settings.get("resize_no_upscale", True)))
        self.no_upscale.switch.toggled.connect(self._changed)
        resize.add(self.no_upscale, gap=0)
        self.aspect = SwitchRow(
            self.theme, "Preserve aspect ratio",
            checked=bool(self.settings.get("resize_aspect", True)))
        self.aspect.switch.toggled.connect(self._changed)
        resize.add(self.aspect, gap=2)

        metadata = inspector.add_group("Metadata")
        self.metadata_group = metadata
        keep = str(self.settings.get("metadata", "preserve")) == "preserve"
        self.keep_exif = SwitchRow(
            self.theme, "Keep EXIF and DPI",
            note="Orientation is always normalised",
            checked=keep)
        self.keep_exif.switch.toggled.connect(self._metadata_changed)
        metadata.add(self.keep_exif, gap=0)
        self.keep_profile = SwitchRow(
            self.theme, "Keep color profile", note="Requires metadata above", checked=keep)
        self.keep_profile.switch.toggled.connect(self._changed)
        metadata.add(self.keep_profile, gap=2)

        output = inspector.add_group("Output")
        self.output_group = output
        self.destination = TextField(
            self.theme, "Destination", value=str(self.settings.get("destination", "")),
            mono=True)
        self.destination.edit.setPlaceholderText("Beside each source")
        self.destination.edit.textChanged.connect(self._changed)
        output.add(self.destination)
        browse = Button(self.theme, "Browse folder…", variant="ghost", small=True)
        browse.clicked.connect(self.browse_destination)
        output.add(browse)
        self.delete_original = SwitchRow(
            self.theme, "Delete original",
            note="After each converted file is verified and saved",
            checked=not bool(self.settings.get("keep_originals", True)))
        self.delete_original.switch.toggled.connect(self._delete_changed)
        output.add(self.delete_original, gap=0)
        self.delete_permanently = SwitchRow(
            self.theme, "Delete permanently",
            note="Skips the Recycle Bin; the converted file becomes the only copy",
            checked=bool(self.settings.get("delete_permanently", False)))
        self.delete_permanently.switch.toggled.connect(self._changed)
        output.add(self.delete_permanently)
        self.delete_permanently.setVisible(
            self.delete_original.switch.isChecked())
        self.unique = SwitchRow(
            self.theme, "Unique name on conflict",
            note="Never overwrite an existing file",
            checked=str(self.settings.get("collision", "unique")) == "unique")
        self.unique.switch.toggled.connect(self._changed)
        output.add(self.unique, gap=2)

        advanced = inspector.add_group("Advanced", collapsed=True)
        self.advanced_group = advanced
        self.background = TextField(
            self.theme, "JPEG background", value=str(self.settings.get("alpha_background",
                                                                    "#ffffff")),
            mono=True)
        self.background.edit.textChanged.connect(self._changed)
        advanced.add(self.background, gap=2)
        advanced.set_summary("1 option")

        self._mode_changed()
        return inspector

    # -- state -----------------------------------------------------------
    def _paths(self) -> tuple[str, ...]:
        return tuple(self.session.inputs)

    def _plan_paths(self) -> tuple[str, ...]:
        return tuple(path for path in self._paths() if path in self._selected)

    def _supported(self, path: str) -> bool:
        return Path(path).suffix.casefold() in IMAGE_SUFFIXES

    def _detail(self, path: Path) -> str:
        key = str(path)
        if key not in self._dimension_cache:
            self._dimension_cache[key] = image_dimensions(path)
        return self._dimension_cache[key]

    def _ui_settings(self) -> dict[str, Any]:
        extension = EXTENSIONS[max(0, min(2, self.format_seg.current()))]
        mode = MODES[max(0, min(2, self.mode.select.currentIndex()))]
        fit = _whole(self.fit.edit.text(), 2560)
        return {
            "destination": self.destination.edit.text().strip(),
            "extension": extension,
            "image_quality": int(self.quality.slider.value()),
            "metadata": ("preserve" if self.keep_exif.switch.isChecked()
                         and self.keep_profile.switch.isChecked() else "remove"),
            "alpha_background": self.background.edit.text().strip() or "#ffffff",
            "resize_mode": mode,
            "resize_width": fit,
            "resize_height": fit,
            "resize_percent": _whole(self.scale.edit.text(), 50),
            "resize_aspect": self.aspect.switch.isChecked(),
            "resize_no_upscale": self.no_upscale.switch.isChecked(),
            "keep_originals": not self.delete_original.switch.isChecked(),
            "delete_permanently": (self.delete_original.switch.isChecked()
                                   and self.delete_permanently.switch.isChecked()),
            "collision": "unique" if self.unique.switch.isChecked() else "skip",
        }

    def _remember(self, **changes: Any) -> None:
        self.view.remember(**changes)
        self.session = self.view.state

    def _selection(self) -> tuple[str, ...]:
        return ordered_selection(self._selected, self.view.state.inputs)

    def _sync_settings(self) -> None:
        self.settings.update(self._ui_settings())
        self.settings["_selection_known"] = True
        self._remember(settings=dict(self.settings), selected=self._selection())

    def _delete_changed(self, checked: bool) -> None:
        if not checked:
            self.delete_permanently.switch.setChecked(False)
        self.delete_permanently.setVisible(bool(checked))
        self._changed()

    def _changed(self, *_args) -> None:
        if not hasattr(self, "destination"):
            return
        if hasattr(self, "delete_permanently"):
            self.delete_permanently.setVisible(self.delete_original.switch.isChecked())
        self._sync_settings()
        self._sync_summaries()
        self._update_summary()

    def _sync_summaries(self) -> None:
        if not hasattr(self, "format_group"):
            return
        index = max(0, self.format_seg.current())
        self.format_group.set_summary(
            f"{EXTENSION_LABELS[index]} · {self.quality.slider.value()}")
        mode = MODES[max(0, min(2, self.mode.select.currentIndex()))]
        self.resize_group.set_summary(
            {"none": "Keep original", "dimensions": "Fit within",
             "percent": "Percent"}[mode])
        keeping = (self.keep_exif.switch.isChecked()
                   and self.keep_profile.switch.isChecked())
        self.metadata_group.set_summary("Preserve" if keeping else "Strip")
        destination = self.destination.edit.text().strip()
        self.output_group.set_summary(
            destination or "Beside each source")

    def _metadata_changed(self, _value: bool) -> None:
        # Keep EXIF is the parent switch; the colour-profile row stays mounted
        # but disables when there is no EXIF block to preserve.
        keeping = self.keep_exif.switch.isChecked()
        if not keeping:
            self.keep_profile.switch.setChecked(False)
        set_available(self.keep_profile, keeping, "Keep EXIF first")
        self._changed()

    def _mode_changed(self, *_args) -> None:
        mode = MODES[max(0, min(2, self.mode.select.currentIndex()))]
        from contextlib import nullcontext
        inspector = getattr(self, "inspector", None)
        context = (inspector.anchor_scroll(self.mode)
                   if inspector is not None else nullcontext())
        with context:
            self.size_slot.reveal(
                self.fit if mode == "dimensions" else
                self.scale if mode == "percent" else None)
            set_available(self.fit, mode == "dimensions", "Fit within only")
            set_available(self.scale, mode == "percent", "Percent only")
            set_available(
                self.no_upscale, mode != "none", "Nothing is being resized")
            set_available(
                self.aspect, mode == "dimensions", "Fit within only")
        self._changed()

    # -- rows ------------------------------------------------------------
    def _refresh(self) -> None:
        paths = self._paths()
        self._shown = paths
        known = set(paths)
        self._selected &= known
        rows = []
        ready = issues = 0
        total = 0
        reads = 0
        for path in paths:
            item = Path(path)
            try:
                size = item.stat().st_size
                exists = True
            except OSError:
                size = 0
                exists = False
            total += size
            supported = exists and self._supported(path)
            if supported:
                ready += 1
            else:
                issues += 1
            if self._filter == 1 and not supported:
                continue
            if self._filter == 2 and supported:
                continue
            detail = "—"
            if supported:
                cached = str(item) in self._dimension_cache
                if cached or reads < MAX_DIMENSION_READS:
                    detail = self._detail(item)
                    if not cached:
                        reads += 1
            note = "" if supported else ("· missing" if not exists else "· unsupported here")
            rows.append(dict(
                name=item.name or path,
                extension=(item.suffix.lstrip(".") or "file")[:5],
                size=readable_size(size) if exists else "—",
                detail=detail,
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
            self.attention_label.setText("add images to begin")
        else:
            self.attention_label.setText(
                f"{issues} need attention" if issues else "all supported")
        self.separator_label.setVisible(bool(issues))
        self.output_label.setText(self.settings.get("destination") or "Beside each source")
        self._update_summary()

    def _summary(self) -> tuple[tuple[str, str], ...]:
        count = len(self._selected)
        settings = self._ui_settings() if hasattr(self, "destination") else self.settings
        fmt = FORMAT_NAMES.get(str(settings.get("extension")), "WebP")
        quality = int(settings.get("image_quality", 85))
        mode = str(settings.get("resize_mode", "none"))
        if mode == "dimensions":
            size = f"fit {int(settings.get('resize_width', 2560))} px"
        elif mode == "percent":
            size = f"{int(settings.get('resize_percent', 50))}%"
        else:
            size = "original size"
        keep = ("keep originals" if settings.get("keep_originals")
                else "delete permanently" if settings.get("delete_permanently")
                else "recycle originals")
        return (
            (f"{count} file{'s' if count != 1 else ''}", "strong"),
            ("→", "sep"),
            (f"{fmt} · quality {quality} · {size}", "normal"),
            ("·", "sep"),
            (keep, "normal"),
        )

    def _estimate(self) -> str:
        total = 0
        for path in self._plan_paths():
            try:
                total += Path(path).stat().st_size
            except OSError:
                pass
        return f"{readable_size(total)} in" if total else "nothing selected"

    def _update_summary(self) -> None:
        if hasattr(self, "runbar"):
            self.runbar.set_summary(self._summary(), self._estimate())

    def _filter_changed(self, index: int) -> None:
        self._filter = index
        self._refresh()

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
            self, "Add images", "", IMAGE_FILTER)
        if paths:
            self._add(paths)

    def add_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Add a folder of images")
        if folder:
            self._add([folder])

    def _add(self, paths) -> None:
        self.view.add_paths(paths)
        for path in paths:
            if Path(path).is_file():
                self._selected.add(path)
        self.settings["_selection_known"] = True
        self._remember(selected=self._selection(), settings=dict(self.settings))
        self._refresh()

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:  # noqa: N802
        paths = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
        if paths:
            self._add(paths)
            event.acceptProposedAction()

    def browse_destination(self) -> None:
        current = self.destination.edit.text().strip()
        folder = QFileDialog.getExistingDirectory(self, "Output folder", current)
        if folder:
            self.destination.edit.setText(folder)

    def refresh(self) -> None:
        """Called when another part of the session (a scan) changed the inputs."""
        self.session = self.view.state
        paths = tuple(self.session.inputs)
        if paths != getattr(self, "_shown", ()):
            previous = set(getattr(self, "_shown", ()))
            if not (previous - set(paths)):
                # Pure additions (a dropped file, a scanned folder) are selected
                # by default; a removal must never re-select what is left.
                self._selected.update(path for path in paths if path not in previous)
            self._selected &= set(paths)
            self._refresh()

    # -- planning --------------------------------------------------------
    def _engine(self):
        loader = getattr(self.view.shell, "engine_loader", None)
        if loader is None:
            self.view.notify(
                "Images engine unavailable",
                "This window was started without an engine registry. Launch Media Tool "
                "normally to convert images.",
            )
            return None
        try:
            return loader.get("images")
        except Exception as error:
            self.view.notify("Images engine unavailable", str(error))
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
            without_ui_keys(self.settings).items())))

    def _plan_now(self) -> None:
        if self._plan_task is not None and self._plan_task.isRunning():
            return
        paths = self._plan_paths()
        if not paths:
            self.view.notify("Nothing to plan",
                             "Add images or a folder, and keep at least one selected.")
            return
        engine = self._engine()
        if engine is None:
            return
        self._sync_settings()
        self._busy(True)
        task = PlanTask(self.view, engine, paths,
                        without_ui_keys(self.settings), self.view.shell.store.directory)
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
        self._plan_key = (self._plan_paths(), tuple(sorted(
            without_ui_keys(self.settings).items())))
        if self._start_when_planned:
            self._start_when_planned = False
            self._start_plan(plan)
            return
        self._show_plan(plan)

    def _specs(self, plan) -> list[dict]:
        specs = []
        for item in plan.items:
            data = item.data if isinstance(item.data, dict) else {}
            spec = data.get("spec")
            if isinstance(spec, dict):
                specs.append(dict(spec))
        return specs

    def _start_plan(self, plan, *, confirmed: bool = False) -> None:
        specs = self._specs(plan)
        if not specs:
            self._show_plan(plan)
            return
        if (not confirmed
                and not self.settings.get("keep_originals", True)
                and self.settings.get("delete_permanently", False)):
            self.view.show_sheet(
                "Delete originals permanently?",
                f"{len(specs)} source file{'s' if len(specs) != 1 else ''} will bypass the Recycle Bin",
                label(
                    "Verified original images will be deleted permanently after conversion. "
                    "This cannot be undone.",
                    size=12, color=self.theme.text_2, wrap=True,
                ),
                "Turn off Delete permanently to keep a Recycle Bin copy instead.",
                [("Cancel", self.view.close_sheet, False),
                 ("Start & delete permanently",
                  lambda: self._start_plan(plan, confirmed=True), True)],
            )
            return
        extension = str(self.settings.get("extension", "webp")).upper()
        title = f"{len(specs)} images → {extension}"
        self.view.start_job(title, "images", specs)
        self._remember(plan_summary=plan.summary)
        self.view.persist()
        self._plan = None
        self.view.close_sheet()

    # -- preview sheet ---------------------------------------------------
    def _show_plan(self, plan) -> None:
        specs = self._specs(plan)
        content = self._plan_content(plan)
        actions = [("Close", self.view.close_sheet, False)]
        if specs:
            actions.append((f"Start {len(specs)} conversion"
                            f"{'s' if len(specs) != 1 else ''}",
                            lambda: self._start_plan(plan), True))
        self.view.show_sheet(
            "Plan preview",
            f"{len(specs)} outputs · {readable_size(plan.estimated_bytes)} input"
            if specs else "Nothing runnable — review the issues",
            content,
            "Nothing has been written yet. The plan is frozen for this run.",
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
                text = issue.message if not issue.path else f"{issue.path.name}: {issue.message}"
                line = label(text, size=11.5, color=self.theme.danger, wrap=True)
                rows.addWidget(line)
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
            note = label("planned", size=10.5, color=self.theme.ok)
            note.setFixedWidth(58)
            note.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            line.addWidget(note)
            if item.note:
                row.setToolTip(item.note)
            rows.addWidget(row)
        if len(plan.items) > MAX_SHEET_ROWS:
            rows.addWidget(label(f"… and {len(plan.items) - MAX_SHEET_ROWS} more outputs",
                                 size=11, color=self.theme.text_3))
        rows.addStretch(1)
        scroll.setWidget(body)
        column.addWidget(scroll, 1)

        if notes:
            first = notes[0].message
            note = label(first, size=11, color=self.theme.text_3, wrap=True)
            column.addWidget(note)
        return page

    # -- reset / compact -------------------------------------------------
    def reset(self) -> None:
        self.settings = dict(DEFAULTS)
        self.settings["_selection_known"] = True
        self.view.remember(settings=dict(DEFAULTS), selected=self._selection())
        self.view.rebuild_pane()

    def set_compact(self, compact: bool) -> None:
        if hasattr(self, "_head_frame"):
            self._head_frame.setFixedHeight(
                SIZES["session_head_compact" if compact else "session_head"])
        if hasattr(self, "drop_zone"):
            self.drop_zone.set_compact(compact)
            self.drop_zone.set_subtitle(
                "or browse — PNG, JPG, WebP, BMP, TIFF" if compact else
                "or browse — PNG, JPG, WebP, BMP, TIFF · folders are scanned")

    def theme_changed(self, theme) -> None:
        """The pane is rebuilt on a theme switch; this hook exists for parity."""
        return None
