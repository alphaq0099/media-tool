"""Visual PDF page grid and draggable file order list for DocumentsScreen.

Powers six tasks with a single shared ``pypdfium2``-backed widget:
- **render** (PDF to images): click pages to choose which ones to export
- **extract**: click pages to keep
- **remove**: click pages to drop (marked in danger tint)
- **reorder**: drag page cards to set page order
- **split**: click dividers between pages to create split ranges
- **rotate**: rotate preview live and sync the target rotation angle

Plus ``FileOrderList`` for drag-to-reorder on **merge** and **images_pdf**.
All background rendering stops cleanly on hide/destroy with zero idle timers.
"""
from __future__ import annotations

from collections import OrderedDict
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QMimeData, Qt, QThread, Signal
from PySide6.QtGui import QDrag, QImage, QPainter, QPixmap, QTransform
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ..design.primitives import Button, CheckBox, ElidedLabel, IconButton, label
from ..design.tokens import Theme, qcolor

PAGE_MIME = "application/x-media-tool-pdf-page"
FILE_MIME = "application/x-media-tool-doc-order"
MAX_PREVIEW_PAGES = 120
MAX_CACHE_BYTES = 32 * 1024 * 1024


def format_pages(pages: list[int], *, collapse: bool = True) -> str:
    """Format 1-based page numbers as ``1, 3-5`` (or explicit order when ``collapse=False``)."""
    if not pages:
        return ""
    if not collapse:
        return ", ".join(str(p) for p in pages)
    ordered = sorted(set(pages))
    parts: list[str] = []
    start = end = ordered[0]
    for p in ordered[1:]:
        if p == end + 1:
            end = p
        else:
            parts.append(f"{start}-{end}" if end > start else str(start))
            start = end = p
    parts.append(f"{start}-{end}" if end > start else str(start))
    return ", ".join(parts)


def format_splits(page_count: int, breaks: set[int]) -> str:
    """Convert split-after boundaries (1-based) into ``1-3\\n4-6`` range lines."""
    if page_count <= 0:
        return ""
    valid = sorted(b for b in breaks if 1 <= b < page_count)
    lines: list[str] = []
    start = 1
    for b in valid:
        lines.append(f"{start}-{b}" if b > start else str(start))
        start = b + 1
    lines.append(f"{start}-{page_count}" if page_count > start else str(start))
    return "\n".join(lines)


class PdfPagesWorker(QThread):
    countReady = Signal(str, int)
    pageReady = Signal(str, int, object)

    def __init__(self, path: str, max_pages: int = MAX_PREVIEW_PAGES,
                 max_width: int = 136, max_height: int = 176,
                 parent: QWidget | None = None):
        super().__init__(parent)
        self.path = path
        self.max_pages = max_pages
        self.max_width = max_width
        self.max_height = max_height

    def cancel(self) -> None:
        try:
            self.requestInterruption()
        except RuntimeError:
            pass

    def run(self) -> None:
        try:
            import pypdfium2 as pdfium
        except Exception:
            return
        if self.isInterruptionRequested():
            return
        from .thumbnails import PDFIUM_LOCK
        with PDFIUM_LOCK:
            doc = None
            try:
                doc = pdfium.PdfDocument(self.path)
                total = len(doc)
                if self.isInterruptionRequested():
                    return
                self.countReady.emit(self.path, total)
                limit = min(total, self.max_pages)
                for idx in range(limit):
                    if self.isInterruptionRequested():
                        return
                    page = doc[idx]
                    pw, ph = page.get_size()
                    scale = min(self.max_width / max(pw, 1.0),
                                self.max_height / max(ph, 1.0), 1.5)
                    bitmap = page.render(scale=max(0.2, scale))
                    pil = bitmap.to_pil().convert("RGBA")
                    raw = pil.tobytes("raw", "RGBA")
                    image = QImage(raw, pil.width, pil.height,
                                   pil.width * 4, QImage.Format.Format_RGBA8888).copy()
                    if not self.isInterruptionRequested():
                        self.pageReady.emit(self.path, idx + 1, image)
            except Exception:
                return
            finally:
                if doc is not None:
                    try:
                        doc.close()
                    except Exception:
                        pass


class PdfPageCard(QFrame):
    clicked = Signal(int)
    rotateClicked = Signal(int)

    def __init__(
        self,
        theme: Theme,
        *,
        page_num: int,
        mode: str,
        selected: bool = False,
        removed: bool = False,
        rotation: int = 0,
        pixmap: QPixmap | None = None,
    ):
        super().__init__()
        self.theme = theme
        self.page_num = page_num
        self.mode = mode
        self._selected = selected
        self._removed = removed
        self._dragging = False
        self._drop_target = False
        self._rotation = rotation % 360
        self._raw_pixmap: QPixmap | None = pixmap
        self._drag_start = None
        self.setObjectName("PdfPageCard")
        self.setFixedSize(128, 166)
        self.setCursor(Qt.CursorShape.OpenHandCursor if mode == "reorder"
                       else Qt.CursorShape.PointingHandCursor)

        col = QVBoxLayout(self)
        col.setContentsMargins(6, 6, 6, 6)
        col.setSpacing(4)

        self._img = QLabel()
        self._img.setFixedSize(114, 128)
        self._img.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._img.setStyleSheet(
            f"QLabel {{ background: {theme.surface_2}; border-radius: 5px; "
            f"color: {theme.text_3}; font-size: 11px; }}"
        )
        col.addWidget(self._img, 0, Qt.AlignmentFlag.AlignCenter)

        foot = QHBoxLayout()
        foot.setContentsMargins(2, 0, 2, 0)
        foot.setSpacing(4)
        self._num_lbl = label(f"Page {page_num}", size=10.5, mono=True,
                              weight=600, color=theme.text_2)
        foot.addWidget(self._num_lbl, 1)

        self._state_lbl = label("", size=10, weight=700, color=theme.accent)
        foot.addWidget(self._state_lbl)

        self._rot_btn = Button(theme, "↻", variant="ghost", small=True)
        self._rot_btn.setFixedSize(22, 20)
        self._rot_btn.setToolTip("Rotate preview 90°")
        self._rot_btn.clicked.connect(lambda: self.rotateClicked.emit(self.page_num))
        self._rot_btn.setVisible(mode == "rotate")
        foot.addWidget(self._rot_btn)
        col.addLayout(foot)

        self.set_pixmap(pixmap)
        self._apply_style()

    def set_pixmap(self, pixmap: QPixmap | None) -> None:
        self._raw_pixmap = pixmap
        self._render_pixmap()

    def set_rotation(self, angle: int) -> None:
        self._rotation = angle % 360
        self._render_pixmap()

    def set_state(self, *, selected: bool = False, removed: bool = False) -> None:
        self._selected = selected
        self._removed = removed
        self._apply_style()

    def _render_pixmap(self) -> None:
        if self._raw_pixmap is not None and not self._raw_pixmap.isNull():
            pm = self._raw_pixmap
            if self._rotation:
                pm = pm.transformed(QTransform().rotate(self._rotation),
                                    Qt.TransformationMode.SmoothTransformation)
            scaled = pm.scaled(112, 126, Qt.AspectRatioMode.KeepAspectRatio,
                               Qt.TransformationMode.SmoothTransformation)
            self._img.setPixmap(scaled)
        else:
            self._img.clear()
            self._img.setText(str(self.page_num))

    def set_dragging(self, active: bool) -> None:
        self._dragging = active
        self._apply_style()

    def set_drop_target(self, active: bool) -> None:
        if self._drop_target != active:
            self._drop_target = active
            self._apply_style()

    def _apply_style(self) -> None:
        if self._dragging:
            bg, border, style, badge, color = (
                self.theme.surface_2, self.theme.accent_line, "dashed", "", self.theme.text_3)
        elif self._drop_target:
            bg, border, style, badge, color = (
                self.theme.accent_soft, self.theme.accent, "solid", "HERE", self.theme.accent)
        elif self._removed:
            c = qcolor(self.theme.danger)
            bg = f"rgba({c.red()}, {c.green()}, {c.blue()}, 34)"
            border, style, badge, color = self.theme.danger, "solid", "DROP", self.theme.danger
        elif self._selected:
            bg, border, style, badge, color = (
                self.theme.accent_soft, self.theme.accent, "solid", "✓", self.theme.accent)
        else:
            bg, border, style, badge, color = (
                self.theme.surface, self.theme.border, "solid", "", self.theme.text_2)
        self.setStyleSheet(
            f"QFrame#PdfPageCard {{ background: {bg}; border: 1.5px {style} {border}; "
            f"border-radius: 8px; }}"
        )
        self._state_lbl.setText(badge)
        self._state_lbl.setStyleSheet(f"QLabel {{ color: {color}; font-size: 10px; font-weight: 700; }}")

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            if self.mode == "reorder":
                self._drag_start = event.position().toPoint()
            else:
                self.clicked.emit(self.page_num)
        super().mousePressEvent(event)

    def _drag_preview(self) -> QPixmap:
        snapshot = self.grab()
        pad = 12
        canvas = QPixmap(snapshot.width() + pad * 2, snapshot.height() + pad * 2)
        canvas.fill(Qt.GlobalColor.transparent)
        painter = QPainter(canvas)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.translate(canvas.width() / 2.0, canvas.height() / 2.0)
        painter.rotate(-2.5)
        painter.setOpacity(0.9)
        painter.drawPixmap(-snapshot.width() // 2, -snapshot.height() // 2, snapshot)
        painter.end()
        return canvas

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if (self.mode != "reorder" or self._drag_start is None
                or not (event.buttons() & Qt.MouseButton.LeftButton)):
            return super().mouseMoveEvent(event)
        if (event.position().toPoint() - self._drag_start).manhattanLength() < 6:
            return
        hotspot = self._drag_start
        self._drag_start = None
        drag = QDrag(self)
        mime = QMimeData()
        mime.setData(PAGE_MIME, str(self.page_num).encode("utf-8"))
        drag.setMimeData(mime)
        preview = self._drag_preview()
        drag.setPixmap(preview)
        drag.setHotSpot(hotspot)
        self.set_dragging(True)
        try:
            drag.exec(Qt.DropAction.MoveAction)
        finally:
            self.set_dragging(False)


class PdfPageGrid(QScrollArea):
    """Shared interactive PDF page grid for render/extract/remove/reorder/split/rotate."""

    pagesChanged = Signal(str)
    rangesChanged = Signal(str)
    rotationChanged = Signal(int)
    activeFileChanged = Signal(str)
    removeFileRequested = Signal(str)

    def __init__(self, theme: Theme, parent: QWidget | None = None):
        super().__init__(parent)
        self.theme = theme
        self.setObjectName("TableCard")
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setAcceptDrops(True)

        self._host = QWidget()
        self._host.setObjectName("TableBody")
        self._host.setAcceptDrops(True)
        root = QVBoxLayout(self._host)
        root.setContentsMargins(12, 10, 12, 12)
        root.setSpacing(10)

        # Document tabs strip (shown when 2+ PDFs are loaded)
        self._tab_scroll = QScrollArea()
        self._tab_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._tab_scroll.setWidgetResizable(True)
        self._tab_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._tab_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._tab_scroll.setFixedHeight(36)
        self._tab_scroll.setStyleSheet(
            f"QScrollArea {{ background: transparent; border-bottom: 1px solid {theme.border}; }}"
        )
        self._tab_host = QWidget()
        self._tab_host.setStyleSheet("QWidget { background: transparent; }")
        self._tab_layout = QHBoxLayout(self._tab_host)
        self._tab_layout.setContentsMargins(0, 0, 0, 4)
        self._tab_layout.setSpacing(6)
        self._tab_layout.addStretch(1)
        self._tab_scroll.setWidget(self._tab_host)
        self._tab_scroll.setVisible(False)
        root.addWidget(self._tab_scroll)
        self._tab_buttons: dict[str, QFrame] = {}
        self._tab_state: dict[str, dict[str, Any]] = {}
        self._last_clicked_page: int | None = None
        self._drop_target_page: int | None = None

        # Header toolbar
        bar = QHBoxLayout()
        bar.setContentsMargins(0, 0, 0, 0)
        bar.setSpacing(8)
        self._title = ElidedLabel("Select a PDF to preview pages", theme,
                                  size=12, weight=600, color=theme.text)
        bar.addWidget(self._title, 1)
        self._hint = label("", size=11, color=theme.text_3)
        bar.addWidget(self._hint)
        self._select_all_btn = Button(theme, "Select all", variant="ghost", small=True)
        self._select_all_btn.clicked.connect(self._select_all)
        bar.addWidget(self._select_all_btn)
        self._clear_btn = Button(theme, "Clear", variant="ghost", small=True)
        self._clear_btn.clicked.connect(self._clear_selection)
        bar.addWidget(self._clear_btn)
        self._rotate_all_btn = Button(theme, "Rotate all ↻", variant="ghost", small=True)
        self._rotate_all_btn.clicked.connect(self._rotate_all)
        bar.addWidget(self._rotate_all_btn)
        root.addLayout(bar)

        self._grid_host = QWidget()
        self._grid = QGridLayout(self._grid_host)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setSpacing(10)
        self._grid.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        root.addWidget(self._grid_host, 1)
        self.setWidget(self._host)

        self._path = ""
        self._pdf_paths: list[str] = []
        self._mode = "extract"
        self._page_count = 0
        self._order: list[int] = []
        self._selected: set[int] = set()
        self._splits: set[int] = set()
        self._rotation = 90
        self._cards: dict[int, PdfPageCard] = {}
        self._cache: OrderedDict[tuple[str, int], QPixmap] = OrderedDict()
        self._cache_bytes = 0
        self._worker: PdfPagesWorker | None = None

        self.destroyed.connect(self.stop)

    def stop(self) -> None:
        worker = self._worker
        if worker is not None:
            self._worker = None
            worker.cancel()
            try:
                worker.wait(500)
            except RuntimeError:
                pass

    def _style_tab(self, pill: QFrame, active: bool) -> None:
        if active:
            pill.setStyleSheet(
                f"QFrame#PdfTabPill {{ background: {self.theme.accent_soft}; "
                f"border: 1px solid {self.theme.accent_line}; border-radius: 6px; }}"
                f"QPushButton#PdfTabLabel {{ background: transparent; border: none; color: {self.theme.accent}; "
                f"font-size: 11.5px; font-weight: 600; padding: 0px; }}"
            )
        else:
            pill.setStyleSheet(
                f"QFrame#PdfTabPill {{ background: transparent; "
                f"border: 1px solid transparent; border-radius: 6px; }}"
                f"QFrame#PdfTabPill:hover {{ background: {self.theme.surface_2}; }}"
                f"QPushButton#PdfTabLabel {{ background: transparent; border: none; color: {self.theme.text_2}; "
                f"font-size: 11.5px; font-weight: 500; padding: 0px; }}"
                f"QPushButton#PdfTabLabel:hover {{ color: {self.theme.text}; }}"
            )

    def _update_title(self, path: str, total: int = 0) -> None:
        if not path:
            self._title.setText("Add a PDF to preview its pages")
            return
        name = Path(path).name
        multi = len(self._pdf_paths) > 1
        if total > 0:
            suffix = f" (showing first {MAX_PREVIEW_PAGES})" if total > MAX_PREVIEW_PAGES else ""
            pages = f"{total} page{'s' if total != 1 else ''}{suffix}"
            self._title.setText(pages if multi else f"{name} · {pages}")
        else:
            self._title.setText("" if multi else name)

    def set_pdf_choices(self, paths: list[str], active: str) -> None:
        clean = [p for p in paths if Path(p).suffix.casefold() == ".pdf"]
        show_tabs = len(clean) > 1
        if clean != self._pdf_paths:
            self._pdf_paths = clean
            valid = set(clean)
            for stale in [k for k in self._tab_state if k not in valid]:
                self._tab_state.pop(stale, None)
            while self._tab_layout.count() > 1:
                entry = self._tab_layout.takeAt(0)
                w = entry.widget()
                if w is not None:
                    w.hide()
                    w.setParent(None)
                    w.deleteLater()
            self._tab_buttons.clear()
            for idx, p in enumerate(clean):
                full_name = Path(p).name
                short = full_name if len(full_name) <= 28 else full_name[:25] + "…"
                pill = QFrame()
                pill.setObjectName("PdfTabPill")
                pill.setFixedHeight(26)
                row = QHBoxLayout(pill)
                row.setContentsMargins(10, 0, 10, 0)
                row.setSpacing(6)
                btn = QPushButton(short)
                btn.setObjectName("PdfTabLabel")
                btn.setCursor(Qt.CursorShape.PointingHandCursor)
                btn.setToolTip(full_name)
                btn.clicked.connect(lambda _c=False, target=p: self._tab_clicked(target))
                row.addWidget(btn)
                rm = QPushButton("×")
                rm.setObjectName("PdfTabClose")
                rm.setFixedSize(16, 16)
                rm.setCursor(Qt.CursorShape.PointingHandCursor)
                rm.setToolTip(f"Remove {full_name}")
                rm.setStyleSheet(
                    f"QPushButton#PdfTabClose {{ padding: 0px; margin: 0px; border: none; "
                    f"border-radius: 4px; background: transparent; color: {self.theme.text_2}; "
                    f"font-size: 14px; font-weight: 500; text-align: center; }}"
                    f"QPushButton#PdfTabClose:hover {{ background: {self.theme.surface_3}; "
                    f"color: {self.theme.text}; }}"
                )
                rm.clicked.connect(lambda _c=False, target=p: self.removeFileRequested.emit(target))
                row.addWidget(rm, 0, Qt.AlignmentFlag.AlignVCenter)
                self._style_tab(pill, p == active)
                self._tab_buttons[p] = pill
                self._tab_layout.insertWidget(idx, pill)
        else:
            for p, pill in self._tab_buttons.items():
                self._style_tab(pill, p == active)
        self._tab_scroll.setVisible(show_tabs)
        if self._path:
            self._update_title(self._path, self._page_count)

    def _save_tab_state(self) -> None:
        if self._path and self._page_count > 0:
            self._tab_state[self._path] = {
                "selected": set(self._selected),
                "splits": set(self._splits),
                "order": list(self._order),
                "rotation": self._rotation,
            }

    def _restore_tab_state(self, path: str) -> None:
        state = self._tab_state.get(path)
        if not state:
            self._selected.clear()
            self._splits.clear()
            return
        self._selected = set(state.get("selected") or ())
        self._splits = set(state.get("splits") or ())
        saved_order = state.get("order") or []
        if saved_order and len(saved_order) == len(self._order):
            self._order = list(saved_order)
        saved_rot = state.get("rotation")
        if saved_rot in (90, 180, 270):
            self._rotation = saved_rot

    def _emit_current_state(self) -> None:
        if self._mode == "split":
            self.rangesChanged.emit(format_splits(self._page_count, self._splits))
        elif self._mode == "reorder":
            self.pagesChanged.emit(format_pages(self._order, collapse=False) if self._order else "")
        elif self._mode in ("render", "extract", "remove", "rotate"):
            self.pagesChanged.emit(format_pages(sorted(self._selected)))
            if self._mode == "rotate":
                self.rotationChanged.emit(self._rotation)

    def _tab_clicked(self, picked: str) -> None:
        for p, pill in self._tab_buttons.items():
            self._style_tab(pill, p == picked)
        if picked != self._path:
            self._save_tab_state()
            self.activeFileChanged.emit(picked)
            self.load(picked, self._mode, rotation=self._rotation)
            self._emit_current_state()

    def load(self, path: str, mode: str, *, rotation: int = 90) -> None:
        same_path = (path == self._path)
        self._mode = mode
        self._rotation = rotation if rotation in (90, 180, 270) else 90
        self._select_all_btn.setVisible(mode in ("extract", "remove", "render", "rotate"))
        self._clear_btn.setVisible(mode in ("extract", "remove", "render", "split"))
        self._rotate_all_btn.setVisible(mode == "rotate")
        hints = {
            "render": "Click pages to export",
            "extract": "Click pages to keep",
            "remove": "Click pages to remove",
            "reorder": "Drag cards to reorder",
            "split": "Click between pages to split",
            "rotate": "Click ↻ or select pages to rotate",
        }
        self._hint.setText(hints.get(mode, ""))

        if not path or not Path(path).is_file() or Path(path).suffix.casefold() != ".pdf":
            self.stop()
            self._path = ""
            self._page_count = 0
            self._order = []
            self._cards.clear()
            self._clear_grid()
            self._title.setText("Add a PDF to preview its pages")
            return

        if same_path and self._page_count > 0:
            self._rebuild_cards()
            return

        self.stop()
        if self._path and self._path != path:
            self._save_tab_state()
        self._path = path
        self._update_title(path, 0)
        self._page_count = 0
        self._order = []
        self._selected.clear()
        self._splits.clear()
        self._last_clicked_page = None
        self._cards.clear()
        self._clear_grid()

        worker = PdfPagesWorker(path, parent=self)
        worker.countReady.connect(self._on_count)
        worker.pageReady.connect(self._on_page)
        worker.finished.connect(lambda w=worker: self._on_done(w))
        self._worker = worker
        worker.start()

    def set_rotation(self, angle: int) -> None:
        self._rotation = angle if angle in (90, 180, 270) else 90
        if self._mode == "rotate":
            for num, card in self._cards.items():
                show_rot = self._rotation if (not self._selected or num in self._selected) else 0
                card.set_rotation(show_rot)

    def _on_count(self, path: str, total: int) -> None:
        if path != self._path:
            return
        self._page_count = total
        self._order = list(range(1, min(total, MAX_PREVIEW_PAGES) + 1))
        self._restore_tab_state(path)
        self._update_title(path, total)
        self._rebuild_cards()

    def _on_page(self, path: str, page_num: int, image: QImage) -> None:
        pixmap = QPixmap.fromImage(image)
        key = (path, page_num)
        cost = pixmap.width() * pixmap.height() * 4
        self._cache[key] = pixmap
        self._cache.move_to_end(key)
        self._cache_bytes += cost
        while self._cache_bytes > MAX_CACHE_BYTES and self._cache:
            _old_key, old = self._cache.popitem(last=False)
            self._cache_bytes -= old.width() * old.height() * 4
        if path == self._path and page_num in self._cards:
            self._cards[page_num].set_pixmap(pixmap)

    def _on_done(self, worker: PdfPagesWorker) -> None:
        if self._worker is worker:
            self._worker = None

    def _clear_grid(self) -> None:
        while self._grid.count():
            item = self._grid.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

    def _columns(self) -> int:
        width = max(320, self.viewport().width() - 24)
        step = 172 if self._mode == "split" else 138
        return max(2, width // step)

    def _rebuild_cards(self) -> None:
        self._clear_grid()
        self._cards.clear()
        cols = self._columns()
        row = col = 0
        for idx, page_num in enumerate(self._order):
            selected = page_num in self._selected and self._mode != "remove"
            removed = page_num in self._selected and self._mode == "remove"
            rot = 0
            if self._mode == "rotate":
                rot = self._rotation if (not self._selected or page_num in self._selected) else 0
            card = PdfPageCard(
                self.theme,
                page_num=page_num,
                mode=self._mode,
                selected=selected,
                removed=removed,
                rotation=rot,
                pixmap=self._cache.get((self._path, page_num)),
            )
            card.clicked.connect(self._card_clicked)
            card.rotateClicked.connect(self._rotate_one)
            self._cards[page_num] = card
            self._grid.addWidget(card, row, col)
            col += 1
            if self._mode == "split" and idx < len(self._order) - 1:
                active = page_num in self._splits
                div = Button(self.theme, "✂", variant="ghost", small=True)
                div.setFixedSize(28, 166)
                div.setToolTip("Toggle split after this page")
                div.setStyleSheet(
                    f"QPushButton {{ background: {self.theme.accent_soft if active else self.theme.surface}; "
                    f"border: {'1.5px solid ' + self.theme.accent if active else '1.5px dashed ' + self.theme.text_3}; "
                    f"border-radius: 6px; color: {self.theme.accent if active else self.theme.text_2}; "
                    f"font-size: 13px; padding: 0px; }}"
                    f"QPushButton:hover {{ background: {self.theme.accent_soft}; "
                    f"border: 1.5px dashed {self.theme.accent}; color: {self.theme.accent}; }}"
                )
                div.clicked.connect(lambda _c=False, p=page_num: self._toggle_split(p))
                self._grid.addWidget(div, row, col)
                col += 1
                if col >= cols * 2:
                    col = 0
                    row += 1
            elif col >= cols:
                col = 0
                row += 1

    def _card_clicked(self, page_num: int) -> None:
        if self._mode not in ("render", "extract", "remove", "rotate"):
            return
        shift = bool(QApplication.keyboardModifiers() & Qt.KeyboardModifier.ShiftModifier)
        if shift and self._last_clicked_page in self._order and page_num in self._order:
            a = self._order.index(self._last_clicked_page)
            b = self._order.index(page_num)
            lo, hi = (a, b) if a <= b else (b, a)
            select_state = page_num not in self._selected
            for num in self._order[lo:hi + 1]:
                if select_state:
                    self._selected.add(num)
                else:
                    self._selected.discard(num)
                c = self._cards.get(num)
                if c is not None:
                    c.set_state(
                        selected=num in self._selected and self._mode != "remove",
                        removed=num in self._selected and self._mode == "remove",
                    )
        else:
            if page_num in self._selected:
                self._selected.discard(page_num)
            else:
                self._selected.add(page_num)
            card = self._cards.get(page_num)
            if card is not None:
                card.set_state(
                    selected=page_num in self._selected and self._mode != "remove",
                    removed=page_num in self._selected and self._mode == "remove",
                )
        self._last_clicked_page = page_num
        if self._mode == "rotate":
            self.set_rotation(self._rotation)
        self.pagesChanged.emit(format_pages(sorted(self._selected)))

    def _toggle_split(self, after_page: int) -> None:
        if after_page in self._splits:
            self._splits.discard(after_page)
        else:
            self._splits.add(after_page)
        self._rebuild_cards()
        self.rangesChanged.emit(format_splits(self._page_count, self._splits))

    def _select_all(self) -> None:
        self._selected = set(self._order)
        for num, card in self._cards.items():
            card.set_state(
                selected=self._mode != "remove",
                removed=self._mode == "remove",
            )
        if self._mode == "rotate":
            self.set_rotation(self._rotation)
        self.pagesChanged.emit(format_pages(sorted(self._selected)))

    def _clear_selection(self) -> None:
        self._selected.clear()
        self._splits.clear()
        for card in self._cards.values():
            card.set_state(selected=False, removed=False)
        if self._mode == "split":
            self._rebuild_cards()
            self.rangesChanged.emit("")
        else:
            if self._mode == "rotate":
                self.set_rotation(self._rotation)
            self.pagesChanged.emit("")

    def _rotate_one(self, page_num: int) -> None:
        if page_num not in self._selected:
            self._selected.add(page_num)
        self._rotation = {90: 180, 180: 270, 270: 90}.get(self._rotation, 90)
        self.set_rotation(self._rotation)
        self.rotationChanged.emit(self._rotation)
        self.pagesChanged.emit(format_pages(sorted(self._selected)))

    def _rotate_all(self) -> None:
        self._rotation = {90: 180, 180: 270, 270: 90}.get(self._rotation, 90)
        self.set_rotation(self._rotation)
        self.rotationChanged.emit(self._rotation)

    # -- drag-to-reorder -------------------------------------------------
    def _set_drop_target(self, page_num: int | None) -> None:
        if self._drop_target_page == page_num:
            return
        if self._drop_target_page is not None and self._drop_target_page in self._cards:
            self._cards[self._drop_target_page].set_drop_target(False)
        self._drop_target_page = page_num
        if page_num is not None and page_num in self._cards:
            self._cards[page_num].set_drop_target(True)

    def _nearest_page(self, event) -> int | None:
        pos = self._grid_host.mapFrom(self, event.position().toPoint())
        best_page: int | None = None
        best_dist = 1e18
        for num in self._order:
            card = self._cards.get(num)
            if card is None:
                continue
            c = card.geometry().center()
            dist = (pos.x() - c.x()) ** 2 + (pos.y() - c.y()) ** 2
            if dist < best_dist:
                best_dist = dist
                best_page = num
        return best_page

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if self._mode == "reorder" and event.mimeData().hasFormat(PAGE_MIME):
            event.acceptProposedAction()
            self._set_drop_target(self._nearest_page(event))
            return
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event) -> None:  # noqa: N802
        if self._mode == "reorder" and event.mimeData().hasFormat(PAGE_MIME):
            event.acceptProposedAction()
            self._set_drop_target(self._nearest_page(event))
            return
        super().dragMoveEvent(event)

    def dragLeaveEvent(self, event) -> None:  # noqa: N802
        self._set_drop_target(None)
        super().dragLeaveEvent(event)

    def dropEvent(self, event) -> None:  # noqa: N802
        self._set_drop_target(None)
        if self._mode != "reorder" or not event.mimeData().hasFormat(PAGE_MIME):
            return super().dropEvent(event)
        try:
            src_page = int(bytes(event.mimeData().data(PAGE_MIME)).decode("utf-8"))
        except ValueError:
            return
        if src_page not in self._order:
            return
        nearest = self._nearest_page(event)
        target_index = self._order.index(nearest) if nearest in self._order else len(self._order) - 1
        old_index = self._order.index(src_page)
        if old_index != target_index:
            self._order.pop(old_index)
            self._order.insert(target_index, src_page)
            self._rebuild_cards()
            self.pagesChanged.emit(format_pages(self._order, collapse=False))
        event.acceptProposedAction()


class _OrderRow(QFrame):
    def __init__(
        self,
        theme: Theme,
        *,
        path: str,
        order_index: int,
        name: str,
        detail: str,
        size: str,
        extension: str,
        selected: bool,
        thumbnail: QPixmap | None = None,
        on_toggle: Callable[[bool], None] | None = None,
        on_remove: Callable[[], None] | None = None,
    ):
        super().__init__()
        self.theme = theme
        self.path = path
        self._selected = bool(selected)
        self._on_toggle = on_toggle
        self._drag_start = None
        self.setObjectName("DocOrderRow")
        self.setFixedHeight(50)
        self._apply_style()

        row = QHBoxLayout(self)
        row.setContentsMargins(12, 4, 10, 4)
        row.setSpacing(10)

        grip = QLabel("⋮⋮")
        grip.setFixedWidth(16)
        grip.setAlignment(Qt.AlignmentFlag.AlignCenter)
        grip.setCursor(Qt.CursorShape.OpenHandCursor)
        grip.setToolTip("Drag to reorder")
        grip.setStyleSheet(f"QLabel {{ color: {theme.text_3}; font-size: 13px; font-weight: 700; }}")
        grip.mousePressEvent = self._press
        grip.mouseMoveEvent = self._move
        row.addWidget(grip)

        self.badge = label(f"#{order_index}", size=10.5, mono=True, weight=700,
                           color=theme.accent)
        self.badge.setFixedWidth(26)
        self.badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        row.addWidget(self.badge)

        self.check = CheckBox(theme, self._selected)
        self.check.setCursor(Qt.CursorShape.PointingHandCursor)
        self.check.mouseReleaseEvent = self._toggle
        row.addWidget(self.check)

        thumb = QLabel()
        thumb.setFixedSize(44, 32)
        thumb.setAlignment(Qt.AlignmentFlag.AlignCenter)
        thumb.setStyleSheet(
            f"QLabel {{ background: {theme.surface_2}; border: 1px solid {theme.border}; "
            f"border-radius: 5px; color: {theme.text_2}; font-size: 9px; font-weight: 700; }}"
        )
        if thumbnail is not None and not thumbnail.isNull():
            thumb.setPixmap(thumbnail.scaled(
                42, 30, Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation))
        else:
            thumb.setText(extension.upper()[:5])
        row.addWidget(thumb)

        row.addWidget(ElidedLabel(name, theme, size=12.5, color=theme.text), 1)
        row.addWidget(label(size, size=11.5, mono=True, color=theme.text_2))
        row.addWidget(label(detail, size=11.5, mono=True, color=theme.text_2))
        if on_remove is not None:
            rm = IconButton(theme, "x", size=13, box=26, tooltip="Remove")
            rm.clicked.connect(on_remove)
            row.addWidget(rm)

    def _apply_style(self) -> None:
        bg = self.theme.accent_soft if self._selected else "transparent"
        border = self.theme.border_2 if self._selected else self.theme.border
        self.setStyleSheet(
            f"QFrame#DocOrderRow {{ background: {bg}; border-bottom: 1px solid {border}; }}"
        )

    def _toggle(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._selected = not self._selected
            self.check.setChecked(self._selected)
            self._apply_style()
            if self._on_toggle is not None:
                self._on_toggle(self._selected)

    def _press(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_start = event.position().toPoint()

    def _move(self, event) -> None:
        if self._drag_start is None or not (event.buttons() & Qt.MouseButton.LeftButton):
            return
        if (event.position().toPoint() - self._drag_start).manhattanLength() < 6:
            return
        self._drag_start = None
        drag = QDrag(self)
        mime = QMimeData()
        mime.setData(FILE_MIME, self.path.encode("utf-8"))
        drag.setMimeData(mime)
        drag.exec(Qt.DropAction.MoveAction)


class FileOrderList(QScrollArea):
    """Draggable file list for Merge PDFs and Images to PDF."""

    orderChanged = Signal(list)

    def __init__(self, theme: Theme, parent: QWidget | None = None):
        super().__init__(parent)
        self.theme = theme
        self.setObjectName("TableCard")
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setAcceptDrops(True)
        self._host = QWidget()
        self._host.setObjectName("TableBody")
        self._host.setAcceptDrops(True)
        self._layout = QVBoxLayout(self._host)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(0)
        self._layout.addStretch(1)
        self.setWidget(self._host)
        self._rows: dict[str, _OrderRow] = {}
        self._order: list[str] = []

    def set_items(self, items: list[dict[str, Any]]) -> None:
        while self._layout.count() > 1:
            entry = self._layout.takeAt(0)
            w = entry.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()
        self._rows.clear()
        self._order = []
        for idx, item in enumerate(items):
            path = item["path"]
            self._order.append(path)
            row = _OrderRow(
                self.theme,
                path=path,
                order_index=idx + 1,
                name=item["name"],
                detail=item["detail"],
                size=item["size"],
                extension=item["extension"],
                selected=item["selected"],
                thumbnail=item.get("thumbnail"),
                on_toggle=item.get("on_toggle"),
                on_remove=item.get("on_remove"),
            )
            self._rows[path] = row
            self._layout.insertWidget(idx, row)

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if event.mimeData().hasFormat(FILE_MIME):
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event) -> None:  # noqa: N802
        if event.mimeData().hasFormat(FILE_MIME):
            event.acceptProposedAction()
            return
        super().dragMoveEvent(event)

    def dropEvent(self, event) -> None:  # noqa: N802
        if not event.mimeData().hasFormat(FILE_MIME):
            return super().dropEvent(event)
        src_path = bytes(event.mimeData().data(FILE_MIME)).decode("utf-8", errors="ignore")
        if src_path not in self._order:
            return
        drop_y = event.position().y() + self.verticalScrollBar().value()
        target_index = len(self._order) - 1
        for idx, path in enumerate(self._order):
            row = self._rows.get(path)
            if row is not None and drop_y < row.geometry().center().y():
                target_index = idx
                break
        old_index = self._order.index(src_path)
        if old_index != target_index:
            self._order.pop(old_index)
            self._order.insert(target_index, src_path)
            for idx, path in enumerate(self._order):
                row = self._rows.get(path)
                if row is not None:
                    self._layout.removeWidget(row)
                    self._layout.insertWidget(idx, row)
                    row.badge.setText(f"#{idx + 1}")
            self.orderChanged.emit(list(self._order))
        event.acceptProposedAction()
