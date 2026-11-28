"""The Images session, rendered from design-system components.

This is the style lab's single screen: the same content as the HTML prototype,
built with real Qt widgets and the token layer. Other sessions follow the same
composition once this one passes the fidelity gate.
"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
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
from ..design.shell import DropZone, FileTable, Inspector, RunBar
from ..design.tokens import SIZES, Theme

ROWS = [
    dict(name="IMG_2481.jpg", extension="JPG", size="4.2 MB", detail="1920 × 1080", selected=True),
    dict(name="IMG_2482.jpg", extension="JPG", size="3.9 MB", detail="1920 × 1080", selected=True),
    dict(name="Screenshot 2026-11-24.png", extension="PNG", size="1.1 MB", detail="2560 × 1440", selected=True),
    dict(name="poster_final_v3.png", extension="PNG", size="8.6 MB", detail="4096 × 6144", selected=True),
    dict(name="banner@2x.png", extension="PNG", size="2.4 MB", detail="2880 × 1200", selected=True),
    dict(name="DSC_0091.ARW", extension="ARW", size="24.8 MB", detail="6000 × 4000",
         note="· raw, needs decode"),
    dict(name="IMG_2485.jpg", extension="JPG", size="4.4 MB", detail="1920 × 1080", selected=True),
    dict(name="IMG_2486.jpg", extension="JPG", size="4.1 MB", detail="1920 × 1080", selected=True),
    dict(name="logo-mark.svg", extension="SVG", size="18 KB", detail="—", note="· vector, skipped"),
]


class ImagesSession(QWidget):
    def __init__(self, theme: Theme):
        super().__init__()
        self.theme = theme
        self._head_frame: QFrame | None = None
        self.drop_zone: DropZone | None = None
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        column.addWidget(self._head(theme))
        column.addWidget(self._body(theme), 1)
        column.addWidget(
            RunBar(
                theme,
                summary=(
                    ("24 files", "strong"),
                    ("→", "sep"),
                    ("WebP · quality 85 · max 2560 px", "normal"),
                    ("·", "sep"),
                    ("keep originals", "normal"),
                ),
                estimate="~38 s · ~180 MB saved",
                primary="Start convert",
            )
        )

    def _head(self, theme: Theme) -> QWidget:
        head = QFrame()
        head.setObjectName("SessionHead")
        head.setFixedHeight(SIZES["session_head"])
        self._head_frame = head
        row = QHBoxLayout(head)
        row.setContentsMargins(18, 0, 18, 0)
        row.setSpacing(12)
        row.addWidget(label("Images", size=13, color=theme.text_3, name="Crumb"))
        row.addWidget(label("/", size=13, color=theme.text_3, name="CrumbSep"))
        row.addWidget(
            label("Convert to WebP", size=14.5, weight=600, color=theme.text, name="CrumbStrong")
        )
        row.addStretch(1)
        row.addWidget(Chip(theme, "24 files", num="1.24 GB", icon="folder"))
        row.addWidget(Button(theme, "Preview plan", icon="eye"))
        return head

    def set_compact(self, compact: bool) -> None:
        if self._head_frame is not None:
            key = "session_head_compact" if compact else "session_head"
            self._head_frame.setFixedHeight(SIZES[key])
        if self.drop_zone is not None:
            self.drop_zone.set_compact(compact)

    def _body(self, theme: Theme) -> QWidget:
        body = QWidget()
        row = QHBoxLayout(body)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        row.addWidget(self._canvas(theme), 1)
        self.inspector = self._inspector(theme)
        row.addWidget(self.inspector)
        return body

    def _canvas(self, theme: Theme) -> QWidget:
        canvas = QWidget()
        column = QVBoxLayout(canvas)
        column.setContentsMargins(16, 14, 16, 0)
        column.setSpacing(10)

        self.drop_zone = DropZone(
            theme,
            "Drop images here",
            "or browse — PNG, JPG, TIFF, BMP, WebP · up to 20,000 files",
            (
                Button(theme, "Add files", icon="plus"),
                IconButton(theme, "folder", box=32, tooltip="Add folder"),
            ),
        )
        column.addWidget(self.drop_zone)


        list_head = QWidget()
        head_row = QHBoxLayout(list_head)
        head_row.setContentsMargins(0, 0, 0, 0)
        head_row.setSpacing(8)
        head_row.addWidget(
            label("INPUTS", size=11, weight=700, name="ListTitle", color=theme.text_3, spacing=0.6)
        )
        head_row.addWidget(Chip(theme, "selected", num="24", accent=True, num_first=True))
        head_row.addStretch(1)
        head_row.addWidget(Segmented(theme, ("All", "Images", "Issues")))
        head_row.addWidget(IconButton(theme, "list", size=14, tooltip="List view"))
        head_row.addWidget(IconButton(theme, "grid", size=14, tooltip="Grid view"))
        list_head.setFixedHeight(30)
        column.addWidget(list_head)

        column.addWidget(FileTable(theme, ("File", "Size", "Dimensions"), ROWS), 1)

        foot = QWidget()
        foot_row = QHBoxLayout(foot)
        foot_row.setContentsMargins(2, 8, 2, 12)
        foot_row.setSpacing(4)
        foot_row.addWidget(label("22", size=11.5, weight=600, name="ListFootStrong", color=theme.text_2))
        foot_row.addWidget(label("ready", size=11.5, name="ListFoot", color=theme.text_3))
        foot_row.addSpacing(6)
        foot_row.addWidget(label("·", size=11.5, name="ListFoot", color=theme.text_3))
        foot_row.addSpacing(6)
        foot_row.addWidget(
            label("2 need attention", size=11.5, name="ListFootWarn", color=theme.warn)
        )
        foot_row.addStretch(1)
        foot_row.addWidget(label("Output →", size=11.5, name="ListFoot", color=theme.text_3))
        foot_row.addWidget(
            label("C:\\Out\\WebP", size=11.5, mono=True, name="MonoValue", color=theme.text_2)
        )
        column.addWidget(foot)
        return canvas

    def _inspector(self, theme: Theme) -> Inspector:
        inspector = Inspector(theme)

        fmt = inspector.add_group("Format")
        fmt.add(Segmented(theme, ("WebP", "AVIF", "JPEG"), full=True))
        fmt.add(RangeField(theme, "Quality", hint="visually lossless", minimum=40, maximum=100, value=85))
        fmt.add(
            SelectField(
                theme,
                "Method",
                ("6 — balanced", "4 — fast", "8 — smallest"),
                hint="slower = smaller",
            ),
            gap=2,
        )

        resize = inspector.add_group("Resize")
        resize.add(TextField(theme, "Fit within", value="2560", mono=True, suffix="px"))
        resize.add(
            SwitchRow(
                theme,
                "Don’t enlarge",
                note="Keep originals smaller than the limit",
                checked=True,
            ),
            gap=0,
        )
        resize.add(SwitchRow(theme, "Preserve aspect ratio", checked=True), gap=2)

        metadata = inspector.add_group("Metadata")
        metadata.add(SwitchRow(theme, "Keep EXIF", checked=True), gap=0)
        metadata.add(
            SwitchRow(
                theme,
                "Strip GPS location",
                note="Recommended when sharing",
                checked=True,
            ),
            gap=2,
        )

        output = inspector.add_group("Output")
        output.add(TextField(theme, "Destination", value="C:\\Out\\WebP", mono=True))
        output.add(TextField(theme, "Name pattern", value="{name}.webp", mono=True))
        output.add(SwitchRow(theme, "Keep originals", checked=True), gap=0)
        output.add(SwitchRow(theme, "Overwrite existing", checked=False), gap=2)

        advanced = inspector.add_group("Advanced", collapsed=True)
        advanced.add(SwitchRow(theme, "Copy color profile", checked=True), gap=0)
        advanced.add(SwitchRow(theme, "Threads per job", checked=False), gap=2)

        inspector.finish(
            f'<b style="color:{theme.text_2}">Runs in this tab.</b> '
            "Other tabs keep their own inputs, settings and jobs — start as many as you want."
        )
        return inspector
