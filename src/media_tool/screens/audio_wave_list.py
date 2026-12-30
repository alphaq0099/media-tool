"""Inline per-row waveform editor list for Audio Trim / Split / Join.

When an editing action is active, the multi-column audio table transforms into
one full-width waveform row per file with Play/Pause/Stop preview of the active
range via ``ffplay``. Switching back to Convert/Volume/Normalize/Tags restores
the normal table with zero idle background work.
"""
from __future__ import annotations

import subprocess
import time
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QMimeData, Qt, QTimer, Signal
from PySide6.QtGui import QDrag, QPalette
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ..design.primitives import CheckBox, ElidedLabel, IconButton, label
from ..design.tokens import Theme, qcolor
from ..waveform_ui import WaveCanvas, WaveWorker, stamp


def _wave_palette(theme: Theme) -> QPalette:
    pal = QPalette()
    pal.setColor(QPalette.ColorRole.Base, qcolor(theme.surface_2))
    pal.setColor(QPalette.ColorRole.Mid, qcolor(theme.border))
    pal.setColor(QPalette.ColorRole.Link, qcolor(theme.accent))
    pal.setColor(QPalette.ColorRole.PlaceholderText, qcolor(theme.text_3))
    pal.setColor(QPalette.ColorRole.WindowText, qcolor(theme.text))
    return pal


ROW_MIME = "application/x-media-tool-audio-wave-row"


class AudioWaveRow(QFrame):
    playRequested = Signal(str)
    stopRequested = Signal(str)
    rangeEdited = Signal(str, float, float)
    rangesEdited = Signal(str, list)

    def __init__(
        self,
        theme: Theme,
        *,
        path: str,
        name: str,
        extension: str,
        duration: str,
        selected: bool,
        mode: str = "trim",
        order_index: int = 0,
        thumbnail=None,
        wave_data: dict[str, Any] | None = None,
        initial_ranges: list[tuple[float, float]] | None = None,
        on_toggle: Callable[[bool], None] | None = None,
        on_remove: Callable[[], None] | None = None,
    ):
        super().__init__()
        self.theme = theme
        self.path = path
        self.mode = mode
        self._selected = bool(selected)
        self._on_toggle = on_toggle
        self._playing = False
        self._paused = False
        self._drag_start = None
        self.setObjectName("AudioWaveRow")
        self._apply_style()

        column = QVBoxLayout(self)
        column.setContentsMargins(12, 8, 12, 8)
        column.setSpacing(6)

        # Header row: [grip + #N in join], checkbox, thumb, name, range/parts, [+ in split], play/pause, stop, remove
        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(10)

        self.drag_handle = QLabel("⋮⋮")
        self.drag_handle.setFixedWidth(16)
        self.drag_handle.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.drag_handle.setCursor(Qt.CursorShape.OpenHandCursor)
        self.drag_handle.setToolTip("Drag to reorder joined tracks")
        self.drag_handle.setStyleSheet(
            f"QLabel {{ color: {theme.text_3}; font-size: 13px; font-weight: 700; }}"
        )
        self.drag_handle.setVisible(mode == "join")
        self.drag_handle.mousePressEvent = self._handle_press
        self.drag_handle.mouseMoveEvent = self._handle_move
        head.addWidget(self.drag_handle)

        self.order_badge = label(f"#{order_index}" if order_index else "", size=10.5,
                                 mono=True, weight=700, color=theme.accent)
        self.order_badge.setFixedWidth(22)
        self.order_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.order_badge.setVisible(mode == "join" and order_index > 0)
        head.addWidget(self.order_badge)

        self.check = CheckBox(theme, self._selected)
        self.check.setCursor(Qt.CursorShape.PointingHandCursor)
        self.check.mouseReleaseEvent = self._toggle_event
        head.addWidget(self.check)

        self._thumb = QLabel()
        self._thumb.setFixedSize(44, 30)
        self._thumb.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._thumb.setStyleSheet(
            f"QLabel {{ background: {theme.surface_2}; border: 1px solid {theme.border}; "
            f"border-radius: 5px; color: {theme.text_2}; font-size: 9px; font-weight: 700; }}"
        )
        self._extension = extension.upper()
        self.set_thumbnail(thumbnail)
        head.addWidget(self._thumb)

        head.addWidget(ElidedLabel(name, theme, size=12.5, color=theme.text), 1)

        self.range_label = label(duration or "—", size=11, mono=True, color=theme.text_2)
        head.addWidget(self.range_label)

        self.add_split_btn = IconButton(
            theme, "plus", size=12, box=26,
            tooltip="Split active range in half (or double-click waveform; right-click or Delete removes a part)")
        self.add_split_btn.clicked.connect(self._split_active)
        self.add_split_btn.setVisible(mode == "split")
        head.addWidget(self.add_split_btn)

        self.play_btn = IconButton(theme, "play", size=13, box=26, tooltip="Play selected range")
        self.play_btn.clicked.connect(lambda: self.playRequested.emit(self.path))
        head.addWidget(self.play_btn)

        self.stop_btn = IconButton(theme, "stop", size=11, box=26, tooltip="Stop preview")
        self.stop_btn.clicked.connect(lambda: self.stopRequested.emit(self.path))
        head.addWidget(self.stop_btn)

        if on_remove is not None:
            remove = IconButton(theme, "x", size=13, box=26, tooltip="Remove")
            remove.clicked.connect(on_remove)
            head.addWidget(remove)

        column.addLayout(head)

        self.canvas = WaveCanvas(self)
        self.canvas.multi_range = (mode == "split")
        self.canvas.setFixedHeight(104)
        self.canvas.setMinimumHeight(104)
        self.canvas.setPalette(_wave_palette(theme))
        if mode == "split":
            self.canvas.setToolTip(
                "Drag pin edges to adjust parts. Double-click to split or add a part. "
                "Right-click a part or press Delete to remove it.")
        elif mode == "join":
            self.canvas.setToolTip(
                "Drag start/end pins to trim this track before joining. "
                "Drag the ⋮⋮ handle to reorder tracks.")
        self.canvas.edited.connect(self._on_edited)
        self.canvas.rangesChanged.connect(self._on_ranges_changed)
        if wave_data is not None:
            self.set_wave_data(wave_data, initial_ranges=initial_ranges)
        column.addWidget(self.canvas)

    def _handle_press(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_start = event.position().toPoint()

    def _handle_move(self, event) -> None:
        if self._drag_start is None or not (event.buttons() & Qt.MouseButton.LeftButton):
            return
        if (event.position().toPoint() - self._drag_start).manhattanLength() < 6:
            return
        self._drag_start = None
        drag = QDrag(self)
        mime = QMimeData()
        mime.setData(ROW_MIME, self.path.encode("utf-8"))
        drag.setMimeData(mime)
        drag.exec(Qt.DropAction.MoveAction)

    def set_order_index(self, index: int) -> None:
        self.order_badge.setText(f"#{index}" if index else "")
        self.order_badge.setVisible(self.mode == "join" and index > 0)

    def _split_active(self) -> None:
        self.canvas.split_selected()

    def _apply_style(self) -> None:
        if self._selected:
            self.setStyleSheet(
                f"QFrame#AudioWaveRow {{ background: {self.theme.accent_soft}; "
                f"border-bottom: 1px solid {self.theme.border_2}; }}"
            )
        else:
            self.setStyleSheet(
                f"QFrame#AudioWaveRow {{ background: transparent; "
                f"border-bottom: 1px solid {self.theme.border}; }}"
            )

    def _toggle_event(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._selected = not self._selected
            self.check.setChecked(self._selected)
            self._apply_style()
            if self._on_toggle is not None:
                self._on_toggle(self._selected)

    def set_thumbnail(self, pixmap) -> None:
        if pixmap is not None and not pixmap.isNull():
            scaled = pixmap.scaled(
                42, 28,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            self._thumb.setPixmap(scaled)
        else:
            self._thumb.clear()
            self._thumb.setText(self._extension[:5])

    def set_wave_data(
        self,
        data: dict[str, Any],
        *,
        initial_ranges: list[tuple[float, float]] | None = None,
    ) -> None:
        self.canvas.data = data
        duration = float(data.get("duration") or 0)
        if initial_ranges:
            self.canvas.set_ranges(initial_ranges)
        elif duration > 0 and not self.canvas.ranges:
            self.canvas.ranges = [(0.0, duration)]
            self.canvas.selected = 0
        self._update_range_label()
        self.canvas.update()

    def _update_range_label(self) -> None:
        if not self.canvas.ranges:
            return
        start, end = self.canvas.ranges[self.canvas.selected]
        text = f"{stamp(start)} – {stamp(end)}"
        if self.mode == "split" and len(self.canvas.ranges) > 1:
            text = f"{len(self.canvas.ranges)} parts · {text}"
        self.range_label.setText(text)

    def current_range(self) -> tuple[float, float]:
        if self.canvas.ranges:
            return tuple(self.canvas.ranges[self.canvas.selected])
        duration = float((self.canvas.data or {}).get("duration") or 0)
        return (0.0, duration)

    def set_playback_state(self, *, playing: bool, paused: bool = False) -> None:
        from ..design import icons

        self._playing = playing
        self._paused = paused
        icon_name = "pause" if (playing and not paused) else "play"
        tip = "Pause preview" if (playing and not paused) else "Play selected range"
        self.play_btn.setIcon(icons.icon(
            icon_name,
            self.theme.accent if playing else self.theme.text_2,
            13,
            active=self.theme.text,
        ))
        self.play_btn.setToolTip(tip)

    def _on_edited(self, start: float, end: float) -> None:
        self._update_range_label()
        self.rangeEdited.emit(self.path, start, end)

    def _on_ranges_changed(self, ranges: list) -> None:
        self._update_range_label()
        self.rangesEdited.emit(self.path, list(ranges))


class AudioWaveList(QScrollArea):
    """Scrollable list of inline waveform rows with sequential decoding & ffplay."""

    rangeEdited = Signal(str, float, float)
    rangesEdited = Signal(str, list)
    orderChanged = Signal(list)

    def __init__(self, theme: Theme, view, parent: QWidget | None = None):
        super().__init__(parent)
        self.theme = theme
        self._view = view
        self._mode = "trim"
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

        self._rows: dict[str, AudioWaveRow] = {}
        self._order: list[str] = []
        self._wave_cache: dict[str, dict[str, Any]] = {}
        self._row_ranges: dict[str, list[tuple[float, float]]] = {}
        self._failed_paths: set[str] = set()
        self._worker: WaveWorker | None = None

        self._proc: subprocess.Popen | None = None
        self._playing_path: str = ""
        self._paused = False
        self._play_started_at = 0.0
        self._play_offset = 0.0
        self._play_end = 0.0
        self._poll = QTimer(self)
        self._poll.setInterval(200)
        self._poll.timeout.connect(self._check_playback)

        self.destroyed.connect(self.stop_all)

    def set_mode(self, mode: str) -> None:
        self._mode = mode if mode in ("trim", "split", "join") else "trim"

    def set_row_ranges(self, path: str, ranges: list[tuple[float, float]]) -> None:
        cleaned = [(float(s), float(e)) for s, e in ranges]
        self._row_ranges[path] = cleaned
        row = self._rows.get(path)
        if row is not None and row.canvas.data is not None:
            row.canvas.set_ranges(cleaned)
            row._update_range_label()

    def current_order(self) -> list[str]:
        return list(self._order)

    def row_ranges(self) -> dict[str, tuple[float, float]]:
        result: dict[str, tuple[float, float]] = {}
        for path, row in self._rows.items():
            if row.canvas.ranges:
                result[path] = tuple(row.canvas.ranges[row.canvas.selected])
            elif path in self._row_ranges and self._row_ranges[path]:
                result[path] = tuple(self._row_ranges[path][0])
        return result

    def set_items(self, items: list[dict[str, Any]]) -> None:
        self.stop_playback()
        while self._layout.count() > 1:
            entry = self._layout.takeAt(0)
            widget = entry.widget()
            if widget is not None:
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()
        self._rows.clear()
        self._order = []
        for pos, item in enumerate(items):
            path = item["path"]
            self._order.append(path)
            saved = item.get("ranges") or self._row_ranges.get(path)
            row = AudioWaveRow(
                self.theme,
                path=path,
                name=item["name"],
                extension=item["extension"],
                duration=item["duration"],
                selected=item["selected"],
                mode=self._mode,
                order_index=pos + 1,
                thumbnail=item.get("thumbnail"),
                wave_data=self._wave_cache.get(path),
                initial_ranges=list(saved) if saved else None,
                on_toggle=item.get("on_toggle"),
                on_remove=item.get("on_remove"),
            )
            row.playRequested.connect(self._toggle_play)
            row.stopRequested.connect(lambda _p: self.stop_playback())
            row.rangeEdited.connect(self._handle_range_edited)
            row.rangesEdited.connect(self._handle_ranges_edited)
            self._rows[path] = row
            self._layout.insertWidget(pos, row)
        self._pump_next()

    def _handle_range_edited(self, path: str, start: float, end: float) -> None:
        if path in self._rows and self._rows[path].canvas.ranges:
            self._row_ranges[path] = list(self._rows[path].canvas.ranges)
        else:
            self._row_ranges[path] = [(start, end)]
        self.rangeEdited.emit(path, start, end)

    def _handle_ranges_edited(self, path: str, ranges: list) -> None:
        self._row_ranges[path] = [(float(s), float(e)) for s, e in ranges]
        self.rangesEdited.emit(path, list(self._row_ranges[path]))

    # -- drag-to-reorder (join mode) -------------------------------------
    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if self._mode == "join" and event.mimeData().hasFormat(ROW_MIME):
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event) -> None:  # noqa: N802
        if self._mode == "join" and event.mimeData().hasFormat(ROW_MIME):
            event.acceptProposedAction()
            return
        super().dragMoveEvent(event)

    def dropEvent(self, event) -> None:  # noqa: N802
        if self._mode != "join" or not event.mimeData().hasFormat(ROW_MIME):
            return super().dropEvent(event)
        src_path = bytes(event.mimeData().data(ROW_MIME)).decode("utf-8", errors="ignore")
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
            self._relayout_order()
            self.orderChanged.emit(list(self._order))
        event.acceptProposedAction()

    def _relayout_order(self) -> None:
        for idx, path in enumerate(self._order):
            row = self._rows.get(path)
            if row is not None:
                self._layout.removeWidget(row)
                self._layout.insertWidget(idx, row)
                row.set_order_index(idx + 1)

    def update_thumbnail(self, path: str, pixmap) -> None:
        row = self._rows.get(path)
        if row is not None:
            row.set_thumbnail(pixmap)

    # -- waveform decoding -----------------------------------------------
    def _pump_next(self) -> None:
        if self._worker is not None or not self.isVisible():
            return
        for target in list(self._rows):
            if target in self._wave_cache or target in self._failed_paths:
                continue
            from ..domain import FileRecord
            try:
                record = FileRecord.from_path(Path(target))
            except Exception:
                self._failed_paths.add(target)
                continue
            worker = WaveWorker(target, record, 0, self)
            worker.ready.connect(self._wave_ready)
            worker.failed.connect(lambda _msg, p=target: self._wave_failed(p))
            worker.finished.connect(lambda w=worker: self._worker_done(w))
            self._worker = worker
            if hasattr(self._view, "track"):
                self._view.track(worker)
            worker.start()
            return

    def _wave_ready(self, key: str, data: dict[str, Any]) -> None:
        self._wave_cache[key] = data
        row = self._rows.get(key)
        if row is not None:
            row.set_wave_data(data, initial_ranges=self._row_ranges.get(key))

    def _wave_failed(self, path: str) -> None:
        self._failed_paths.add(path)

    def _worker_done(self, worker: WaveWorker) -> None:
        if self._worker is worker:
            self._worker = None
        self._pump_next()

    # -- ffplay preview --------------------------------------------------
    def _toggle_play(self, path: str) -> None:
        row = self._rows.get(path)
        if row is None:
            return
        if self._playing_path == path and self._proc is not None and not self._paused:
            # Pause by terminating ffplay and saving elapsed position.
            self._play_offset += max(0.0, time.monotonic() - self._play_started_at)
            self._kill_proc()
            self._paused = True
            self._poll.stop()
            row.set_playback_state(playing=True, paused=True)
            return
        start, end = row.current_range()
        if self._playing_path == path and self._paused:
            resume_at = min(max(start, self._play_offset), max(start, end - 0.1))
            self._start_ffplay(path, resume_at, end)
            return
        self.stop_playback()
        self._start_ffplay(path, start, end)

    def _start_ffplay(self, path: str, start: float, end: float) -> None:
        from ..tool_paths import resolve_tool
        ffplay = resolve_tool("ffplay")
        if not ffplay:
            return
        duration = max(0.1, end - start) if end > start else 0.0
        args = [ffplay, "-nodisp", "-autoexit", "-loglevel", "quiet",
                "-ss", f"{max(0.0, start):.3f}"]
        if duration > 0:
            args.extend(["-t", f"{duration:.3f}"])
        args.append(path)
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            self._proc = subprocess.Popen(
                args,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=flags,
            )
        except OSError:
            self._proc = None
            return
        self._playing_path = path
        self._paused = False
        self._play_started_at = time.monotonic()
        self._play_offset = max(0.0, start)
        self._play_end = end
        row = self._rows.get(path)
        if row is not None:
            row.set_playback_state(playing=True, paused=False)
        self._poll.start()

    def _check_playback(self) -> None:
        if self._proc is None or self._proc.poll() is not None:
            self.stop_playback()

    def _kill_proc(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=1.5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    def stop_playback(self) -> None:
        self._poll.stop()
        self._kill_proc()
        prev = self._playing_path
        self._playing_path = ""
        self._paused = False
        if prev and prev in self._rows:
            self._rows[prev].set_playback_state(playing=False, paused=False)

    def stop_worker(self) -> None:
        worker = self._worker
        if worker is not None:
            self._worker = None
            try:
                worker.requestInterruption()
                worker.wait(500)
            except RuntimeError:
                pass

    def stop_all(self) -> None:
        self.stop_playback()
        self.stop_worker()

    def resume(self) -> None:
        self._pump_next()
