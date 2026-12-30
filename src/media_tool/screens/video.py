"""Video: the second real engine screen.

The layout follows the prototype and the Images screen (head, canvas,
inspector, run bar) while every control maps onto the Video manifest. The
prototype's codec/frames controls are replaced by the settings this planner
really accepts: container, action, codec, quality or size target, resize,
track selection and the output rules. Planning runs through the wrapped
FFmpeg engine, so the sheet previews exactly what the lane will run.
"""
from __future__ import annotations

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
from ..video_formats import HEVC_QUALITY, VP9_QUALITY
from .base import (
    VIDEO_FILTER,
    VIDEO_SUFFIXES,
    PlanTask,
    format_duration,
    ordered_selection,
    readable_size,
    without_ui_keys,
)

if TYPE_CHECKING:  # pragma: no cover - typing only
    from ..sessions.window import SessionView


DEFAULTS: dict[str, Any] = {
    "destination": "",
    "extension": "mp4",
    "video_action": "convert",
    "video_mode": "quality",
    "video_codec": "h264",
    "video_crf": 23,
    "video_preset": "veryfast",
    "video_threads": 2,
    "video_audio": 1,
    "video_allow_omissions": False,
    "video_audio_mode": "single",
    "video_audio_tracks": "",
    "video_subtitle_mode": "none",
    "video_subtitle_tracks": "",
    "video_target_size": 10.0,
    "video_target_unit": "MB",
    "video_audio_kbps": 128,
    "video_reuse_analysis": False,
    "resize_mode": "none",
    "resize_width": 1920,
    "resize_height": 1080,
    "resize_percent": 50,
    "resize_aspect": True,
    "resize_no_upscale": True,
    "keep_originals": True,
    "delete_permanently": False,
    "collision": "unique",
}

CONTAINERS = ("mp4", "mkv", "webm")
CONTAINER_LABELS = ("MP4", "MKV", "WebM")
CODECS = ("h264", "hevc", "vp9")
CODEC_LABELS = ("H.264", "H.265", "VP9")
CODEC_NAMES = dict(zip(CODECS, CODEC_LABELS))
COMPATIBLE_CODECS = {"mp4": (0, 1), "mkv": (0, 1), "webm": (2,)}
ACTIONS = ("convert", "remux")
ACTION_LABELS = ("Convert", "Remux")
MODES = ("quality", "target_size")
MODE_LABELS = ("Quality", "Target size")
PRESETS = ("superfast", "veryfast", "medium")
PRESET_LABELS = ("Fastest", "Fast", "Balanced")
QUALITY_CRFS = (28, 23, 20, 18)
QUALITY_NAMES = ("Low", "Balanced", "High", "Best")
# The planner accepts these four keys for every codec and maps them to that
# codec's own CRF, so the preset list must show the value it will really use.
QUALITY_LEVELS = {
    "h264": dict(zip(QUALITY_CRFS, QUALITY_CRFS)),
    "hevc": HEVC_QUALITY,
    "vp9": VP9_QUALITY,
}


def quality_labels(codec: str) -> tuple[str, ...]:
    levels = QUALITY_LEVELS.get(codec, QUALITY_LEVELS["h264"])
    return tuple(f"{name} ({levels[crf]})"
                 for name, crf in zip(QUALITY_NAMES, QUALITY_CRFS))


AUDIO_MODES = ("single", "all", "custom", "none")
AUDIO_LABELS = ("One track", "All tracks", "Choose tracks", "No audio")
AUDIO_KBPS = (64, 96, 128, 192, 256, 320)
SUBTITLE_MODES = ("none", "all", "custom")
SUBTITLE_LABELS = ("None", "All tracks", "Choose tracks")
RESIZE_MODES = ("none", "dimensions", "percent")
RESIZE_LABELS = ("Keep original", "Fit within", "Percent")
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


class VideoScreen(QWidget):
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
        self._plan: Any = None
        self._plan_task: PlanTask | None = None
        self._start_when_planned = False
        self._durations: dict[str, str] = {}
        self._meta_cache: dict[str, dict[str, str]] = {}
        self._meta_worker = None
        self._row_index: dict[str, int] = {}
        from .thumbnails import ThumbnailLoader
        self._thumbs = ThumbnailLoader(self, view, "video", self._thumb_ready)
        self.destroyed.connect(self._stop_meta_worker)
        self._updating = True
        self._build()
        self._updating = False
        self._sync_controls()
        self._refresh()

    # -- construction ----------------------------------------------------
    def _build(self) -> None:
        self.setObjectName("VideoScreen")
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
            primary="Start encode",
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
        row.addWidget(label("Video", size=13, color=self.theme.text_3, name="Crumb"))
        row.addWidget(label("/", size=13, color=self.theme.text_3, name="CrumbSep"))
        self.mode_crumb = label("Convert", size=14.5, weight=600, color=self.theme.text,
                                name="CrumbStrong")
        row.addWidget(self.mode_crumb)
        row.addStretch(1)
        self.files_chip = Chip(self.theme, "0 files", num="0 B", icon="film")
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
            "Drop videos here",
            "or browse — MP4, MKV, MOV, AVI, WebM · folders are scanned",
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
        self.mode_chip = Chip(self.theme, "MP4 · H.264", icon="film")
        head_row.addWidget(self.mode_chip)
        list_head.setFixedHeight(30)
        column.addWidget(list_head)

        self.table = FileTable(
            self.theme,
            ("File", "Resolution", "Codec", "FPS", "Bitrate", "Streams",
             "Folder", "Created", "Aspect", "Container", "Audio", "Size", "Duration"),
            (),
            col_widths=(104, 108, 66, 86, 76, 128, 96, 70, 82, 134, 76, 72),
            default_hidden=("Folder", "Created", "Aspect", "Container", "Audio"),
        )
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
        foot.setVisible(False)
        column.addWidget(foot)
        column.addSpacing(14)
        return canvas

    def _inspector(self) -> Inspector:
        inspector = Inspector(self.theme)
        inspector.reset_button.clicked.connect(self.reset)

        codec = inspector.add_group("Codec")
        self.codec_group = codec
        action = str(self.settings.get("video_action", "convert"))
        self.action_seg = Segmented(
            self.theme, ACTION_LABELS,
            index=ACTIONS.index(action) if action in ACTIONS else 0,
            full=True, on_change=lambda _index: self._action_changed())
        codec.add(self.action_seg)

        container = str(self.settings.get("extension", "mp4"))
        self.container_seg = Segmented(
            self.theme, CONTAINER_LABELS,
            index=CONTAINERS.index(container) if container in CONTAINERS else 0,
            full=True, on_change=lambda _index: self._container_changed())
        codec.add(self.container_seg, gap=8)

        selected_codec = str(self.settings.get("video_codec", "h264"))
        self.codec_seg = Segmented(
            self.theme, CODEC_LABELS,
            index=CODECS.index(selected_codec) if selected_codec in CODECS else 0,
            full=True, on_change=lambda _index: self._codec_changed())
        codec.add(self.codec_seg, gap=8)

        mode = str(self.settings.get("video_mode", "quality"))
        self.mode_seg = Segmented(
            self.theme, MODE_LABELS,
            index=MODES.index(mode) if mode in MODES else 0,
            full=True, on_change=lambda _index: self._mode_changed())
        codec.add(self.mode_seg, gap=8)

        self.quality_range = RangeField(
            self.theme, "Quality (CRF)", hint="lower = better", minimum=16, maximum=30,
            value=_clamp(_whole(str(self.settings.get("video_crf", 23)), 23), 16, 30))
        self.quality_range.slider.valueChanged.connect(self._changed)

        crf = _whole(str(self.settings.get("video_crf", 23)), 23)
        nearest = min(range(len(QUALITY_CRFS)),
                      key=lambda index: abs(QUALITY_CRFS[index] - crf))
        self.quality_select = SelectField(
            self.theme, "Quality preset", quality_labels(selected_codec),
            hint=f"{CODEC_NAMES[selected_codec]} levels", index=nearest)
        self.quality_select.select.currentIndexChanged.connect(self._changed)

        self.target_size = TextField(
            self.theme, "Maximum size per file",
            value=f"{float(self.settings.get('video_target_size', 10) or 10):g}",
            mono=True)
        self.target_size.edit.textChanged.connect(self._changed)
        self.target_unit = Segmented(
            self.theme, ("MB", "MiB"),
            index=1 if str(self.settings.get("video_target_unit", "MB")) == "MiB" else 0,
            on_change=lambda _index: self._changed())
        target_row = QWidget()
        target_column = QVBoxLayout(target_row)
        target_column.setContentsMargins(0, 0, 0, 0)
        target_column.setSpacing(6)
        target_column.addWidget(self.target_size)
        target_column.addWidget(self.target_unit)
        self.target_row = target_row

        # Quality offers three shapes for the same slot: a CRF slider, a
        # codec-specific preset, or a target-size row. One fixed holder keeps
        # Speed and Picture from moving when the mode changes.
        self.quality_slot = FieldSlot()
        self.quality_slot.hold(self.quality_range, self.quality_select, target_row)
        codec.add(self.quality_slot, gap=8)

        preset = str(self.settings.get("video_preset", "veryfast"))
        self.speed = SelectField(
            self.theme, "Speed", PRESET_LABELS,
            index=PRESETS.index(preset) if preset in PRESETS else 1,
            hint="faster uses less CPU")
        self.speed.select.currentIndexChanged.connect(self._changed)
        codec.add(self.speed)

        picture = inspector.add_group("Resize")
        self.picture_group = picture
        resize = str(self.settings.get("resize_mode", "none"))
        self.resize_mode = SelectField(
            self.theme, "Size", RESIZE_LABELS,
            index=RESIZE_MODES.index(resize) if resize in RESIZE_MODES else 0)
        self.resize_mode.select.currentIndexChanged.connect(self._resize_changed)
        picture.add(self.resize_mode)
        self.fit_width = TextField(
            self.theme, "Width", value=str(self.settings.get("resize_width", 1920)),
            mono=True, suffix="px")
        self.fit_width.edit.textChanged.connect(self._changed)
        self.fit_height = TextField(
            self.theme, "Height", value=str(self.settings.get("resize_height", 1080)),
            mono=True, suffix="px")
        self.fit_height.edit.textChanged.connect(self._changed)
        fit_row = QWidget()
        fit_column = QVBoxLayout(fit_row)
        fit_column.setContentsMargins(0, 0, 0, 0)
        fit_column.setSpacing(8)
        fit_column.addWidget(self.fit_width)
        fit_column.addWidget(self.fit_height)
        self.fit_row = fit_row
        self.scale = TextField(
            self.theme, "Scale", value=str(self.settings.get("resize_percent", 50)),
            mono=True, suffix="%")
        self.scale.edit.textChanged.connect(self._changed)
        self.size_slot = FieldSlot()
        self.size_slot.hold(fit_row, self.scale)
        picture.add(self.size_slot)
        self.no_upscale = SwitchRow(
            self.theme, "Don’t enlarge", note="Keep videos smaller than the limit",
            checked=bool(self.settings.get("resize_no_upscale", True)))
        self.no_upscale.switch.toggled.connect(self._changed)
        picture.add(self.no_upscale, gap=0)
        self.aspect = SwitchRow(
            self.theme, "Preserve aspect ratio",
            checked=bool(self.settings.get("resize_aspect", True)))
        self.aspect.switch.toggled.connect(self._changed)
        picture.add(self.aspect, gap=2)

        audio = inspector.add_group("Audio")
        self.audio_group = audio
        audio_mode = str(self.settings.get("video_audio_mode", "single"))
        self.audio_mode = SelectField(
            self.theme, "Audio tracks", AUDIO_LABELS,
            index=AUDIO_MODES.index(audio_mode) if audio_mode in AUDIO_MODES else 0)
        self.audio_mode.select.currentIndexChanged.connect(self._audio_changed)
        audio.add(self.audio_mode)
        self.audio_track = TextField(
            self.theme, "Track number", value=str(self.settings.get("video_audio", 1)),
            mono=True)
        self.audio_track.edit.textChanged.connect(self._changed)
        self.audio_tracks = TextField(
            self.theme, "Tracks, e.g. 2, 1",
            value=str(self.settings.get("video_audio_tracks", "")), mono=True)
        self.audio_tracks.edit.textChanged.connect(self._changed)
        self.track_slot = FieldSlot()
        self.track_slot.hold(self.audio_track, self.audio_tracks)
        audio.add(self.track_slot)
        bitrate = _whole(str(self.settings.get("video_audio_kbps", 128)), 128)
        bitrate_index = min(range(len(AUDIO_KBPS)),
                            key=lambda index: abs(AUDIO_KBPS[index] - bitrate))
        self.audio_kbps = SelectField(
            self.theme, "Audio bitrate", tuple(f"{rate} kb/s" for rate in AUDIO_KBPS),
            index=bitrate_index, hint="per track")
        self.audio_kbps.select.currentIndexChanged.connect(self._changed)
        audio.add(self.audio_kbps)

        subtitle_mode = str(self.settings.get("video_subtitle_mode", "none"))
        self.subtitle_mode = SelectField(
            self.theme, "Existing subtitles", SUBTITLE_LABELS,
            index=(SUBTITLE_MODES.index(subtitle_mode)
                   if subtitle_mode in SUBTITLE_MODES else 0))
        self.subtitle_mode.select.currentIndexChanged.connect(self._subtitle_changed)
        audio.add(self.subtitle_mode)
        self.subtitle_tracks = TextField(
            self.theme, "Subtitle tracks, e.g. 1, 2",
            value=str(self.settings.get("video_subtitle_tracks", "")), mono=True)
        self.subtitle_tracks.edit.textChanged.connect(self._changed)
        audio.add(self.subtitle_tracks, gap=2)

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
        self.threads = TextField(
            self.theme, "CPU threads", value=str(self.settings.get("video_threads", 2)),
            mono=True)
        self.threads.edit.textChanged.connect(self._changed)
        advanced.add(self.threads)
        self.reuse = SwitchRow(
            self.theme, "Reuse analysis on retry",
            note="Target size only; removed on success",
            checked=bool(self.settings.get("video_reuse_analysis", False)))
        self.reuse.switch.toggled.connect(self._changed)
        advanced.add(self.reuse, gap=0)
        self.omissions = SwitchRow(
            self.theme, "Allow omitted tracks",
            note="Continue after an explicit Review",
            checked=bool(self.settings.get("video_allow_omissions", False)))
        self.omissions.switch.toggled.connect(self._changed)
        advanced.add(self.omissions, gap=2)
        advanced.set_summary("3 options")

        return inspector

    # -- state -----------------------------------------------------------
    def _container(self) -> str:
        return CONTAINERS[_clamp(self.container_seg.current(), 0, len(CONTAINERS) - 1)]

    def _codec(self) -> str:
        return CODECS[_clamp(self.codec_seg.current(), 0, len(CODECS) - 1)]

    def _action(self) -> str:
        return ACTIONS[_clamp(self.action_seg.current(), 0, len(ACTIONS) - 1)]

    def _mode(self) -> str:
        return MODES[_clamp(self.mode_seg.current(), 0, len(MODES) - 1)]

    def _paths(self) -> tuple[str, ...]:
        return tuple(self.session.inputs)

    def _plan_paths(self) -> tuple[str, ...]:
        return tuple(path for path in self._paths() if path in self._selected)

    def _supported(self, path: str) -> bool:
        return Path(path).suffix.casefold() in VIDEO_SUFFIXES

    def _ui_settings(self) -> dict[str, Any]:
        codec = self._codec()
        if codec == "h264":
            crf = int(self.quality_range.slider.value())
        else:
            crf = QUALITY_CRFS[_clamp(self.quality_select.select.currentIndex(), 0,
                                      len(QUALITY_CRFS) - 1)]
        resize = RESIZE_MODES[_clamp(self.resize_mode.select.currentIndex(), 0,
                                     len(RESIZE_MODES) - 1)]
        width = _clamp(_whole(self.fit_width.edit.text(), 1920), 1, 20000)
        height = _clamp(_whole(self.fit_height.edit.text(), 1080), 1, 20000)
        percent = _clamp(_whole(self.scale.edit.text(), 50), 1, 400)
        target = _number(self.target_size.edit.text(), 10.0)
        target = max(0.1, min(100000.0, target))
        audio_mode = AUDIO_MODES[_clamp(self.audio_mode.select.currentIndex(), 0,
                                        len(AUDIO_MODES) - 1)]
        subtitle_mode = SUBTITLE_MODES[_clamp(self.subtitle_mode.select.currentIndex(), 0,
                                              len(SUBTITLE_MODES) - 1)]
        return {
            "destination": self.destination.edit.text().strip(),
            "extension": self._container(),
            "video_action": self._action(),
            "video_mode": self._mode(),
            "video_codec": codec,
            "video_crf": crf,
            "video_preset": PRESETS[_clamp(self.speed.select.currentIndex(), 0,
                                           len(PRESETS) - 1)],
            "video_threads": _clamp(_whole(self.threads.edit.text(), 2), 1, 8),
            "video_audio": _clamp(_whole(self.audio_track.edit.text(), 1), 0, 99),
            "video_allow_omissions": self.omissions.switch.isChecked(),
            "video_audio_mode": audio_mode,
            "video_audio_tracks": self.audio_tracks.edit.text().strip(),
            "video_subtitle_mode": subtitle_mode,
            "video_subtitle_tracks": self.subtitle_tracks.edit.text().strip(),
            "video_target_size": target,
            "video_target_unit": "MiB" if self.target_unit.current() == 1 else "MB",
            "video_audio_kbps": AUDIO_KBPS[_clamp(self.audio_kbps.select.currentIndex(), 0,
                                                  len(AUDIO_KBPS) - 1)],
            "video_reuse_analysis": self.reuse.switch.isChecked(),
            "resize_mode": resize,
            "resize_width": width,
            "resize_height": height,
            "resize_percent": percent,
            "resize_aspect": self.aspect.switch.isChecked(),
            "resize_no_upscale": self.no_upscale.switch.isChecked(),
            "keep_originals": not self.delete_original.switch.isChecked(),
            "delete_permanently": (self.delete_original.switch.isChecked()
                                   and self.delete_permanently.switch.isChecked()),
            "collision": "unique" if self.unique.switch.isChecked() else "skip",
        }

    def _engine_settings(self) -> dict[str, Any]:
        """The draft as the engine may see it.

        Remux copies streams, so quality and resize stay in the draft but must
        not reach the planner; switching back to Convert restores them exactly.
        """
        values = self._ui_settings()
        if values["video_action"] == "remux":
            values["video_mode"] = "quality"
            values["resize_mode"] = "none"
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

    def _delete_changed(self, checked: bool) -> None:
        if not checked:
            self.delete_permanently.switch.setChecked(False)
        self.delete_permanently.setVisible(bool(checked))
        self._changed()

    def _changed(self, *_args) -> None:
        if self._updating or not hasattr(self, "destination"):
            return
        if hasattr(self, "delete_permanently"):
            self.delete_permanently.setVisible(self.delete_original.switch.isChecked())
        self._sync_settings()
        self._sync_summaries()
        self._update_summary()

    def _sync_summaries(self) -> None:
        if not hasattr(self, "codec_group"):
            return
        remux = self._action() == "remux"
        mode = "Remux" if remux else (
            "Target size" if self._mode() == "target_size" else "Convert")
        self.codec_group.set_summary(
            f"{self._container().upper()} · {CODEC_NAMES[self._codec()]} · {mode}")
        if remux:
            picture = "Untouched"
        else:
            index = max(0, min(len(RESIZE_LABELS) - 1,
                               self.resize_mode.select.currentIndex()))
            picture = RESIZE_LABELS[index]
        self.picture_group.set_summary(picture)
        index = max(0, min(len(AUDIO_LABELS) - 1,
                           self.audio_mode.select.currentIndex()))
        self.audio_group.set_summary(AUDIO_LABELS[index])
        destination = self.destination.edit.text().strip()
        self.output_group.set_summary(destination or "Beside each source")

    # -- control coupling ------------------------------------------------
    def _anchor(self, widget):
        """Keep the control under the pointer in place across a relayout."""
        from contextlib import nullcontext

        inspector = getattr(self, "inspector", None)
        return inspector.anchor_scroll(widget) if inspector is not None else nullcontext()

    def _set_codec_silently(self, index: int) -> None:
        previous = self._updating
        self._updating = True
        try:
            self.codec_seg.set_index(index)
        finally:
            self._updating = previous

    def _set_mode_silently(self, index: int) -> None:
        previous = self._updating
        self._updating = True
        try:
            self.mode_seg.set_index(index)
        finally:
            self._updating = previous

    def _action_changed(self, *_args) -> None:
        if self._updating:
            return
        with self._anchor(self.action_seg):
            self._sync_controls()
            self._changed()

    def _container_changed(self, *_args) -> None:
        if self._updating:
            return
        with self._anchor(self.container_seg):
            self._sync_controls()
            self._changed()

    def _codec_changed(self, *_args) -> None:
        if self._updating:
            return
        codec = self._codec()
        current = self.quality_range.slider.value()
        nearest = min(range(len(QUALITY_CRFS)),
                      key=lambda index: abs(QUALITY_CRFS[index] - current))
        self.quality_select.select.set_items(quality_labels(codec), index=nearest)
        self.quality_select.set_hint(f"{CODEC_NAMES[codec]} levels")
        with self._anchor(self.codec_seg):
            self._sync_controls()
            self._changed()

    def _mode_changed(self, *_args) -> None:
        if self._updating:
            return
        with self._anchor(self.mode_seg):
            self._sync_controls()
            self._changed()

    def _resize_changed(self, *_args) -> None:
        if self._updating:
            return
        with self._anchor(self.resize_mode):
            self._sync_resize()
            self._changed()

    def _audio_changed(self, *_args) -> None:
        if self._updating:
            return
        with self._anchor(self.audio_mode):
            self._sync_tracks()
            self._changed()

    def _subtitle_changed(self, *_args) -> None:
        if self._updating:
            return
        with self._anchor(self.subtitle_mode):
            self._sync_tracks()
            self._changed()

    def _sync_controls(self) -> None:
        if not hasattr(self, "container_seg"):
            return
        remux = self._action() == "remux"
        container = self._container()
        allowed = COMPATIBLE_CODECS.get(container, (0, 1))
        for index, button in enumerate(self.codec_seg._buttons):
            button.setEnabled(index in allowed and not remux)
        if self.codec_seg.current() not in allowed:
            self._set_codec_silently(allowed[0])
        set_available(self.codec_seg, not remux, "Remux copies the source codec")
        self.codec_seg.setVisible(not remux)

        codec = self._codec()
        labels = quality_labels(codec)
        select = self.quality_select.select
        if select.count() != len(labels) or select.itemText(0) != labels[0]:
            select.set_items(labels)
        self.quality_select.set_hint(f"{CODEC_NAMES[codec]} levels")
        self.mode_seg.set_item_enabled(1, not remux and codec != "vp9")
        if codec == "vp9" and self.mode_seg.current() == 1:
            self._set_mode_silently(0)
        mode = self._mode()

        target = mode == "target_size" and not remux
        if remux:
            self.quality_slot.reveal(None)
        elif target:
            self.quality_slot.reveal(self.target_row)
        elif codec == "h264":
            self.quality_slot.reveal(self.quality_range)
        else:
            self.quality_slot.reveal(self.quality_select)
        self.quality_slot.setVisible(not remux)
        self.quality_range.setVisible(not remux and not target and codec == "h264")
        set_available(
            self.quality_range,
            not remux and not target and codec == "h264",
            "H.264 renders CRF" if not remux and not target else
            ("Target size only" if target else "No re-encode"))
        self.quality_select.setVisible(not remux and not target and codec != "h264")
        set_available(
            self.quality_select,
            not remux and not target and codec != "h264",
            f"{CODEC_NAMES[codec]} levels" if not remux and not target else
            ("Target size only" if target else "No re-encode"))
        self.target_size.setVisible(target)
        set_available(
            self.target_size, target, "Target size only")
        self.target_unit.setVisible(target)
        set_available(
            self.target_unit, target, "Target size only")
        self.speed.setVisible(not remux)
        set_available(self.speed, not remux, "Remux does not re-encode")
        self.mode_seg.setVisible(not remux)
        set_available(self.mode_seg, not remux, "Remux does not re-encode")
        self.reuse.setVisible(not remux and target)
        set_available(self.reuse, not remux and target, "Target size only")

        self._sync_resize()
        self._sync_tracks()

        if hasattr(self, "mode_crumb"):
            self.mode_crumb.setText(
                "Remux" if remux else ("Target size" if target else "Convert"))
        if hasattr(self, "mode_chip"):
            detail = (f"{container.upper()} · remux" if remux else
                      f"{container.upper()} · {CODEC_NAMES[codec]}")
            self.mode_chip.set_values(detail)
        if hasattr(self, "runbar"):
            if remux:
                self.runbar.primary.setText("Start remux")
            elif target:
                self.runbar.primary.setText("Start compress")
            else:
                self.runbar.primary.setText("Start encode")
        self._sync_summaries()

    def _sync_resize(self) -> None:
        if not hasattr(self, "resize_mode"):
            return
        remux = self._action() == "remux"
        mode = RESIZE_MODES[_clamp(self.resize_mode.select.currentIndex(), 0,
                                   len(RESIZE_MODES) - 1)]
        if remux or mode == "none":
            self.size_slot.reveal(None)
            self.size_slot.setVisible(False)
        elif mode == "dimensions":
            self.size_slot.reveal(self.fit_row)
            self.size_slot.setVisible(True)
        else:
            self.size_slot.reveal(self.scale)
            self.size_slot.setVisible(True)
        set_available(self.resize_mode, not remux, "Remux keeps the source size")
        self.fit_width.setVisible(not remux and mode == "dimensions")
        set_available(
            self.fit_width, not remux and mode == "dimensions", "Fit within only")
        self.fit_height.setVisible(not remux and mode == "dimensions")
        set_available(
            self.fit_height, not remux and mode == "dimensions", "Fit within only")
        self.scale.setVisible(not remux and mode == "percent")
        set_available(
            self.scale, not remux and mode == "percent", "Percent only")
        self.no_upscale.setVisible(not remux and mode != "none")
        set_available(
            self.no_upscale, not remux and mode != "none",
            "Nothing is being resized" if not remux else "Remux keeps the source size")
        self.aspect.setVisible(not remux and mode == "dimensions")
        set_available(
            self.aspect, not remux and mode == "dimensions", "Fit within only")

    def _sync_tracks(self) -> None:
        if not hasattr(self, "audio_mode"):
            return
        audio = AUDIO_MODES[_clamp(self.audio_mode.select.currentIndex(), 0,
                                   len(AUDIO_MODES) - 1)]
        if audio == "single":
            self.track_slot.reveal(self.audio_track)
        elif audio == "custom":
            self.track_slot.reveal(self.audio_tracks)
        else:
            self.track_slot.reveal(None)
        self.track_slot.setVisible(audio in ("single", "custom"))
        self.audio_track.setVisible(audio == "single")
        set_available(self.audio_track, audio == "single", "Single track only")
        self.audio_tracks.setVisible(audio == "custom")
        set_available(self.audio_tracks, audio == "custom", "Choose tracks only")
        subtitle = SUBTITLE_MODES[_clamp(self.subtitle_mode.select.currentIndex(), 0,
                                         len(SUBTITLE_MODES) - 1)]
        self.subtitle_tracks.setVisible(subtitle == "custom")
        set_available(
            self.subtitle_tracks, subtitle == "custom", "Choose tracks only")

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
        for path in paths:
            item = Path(path)
            folder = item.parent.name or str(item.parent)
            try:
                info = item.stat()
                size = info.st_size
                created = datetime.fromtimestamp(info.st_ctime).strftime("%Y-%m-%d")
                exists = True
            except OSError:
                size = 0
                created = "—"
                exists = False
            total += size
            supported = exists and self._supported(path)
            if supported:
                ready += 1
            else:
                issues += 1
            note = "" if supported else ("· missing" if not exists else "· unsupported here")
            meta = self._meta_cache.get(str(Path(path)), {})
            duration = meta.get("duration") or self._durations.get(str(Path(path)), "—")
            rows.append(dict(
                name=item.name or path,
                extension=(item.suffix.lstrip(".") or "file")[:5],
                size=readable_size(size) if exists else "—",
                detail=duration,
                selected=path in self._selected,
                note=note,
                on_remove=lambda _checked=False, value=path: self.remove(value),
                on_toggle=lambda value, key=path: self.toggle(key, value),
                thumbnail=self._thumbs.get(path),
                extras=(
                    meta.get("resolution", "—"),
                    meta.get("codec", "—"),
                    meta.get("fps", "—"),
                    meta.get("bitrate", "—"),
                    meta.get("streams", "—"),
                    folder,
                    created,
                    meta.get("aspect", "—"),
                    meta.get("container", "—"),
                    meta.get("audio", "—"),
                ),
            ))
        self._row_index = {path: idx for idx, path in enumerate(paths)}
        self.table.set_rows(rows)
        live = [p for p in paths if Path(p).is_file() and self._supported(p)]
        self._thumbs.load(live)
        self._load_video_meta(live)
        self.files_chip.set_values(f"{len(paths)} files", readable_size(total))
        self.selected_chip.set_values(num=str(len(self._selected)))
        self.ready_label.setText(str(ready))
        if not paths:
            self.attention_label.setText("add videos to begin")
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

    def _load_video_meta(self, paths: list[str]) -> None:
        self._stop_meta_worker()
        if not self.isVisible():
            return
        missing = [p for p in paths if str(Path(p)) not in self._meta_cache]
        if not missing:
            return
        from .thumbnails import VideoMetaWorker

        worker = VideoMetaWorker(missing, self)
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
        if meta.get("duration") and meta["duration"] != "—":
            self._durations[key] = meta["duration"]
        index = self._row_index.get(path)
        if index is not None:
            item = Path(path)
            folder = item.parent.name or str(item.parent)
            try:
                created = datetime.fromtimestamp(item.stat().st_ctime).strftime("%Y-%m-%d")
            except OSError:
                created = "—"
            self.table.update_cells(
                index,
                extras=(
                    meta.get("resolution", "—"),
                    meta.get("codec", "—"),
                    meta.get("fps", "—"),
                    meta.get("bitrate", "—"),
                    meta.get("streams", "—"),
                    folder,
                    created,
                    meta.get("aspect", "—"),
                    meta.get("container", "—"),
                    meta.get("audio", "—"),
                ),
                detail=meta.get("duration", "—"),
            )

    def _thumb_ready(self, path: str, pixmap) -> None:
        index = self._row_index.get(path)
        if index is not None:
            self.table.update_thumbnail(index, pixmap)

    def hideEvent(self, event) -> None:  # noqa: N802
        self._thumbs.stop()
        self._stop_meta_worker()
        super().hideEvent(event)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._thumbs.resume()
        if hasattr(self, "_shown"):
            live = [p for p in self._shown if Path(p).is_file() and self._supported(p)]
            self._load_video_meta(live)

    def _summary(self) -> tuple[tuple[str, str], ...]:
        count = len(self._selected)
        settings = self._ui_settings() if hasattr(self, "destination") else self.settings
        action = str(settings.get("video_action", "convert"))
        container = str(settings.get("extension", "mp4")).upper()
        codec = CODEC_NAMES.get(str(settings.get("video_codec", "h264")), "H.264")
        if action == "remux":
            detail = f"{container} · remux, no re-encode"
        elif str(settings.get("video_mode", "quality")) == "target_size":
            detail = (f"{container} · {codec} · "
                      f"{float(settings.get('video_target_size', 10)):g} "
                      f"{settings.get('video_target_unit', 'MB')} each")
        else:
            # The preset keys are shared across codecs; show the CRF the
            # chosen codec will actually use, not the H.264 key behind it.
            codec_id = str(settings.get("video_codec", "h264"))
            raw = int(settings.get("video_crf", 23))
            crf = QUALITY_LEVELS.get(codec_id, QUALITY_LEVELS["h264"]).get(raw, raw)
            detail = f"{container} · {codec} · CRF {crf}"
            mode = str(settings.get("resize_mode", "none"))
            if mode == "dimensions":
                detail += (f" · {int(settings.get('resize_width', 1920))}"
                           f"×{int(settings.get('resize_height', 1080))}")
            elif mode == "percent":
                detail += f" · {int(settings.get('resize_percent', 50))}%"
        keep = ("keep originals" if settings.get("keep_originals")
                else "delete permanently" if settings.get("delete_permanently")
                else "recycle originals")
        dest = str(settings.get("destination") or "").strip() or "Beside each source"
        return (
            (f"{count} video{'s' if count != 1 else ''}", "strong"),
            ("→", "sep"),
            (detail, "normal"),
            ("·", "sep"),
            (keep, "normal"),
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
            self, "Add videos", "", VIDEO_FILTER)
        if paths:
            self._add(paths)

    def add_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Add a folder of videos")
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
                "Video engine unavailable",
                "This window was started without an engine registry. Launch Media Tool "
                "normally to convert video.",
            )
            return None
        try:
            return loader.get("video")
        except Exception as error:
            self.view.notify("Video engine unavailable", str(error))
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
                             "Add videos or a folder, and keep at least one selected.")
            return
        engine = self._engine()
        if engine is None:
            return
        self._sync_settings()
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
        for item in plan.items:
            data = item.data if isinstance(item.data, dict) else {}
            spec = data.get("spec")
            if isinstance(spec, dict) and spec.get("duration"):
                self._durations[str(Path(item.source))] = format_duration(spec["duration"])
        self._refresh()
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
        settings = self._ui_settings()
        if (not confirmed
                and not settings.get("keep_originals", True)
                and settings.get("delete_permanently", False)):
            from .base import confirm_delete_permanently

            if not confirm_delete_permanently(
                self.view,
                self.theme,
                subtitle=f"{len(specs)} source file{'s' if len(specs) != 1 else ''} will bypass the Recycle Bin",
                message=(
                    "Verified original videos will be deleted permanently after processing. "
                    "This cannot be undone."
                ),
                note="Turn off Delete permanently to keep a Recycle Bin copy instead.",
                confirm_label="Delete permanently",
                on_confirm=lambda: self._start_plan(plan, confirmed=True),
            ):
                return
        extension = str(settings.get("extension", "mp4")).upper()
        remux = str(settings.get("video_action", "convert")) == "remux"
        action = "remux" if remux else "encode"
        title = f"{len(specs)} videos → {extension} {action}"
        self.view.start_job(title, "video", specs)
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
            if self._action() == "remux":
                action_text = f"Start {len(specs)} remux"
            else:
                action_text = (f"Start {len(specs)} encode"
                               f"{'s' if len(specs) != 1 else ''}")
            actions.append((action_text, lambda: self._start_plan(plan), True))
        count = len(specs)
        subtitle = (f"{count} output{'s' if count != 1 else ''} · "
                    f"{readable_size(plan.estimated_bytes)} input"
                    if specs else "Nothing runnable — review the issues")
        review_count = sum(1 for issue in plan.issues if issue.code == "review")
        if review_count:
            subtitle += (f" · {review_count} need{'s' if review_count == 1 else ''} review")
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
        review = [issue for issue in plan.issues if issue.code == "review"]
        notes = [issue for issue in plan.issues
                 if issue.severity.value != "error" and issue.code != "review"]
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

        if review:
            box = QFrame()
            box.setObjectName("SheetIssueBox")
            rows = QVBoxLayout(box)
            rows.setContentsMargins(12, 10, 12, 10)
            rows.setSpacing(4)
            rows.addWidget(label("Needs review before it can run", size=11.5, weight=600,
                                 color=self.theme.warn, wrap=True))
            for issue in review[:8]:
                text = issue.message if not issue.path else f"{issue.path.name}: {issue.message}"
                rows.addWidget(label(text, size=11.5, color=self.theme.warn, wrap=True))
            if len(review) > 8:
                rows.addWidget(label(f"… and {len(review) - 8} more", size=11,
                                     color=self.theme.text_3))
            rows.addWidget(label(
                "Enable Allow omitted tracks in Advanced, then preview again.",
                size=11, color=self.theme.text_3, wrap=True))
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
            note = label(notes[0].message, size=11, color=self.theme.text_3, wrap=True)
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
                "or browse — MP4, MKV, MOV, AVI, WebM" if compact else
                "or browse — MP4, MKV, MOV, AVI, WebM · folders are scanned")

    def theme_changed(self, theme) -> None:
        """The pane is rebuilt on a theme switch; this hook exists for parity."""
        return None
