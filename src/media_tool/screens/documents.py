"""Documents: the fourth real engine screen.

The layout follows Images, Video and Audio (head, canvas, inspector, run bar).
The legacy Documents form swapped whole field groups per task; this screen keeps
every control mounted and hides only what the current task cannot use, so a
draft survives changing task and changing back.

Two engine-only rules are applied at the planning boundary instead of editing
the visible controls, exactly as the legacy form's ``options()`` did:

* metadata and password policies fall back to "keep" for tasks that produce a
  PDF from something else (images, renders, text, OCR, Office), because the
  planner rejects those combinations;
* merge order is the input table's order, so the forms never need a separate
  reorder dialog while the tab keeps the order the user arranged.

Passwords never enter the session settings. The fields remember a random
handle from ``private_values``; only that handle is stored, and the field is
blank after a rebuild (the handle still resolves for this process). A saved tab
whose handle expired fails validation with the engine's own "re-enter the
password" message.
"""
from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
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
    TextAreaField,
    TextField,
    label,
)
from ..design.settings import set_available
from ..design.shell import DropZone, FileTable, Inspector, RunBar
from ..design.tokens import SIZES
from ..private_values import forget, remember
from .base import (
    DOCUMENT_FILTER,
    IMAGE_SUFFIXES,
    OFFICE_SUFFIXES,
    PlanTask,
    ordered_selection,
    readable_size,
    without_ui_keys,
)

if TYPE_CHECKING:  # pragma: no cover - typing only
    from ..sessions.window import SessionView


DEFAULTS: dict[str, Any] = {
    "destination": "",
    "extension": "pdf",
    "document_task": "merge",
    "collision": "unique",
    "document_pages": "",
    "document_split_mode": "pages",
    "document_ranges": "",
    "document_rotation": 90,
    "document_dpi": 150,
    "document_quality": 85,
    "document_paper": "a4",
    "document_margin": 10.0,
    "document_metadata_mode": "keep",
    "document_title": "",
    "document_author": "",
    "document_subject": "",
    "document_keywords": "",
    "document_protection": "keep",
    "document_input_secret": "",
    "document_output_secret": "",
    "document_downsample": False,
    "document_compression": "lossless",
    "document_image_dpi": 150,
    "document_language": "eng",
    "keep_originals": True,
}

TASKS = ("render", "images_pdf",
         "merge", "split", "extract", "reorder", "remove", "rotate",
         "optimize", "metadata", "protect",
         "text",
         "ocr", "office")
TASK_LABELS = (
    "PDF to images",
    "Images to PDF",
    "Merge PDFs",
    "Split a PDF",
    "Extract pages",
    "Reorder pages",
    "Remove pages",
    "Rotate pages",
    "Optimize PDF",
    "Edit metadata",
    "Password / protect",
    "Extract text",
    "OCR to searchable PDF",
    "Office to PDF",
)
TASK_CRUMBS = (
    "PDF to images", "Images to PDF",
    "Merge", "Split", "Extract", "Reorder", "Remove", "Rotate",
    "Optimize", "Metadata", "Protect",
    "Extract text",
    "OCR", "Office to PDF",
)
TASK_VERBS = (
    "render", "PDF",
    "merge", "split", "extract", "reorder", "remove", "rotate",
    "optimize", "metadata", "protect",
    "text",
    "OCR", "convert",
)
TASK_INDEX = {task: index for index, task in enumerate(TASKS)}

FORMAT_BY_TASK: dict[str, tuple[str, ...]] = {
    "render": ("png", "jpg"),
    "text": ("txt",),
    "ocr": ("pdf", "txt"),
}
OTHER_FORMATS = ("pdf",)
EXT_LABELS = {"pdf": "PDF", "png": "PNG", "jpg": "JPEG", "txt": "TXT"}

SPLIT_MODES = ("pages", "ranges")
SPLIT_LABELS = ("One file per page", "One file per range")
ROTATIONS = (90, 180, 270)
ROTATION_LABELS = ("90° clockwise", "180°", "270° clockwise")
PAPERS = ("a4", "letter", "image")
PAPER_LABELS = ("A4", "Letter", "Image size at DPI")
METADATA_MODES = ("keep", "edit", "remove")
METADATA_LABELS = (
    "Keep supported fields",
    "Edit supplied fields",
    "Remove fields and XMP",
)
PROTECTIONS = ("keep", "set", "remove")
PROTECTION_LABELS = (
    "Keep input protection",
    "Set / change password",
    "Remove password",
)
COMPRESSIONS = ("lossless", "jpeg")
COMPRESSION_LABELS = ("Lossless cleanup", "Compress images (JPEG)")
METADATA_FIELDS = (
    ("title", "Title"),
    ("author", "Author"),
    ("subject", "Subject"),
    ("keywords", "Keywords"),
)
# Tasks whose frozen spec describes every source page, so a page count learned
# from one plan is really the file's length rather than a selected subset.
WHOLE_PAGE_TASKS = frozenset({"rotate", "optimize", "metadata", "protect", "text", "ocr"})
MAX_SHEET_ROWS = 300


def _whole(text: str, default: int) -> int:
    try:
        return int(str(text).strip())
    except (TypeError, ValueError):
        return default


def _number(text: str, default: float) -> float:
    try:
        return float(str(text).strip())
    except (TypeError, ValueError):
        return default


def _clamp(value: int, minimum: int, maximum: int) -> int:
    return max(minimum, min(maximum, value))


def _formats_for(task: str) -> tuple[str, ...]:
    return FORMAT_BY_TASK.get(task, OTHER_FORMATS)


class DocumentsScreen(QWidget):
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
        self._pages: dict[str, str] = {}
        self._meta_cache: dict[str, dict[str, str]] = {}
        self._meta_worker = None
        self._row_index: dict[str, int] = {}
        self._doc_order: tuple[str, ...] = ()
        self._active_pdf: str = ""
        self._syncing_pages = False
        from .thumbnails import ThumbnailLoader
        self._thumbs = ThumbnailLoader(self, view, "document", self._thumb_ready)
        self.destroyed.connect(self._stop_meta_worker)
        self._secret_tokens = {
            "input": str(self.settings.get("document_input_secret", "")),
            "output": str(self.settings.get("document_output_secret", "")),
        }
        self._plan: Any = None
        self._plan_task: PlanTask | None = None
        self._planning_options: tuple[str, str] = ("merge", "")
        self._start_when_planned = False
        self._updating = True
        self._format_options = _formats_for(
            str(self.settings.get("document_task", "merge")))
        self._build()
        self._updating = False
        self._sync_controls()
        self.settings.update(self._ui_settings())
        self._refresh()

    # -- construction ----------------------------------------------------
    def _build(self) -> None:
        self.setObjectName("DocumentsScreen")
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
            primary="Start merge",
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
        row.addWidget(label("Documents", size=13, color=self.theme.text_3, name="Crumb"))
        row.addWidget(label("/", size=13, color=self.theme.text_3, name="CrumbSep"))
        self.mode_crumb = label("Merge", size=14.5, weight=600, color=self.theme.text,
                                name="CrumbStrong")
        row.addWidget(self.mode_crumb)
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
        self._canvas_column = column

        self.drop_zone = DropZone(
            self.theme,
            "Drop PDFs, Office files or images",
            "or browse — PDF, Office, images · folders are scanned",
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
        self.mode_chip = Chip(self.theme, "PDF · Merge", icon="sliders")
        head_row.addWidget(self.mode_chip)
        list_head.setFixedHeight(30)
        column.addWidget(list_head)

        self.table = FileTable(
            self.theme,
            ("File", "Type", "Page size", "Encrypted",
             "Title", "Author", "Subject", "PDF version", "Folder", "Modified", "Created",
             "Size", "Pages"),
            (),
            col_widths=(62, 92, 82, 130, 118, 120, 88, 118, 96, 96, 76, 62),
            default_hidden=("Title", "Author", "Subject", "PDF version", "Folder", "Modified", "Created"),
        )
        column.addWidget(self.table, 1)

        from .pdf_page_grid import FileOrderList, PdfPageGrid
        self.page_grid = PdfPageGrid(self.theme, self)
        self.page_grid.pagesChanged.connect(self._grid_pages_changed)
        self.page_grid.rangesChanged.connect(self._grid_ranges_changed)
        self.page_grid.rotationChanged.connect(self._grid_rotation_changed)
        self.page_grid.activeFileChanged.connect(self._grid_active_changed)
        self.page_grid.removeFileRequested.connect(self.remove)
        self.page_grid.setVisible(False)
        column.addWidget(self.page_grid, 1)

        self.order_list = FileOrderList(self.theme, self)
        self.order_list.orderChanged.connect(self._doc_order_changed)
        self.order_list.setVisible(False)
        column.addWidget(self.order_list, 1)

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
        foot.setVisible(False)
        column.addWidget(foot)
        column.addSpacing(14)
        return canvas

    def _inspector(self) -> Inspector:
        inspector = Inspector(self.theme)
        inspector.reset_button.clicked.connect(self.reset)

        task = inspector.add_group("Task")
        self.task_group = task
        action = str(self.settings.get("document_task", "merge"))
        self.action_select = SelectField(
            self.theme, "Action", TASK_LABELS,
            index=TASK_INDEX.get(action, 0))
        self.action_select.select.currentIndexChanged.connect(self._action_changed)
        task.add(self.action_select)

        extension = str(self.settings.get("extension", "pdf"))
        index = (self._format_options.index(extension)
                 if extension in self._format_options else 0)
        self.format_select = SelectField(
            self.theme, "Format",
            tuple(EXT_LABELS[value] for value in self._format_options),
            hint="output", index=index)
        self.format_select.select.currentIndexChanged.connect(self._format_changed)
        task.add(self.format_select)
        self.office_note = label(
            "Requires an installed LibreOffice. Fonts and page layout can differ.",
            size=10.5, color=self.theme.text_3, wrap=True)
        task.add(self.office_note)

        pages = inspector.add_group("Pages")
        self.pages_group = pages
        self.pages = TextField(
            self.theme, "Pages",
            value=str(self.settings.get("document_pages", "")), mono=True)
        self.pages.edit.setPlaceholderText("All pages; e.g. 1, 3-5")
        self.pages.edit.textChanged.connect(self._changed)
        pages.add(self.pages)

        split = str(self.settings.get("document_split_mode", "pages"))
        self.split_mode = SelectField(
            self.theme, "Split mode", SPLIT_LABELS,
            index=SPLIT_MODES.index(split) if split in SPLIT_MODES else 0)
        self.split_mode.select.currentIndexChanged.connect(self._split_changed)
        pages.add(self.split_mode)

        self.ranges = TextAreaField(
            self.theme, "Page ranges (one per line)",
            value=str(self.settings.get("document_ranges", "")),
            placeholder="1-3\n4-6")
        self.ranges.edit.textChanged.connect(self._changed)
        pages.add(self.ranges)

        rotation = _whole(str(self.settings.get("document_rotation", 90)), 90)
        self.rotation = SelectField(
            self.theme, "Rotation", ROTATION_LABELS,
            index=(ROTATIONS.index(rotation) if rotation in ROTATIONS else 0))
        self.rotation.select.currentIndexChanged.connect(self._changed)
        pages.add(self.rotation)

        self.dpi = TextField(
            self.theme, "Resolution",
            value=f"{_whole(str(self.settings.get('document_dpi', 150)), 150):g}",
            mono=True, suffix="DPI")
        self.dpi.edit.textChanged.connect(self._changed)
        pages.add(self.dpi)

        q_val = _clamp(_whole(str(self.settings.get("document_quality", 85)), 85), 1, 100)
        self.quality = RangeField(
            self.theme, "JPEG quality", hint=f"{q_val}%",
            minimum=1, maximum=100, value=q_val)
        self.quality.slider.valueChanged.connect(self._quality_changed)
        pages.add(self.quality)

        paper = str(self.settings.get("document_paper", "a4"))
        self.paper = SelectField(
            self.theme, "Page size", PAPER_LABELS,
            index=PAPERS.index(paper) if paper in PAPERS else 0)
        self.paper.select.currentIndexChanged.connect(self._changed)
        pages.add(self.paper)

        self.margin = TextField(
            self.theme, "Margins",
            value=f"{_number(str(self.settings.get('document_margin', 10)), 10):g}",
            mono=True, suffix="mm")
        self.margin.edit.textChanged.connect(self._changed)
        pages.add(self.margin, gap=2)

        metadata = inspector.add_group("Metadata")
        self.metadata_group = metadata
        metadata_mode = str(self.settings.get("document_metadata_mode", "keep"))
        self.metadata_mode = SelectField(
            self.theme, "Fields", METADATA_LABELS,
            index=(METADATA_MODES.index(metadata_mode)
                   if metadata_mode in METADATA_MODES else 0))
        self.metadata_mode.select.currentIndexChanged.connect(self._metadata_changed)
        metadata.add(self.metadata_mode)
        self.metadata_fields: dict[str, TextField] = {}
        for key, title in METADATA_FIELDS:
            field = TextField(
                self.theme, title,
                value=str(self.settings.get(f"document_{key}", "")))
            field.edit.setPlaceholderText("Keep existing if blank")
            field.edit.textChanged.connect(self._changed)
            self.metadata_fields[key] = field
            metadata.add(field, gap=6)

        optimize = inspector.add_group("Optimize")
        self.optimize_group = optimize
        compression = str(self.settings.get("document_compression", "lossless"))
        self.compression = SelectField(
            self.theme, "Compression", COMPRESSION_LABELS,
            index=(COMPRESSIONS.index(compression)
                   if compression in COMPRESSIONS else 0))
        self.compression.select.currentIndexChanged.connect(self._compress_changed)
        optimize.add(self.compression)
        self.downsample = SwitchRow(
            self.theme, "Downsample large images",
            note="Optional quality trade-off; transparent images are preserved",
            checked=bool(self.settings.get("document_downsample", False)))
        self.downsample.switch.toggled.connect(self._compress_changed)
        optimize.add(self.downsample, gap=8)
        self.image_dpi = TextField(
            self.theme, "Image limit",
            value=f"{_whole(str(self.settings.get('document_image_dpi', 150)), 150):g}",
            mono=True, suffix="DPI")
        self.image_dpi.edit.textChanged.connect(self._changed)
        optimize.add(self.image_dpi)

        ocr = inspector.add_group("OCR")
        self.ocr_group = ocr
        self.language = TextField(
            self.theme, "Languages",
            value=str(self.settings.get("document_language", "eng")), mono=True)
        self.language.edit.setPlaceholderText("eng or eng+hin")
        self.language.edit.textChanged.connect(self._changed)
        ocr.add(self.language)
        ocr.add(label(
            "Requires installed Tesseract and the selected language packs. "
            "Searchable PDF keeps page images; TXT is text only.",
            size=10.5, color=self.theme.text_3, wrap=True))

        # Content options (Metadata, Optimize, OCR) come before Security, so
        # Documents follows the same slot grammar as every other engine.
        security = inspector.add_group("Security")
        self.security_group = security
        self.input_password = TextField(
            self.theme, "Input password",
            value="", mono=True)
        self.input_password.edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.input_password.edit.setPlaceholderText("If the input PDF is protected")
        self.input_password.edit.textChanged.connect(
            lambda *_: self._secret_changed("input"))
        self.input_password.edit.textEdited.connect(
            lambda *_: self._secret_cleared("input"))
        security.add(self.input_password)

        protection = str(self.settings.get("document_protection", "keep"))
        self.protection = SelectField(
            self.theme, "Protection", PROTECTION_LABELS,
            index=PROTECTIONS.index(protection) if protection in PROTECTIONS else 0)
        self.protection.select.currentIndexChanged.connect(self._protection_changed)
        security.add(self.protection)

        self.output_password = TextField(
            self.theme, "New password",
            value="", mono=True)
        self.output_password.edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.output_password.edit.textChanged.connect(
            lambda *_: self._secret_changed("output"))
        self.output_password.edit.textEdited.connect(
            lambda *_: self._secret_cleared("output"))
        security.add(self.output_password)

        self.confirm = TextField(
            self.theme, "Confirm new password",
            value="", mono=True)
        self.confirm.edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.confirm.edit.textChanged.connect(self._confirm_changed)
        security.add(self.confirm)

        self.show_password = SwitchRow(
            self.theme, "Show password", checked=False,
            on_change=self._show_password)
        security.add(self.show_password, gap=2)
        self.password_note = label("", size=10.5, color=self.theme.warn, wrap=True)
        security.add(self.password_note, gap=2)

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
            note="Document operations always keep the source files",
            checked=False)
        self.delete_original.setEnabled(False)
        output.add(self.delete_original, gap=0)
        self.unique = SwitchRow(
            self.theme, "Unique name on conflict",
            note="Never overwrite an existing file",
            checked=str(self.settings.get("collision", "unique")) == "unique")
        self.unique.switch.toggled.connect(self._changed)
        output.add(self.unique, gap=2)

        return inspector

    # -- state -----------------------------------------------------------
    def _choice(self, select, values: tuple[str, ...]) -> str:
        return values[_clamp(select.select.currentIndex(), 0, len(values) - 1)]

    def _action(self) -> str:
        return TASKS[_clamp(self.action_select.select.currentIndex(), 0, len(TASKS) - 1)]

    def _format(self) -> str:
        return self._format_options[
            _clamp(self.format_select.select.currentIndex(), 0,
                   len(self._format_options) - 1)]

    def _ordered_doc_paths(self, paths: tuple[str, ...]) -> tuple[str, ...]:
        if not self._doc_order:
            return paths
        known = set(paths)
        ordered = [p for p in self._doc_order if p in known]
        seen = set(ordered)
        ordered.extend(p for p in paths if p not in seen)
        return tuple(ordered)

    def _paths(self) -> tuple[str, ...]:
        return tuple(self.session.inputs)

    def _plan_paths(self) -> tuple[str, ...]:
        paths = tuple(path for path in self._paths() if path in self._selected)
        task = self._action()
        if task in ("render", "split", "extract", "reorder", "remove", "rotate"):
            if self._active_pdf and self._active_pdf in self._paths():
                return (self._active_pdf,)
        if task in ("merge", "images_pdf"):
            return self._ordered_doc_paths(paths)
        return paths

    def _supported(self, path: str) -> bool:
        suffix = Path(path).suffix.casefold()
        task = self._action() if hasattr(self, "action_select") else "merge"
        if task == "images_pdf":
            return suffix in IMAGE_SUFFIXES
        if task == "office":
            return suffix in OFFICE_SUFFIXES
        if task == "ocr":
            return suffix == ".pdf" or suffix in IMAGE_SUFFIXES
        return suffix == ".pdf"

    @staticmethod
    def _requirement(task: str) -> str:
        if task == "images_pdf":
            return "image"
        if task == "office":
            return "Office file"
        if task == "ocr":
            return "PDF or image"
        return "PDF"

    def _ui_settings(self) -> dict[str, Any]:
        rotation = ROTATIONS[_clamp(self.rotation.select.currentIndex(), 0,
                                    len(ROTATIONS) - 1)]
        fields = {f"document_{key}": field.edit.text().strip()
                  for key, field in self.metadata_fields.items()}
        return {
            "destination": self.destination.edit.text().strip(),
            "extension": self._format(),
            "document_task": self._action(),
            "collision": "unique" if self.unique.switch.isChecked() else "skip",
            "document_pages": self.pages.edit.text().strip(),
            "document_split_mode": self._choice(self.split_mode, SPLIT_MODES),
            "document_ranges": self.ranges.edit.toPlainText().strip(),
            "document_rotation": rotation,
            "document_dpi": _clamp(_whole(self.dpi.edit.text(), 150), 36, 600),
            "document_quality": _clamp(int(self.quality.slider.value()), 1, 100),
            "document_paper": self._choice(self.paper, PAPERS),
            "document_margin": max(0.0, min(50.0, _number(self.margin.edit.text(), 10.0))),
            "document_metadata_mode": self._choice(self.metadata_mode, METADATA_MODES),
            **fields,
            "document_protection": self._choice(self.protection, PROTECTIONS),
            "document_input_secret": self._secret_tokens.get("input", ""),
            "document_output_secret": self._secret_tokens.get("output", ""),
            "document_downsample": self.downsample.switch.isChecked(),
            "document_compression": self._choice(self.compression, COMPRESSIONS),
            "document_image_dpi": _clamp(_whole(self.image_dpi.edit.text(), 150), 36, 300),
            "document_language": self.language.edit.text().strip() or "eng",
            "keep_originals": True,
        }

    def _engine_settings(self) -> dict[str, Any]:
        """The draft as the planner may see it.

        The visible controls keep every choice, so switching Metadata → Merge →
        Metadata restores the form exactly. Only the copy sent to the engine is
        reduced to the combinations the Documents planner accepts.
        """
        values = self._ui_settings()
        task = values["document_task"]
        if task not in ("metadata", "optimize", "protect"):
            values["document_metadata_mode"] = "keep"
        if task != "protect":
            values["document_protection"] = "keep"
        if values["document_protection"] != "set":
            values["document_output_secret"] = ""
        if task in ("merge", "images_pdf"):
            values["document_order"] = self._plan_paths()
        return values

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
        if self._updating or not hasattr(self, "destination"):
            return
        self._sync_settings()
        self._sync_summaries()
        self._update_summary()

    def _sync_summaries(self) -> None:
        if not hasattr(self, "task_group"):
            return
        task = self._action()
        extension = self._format().upper()
        self.task_group.set_summary(
            f"{extension} · {TASK_LABELS[TASK_INDEX[task]]}")
        if not self.pages_group.header.property("unavailable"):
            if task in ("merge", "extract", "reorder", "remove", "optimize",
                        "metadata", "protect"):
                pages = "All pages"
            elif task == "split":
                split = self._choice(self.split_mode, SPLIT_MODES)
                pages = "All pages" if split == "pages" else "By range"
            else:
                pages = "Task-specific"
            self.pages_group.set_summary(pages)
        if not self.metadata_group.header.property("unavailable"):
            meta_mode = self._choice(self.metadata_mode, METADATA_MODES)
            self.metadata_group.set_summary(
                {"keep": "Keep fields", "edit": "Edit fields",
                 "remove": "Remove fields"}.get(meta_mode, "Keep fields"))
        if not self.optimize_group.header.property("unavailable"):
            compression = self._choice(self.compression, COMPRESSIONS)
            self.optimize_group.set_summary(
                "JPEG images" if compression == "jpeg" else "Lossless")
        if not self.ocr_group.header.property("unavailable"):
            self.ocr_group.set_summary(
                self.language.edit.text().strip() or "eng")
        if not self.security_group.header.property("unavailable"):
            protection = self._choice(self.protection, PROTECTIONS)
            self.security_group.set_summary(
                {"keep": "Input only", "set": "Set password",
                 "remove": "Remove password"}[protection])
        destination = self.destination.edit.text().strip()
        self.output_group.set_summary(destination or "Beside each source")

    # -- secrets ---------------------------------------------------------
    def _secret_field(self, kind: str) -> TextField:
        return self.input_password if kind == "input" else self.output_password

    def _secret_changed(self, kind: str) -> None:
        field = self._secret_field(kind)
        if not hasattr(field, "edit"):
            return
        text = field.edit.text()
        if text:
            self._secret_tokens[kind] = remember(
                text, self._secret_tokens.get(kind) or None)
        if self._updating or not hasattr(self, "destination"):
            return
        self._sync_controls()
        self._changed()

    def _secret_cleared(self, kind: str) -> None:
        field = self._secret_field(kind)
        if hasattr(field, "edit") and not field.edit.text():
            token = self._secret_tokens.get(kind) or ""
            if token:
                forget(token)
            self._secret_tokens[kind] = ""

    def _show_password(self, visible: bool) -> None:
        mode = QLineEdit.EchoMode.Normal if visible else QLineEdit.EchoMode.Password
        self.input_password.edit.setEchoMode(mode)
        self.output_password.edit.setEchoMode(mode)
        self.confirm.edit.setEchoMode(mode)
        if not self._updating:
            self._sync_controls()

    def _password_problem(self) -> str:
        if not hasattr(self, "protection"):
            return ""
        if self._action() != "protect":
            return ""
        if self._choice(self.protection, PROTECTIONS) != "set":
            return ""
        text = self.output_password.edit.text()
        if not text and not self._secret_tokens.get("output"):
            return "Enter a new PDF password."
        if (not self.show_password.switch.isChecked() and text
                and text != self.confirm.edit.text()):
            return "New password and confirmation do not match."
        return ""

    # -- control coupling ------------------------------------------------
    def _sync_format(self) -> None:
        allowed = _formats_for(self._action())
        if allowed == self._format_options:
            return
        current = self._format()
        combo = self.format_select.select
        blocked = combo.blockSignals(True)
        try:
            combo.clear()
            combo.addItems([EXT_LABELS[value] for value in allowed])
        finally:
            combo.blockSignals(blocked)
        self._format_options = allowed
        index = allowed.index(current) if current in allowed else 0
        blocked = combo.blockSignals(True)
        try:
            combo.setCurrentIndex(index)
        finally:
            combo.blockSignals(blocked)

    def _anchor(self, widget):
        from contextlib import nullcontext

        inspector = getattr(self, "inspector", None)
        return inspector.anchor_scroll(widget) if inspector is not None else nullcontext()

    def _action_changed(self, *_args) -> None:
        if self._updating:
            return
        with self._anchor(self.action_select):
            self._sync_controls()
            self._changed()
        # Support changes with the task (a merge needs PDFs; images-to-PDF
        # needs images), so the rows and the ready/attention counts follow.
        self._refresh()

    def _format_changed(self, *_args) -> None:
        if self._updating:
            return
        with self._anchor(self.format_select):
            self._sync_controls()
            self._changed()

    def _split_changed(self, *_args) -> None:
        if self._updating:
            return
        with self._anchor(self.split_mode):
            self._sync_controls()
            self._changed()

    def _metadata_changed(self, *_args) -> None:
        if self._updating:
            return
        with self._anchor(self.metadata_mode):
            self._sync_controls()
            self._changed()

    def _protection_changed(self, *_args) -> None:
        if self._updating:
            return
        with self._anchor(self.protection):
            self._sync_controls()
            self._changed()

    def _confirm_changed(self, *_args) -> None:
        if self._updating:
            return
        with self._anchor(self.confirm):
            self._sync_controls()
            self._changed()

    def _quality_changed(self, value: int) -> None:
        self.quality.set_hint(f"{int(value)}%")
        self._changed()

    def _compress_changed(self, *_args) -> None:
        if self._updating:
            return
        with self._anchor(self.compression):
            self._sync_controls()
            self._changed()

    def _sync_controls(self) -> None:
        if not hasattr(self, "action_select"):
            return
        task = self._action()
        self._sync_format()
        extension = self._format()

        split_mode = self._choice(self.split_mode, SPLIT_MODES)
        ranges = task == "split" and split_mode == "ranges"
        compression = self._choice(self.compression, COMPRESSIONS)
        downsample = self.downsample.switch.isChecked()
        quality_visible = (task in ("images_pdf", "render")
                           or (task == "optimize"
                               and (compression == "jpeg" or downsample)))

        page_visible = {
            "pages": task not in ("images_pdf", "office") and not ranges,
            "split_mode": task == "split",
            "ranges": ranges,
            "rotation": task == "rotate",
            "dpi": task in ("render", "images_pdf", "ocr"),
            "quality": quality_visible,
            "paper": task == "images_pdf",
            "margin": task == "images_pdf",
        }
        reasons = {
            "pages": "Not used by this task",
            "split_mode": "Split only",
            "ranges": "Split by ranges only",
            "rotation": "Rotate only",
            "dpi": "Render, images to PDF or OCR only",
            "quality": "JPEG output only",
            "paper": "Images to PDF only",
            "margin": "Images to PDF only",
        }
        for name, visible in page_visible.items():
            widget = getattr(self, name)
            widget.setVisible(visible)
            set_available(widget, visible, reasons[name])
        # Hide groups that the current task does not use instead of leaving
        # collapsed/disabled headers behind.
        pages_visible = any(page_visible.values())
        self.pages_group.set_available(pages_visible, reason="Not used by this task")
        self.pages_group.setVisible(pages_visible)

        metadata_visible = task in ("metadata", "optimize", "protect")
        self.metadata_group.set_available(
            metadata_visible, reason="Metadata, Optimize or Protect only")
        self.metadata_group.setVisible(metadata_visible)
        editing = self._choice(self.metadata_mode, METADATA_MODES) == "edit"
        for field in self.metadata_fields.values():
            field.setVisible(editing)
            set_available(field, editing, "Edit fields only")

        security_visible = task not in ("images_pdf", "office")
        self.security_group.set_available(
            security_visible,
            reason="Images to PDF or Office keeps the input as-is")
        self.security_group.setVisible(security_visible)
        protecting = self._choice(self.protection, PROTECTIONS)
        self.protection.setVisible(task == "protect")
        set_available(self.protection, task == "protect", "Protect only")
        setting_password = task == "protect" and protecting == "set"
        showing = self.show_password.switch.isChecked()
        self.output_password.setVisible(setting_password)
        set_available(self.output_password, setting_password, "Set protection first")
        self.show_password.setVisible(setting_password)
        set_available(self.show_password, setting_password, "Set protection first")
        self.confirm.setVisible(setting_password and not showing)
        set_available(
            self.confirm, setting_password and not showing,
            "Set protection first")
        problem = self._password_problem()
        self.password_note.setText(problem)
        self.password_note.setVisible(bool(problem))

        optimize_visible = task == "optimize"
        self.optimize_group.set_available(optimize_visible, reason="Optimize only")
        self.optimize_group.setVisible(optimize_visible)
        self.image_dpi.setVisible(downsample)
        set_available(self.image_dpi, downsample, "Downsampling only")

        ocr_visible = task == "ocr"
        self.ocr_group.set_available(ocr_visible, reason="OCR only")
        self.ocr_group.setVisible(ocr_visible)
        self.office_note.setVisible(task == "office")

        self.mode_crumb.setText(TASK_CRUMBS[TASK_INDEX[task]])
        self.mode_chip.set_values(
            f"{EXT_LABELS[extension]} · {TASK_CRUMBS[TASK_INDEX[task]]}")
        self.runbar.primary.setText(f"Start {TASK_VERBS[TASK_INDEX[task]]}")
        if hasattr(self, "page_grid"):
            self._sync_canvas_view()
        self._sync_summaries()

    # -- rows ------------------------------------------------------------
    def _refresh(self) -> None:
        from datetime import datetime

        paths = self._paths()
        self._shown = paths
        known = set(paths)
        self._selected &= known
        rows = []
        ready = issues = 0
        total = 0
        requirement = self._requirement(self._action())
        for path in paths:
            item = Path(path)
            folder = item.parent.name or str(item.parent)
            try:
                info = item.stat()
                size = info.st_size
                modified = datetime.fromtimestamp(info.st_mtime).strftime("%Y-%m-%d")
                created = datetime.fromtimestamp(info.st_ctime).strftime("%Y-%m-%d")
                exists = True
            except OSError:
                size = 0
                modified = "—"
                created = "—"
                exists = False
            total += size
            supported = exists and self._supported(path)
            if supported:
                ready += 1
            else:
                issues += 1
            note = "" if supported else (
                "· missing" if not exists else f"· needs {requirement}")
            meta = self._meta_cache.get(str(Path(path)), {})
            pages = meta.get("pages") or self._pages.get(str(Path(path)), "—")
            rows.append(dict(
                name=item.name or path,
                extension=(item.suffix.lstrip(".") or "file")[:5],
                size=readable_size(size) if exists else "—",
                detail=pages,
                selected=path in self._selected,
                note=note,
                on_remove=lambda _checked=False, value=path: self.remove(value),
                on_toggle=lambda value, key=path: self.toggle(key, value),
                thumbnail=self._thumbs.get(path),
                extras=(
                    meta.get("type", (item.suffix.lstrip(".") or "—").upper()),
                    meta.get("page_size", "—"),
                    meta.get("encrypted", "—"),
                    meta.get("title", "—"),
                    meta.get("author", "—"),
                    meta.get("subject", "—"),
                    meta.get("version", "—"),
                    folder,
                    modified,
                    created,
                ),
            ))
        self._row_index = {path: idx for idx, path in enumerate(paths)}
        self.table.set_rows(rows)
        self._sync_canvas_view(paths)
        live = [p for p in paths if Path(p).is_file() and self._supported(p)]
        self._thumbs.load(live)
        self._load_doc_meta(live)
        self.files_chip.set_values(f"{len(paths)} files", readable_size(total))
        self.selected_chip.set_values(num=str(len(self._selected)))
        self.ready_label.setText(str(ready))
        if not paths:
            self.attention_label.setText("add documents to begin")
        else:
            self.attention_label.setText(
                f"{issues} need attention" if issues else "all supported")
        self.separator_label.setVisible(bool(issues))
        self.output_label.setText(self.settings.get("destination") or "Beside each source")
        self._update_summary()

    def _stop_meta_worker(self) -> None:
        worker = getattr(self, "_meta_worker", None)
        if worker is not None:
            self._meta_worker = None
            try:
                worker.cancel()
                worker.wait(500)
            except RuntimeError:
                pass

    def _meta_done(self, worker) -> None:
        if self._meta_worker is worker:
            self._meta_worker = None

    def _load_doc_meta(self, paths: list[str]) -> None:
        self._stop_meta_worker()
        if not self.isVisible():
            return
        missing = [p for p in paths if str(Path(p)) not in self._meta_cache]
        if not missing:
            return
        from .thumbnails import DocumentMetaWorker

        worker = DocumentMetaWorker(missing, self)
        worker.ready.connect(self._meta_ready)
        worker.finished.connect(lambda w=worker: self._meta_done(w))
        self._meta_worker = worker
        if hasattr(self.view, "track"):
            self.view.track(worker)
        worker.start()

    def _meta_ready(self, path: str, meta: dict[str, str]) -> None:
        from datetime import datetime

        key = str(Path(path))
        self._meta_cache[key] = meta
        index = self._row_index.get(path)
        if index is not None:
            item = Path(path)
            folder = item.parent.name or str(item.parent)
            try:
                info = item.stat()
                modified = datetime.fromtimestamp(info.st_mtime).strftime("%Y-%m-%d")
                created = datetime.fromtimestamp(info.st_ctime).strftime("%Y-%m-%d")
            except OSError:
                modified = "—"
                created = "—"
            self.table.update_cells(
                index,
                extras=(
                    meta.get("type", (item.suffix.lstrip(".") or "—").upper()),
                    meta.get("page_size", "—"),
                    meta.get("encrypted", "—"),
                    meta.get("title", "—"),
                    meta.get("author", "—"),
                    meta.get("subject", "—"),
                    meta.get("version", "—"),
                    folder,
                    modified,
                    created,
                ),
                detail=meta.get("pages", "—"),
            )

    def _thumb_ready(self, path: str, pixmap) -> None:
        index = self._row_index.get(path)
        if index is not None:
            self.table.update_thumbnail(index, pixmap)

    def _grid_pages_changed(self, text: str) -> None:
        if self._syncing_pages:
            return
        self._syncing_pages = True
        try:
            self.pages.edit.setText(text)
        finally:
            self._syncing_pages = False

    def _grid_ranges_changed(self, text: str) -> None:
        if self._syncing_pages:
            return
        self._syncing_pages = True
        try:
            if text and self._choice(self.split_mode, SPLIT_MODES) != "ranges":
                self.split_mode.select.setCurrentIndex(SPLIT_MODES.index("ranges"))
            self.ranges.edit.setPlainText(text)
        finally:
            self._syncing_pages = False

    def _grid_rotation_changed(self, angle: int) -> None:
        if angle in ROTATIONS:
            self.rotation.select.setCurrentIndex(ROTATIONS.index(angle))

    def _grid_active_changed(self, path: str) -> None:
        self._active_pdf = path
        self._update_summary()

    def _doc_order_changed(self, order: list) -> None:
        self._doc_order = tuple(order)
        self._changed()

    def _sync_canvas_view(self, paths: tuple[str, ...] | None = None) -> None:
        if not hasattr(self, "page_grid") or not hasattr(self, "order_list"):
            return
        if paths is None:
            paths = self._paths()
        task = self._action()
        use_grid = task in ("render", "split", "extract", "reorder", "remove", "rotate")
        use_order = task in ("merge", "images_pdf") and len(paths) > 0
        self.page_grid.setVisible(use_grid)
        self.order_list.setVisible(use_order)
        self.table.setVisible(not use_grid and not use_order)
        if use_grid:
            pdfs = [p for p in paths if Path(p).suffix.casefold() == ".pdf"]
            if self._active_pdf in pdfs:
                active_pdf = self._active_pdf
            else:
                active_pdf = next((p for p in pdfs if p in self._selected), pdfs[0] if pdfs else "")
                self._active_pdf = active_pdf
            self.page_grid.set_pdf_choices(pdfs, active_pdf)
            rot = ROTATIONS[_clamp(self.rotation.select.currentIndex(), 0, len(ROTATIONS) - 1)]
            self.page_grid.load(active_pdf, task, rotation=rot)
        else:
            self.page_grid.stop()
        if use_order:
            ordered = self._ordered_doc_paths(paths)
            items = []
            for path in ordered:
                item = Path(path)
                try:
                    size = readable_size(item.stat().st_size)
                except OSError:
                    size = "—"
                meta = self._meta_cache.get(str(item), {})
                items.append({
                    "path": path,
                    "name": item.name or path,
                    "detail": meta.get("pages") or self._pages.get(str(item), "—"),
                    "size": size,
                    "extension": (item.suffix.lstrip(".") or "file")[:5],
                    "selected": path in self._selected,
                    "thumbnail": self._thumbs.get(path),
                    "on_toggle": lambda value, key=path: self.toggle(key, value),
                    "on_remove": lambda _c=False, value=path: self.remove(value),
                })
            self.order_list.set_items(items)

    def hideEvent(self, event) -> None:  # noqa: N802
        self._thumbs.stop()
        self._stop_meta_worker()
        if hasattr(self, "page_grid"):
            self.page_grid.stop()
        super().hideEvent(event)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._thumbs.resume()
        if hasattr(self, "_shown"):
            live = [p for p in self._shown if Path(p).is_file() and self._supported(p)]
            self._load_doc_meta(live)
        if hasattr(self, "page_grid"):
            self._sync_canvas_view()

    def _summary(self) -> tuple[tuple[str, str], ...]:
        count = len(self._plan_paths()) if hasattr(self, "destination") else len(self._selected)
        settings = self._ui_settings() if hasattr(self, "destination") else self.settings
        extension = str(settings.get("extension", "pdf"))
        task = str(settings.get("document_task", "merge"))
        index = TASK_INDEX.get(task, 0)
        detail = f"{EXT_LABELS.get(extension, 'PDF')} · {TASK_CRUMBS[index]}"
        if task == "optimize":
            compression = str(settings.get("document_compression", "lossless"))
            detail += " · JPEG" if compression == "jpeg" else " · lossless"
        elif task == "render":
            detail += f" · {int(settings.get('document_dpi', 150))} DPI"
        elif task == "images_pdf":
            paper = str(settings.get("document_paper", "a4"))
            detail += f" · {PAPER_LABELS[PAPERS.index(paper)]}"
        elif task == "ocr":
            detail += f" · {settings.get('document_language', 'eng')}"
        elif task == "rotate":
            detail += f" · {int(settings.get('document_rotation', 90))}°"
        elif task == "protect":
            protection = str(settings.get("document_protection", "keep"))
            detail += f" · {protection}"
        dest = str(settings.get("destination") or "").strip() or "Beside each source"
        return (
            (f"{count} file{'s' if count != 1 else ''}", "strong"),
            ("→", "sep"),
            (detail, "normal"),
            ("·", "sep"),
            ("keep originals", "normal"),
            ("·", "sep"),
            (f"Output → {dest}", "normal"),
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
            self, "Add documents", "", DOCUMENT_FILTER)
        if paths:
            self._add(paths)

    def add_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Add a folder of documents")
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
                self._selected.update(path for path in paths if path not in previous)
            self._selected &= set(paths)
            self._refresh()

    # -- planning --------------------------------------------------------
    def _engine(self):
        loader = getattr(self.view.shell, "engine_loader", None)
        if loader is None:
            self.view.notify(
                "Documents engine unavailable",
                "This window was started without an engine registry. Launch Media Tool "
                "normally to process documents.",
            )
            return None
        try:
            return loader.get("documents")
        except Exception as error:
            self.view.notify("Documents engine unavailable", str(error))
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
            without_ui_keys(self._engine_settings()).items())))

    def _plan_now(self) -> None:
        if self._plan_task is not None and self._plan_task.isRunning():
            return
        paths = self._plan_paths()
        if not paths:
            self.view.notify("Nothing to plan",
                             "Add documents, and keep at least one selected.")
            return
        problem = self._password_problem()
        if problem:
            self.view.notify("Check the password", problem)
            return
        engine = self._engine()
        if engine is None:
            return
        self._sync_settings()
        self._planning_options = (self._action(), self.pages.edit.text().strip())
        self._busy(True)
        task = PlanTask(self.view, engine, paths,
                        without_ui_keys(self._engine_settings()),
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
        self._plan_key = (self._plan_paths(), tuple(sorted(
            without_ui_keys(self._engine_settings()).items())))
        self._learn_pages(plan)
        self._refresh()
        if self._start_when_planned:
            self._start_when_planned = False
            self._start_plan(plan)
            return
        self._show_plan(plan)

    def _learn_pages(self, plan) -> None:
        """Fill the Pages column only with counts that describe the source.

        A split/extract/render spec counts one output, not the input, and a
        merge with a page selection counts the chosen pages. Those stay "—"
        rather than claiming a wrong length, exactly as Audio treats segments.
        """
        task, pages_text = self._planning_options
        known = set(self._paths())
        for item in plan.items:
            data = item.data if isinstance(item.data, dict) else {}
            spec = data.get("spec")
            if not isinstance(spec, dict):
                continue
            inputs = [entry for entry in spec.get("inputs", ())
                      if isinstance(entry, dict)]
            if task in ("merge", "images_pdf"):
                if task == "merge" and pages_text:
                    continue
                for entry in inputs:
                    source = str(Path(str(entry.get("source", ""))))
                    if source in known and entry.get("pages"):
                        self._pages[source] = str(len(entry["pages"]))
                continue
            if task not in WHOLE_PAGE_TASKS or pages_text or len(inputs) != 1:
                continue
            count = spec.get("page_count")
            if count:
                self._pages[str(Path(item.source))] = str(int(count))

    def _specs(self, plan) -> list[dict]:
        specs = []
        for item in plan.items:
            data = item.data if isinstance(item.data, dict) else {}
            spec = data.get("spec")
            if isinstance(spec, dict):
                specs.append(dict(spec))
        return specs

    def _start_plan(self, plan) -> None:
        specs = self._specs(plan)
        if not specs:
            self._show_plan(plan)
            return
        settings = self._ui_settings()
        extension = str(settings.get("extension", "pdf")).upper()
        task = TASK_CRUMBS[TASK_INDEX[str(settings.get("document_task", "merge"))]]
        title = (f"{len(specs)} document{'s' if len(specs) != 1 else ''} → "
                 f"{extension} {task.lower()}")
        self.view.start_job(title, "documents", specs)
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
            actions.append((f"Start {len(specs)} output{'s' if len(specs) != 1 else ''}",
                            lambda: self._start_plan(plan), True))
        subtitle = (f"{len(specs)} output{'s' if len(specs) != 1 else ''} · "
                    f"{readable_size(plan.estimated_bytes)} input"
                    if specs else "Nothing runnable — review the issues")
        self.view.show_sheet(
            "Plan preview",
            subtitle,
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
        for token in self._secret_tokens.values():
            if token:
                forget(token)
        self._secret_tokens = {"input": "", "output": ""}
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
                "or browse — PDF, Office, images" if compact else
                "or browse — PDF, Office, images · folders are scanned")

    def theme_changed(self, theme) -> None:
        """The pane is rebuilt on a theme switch; this hook exists for parity."""
        return None
