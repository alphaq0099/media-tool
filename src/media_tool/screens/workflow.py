"""Workflow: durable multi-step tool chains in the v2 shell.

Reuses the existing ``workflows.py`` backend (``workflow_snapshot``,
``check_flow``, SQLite ``"workflow"`` adapter) and ``workflow_preview.py`` pure
projection so nothing is duplicated and zero disk probing happens while editing.
"""
from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QMimeData, QSettings, Qt, Signal
from PySide6.QtGui import QDrag
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ..design import icons
from ..design.primitives import (
    Button,
    Chip,
    ElidedLabel,
    IconButton,
    RangeField,
    SelectField,
    TextField,
    label,
)
from ..design.shell import DropZone, Inspector, RunBar
from ..design.tokens import SIZES, Theme, qcolor
from ..domain import FileRecord
from ..planning import PlanRequest
from ..workflow_preview import process_name, project
from ..workflows import LABELS, check_flow, workflow_snapshot
from .base import ordered_selection, readable_size

if TYPE_CHECKING:  # pragma: no cover - typing only
    from ..sessions.window import SessionView

STEP_MIME = "application/x-media-tool-workflow-step"
RECIPES_KEY = "workflows/recipes"

TOOL_KEYS = ("images", "video", "audio", "documents", "archives", "rename")
TOOL_LABELS = ("Images", "Video", "Audio", "Documents", "Archive", "Rename")
TOOL_ICONS = {
    "images": "image",
    "video": "film",
    "audio": "play",
    "documents": "list",
    "archives": "archive",
    "rename": "sliders",
}

IMAGE_FORMATS = ("jpg", "png", "webp", "avif")
VIDEO_FORMATS = ("mp4", "mkv", "webm", "mov")
VIDEO_CODECS = ("h264", "hevc", "vp9")
AUDIO_ACTIONS = ("convert", "trim", "split", "join", "normalize", "volume", "tags")
AUDIO_FORMATS = ("mp3", "m4a", "flac", "wav", "opus")
DOC_TASKS = ("merge", "split", "extract", "reorder", "remove", "rotate",
             "images_pdf", "render", "optimize", "metadata", "text", "ocr", "office")
ARCHIVE_FORMATS = ("zip", "cbz", "7z")
ARCHIVE_LEVELS = (0, 1, 6, 9)
ARCHIVE_LEVEL_LABELS = ("Store (0)", "Fast (1)", "Balanced (6)", "Maximum (9)")
RENAME_STYLES = ("sequence", "clean", "random")
RENAME_STYLE_LABELS = ("Sequence", "Clean separators", "Random")


def _default_step(tool: str) -> dict[str, Any]:
    req = PlanRequest(operation=tool, keep_originals=True,
                      delete_permanently=False, collision="unique")
    data = asdict(req)
    if tool == "images":
        data["extension"] = "jpg"
        data["image_quality"] = 85
    elif tool == "video":
        data["extension"] = "mp4"
        data["video_codec"] = "h264"
        data["video_crf"] = 23
    elif tool == "audio":
        data["extension"] = "mp3"
        data["audio_action"] = "convert"
    elif tool == "documents":
        data["extension"] = "pdf"
        data["document_task"] = "optimize"
    elif tool == "archives":
        data["archive_format"] = "zip"
        data["archive_mode"] = "combined"
        data["archive_name"] = "Archive"
        data["archive_level"] = 6
    elif tool == "rename":
        data["rename_style"] = "sequence"
        data["prefix"] = "File_"
        data["start"] = 1
        data["padding"] = 4
    return {"label": LABELS.get(tool, tool.title()), "request": data}


def _step_summary(req: PlanRequest) -> str:
    op = req.operation
    if op == "images":
        resize = (f" · {req.resize_percent}%" if req.resize_mode == "percent"
                  else f" · {req.resize_width}×{req.resize_height}"
                  if req.resize_mode == "fit" else "")
        return f"{req.extension.upper()} · q{req.image_quality}{resize}"
    if op == "video":
        if req.video_action == "remux":
            return f"Remux → {req.extension.upper()}"
        return f"{req.extension.upper()} · {req.video_codec.upper()} · CRF {req.video_crf}"
    if op == "audio":
        return f"{req.audio_action.title()} → {req.extension.upper()}"
    if op == "documents":
        task = req.document_task.replace("_", " ").title()
        return f"{task} → {req.extension.upper()}"
    if op == "archives":
        mode = req.archive_name if req.archive_mode == "combined" else "per file"
        return f"{req.archive_format.upper()} · {mode} · L{req.archive_level}"
    if op == "rename":
        if req.rename_style == "sequence":
            return f"{req.prefix}{req.start:0{req.padding}d}…"
        return "Clean separators" if req.rename_style == "clean" else "Random names"
    return op


def _step_issue(steps: list[dict[str, Any]], index: int) -> str:
    """Return an error string only when step ``index`` itself breaks the chain."""
    if index == 0 and steps and steps[0]["request"]["operation"] == "rename":
        return "Start with a conversion or archive step. Rename can only change generated workflow files."
    if index > 0:
        try:
            check_flow(steps[:index])
        except ValueError:
            # An earlier step already failed; don't cascade its error onto later rows.
            return ""
    try:
        check_flow(steps[:index + 1])
        return ""
    except ValueError as err:
        return str(err)


class _StepRow(QFrame):
    selected = Signal(int)
    moveRequested = Signal(int, int)
    removeRequested = Signal(int)

    def __init__(
        self,
        theme: Theme,
        *,
        index: int,
        total: int,
        step: dict[str, Any],
        projection: dict[str, Any],
        active: bool,
        issue: str,
    ):
        super().__init__()
        self.theme = theme
        self.index = index
        self._active = active
        self._issue = issue
        self._drag_start = None
        self.setObjectName("WorkflowStepRow")
        self.setFixedHeight(68)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._apply_style()

        req = PlanRequest(**step["request"])
        op = req.operation

        row = QHBoxLayout(self)
        row.setContentsMargins(12, 0, 10, 0)
        row.setSpacing(10)

        # STEP column: drag grip + pipeline connector + number pill
        step_col = QWidget()
        step_col.setFixedWidth(68)
        step_box = QHBoxLayout(step_col)
        step_box.setContentsMargins(0, 0, 0, 0)
        step_box.setSpacing(6)

        grip = QLabel("⋮⋮")
        grip.setFixedWidth(14)
        grip.setAlignment(Qt.AlignmentFlag.AlignCenter)
        grip.setCursor(Qt.CursorShape.OpenHandCursor)
        grip.setToolTip("Drag to reorder step")
        grip.setStyleSheet(f"QLabel {{ color: {theme.text_3}; font-size: 13px; font-weight: 700; }}")
        grip.mousePressEvent = self._grip_press
        grip.mouseMoveEvent = self._grip_move
        step_box.addWidget(grip)

        pipe = QVBoxLayout()
        pipe.setContentsMargins(0, 0, 0, 0)
        pipe.setSpacing(0)
        top_stem = QFrame()
        top_stem.setFixedSize(2, 16)
        top_stem.setStyleSheet(
            f"QFrame {{ background: {theme.border_2 if index > 0 else 'transparent'}; }}"
        )
        badge = label(f"{index + 1:02d}", size=10.5, mono=True, weight=700,
                      color=theme.accent if active else theme.text_2)
        badge.setFixedSize(28, 24)
        badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        badge.setStyleSheet(
            f"QLabel {{ background: {theme.accent_soft if active else theme.surface_2}; "
            f"border: 1px solid {theme.accent_line if active else theme.border_2}; "
            f"border-radius: 6px; color: {theme.accent if active else theme.text_2}; "
            f"font-size: 10.5px; font-weight: 700; }}"
        )
        bot_stem = QFrame()
        bot_stem.setFixedSize(2, 16)
        bot_stem.setStyleSheet(
            f"QFrame {{ background: {theme.border_2 if index < total - 1 else 'transparent'}; }}"
        )
        pipe.addWidget(top_stem, 0, Qt.AlignmentFlag.AlignHCenter)
        pipe.addWidget(badge, 0, Qt.AlignmentFlag.AlignHCenter)
        pipe.addWidget(bot_stem, 0, Qt.AlignmentFlag.AlignHCenter)
        step_box.addLayout(pipe)
        row.addWidget(step_col)

        # OPERATION column: icon tile + title + mono summary
        op_box = QHBoxLayout()
        op_box.setContentsMargins(0, 0, 0, 0)
        op_box.setSpacing(10)
        icon_tile = QLabel()
        icon_tile.setFixedSize(34, 34)
        icon_tile.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icon_tile.setStyleSheet(
            f"QLabel {{ background: {theme.surface_2}; border: 1px solid {theme.border}; "
            f"border-radius: 8px; }}"
        )
        pm = icons.icon(TOOL_ICONS.get(op, "sliders"),
                        theme.accent if active else theme.text_2, 16).pixmap(16, 16)
        icon_tile.setPixmap(pm)
        op_box.addWidget(icon_tile)

        op_text = QVBoxLayout()
        op_text.setContentsMargins(0, 0, 0, 0)
        op_text.setSpacing(2)
        op_text.addWidget(ElidedLabel(process_name(req), theme, size=12.5,
                                      weight=600, color=theme.text))
        op_text.addWidget(ElidedLabel(_step_summary(req), theme, size=11,
                                      mono=True, color=theme.text_3))
        op_box.addLayout(op_text, 1)
        row.addLayout(op_box, 1)

        # INPUT -> OUTPUT column
        in_txt = str(projection.get("input") or "—").replace("\n", ", ")
        out_txt = str(projection.get("output") or "—").replace("\n", ", ")
        flow_lbl = ElidedLabel(f"{in_txt}  →  {out_txt}", theme, size=11,
                               mono=True, color=theme.text_2)
        flow_lbl.setFixedWidth(210)
        flow_lbl.setToolTip(f"Input: {in_txt}\nOutput: {out_txt}")
        row.addWidget(flow_lbl)

        # STATUS column
        status_wrap = QWidget()
        status_wrap.setFixedWidth(74)
        s_lay = QHBoxLayout(status_wrap)
        s_lay.setContentsMargins(0, 0, 0, 0)
        s_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
        if issue:
            dc = qcolor(theme.danger)
            pill = label("Issue", size=10.5, weight=650, color=theme.danger)
            pill.setStyleSheet(
                f"QLabel {{ background: rgba({dc.red()}, {dc.green()}, {dc.blue()}, 30); "
                f"border: 1px solid {theme.danger}; border-radius: 5px; "
                f"padding: 2px 7px; color: {theme.danger}; font-size: 10.5px; font-weight: 650; }}"
            )
            pill.setToolTip(issue)
        else:
            oc = qcolor(theme.ok)
            pill = label("Valid", size=10.5, weight=650, color=theme.ok)
            pill.setStyleSheet(
                f"QLabel {{ background: rgba({oc.red()}, {oc.green()}, {oc.blue()}, 26); "
                f"border: 1px solid rgba({oc.red()}, {oc.green()}, {oc.blue()}, 90); "
                f"border-radius: 5px; padding: 2px 7px; color: {theme.ok}; "
                f"font-size: 10.5px; font-weight: 650; }}"
            )
            pill.setToolTip("Step input matches the previous step's output")
        s_lay.addWidget(pill)
        row.addWidget(status_wrap)

        # ACTIONS column
        act_wrap = QWidget()
        act_wrap.setFixedWidth(84)
        acts = QHBoxLayout(act_wrap)
        acts.setContentsMargins(0, 0, 0, 0)
        acts.setSpacing(2)
        acts.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        up = Button(theme, "↑", variant="ghost", small=True)
        up.setFixedSize(24, 24)
        up.setEnabled(index > 0)
        up.setToolTip("Move step up")
        up.clicked.connect(lambda: self.moveRequested.emit(self.index, self.index - 1))
        down = Button(theme, "↓", variant="ghost", small=True)
        down.setFixedSize(24, 24)
        down.setEnabled(index < total - 1)
        down.setToolTip("Move step down")
        down.clicked.connect(lambda: self.moveRequested.emit(self.index, self.index + 1))
        rm = IconButton(theme, "x", size=12, box=24, tooltip="Remove step")
        rm.clicked.connect(lambda: self.removeRequested.emit(self.index))
        acts.addWidget(up)
        acts.addWidget(down)
        acts.addWidget(rm)
        row.addWidget(act_wrap)

    def _apply_style(self) -> None:
        if self._active:
            self.setStyleSheet(
                f"QFrame#WorkflowStepRow {{ background: {self.theme.accent_soft}; "
                f"border-bottom: 1px solid {self.theme.border_2}; }}"
            )
        else:
            self.setStyleSheet(
                f"QFrame#WorkflowStepRow {{ background: transparent; "
                f"border-bottom: 1px solid {self.theme.border}; }}"
                f"QFrame#WorkflowStepRow:hover {{ background: {self.theme.surface_2}; }}"
            )

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.selected.emit(self.index)
        super().mousePressEvent(event)

    def _grip_press(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_start = event.position().toPoint()

    def _grip_move(self, event) -> None:
        if self._drag_start is None or not (event.buttons() & Qt.MouseButton.LeftButton):
            return
        if (event.position().toPoint() - self._drag_start).manhattanLength() < 6:
            return
        self._drag_start = None
        drag = QDrag(self)
        mime = QMimeData()
        mime.setData(STEP_MIME, str(self.index).encode("utf-8"))
        drag.setMimeData(mime)
        drag.exec(Qt.DropAction.MoveAction)


class _PipelineTable(QFrame):
    stepSelected = Signal(int)
    stepMoved = Signal(int, int)
    stepRemoved = Signal(int)
    addStepRequested = Signal(str)

    def __init__(self, theme: Theme):
        super().__init__()
        self.theme = theme
        self.setObjectName("TableCard")
        self.setAcceptDrops(True)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Header row
        header = QFrame()
        header.setObjectName("TableHeader")
        header.setFixedHeight(32)
        h_row = QHBoxLayout(header)
        h_row.setContentsMargins(12, 0, 10, 0)
        h_row.setSpacing(10)
        h_step = label("STEP", size=10.5, weight=700, color=theme.text_3, spacing=0.6)
        h_step.setFixedWidth(68)
        h_row.addWidget(h_step)
        h_row.addWidget(label("OPERATION", size=10.5, weight=700,
                              color=theme.text_3, spacing=0.6), 1)
        h_flow = label("INPUT → OUTPUT", size=10.5, weight=700,
                       color=theme.text_3, spacing=0.6)
        h_flow.setFixedWidth(210)
        h_row.addWidget(h_flow)
        h_status = label("FLOW", size=10.5, weight=700, color=theme.text_3, spacing=0.6)
        h_status.setFixedWidth(74)
        h_status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        h_row.addWidget(h_status)
        h_act = label("ACTIONS", size=10.5, weight=700, color=theme.text_3, spacing=0.6)
        h_act.setFixedWidth(84)
        h_act.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        h_row.addWidget(h_act)
        root.addWidget(header)

        # Scrollable rows body
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._body = QWidget()
        self._body.setObjectName("TableBody")
        self._rows_layout = QVBoxLayout(self._body)
        self._rows_layout.setContentsMargins(0, 0, 0, 0)
        self._rows_layout.setSpacing(0)
        self._rows_layout.addStretch(1)
        self._scroll.setWidget(self._body)
        root.addWidget(self._scroll, 1)

        # Footer quick-add bar
        footer = QFrame()
        footer.setObjectName("WorkflowAddBar")
        footer.setFixedHeight(44)
        footer.setStyleSheet(
            f"QFrame#WorkflowAddBar {{ background: {theme.surface}; "
            f"border-top: 1px solid {theme.border}; "
            f"border-bottom-left-radius: 10px; border-bottom-right-radius: 10px; }}"
        )
        f_row = QHBoxLayout(footer)
        f_row.setContentsMargins(12, 0, 12, 0)
        f_row.setSpacing(6)
        f_row.addWidget(label("+ ADD STEP", size=10, weight=700,
                              color=theme.text_3, spacing=0.6))
        f_row.addSpacing(4)
        for key, title in zip(TOOL_KEYS, TOOL_LABELS):
            btn = Button(theme, title, icon=TOOL_ICONS[key], variant="ghost", small=True)
            btn.clicked.connect(lambda _c=False, k=key: self.addStepRequested.emit(k))
            f_row.addWidget(btn)
        f_row.addStretch(1)
        root.addWidget(footer)

        self._rows: list[_StepRow] = []

    def set_steps(
        self,
        steps: list[dict[str, Any]],
        inputs: list[dict[str, Any]],
        active_index: int,
    ) -> None:
        while self._rows_layout.count() > 1:
            entry = self._rows_layout.takeAt(0)
            w = entry.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()
        self._rows.clear()

        if not steps:
            empty = QWidget()
            e_lay = QVBoxLayout(empty)
            e_lay.setContentsMargins(24, 48, 24, 48)
            e_lay.setSpacing(6)
            e_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
            t = label("No workflow steps yet", size=13, weight=600, color=self.theme.text_2)
            t.setAlignment(Qt.AlignmentFlag.AlignCenter)
            s = label("Pick a tool below to chain your first step — outputs pass automatically to the next step.",
                      size=11.5, color=self.theme.text_3, wrap=True)
            s.setAlignment(Qt.AlignmentFlag.AlignCenter)
            e_lay.addWidget(t)
            e_lay.addWidget(s)
            self._rows_layout.insertWidget(0, empty)
            return

        projections = project(inputs, steps)
        for idx, step in enumerate(steps):
            proj = projections[idx] if idx < len(projections) else {}
            issue = _step_issue(steps, idx)
            row = _StepRow(
                self.theme,
                index=idx,
                total=len(steps),
                step=step,
                projection=proj,
                active=(idx == active_index),
                issue=issue,
            )
            row.selected.connect(self.stepSelected.emit)
            row.moveRequested.connect(self.stepMoved.emit)
            row.removeRequested.connect(self.stepRemoved.emit)
            self._rows.append(row)
            self._rows_layout.insertWidget(idx, row)

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if event.mimeData().hasFormat(STEP_MIME):
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event) -> None:  # noqa: N802
        if event.mimeData().hasFormat(STEP_MIME):
            event.acceptProposedAction()
            return
        super().dragMoveEvent(event)

    def dropEvent(self, event) -> None:  # noqa: N802
        if not event.mimeData().hasFormat(STEP_MIME):
            return super().dropEvent(event)
        try:
            src = int(bytes(event.mimeData().data(STEP_MIME)).decode("utf-8"))
        except ValueError:
            return
        if not (0 <= src < len(self._rows)):
            return
        drop_y = event.position().y() + self._scroll.verticalScrollBar().value() - 32
        target = len(self._rows) - 1
        for idx, row in enumerate(self._rows):
            if drop_y < row.geometry().center().y():
                target = idx
                break
        if src != target:
            self.stepMoved.emit(src, target)
        event.acceptProposedAction()


class WorkflowScreen(QWidget):
    """v2 durable workflow builder backed by ``workflows.py``."""

    def __init__(self, view: "SessionView"):
        super().__init__()
        self.view = view
        self.theme = view.shell.theme
        self.session = view.state
        self.settings = dict(self.session.settings)
        self._name = str(self.settings.get("workflow_name") or "My workflow")
        raw_steps = self.settings.get("workflow_steps")
        self._steps: list[dict[str, Any]] = (
            json.loads(json.dumps(raw_steps)) if isinstance(raw_steps, list) else []
        )
        self._active_step = 0 if self._steps else -1
        self._updating = True
        self._build()
        self._updating = False
        self._sync_step_editor()
        self._refresh()

    # -- construction ----------------------------------------------------
    def _build(self) -> None:
        self.setObjectName("WorkflowScreen")
        self.setAcceptDrops(True)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self._head())

        body = QWidget()
        h = QHBoxLayout(body)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(0)
        h.addWidget(self._canvas(), 1)
        self.inspector = self._inspector()
        h.addWidget(self.inspector)
        root.addWidget(body, 1)

        self.runbar = RunBar(
            self.theme,
            summary=self._summary(),
            estimate=self._estimate(),
            primary="Start workflow",
            secondary=None,
        )
        self.runbar.primary.clicked.connect(self.start)
        root.addWidget(self.runbar)

    def _head(self) -> QWidget:
        head = QFrame()
        head.setObjectName("SessionHead")
        head.setFixedHeight(SIZES["session_head"])
        self._head_frame = head
        row = QHBoxLayout(head)
        row.setContentsMargins(18, 0, 18, 0)
        row.setSpacing(12)
        row.addWidget(label("Workflow", size=13, color=self.theme.text_3, name="Crumb"))
        row.addWidget(label("/", size=13, color=self.theme.text_3, name="CrumbSep"))
        self.name_crumb = label(self._name, size=14.5, weight=600,
                                color=self.theme.text, name="CrumbStrong")
        row.addWidget(self.name_crumb)
        row.addStretch(1)
        self.files_chip = Chip(self.theme, "0 files", num="0 B", icon="sliders")
        row.addWidget(self.files_chip)
        self.recipes_btn = Button(self.theme, "Recipes", icon="list")
        self.recipes_btn.clicked.connect(self._show_recipes_menu)
        row.addWidget(self.recipes_btn)
        return head

    def _canvas(self) -> QWidget:
        canvas = QWidget()
        col = QVBoxLayout(canvas)
        col.setContentsMargins(16, 14, 16, 0)
        col.setSpacing(10)

        self.drop_zone = DropZone(
            self.theme,
            "Drop files for the workflow",
            "or browse — each step passes its verified outputs to the next",
            (
                Button(self.theme, "Add files", icon="plus"),
                IconButton(self.theme, "folder", box=32, tooltip="Add folder"),
            ),
        )
        btns = self.drop_zone.findChildren(Button)
        if btns:
            btns[0].clicked.connect(self.add_files)
        fbtns = self.drop_zone.findChildren(IconButton)
        if fbtns:
            fbtns[0].clicked.connect(self.add_folder)
        col.addWidget(self.drop_zone)

        list_head = QWidget()
        lh = QHBoxLayout(list_head)
        lh.setContentsMargins(0, 0, 0, 0)
        lh.setSpacing(8)
        lh.addWidget(label("PIPELINE", size=11, weight=700, name="ListTitle",
                           color=self.theme.text_3, spacing=0.6))
        self.steps_chip = Chip(self.theme, "steps", num="0", accent=True, num_first=True)
        lh.addWidget(self.steps_chip)
        lh.addStretch(1)
        self.flow_chip = Chip(self.theme, "Ready", icon="check")
        lh.addWidget(self.flow_chip)
        list_head.setFixedHeight(30)
        col.addWidget(list_head)

        self.pipeline = _PipelineTable(self.theme)
        self.pipeline.stepSelected.connect(self._select_step)
        self.pipeline.stepMoved.connect(self._move_step)
        self.pipeline.stepRemoved.connect(self._remove_step)
        self.pipeline.addStepRequested.connect(self._add_step)
        col.addWidget(self.pipeline, 1)
        col.addSpacing(14)
        return canvas

    def _inspector(self) -> Inspector:
        inspector = Inspector(self.theme)
        inspector.reset_button.clicked.connect(self.reset)

        wf = inspector.add_group("Workflow", slot="TASK")
        self.name_field = TextField(self.theme, "Name", value=self._name)
        self.name_field.edit.textChanged.connect(self._name_changed)
        wf.add(self.name_field)

        step = inspector.add_group("Step", slot="OPTIONS")
        self.step_group = step
        self.tool_select = SelectField(self.theme, "Tool", TOOL_LABELS, index=0)
        self.tool_select.select.currentIndexChanged.connect(self._step_tool_changed)
        step.add(self.tool_select)

        # Shared format / action / task selectors toggled per selected step tool
        self.img_format = SelectField(self.theme, "Format", tuple(f.upper() for f in IMAGE_FORMATS))
        self.img_format.select.currentIndexChanged.connect(self._step_field_changed)
        step.add(self.img_format)
        self.img_quality = RangeField(self.theme, "Quality", hint="85%", minimum=40, maximum=100, value=85)
        self.img_quality.slider.valueChanged.connect(self._step_field_changed)
        step.add(self.img_quality)

        self.vid_format = SelectField(self.theme, "Format", tuple(f.upper() for f in VIDEO_FORMATS))
        self.vid_format.select.currentIndexChanged.connect(self._step_field_changed)
        step.add(self.vid_format)
        self.vid_codec = SelectField(self.theme, "Codec", tuple(c.upper() for c in VIDEO_CODECS))
        self.vid_codec.select.currentIndexChanged.connect(self._step_field_changed)
        step.add(self.vid_codec)
        self.vid_crf = RangeField(self.theme, "CRF quality", hint="23", minimum=14, maximum=36, value=23)
        self.vid_crf.slider.valueChanged.connect(self._step_field_changed)
        step.add(self.vid_crf)

        self.aud_action = SelectField(self.theme, "Action", tuple(a.title() for a in AUDIO_ACTIONS))
        self.aud_action.select.currentIndexChanged.connect(self._step_field_changed)
        step.add(self.aud_action)
        self.aud_format = SelectField(self.theme, "Format", tuple(f.upper() for f in AUDIO_FORMATS))
        self.aud_format.select.currentIndexChanged.connect(self._step_field_changed)
        step.add(self.aud_format)

        self.doc_task = SelectField(
            self.theme, "Task", tuple(t.replace("_", " ").title() for t in DOC_TASKS))
        self.doc_task.select.currentIndexChanged.connect(self._step_field_changed)
        step.add(self.doc_task)
        self.doc_pages = TextField(self.theme, "Pages", value="", mono=True)
        self.doc_pages.edit.setPlaceholderText("All pages; e.g. 1, 3-5")
        self.doc_pages.edit.textChanged.connect(self._step_field_changed)
        step.add(self.doc_pages)

        self.arc_format = SelectField(self.theme, "Format", tuple(f.upper() for f in ARCHIVE_FORMATS))
        self.arc_format.select.currentIndexChanged.connect(self._step_field_changed)
        step.add(self.arc_format)
        self.arc_name = TextField(self.theme, "Archive name", value="Archive", mono=True)
        self.arc_name.edit.textChanged.connect(self._step_field_changed)
        step.add(self.arc_name)
        self.arc_level = SelectField(self.theme, "Level", ARCHIVE_LEVEL_LABELS, index=2)
        self.arc_level.select.currentIndexChanged.connect(self._step_field_changed)
        step.add(self.arc_level)

        self.ren_style = SelectField(self.theme, "Style", RENAME_STYLE_LABELS, index=0)
        self.ren_style.select.currentIndexChanged.connect(self._step_field_changed)
        step.add(self.ren_style)
        self.ren_prefix = TextField(self.theme, "Prefix", value="File_", mono=True)
        self.ren_prefix.edit.textChanged.connect(self._step_field_changed)
        step.add(self.ren_prefix)

        self.step_dest = TextField(self.theme, "Output folder", value="", mono=True)
        self.step_dest.edit.setPlaceholderText("Beside previous output")
        self.step_dest.edit.textChanged.connect(self._step_field_changed)
        step.add(self.step_dest)

        safety = inspector.add_group("Output", collapsed=False)
        safety.set_summary("Protected")
        safety.add(label(
            "Workflows always keep originals, use unique names, and verify "
            "each step's outputs with SHA-256 before passing them on.",
            size=10.5, color=self.theme.text_3, wrap=True))
        return inspector

    # -- persistence -----------------------------------------------------
    def _save_state(self) -> None:
        self.settings["workflow_name"] = self._name
        self.settings["workflow_steps"] = json.loads(json.dumps(self._steps))
        self.view.remember(settings=dict(self.settings))
        self.session = self.view.state

    # -- step management -------------------------------------------------
    def _add_step(self, tool: str) -> None:
        if len(self._steps) >= 20:
            self.view.notify("Step limit reached", "A workflow can contain up to 20 steps.")
            return
        self._steps.append(_default_step(tool))
        self._active_step = len(self._steps) - 1
        self._save_state()
        self._sync_step_editor()
        self._refresh()

    def _select_step(self, index: int) -> None:
        if 0 <= index < len(self._steps):
            self._active_step = index
            self._sync_step_editor()
            self._refresh()

    def _move_step(self, src: int, dst: int) -> None:
        if not (0 <= src < len(self._steps) and 0 <= dst < len(self._steps)) or src == dst:
            return
        item = self._steps.pop(src)
        self._steps.insert(dst, item)
        self._active_step = dst
        self._save_state()
        self._sync_step_editor()
        self._refresh()

    def _remove_step(self, index: int) -> None:
        if not (0 <= index < len(self._steps)):
            return
        self._steps.pop(index)
        if not self._steps:
            self._active_step = -1
        else:
            self._active_step = min(self._active_step, len(self._steps) - 1)
        self._save_state()
        self._sync_step_editor()
        self._refresh()

    def _name_changed(self, text: str) -> None:
        if self._updating:
            return
        self._name = text.strip() or "My workflow"
        self.name_crumb.setText(self._name)
        self._save_state()

    def _step_tool_changed(self, index: int) -> None:
        if self._updating or not (0 <= self._active_step < len(self._steps)):
            return
        tool = TOOL_KEYS[max(0, min(index, len(TOOL_KEYS) - 1))]
        self._steps[self._active_step] = _default_step(tool)
        self._save_state()
        self._sync_step_editor()
        self._refresh()

    def _step_field_changed(self, *_args) -> None:
        if self._updating or not (0 <= self._active_step < len(self._steps)):
            return
        step = self._steps[self._active_step]
        req = dict(step["request"])
        op = req.get("operation", "images")
        req["destination"] = self.step_dest.edit.text().strip()
        if op == "images":
            req["extension"] = IMAGE_FORMATS[self.img_format.select.currentIndex()]
            q = int(self.img_quality.slider.value())
            req["image_quality"] = q
            self.img_quality.set_hint(f"{q}%")
        elif op == "video":
            req["extension"] = VIDEO_FORMATS[self.vid_format.select.currentIndex()]
            req["video_codec"] = VIDEO_CODECS[self.vid_codec.select.currentIndex()]
            crf = int(self.vid_crf.slider.value())
            req["video_crf"] = crf
            self.vid_crf.set_hint(str(crf))
        elif op == "audio":
            req["audio_action"] = AUDIO_ACTIONS[self.aud_action.select.currentIndex()]
            req["extension"] = AUDIO_FORMATS[self.aud_format.select.currentIndex()]
        elif op == "documents":
            task = DOC_TASKS[self.doc_task.select.currentIndex()]
            req["document_task"] = task
            req["extension"] = "txt" if task == "text" else ("png" if task == "render" else "pdf")
            req["document_pages"] = self.doc_pages.edit.text().strip()
        elif op == "archives":
            req["archive_format"] = ARCHIVE_FORMATS[self.arc_format.select.currentIndex()]
            req["archive_name"] = self.arc_name.edit.text().strip() or "Archive"
            req["archive_level"] = ARCHIVE_LEVELS[self.arc_level.select.currentIndex()]
        elif op == "rename":
            req["rename_style"] = RENAME_STYLES[self.ren_style.select.currentIndex()]
            req["prefix"] = self.ren_prefix.edit.text() or "File_"
        step["request"] = req
        self._save_state()
        self._refresh()

    def _sync_step_editor(self) -> None:
        has = 0 <= self._active_step < len(self._steps)
        self.step_group.setVisible(has)
        if not has:
            return
        prev = self._updating
        self._updating = True
        try:
            req = self._steps[self._active_step]["request"]
            op = req.get("operation", "images")
            self.step_group.set_summary(f"#{self._active_step + 1:02d} · {LABELS.get(op, op)}")
            self.tool_select.select.setCurrentIndex(TOOL_KEYS.index(op) if op in TOOL_KEYS else 0)
            self.step_dest.edit.setText(str(req.get("destination") or ""))

            for w in (self.img_format, self.img_quality):
                w.setVisible(op == "images")
            for w in (self.vid_format, self.vid_codec, self.vid_crf):
                w.setVisible(op == "video")
            for w in (self.aud_action, self.aud_format):
                w.setVisible(op == "audio")
            for w in (self.doc_task, self.doc_pages):
                w.setVisible(op == "documents")
            for w in (self.arc_format, self.arc_name, self.arc_level):
                w.setVisible(op == "archives")
            for w in (self.ren_style, self.ren_prefix):
                w.setVisible(op == "rename")

            if op == "images":
                ext = req.get("extension", "jpg")
                self.img_format.select.setCurrentIndex(
                    IMAGE_FORMATS.index(ext) if ext in IMAGE_FORMATS else 0)
                q = int(req.get("image_quality", 85))
                self.img_quality.slider.setValue(q)
                self.img_quality.set_hint(f"{q}%")
            elif op == "video":
                ext = req.get("extension", "mp4")
                self.vid_format.select.setCurrentIndex(
                    VIDEO_FORMATS.index(ext) if ext in VIDEO_FORMATS else 0)
                codec = req.get("video_codec", "h264")
                self.vid_codec.select.setCurrentIndex(
                    VIDEO_CODECS.index(codec) if codec in VIDEO_CODECS else 0)
                crf = int(req.get("video_crf", 23))
                self.vid_crf.slider.setValue(crf)
                self.vid_crf.set_hint(str(crf))
            elif op == "audio":
                act = req.get("audio_action", "convert")
                self.aud_action.select.setCurrentIndex(
                    AUDIO_ACTIONS.index(act) if act in AUDIO_ACTIONS else 0)
                ext = req.get("extension", "mp3")
                self.aud_format.select.setCurrentIndex(
                    AUDIO_FORMATS.index(ext) if ext in AUDIO_FORMATS else 0)
            elif op == "documents":
                task = req.get("document_task", "optimize")
                self.doc_task.select.setCurrentIndex(
                    DOC_TASKS.index(task) if task in DOC_TASKS else 0)
                self.doc_pages.edit.setText(str(req.get("document_pages") or ""))
            elif op == "archives":
                fmt = req.get("archive_format", "zip")
                self.arc_format.select.setCurrentIndex(
                    ARCHIVE_FORMATS.index(fmt) if fmt in ARCHIVE_FORMATS else 0)
                self.arc_name.edit.setText(str(req.get("archive_name") or "Archive"))
                lvl = int(req.get("archive_level", 6))
                self.arc_level.select.setCurrentIndex(
                    ARCHIVE_LEVELS.index(lvl) if lvl in ARCHIVE_LEVELS else 2)
            elif op == "rename":
                st = req.get("rename_style", "sequence")
                self.ren_style.select.setCurrentIndex(
                    RENAME_STYLES.index(st) if st in RENAME_STYLES else 0)
                self.ren_prefix.edit.setText(str(req.get("prefix") or "File_"))
        finally:
            self._updating = prev

    # -- refresh / summary -----------------------------------------------
    def _inputs_data(self) -> list[dict[str, str]]:
        return [{"path": p, "name": Path(p).name or p} for p in self.session.inputs]

    def _refresh(self) -> None:
        paths = tuple(self.session.inputs)
        total = 0
        for p in paths:
            try:
                total += Path(p).stat().st_size
            except OSError:
                pass
        self.files_chip.set_values(f"{len(paths)} files", readable_size(total))
        self.steps_chip.set_values(num=str(len(self._steps)))
        self.pipeline.set_steps(self._steps, self._inputs_data(), self._active_step)

        issue = ""
        if self._steps:
            if self._steps[0]["request"]["operation"] == "rename":
                issue = "Start with a conversion or archive step. Rename can only change generated workflow files."
            else:
                try:
                    check_flow(self._steps)
                except ValueError as err:
                    issue = str(err)
        self.flow_chip.set_values("Check flow" if issue else ("Valid" if self._steps else "Empty"))
        self.flow_chip.setToolTip(issue or "Pipeline steps are compatible")
        self.runbar.set_summary(self._summary(), self._estimate())

    def _summary(self) -> tuple[tuple[str, str], ...]:
        n = len(self.session.inputs)
        s = len(self._steps)
        return (
            (f"{n} file{'s' if n != 1 else ''}", "strong"),
            ("→", "sep"),
            (f"{s} step{'s' if s != 1 else ''}", "strong"),
            ("·", "sep"),
            ("keep originals", "normal"),
            ("·", "sep"),
            ("unique names", "normal"),
        )

    def _estimate(self) -> str:
        total = 0
        for p in self.session.inputs:
            try:
                total += Path(p).stat().st_size
            except OSError:
                pass
        return f"{readable_size(total)} in" if total else "add files"

    # -- inputs ----------------------------------------------------------
    def add_files(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(self, "Add workflow inputs", "")
        if paths:
            self.view.add_paths(paths)
            self.session = self.view.state
            self._refresh()

    def add_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Add folder for workflow")
        if folder:
            self.view.add_paths([folder])
            self.session = self.view.state
            self._refresh()

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:  # noqa: N802
        paths = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
        if paths:
            self.view.add_paths(paths)
            self.session = self.view.state
            self._refresh()
            event.acceptProposedAction()

    def refresh(self) -> None:
        self.session = self.view.state
        self._refresh()

    # -- recipes ---------------------------------------------------------
    def _load_recipes(self) -> dict[str, list[dict[str, Any]]]:
        raw = QSettings("MediaTool", "MediaTool").value(RECIPES_KEY, "{}")
        try:
            data = json.loads(str(raw))
            return data if isinstance(data, dict) else {}
        except (TypeError, ValueError):
            return {}

    def _save_recipes(self, recipes: dict[str, list[dict[str, Any]]]) -> None:
        QSettings("MediaTool", "MediaTool").setValue(RECIPES_KEY, json.dumps(recipes))

    def _show_recipes_menu(self) -> None:
        menu = QMenu(self)
        menu.addAction("New workflow", self.reset)
        menu.addAction("Save current as recipe", self._save_recipe)
        recipes = self._load_recipes()
        if recipes:
            menu.addSeparator()
            load_menu = menu.addMenu("Load recipe")
            for name in sorted(recipes):
                load_menu.addAction(name, lambda _c=False, n=name: self._apply_recipe(n))
            del_menu = menu.addMenu("Delete recipe")
            for name in sorted(recipes):
                del_menu.addAction(name, lambda _c=False, n=name: self._delete_recipe(n))
        menu.exec(self.recipes_btn.mapToGlobal(self.recipes_btn.rect().bottomLeft()))

    def _save_recipe(self) -> None:
        if not self._steps:
            self.view.notify("Nothing to save", "Add at least one step before saving a recipe.")
            return
        recipes = self._load_recipes()
        recipes[self._name] = json.loads(json.dumps(self._steps))
        self._save_recipes(recipes)
        self.view.notify("Recipe saved", f"Saved '{self._name}' ({len(self._steps)} steps).")

    def _apply_recipe(self, name: str) -> None:
        recipes = self._load_recipes()
        steps = recipes.get(name)
        if not isinstance(steps, list):
            return
        self._name = name
        self._steps = json.loads(json.dumps(steps))
        self._active_step = 0 if self._steps else -1
        self._updating = True
        self.name_field.edit.setText(name)
        self.name_crumb.setText(name)
        self._updating = False
        self._save_state()
        self._sync_step_editor()
        self._refresh()

    def _delete_recipe(self, name: str) -> None:
        recipes = self._load_recipes()
        if recipes.pop(name, None) is not None:
            self._save_recipes(recipes)

    # -- run -------------------------------------------------------------
    def start(self, *_args) -> None:
        if not self._steps:
            self.view.notify("No steps added", "Add at least one step to the pipeline.")
            return
        if not self.session.inputs:
            self.view.notify("No input files", "Add files to run this workflow on.")
            return
        try:
            records = [FileRecord.from_path(p) for p in self.session.inputs]
            specs = workflow_snapshot(records, self._steps)
        except Exception as err:
            self.view.notify("Workflow cannot start", str(err))
            return
        title = f"{self._name} ({len(specs)} step{'s' if len(specs) != 1 else ''})"
        self.view.start_job(title, "workflow", specs)
        self.view.persist()

    def reset(self) -> None:
        self._name = "My workflow"
        self._steps = []
        self._active_step = -1
        self._updating = True
        self.name_field.edit.setText(self._name)
        self.name_crumb.setText(self._name)
        self._updating = False
        self._save_state()
        self._sync_step_editor()
        self._refresh()

    def set_compact(self, compact: bool) -> None:
        if hasattr(self, "_head_frame"):
            self._head_frame.setFixedHeight(
                SIZES["session_head_compact" if compact else "session_head"])
        if hasattr(self, "drop_zone"):
            self.drop_zone.set_compact(compact)

    def theme_changed(self, theme: Theme) -> None:
        self.theme = theme
        if hasattr(self, "pipeline"):
            self.pipeline.theme = theme
            self._refresh()
