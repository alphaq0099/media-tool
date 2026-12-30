"""Helpers shared by the real engine screens.

A screen owns its widgets and settings draft; the session view owns identity,
persistence and the lane. Planning is the only slow part of building a preview,
so it runs on a short-lived thread and reports back through Qt signals. Nothing
here polls: a worker exists only for the duration of one plan.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from PySide6.QtCore import QThread, Signal

from ..core.contracts import FileRecord
from ..domain import AUDIO_EXTS, category


IMAGE_SUFFIXES = frozenset({".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"})
IMAGE_FILTER = (
    "Images (*.jpg *.jpeg *.png *.webp *.bmp *.tif *.tiff);;All files (*)"
)
VIDEO_SUFFIXES = frozenset({
    ".mp4", ".mkv", ".mov", ".avi", ".webm", ".m4v", ".wmv", ".flv",
    ".mpg", ".mpeg", ".ts", ".mts", ".m2ts", ".3gp", ".ogv",
})
VIDEO_FILTER = (
    "Videos (*.mp4 *.mkv *.mov *.avi *.webm *.m4v *.wmv *.flv *.mpg *.mpeg "
    "*.ts *.mts *.m2ts *.3gp *.ogv);;All files (*)"
)
AUDIO_SUFFIXES = frozenset(AUDIO_EXTS) | VIDEO_SUFFIXES
AUDIO_FILTER = (
    "Audio and video (*.mp3 *.wav *.flac *.aac *.ogg *.m4a *.opus *.wma "
    "*.mp4 *.mkv *.mov *.avi *.webm *.m4v *.wmv *.flv *.mpg *.mpeg *.ts "
    "*.mts *.m2ts *.3gp *.ogv);;All files (*)"
)
OFFICE_SUFFIXES = frozenset({".docx", ".odt", ".xlsx", ".ods", ".pptx", ".odp"})
DOCUMENT_FILTER = (
    "PDFs, Office and images (*.pdf *.docx *.odt *.xlsx *.ods *.pptx *.odp "
    "*.jpg *.jpeg *.png *.webp *.bmp *.tif *.tiff);;All files (*)"
)


def readable_size(size: int) -> str:
    """Decimal units, matching the prototype's 4.2 MB rather than 4.0 MiB."""
    value = float(max(0, int(size or 0)))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1000 or unit == "TB":
            if unit == "B":
                return f"{value:,.0f} B"
            return f"{value:,.1f} {unit}" if value < 100 else f"{value:,.0f} {unit}"
        value /= 1000
    return f"{value:,.0f} TB"


def image_dimensions(path: Path) -> str:
    """Read only the image header. Returns an em dash when unavailable."""
    try:
        from PIL import Image

        with Image.open(path) as image:
            width, height = image.size
            orientation = image.getexif().get(274, 1)
            if orientation in (5, 6, 7, 8):
                width, height = height, width
            return f"{width} × {height}"
    except Exception:
        return "—"


def format_duration(seconds: Any) -> str:
    """Match the prototype's 18:42 / 52:07 labels."""
    try:
        total = int(round(float(seconds)))
    except (TypeError, ValueError):
        return "—"
    if total <= 0:
        return "—"
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def input_category(path: Path) -> str:
    suffix = path.suffix.casefold()
    if suffix in IMAGE_SUFFIXES:
        return "Image"
    return category(path)


def core_records(paths: Iterable[str]) -> tuple[FileRecord, ...]:
    """Translate session paths into the engine's read-only input contract."""
    records: list[FileRecord] = []
    for raw in paths:
        path = Path(raw)
        size = 0
        try:
            size = path.stat().st_size
        except OSError:
            pass
        # Archive/Folders engines need the folder itself, not just its contents.
        media_type = "Folder" if path.is_dir() else category(path)
        records.append(FileRecord(path=path, size=size, media_type=media_type))
    return tuple(records)


def without_ui_keys(settings: Mapping[str, Any]) -> dict[str, Any]:
    """Drop view-only keys (leading underscore) before an engine sees them."""
    return {name: value for name, value in settings.items() if not name.startswith("_")}


def ordered_selection(selected: Iterable[str], inputs: Iterable[str]) -> tuple[str, ...]:
    """Store a selection in input order, so a tab reopens exactly as it was."""
    chosen = set(selected)
    return tuple(path for path in inputs if path in chosen)


@dataclass
class PlanContext:
    """The read-only slice of the host an engine needs while planning."""

    temp_dir: Path
    stop: threading.Event

    def cancelled(self) -> bool:
        return self.stop.is_set()

    def log(self, level: str, message: str) -> None:  # pragma: no cover - diagnostics only
        return None


class PlanTask(QThread):
    """Plan one session off the GUI thread; cancelled between inputs."""

    planned = Signal(object)
    failed = Signal(str)
    finishedTask = Signal(object)

    def __init__(self, owner: Any, engine: Any, paths: Sequence[str],
                 settings: Mapping[str, Any], temp_dir: str | Path):
        super().__init__()
        self.owner = owner
        self.engine = engine
        self.paths = tuple(paths)
        self.settings = dict(settings)
        self.temp_dir = Path(temp_dir)
        self._stop = threading.Event()

    def cancel(self) -> None:
        self._stop.set()
        self.requestInterruption()

    def run(self) -> None:  # noqa: N802 - Qt override
        try:
            if self._stop.is_set():
                return
            plan = self.engine.plan(
                core_records(self.paths),
                self.settings,
                PlanContext(self.temp_dir, self._stop),
            )
        except Exception as error:
            if not self._stop.is_set():
                self.failed.emit(str(error) or type(error).__name__)
        else:
            if not self._stop.is_set():
                self.planned.emit(plan)
        finally:
            self.finishedTask.emit(self)


def target_name(path: Path, extension: str) -> str:
    return f"{path.stem}.{extension}"


_SKIP_DELETE_PERMANENT_KEY = "confirmations/skip_delete_permanently"


def confirm_delete_permanently(
    view,
    theme,
    *,
    title: str = "Delete originals permanently?",
    subtitle: str = "Skips the Recycle Bin",
    message: str,
    note: str = "Turn off Delete permanently to move verified originals to the Recycle Bin instead.",
    confirm_label: str = "Delete permanently",
    on_confirm,
) -> bool:
    """Show a compact confirmation sheet with a persistent 'Don't ask again' box.

    Returns True when the caller may proceed immediately (user previously opted out).
    """
    from PySide6.QtCore import QSettings, Qt
    from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget
    from ..design.primitives import CheckBox, label

    store = QSettings("MediaTool", "MediaTool")
    if store.value(_SKIP_DELETE_PERMANENT_KEY, False, type=bool):
        return True

    body = QWidget()
    layout = QVBoxLayout(body)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(10)
    layout.addWidget(label(message, size=12, color=theme.text_2, wrap=True))

    state = {"checked": False}
    check_row = QWidget()
    check_row.setCursor(Qt.CursorShape.PointingHandCursor)
    row_layout = QHBoxLayout(check_row)
    row_layout.setContentsMargins(0, 0, 0, 0)
    row_layout.setSpacing(8)
    box = CheckBox(theme, False)
    text = label("Don't ask again", size=11.5, color=theme.text_2)
    row_layout.addWidget(box)
    row_layout.addWidget(text)
    row_layout.addStretch(1)

    def _toggle(_event) -> None:
        state["checked"] = not state["checked"]
        box.setChecked(state["checked"])

    check_row.mouseReleaseEvent = _toggle
    layout.addWidget(check_row)

    def _accept() -> None:
        if state["checked"]:
            store.setValue(_SKIP_DELETE_PERMANENT_KEY, True)
        view.close_sheet()
        on_confirm()

    view.show_sheet(
        title,
        subtitle,
        body,
        note,
        [("Cancel", view.close_sheet, False),
         (confirm_label, _accept, True)],
        compact=True,
    )
    return False
