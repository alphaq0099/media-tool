"""Audio: the third real engine screen.

The layout follows Images and Video (head, canvas, inspector, run bar) while the
controls map onto the Audio manifest. Audio accepts both audio files and video
files, because extracting a track is the same operation as converting one.

The legacy form changed shape with the chosen task; this screen keeps every
control mounted and only hides what the current task cannot use, so a draft
survives switching from Trim to Split and back. Copy mode keeps the encode
draft visible but reduces it to a stream copy at the planning boundary, exactly
as Remux does on the Video screen.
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
    Segmented,
    SelectField,
    SwitchRow,
    TextAreaField,
    TextField,
    label,
)
from ..design.settings import FieldSlot, set_available
from ..design.shell import DropZone, FileTable, Inspector, RunBar
from ..design.tokens import SIZES
from .base import (
    AUDIO_FILTER,
    AUDIO_SUFFIXES,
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
    "extension": "mp3",
    "audio_action": "convert",
    "audio_mode": "encode",
    "audio_tracks_mode": "all",
    "audio_tracks": "",
    "audio_rate_mode": "quality",
    "audio_quality": 2,
    "audio_bitrate": 192,
    "audio_sample_rate": 0,
    "audio_channels": "preserve",
    "audio_start": "0",
    "audio_end": "",
    "audio_ranges": "",
    "audio_join_order": (),
    "audio_join_ranges": "",
    "audio_gain": 0.0,
    "audio_lufs": -16.0,
    "audio_true_peak": -1.5,
    "audio_fade_in": 0.0,
    "audio_fade_out": 0.0,
    "audio_tag_mode": "keep",
    "audio_tag_title": "",
    "audio_tag_artist": "",
    "audio_tag_album": "",
    "audio_tag_track": "",
    "audio_tag_date": "",
    "audio_tag_genre": "",
    "audio_cover_mode": "keep",
    "audio_cover_path": "",
    "keep_originals": True,
    "collision": "unique",
}

FORMATS = ("mp3", "m4a", "flac", "wav", "opus")
FORMAT_LABELS = ("MP3", "M4A", "FLAC", "WAV", "Opus")
FORMAT_NAMES = dict(zip(FORMATS, FORMAT_LABELS))
LOSSY = ("mp3", "m4a", "opus")
ACTIONS = ("convert", "trim", "split", "join", "tags", "volume", "normalize")
ACTION_LABELS = (
    "Convert / extract",
    "Trim",
    "Split",
    "Join",
    "Tags & cover",
    "Volume",
    "Normalize loudness",
)
ACTION_CRUMBS = ("Convert", "Trim", "Split", "Join", "Tags", "Volume", "Normalize")
ACTION_VERBS = ("audio", "trim", "split", "join", "tagging", "volume", "normalize")
MODES = ("encode", "copy")
MODE_LABELS = ("Convert audio", "Copy encoded audio")
TRACK_MODES = ("all", "single", "custom")
TRACK_LABELS = ("All tracks", "First track", "Choose tracks")
RATE_MODES = ("quality", "bitrate")
RATE_LABELS = ("Quality (VBR)", "Bitrate")
QUALITY_VALUES = (7, 4, 2, 0)
QUALITY_LABELS = ("Low (7)", "Balanced (4)", "High (2)", "Best (0)")
BITRATES = (32, 48, 64, 96, 128, 160, 192, 256, 320)
SAMPLE_RATES = (0, 8000, 11025, 12000, 16000, 22050, 24000, 32000, 44100,
                48000, 88200, 96000, 192000)
SAMPLE_LABELS = ("Automatic",) + tuple(f"{rate:,} Hz" for rate in SAMPLE_RATES[1:])
CHANNELS = ("preserve", "mono", "stereo")
CHANNEL_LABELS = ("Original channels", "Mono", "Stereo")
TAG_MODES = ("keep", "edit", "remove")
TAG_LABELS = ("Keep supported tags", "Edit supplied fields", "Remove tags")
COVER_MODES = ("keep", "replace", "remove")
COVER_LABELS = ("Keep cover", "Replace cover", "Remove cover")
TAG_FIELDS = (
    ("title", "Title"),
    ("artist", "Artist"),
    ("album", "Album"),
    ("track", "Track"),
    ("date", "Year / date"),
    ("genre", "Genre"),
)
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


def _nearest(values: tuple[int, ...], value: int) -> int:
    return min(range(len(values)), key=lambda index: abs(values[index] - value))


class AudioScreen(QWidget):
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
        self._syncing_wave = False
        self._join_order: tuple[str, ...] = tuple(self.settings.get("audio_join_order") or ())
        self._join_ranges: dict[str, tuple[float, float]] = self._load_join_ranges(
            self.settings.get("audio_join_ranges", ""))
        from .thumbnails import ThumbnailLoader
        self._thumbs = ThumbnailLoader(self, view, "audio", self._thumb_ready)
        self.destroyed.connect(self._stop_meta_worker)
        self._updating = True
        self._build()
        self._updating = False
        self._sync_controls()
        self.settings.update(self._ui_settings())
        self._refresh()

    # -- construction ----------------------------------------------------
    def _build(self) -> None:
        self.setObjectName("AudioScreen")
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
            primary="Start audio",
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
        row.addWidget(label("Audio", size=13, color=self.theme.text_3, name="Crumb"))
        row.addWidget(label("/", size=13, color=self.theme.text_3, name="CrumbSep"))
        self.mode_crumb = label("Convert", size=14.5, weight=600, color=self.theme.text,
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
            "Drop audio or video here",
            "or browse — MP3, M4A, FLAC, WAV, Opus, video · folders are scanned",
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
        self.mode_chip = Chip(self.theme, "MP3 · Convert", icon="sliders")
        head_row.addWidget(self.mode_chip)
        list_head.setFixedHeight(30)
        column.addWidget(list_head)

        self.table = FileTable(
            self.theme,
            ("File", "Codec", "Bitrate", "Sample rate", "Channels",
             "Artist", "Album", "Title", "Year", "Folder", "Modified", "Created",
             "Size", "Duration"),
            (),
            col_widths=(68, 86, 94, 78, 120, 120, 140, 62, 118, 96, 96, 76, 72),
            default_hidden=("Artist", "Album", "Title", "Year", "Folder", "Modified", "Created"),
        )
        column.addWidget(self.table, 1)

        from .audio_wave_list import AudioWaveList
        self.wave_list = AudioWaveList(self.theme, self.view, self)
        self.wave_list.rangeEdited.connect(self._wave_edited)
        self.wave_list.rangesEdited.connect(self._wave_ranges_edited)
        self.wave_list.orderChanged.connect(self._join_order_changed)
        self.wave_list.setVisible(False)
        column.addWidget(self.wave_list, 1)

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
        action = str(self.settings.get("audio_action", "convert"))
        self.action_select = SelectField(
            self.theme, "Action", ACTION_LABELS,
            index=ACTIONS.index(action) if action in ACTIONS else 0)
        self.action_select.select.currentIndexChanged.connect(self._action_changed)
        task.add(self.action_select)

        extension = str(self.settings.get("extension", "mp3"))
        self.format_select = SelectField(
            self.theme, "Format", FORMAT_LABELS, hint="output",
            index=FORMATS.index(extension) if extension in FORMATS else 0)
        self.format_select.select.currentIndexChanged.connect(self._format_changed)
        task.add(self.format_select)

        mode = str(self.settings.get("audio_mode", "encode"))
        self.mode_select = SelectField(
            self.theme, "Processing", MODE_LABELS,
            index=MODES.index(mode) if mode in MODES else 0)
        self.mode_select.select.currentIndexChanged.connect(self._mode_changed)
        task.add(self.mode_select)
        self.copy_note = label(
            "Copy keeps the encoded stream: sample rate, channels and fades are unchanged.",
            size=10.5, color=self.theme.text_3, wrap=True)
        self.copy_note.setVisible(False)
        task.add(self.copy_note)

        tracks = str(self.settings.get("audio_tracks_mode", "all"))
        self.tracks_select = SelectField(
            self.theme, "Audio tracks", TRACK_LABELS,
            index=TRACK_MODES.index(tracks) if tracks in TRACK_MODES else 0)
        self.tracks_select.select.currentIndexChanged.connect(self._tracks_changed)
        task.add(self.tracks_select)
        self.track_list = TextField(
            self.theme, "Track numbers, e.g. 2, 1",
            value=str(self.settings.get("audio_tracks", "")), mono=True)
        self.track_list.edit.textChanged.connect(self._changed)
        task.add(self.track_list)

        encoding = inspector.add_group("Encoding")
        self.encoding_group = encoding
        rate = str(self.settings.get("audio_rate_mode", "quality"))
        self.rate_mode = Segmented(
            self.theme, RATE_LABELS,
            index=RATE_MODES.index(rate) if rate in RATE_MODES else 0,
            full=True, on_change=lambda _index: self._rate_changed())
        encoding.add(self.rate_mode)
        quality = _whole(str(self.settings.get("audio_quality", 2)), 2)
        self.quality = SelectField(
            self.theme, "VBR quality", QUALITY_LABELS,
            hint="lower = better", index=_nearest(QUALITY_VALUES, quality))
        self.quality.select.currentIndexChanged.connect(self._changed)
        bitrate = _whole(str(self.settings.get("audio_bitrate", 192)), 192)
        self.bitrate = SelectField(
            self.theme, "Bitrate",
            tuple(f"{rate} kb/s" for rate in BITRATES), index=_nearest(BITRATES, bitrate))
        self.bitrate.select.currentIndexChanged.connect(self._changed)
        # VBR quality and CBR bitrate are one choice, not two stacked rows.
        self.rate_slot = FieldSlot()
        self.rate_slot.hold(self.quality, self.bitrate)
        encoding.add(self.rate_slot, gap=8)
        sample = _whole(str(self.settings.get("audio_sample_rate", 0)), 0)
        self.sample_rate = SelectField(
            self.theme, "Sample rate", SAMPLE_LABELS,
            index=(SAMPLE_RATES.index(sample) if sample in SAMPLE_RATES else 0))
        self.sample_rate.select.currentIndexChanged.connect(self._changed)
        encoding.add(self.sample_rate)
        channel = str(self.settings.get("audio_channels", "preserve"))
        self.channels = SelectField(
            self.theme, "Channels", CHANNEL_LABELS,
            index=CHANNELS.index(channel) if channel in CHANNELS else 0)
        self.channels.select.currentIndexChanged.connect(self._changed)
        encoding.add(self.channels)

        edit = inspector.add_group("Edit")
        self.edit_group = edit
        self.trim_start = TextField(
            self.theme, "Start — seconds or MM:SS",
            value=str(self.settings.get("audio_start", "0")), mono=True)
        self.trim_start.edit.textChanged.connect(self._changed)
        edit.add(self.trim_start)
        self.trim_end = TextField(
            self.theme, "End — blank means end of track",
            value=str(self.settings.get("audio_end", "")), mono=True)
        self.trim_end.edit.textChanged.connect(self._changed)
        edit.add(self.trim_end)
        self.split_ranges = TextAreaField(
            self.theme, "Ranges (start - end)",
            value=str(self.settings.get("audio_ranges", "")),
            placeholder="0 - 00:30\n00:30 - 01:00\n01:00 - end")
        self.split_ranges.edit.textChanged.connect(self._changed)
        self.split_ranges.edit.textChanged.connect(self._split_text_to_wave)
        edit.add(self.split_ranges)
        self.join_note = label(
            "Drag rows (⋮⋮) to reorder. Drag each waveform's pins to trim before joining.",
            size=10.5, color=self.theme.text_3, wrap=True)
        edit.add(self.join_note)
        self.fade_in = TextField(
            self.theme, "Fade in", value=f"{_number(str(self.settings.get('audio_fade_in', 0)), 0):g}",
            mono=True, suffix="s")
        self.fade_in.edit.textChanged.connect(self._changed)
        edit.add(self.fade_in)
        self.fade_out = TextField(
            self.theme, "Fade out",
            value=f"{_number(str(self.settings.get('audio_fade_out', 0)), 0):g}",
            mono=True, suffix="s")
        self.fade_out.edit.textChanged.connect(self._changed)
        edit.add(self.fade_out, gap=2)

        levels = inspector.add_group("Levels")
        self.levels_group = levels
        self.gain = TextField(
            self.theme, "Gain",
            value=f"{_number(str(self.settings.get('audio_gain', 0)), 0):g}",
            mono=True, suffix="dB")
        self.gain.edit.textChanged.connect(self._changed)
        levels.add(self.gain)
        self.lufs = TextField(
            self.theme, "Target loudness",
            value=f"{_number(str(self.settings.get('audio_lufs', -16)), -16):g}",
            mono=True, suffix="LUFS")
        self.lufs.edit.textChanged.connect(self._changed)
        levels.add(self.lufs)
        self.true_peak = TextField(
            self.theme, "True peak",
            value=f"{_number(str(self.settings.get('audio_true_peak', -1.5)), -1.5):g}",
            mono=True, suffix="dBTP")
        self.true_peak.edit.textChanged.connect(self._changed)
        levels.add(self.true_peak, gap=2)

        tags = inspector.add_group("Tags")
        self.tags_group = tags
        tag_mode = str(self.settings.get("audio_tag_mode", "keep"))
        self.tag_mode = SelectField(
            self.theme, "Tags", TAG_LABELS,
            index=TAG_MODES.index(tag_mode) if tag_mode in TAG_MODES else 0)
        self.tag_mode.select.currentIndexChanged.connect(self._tag_changed)
        tags.add(self.tag_mode)
        self.tag_fields: dict[str, TextField] = {}
        for key, title in TAG_FIELDS:
            field = TextField(
                self.theme, title,
                value=str(self.settings.get(f"audio_tag_{key}", "")))
            field.edit.setPlaceholderText("Keep existing if blank")
            field.edit.textChanged.connect(self._changed)
            self.tag_fields[key] = field
            tags.add(field, gap=6)
        cover_mode = str(self.settings.get("audio_cover_mode", "keep"))
        self.cover_mode = SelectField(
            self.theme, "Artwork", COVER_LABELS,
            index=COVER_MODES.index(cover_mode) if cover_mode in COVER_MODES else 0)
        self.cover_mode.select.currentIndexChanged.connect(self._tag_changed)
        tags.add(self.cover_mode)
        self.cover_path = TextField(
            self.theme, "Cover image",
            value=str(self.settings.get("audio_cover_path", "")), mono=True)
        self.cover_path.edit.textChanged.connect(self._changed)
        self.cover_path.edit.setPlaceholderText("JPEG or PNG")
        tags.add(self.cover_path)
        self.cover_browse = Button(self.theme, "Choose cover…", variant="ghost", small=True)
        self.cover_browse.clicked.connect(self.browse_cover)
        tags.add(self.cover_browse, gap=2)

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
            note="Audio operations always keep the source file",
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
        return self._choice(self.action_select, ACTIONS)

    def _format(self) -> str:
        return self._choice(self.format_select, FORMATS)

    def _mode(self) -> str:
        return self._choice(self.mode_select, MODES)

    def _tracks_mode(self) -> str:
        return self._choice(self.tracks_select, TRACK_MODES)

    def _rate_mode(self) -> str:
        return RATE_MODES[_clamp(self.rate_mode.current(), 0, len(RATE_MODES) - 1)]

    @staticmethod
    def _load_join_ranges(text: Any) -> dict[str, tuple[float, float]]:
        import json
        if not text or not str(text).strip():
            return {}
        try:
            raw = json.loads(str(text))
            if not isinstance(raw, dict):
                return {}
            return {
                str(k): (float(v[0]), float(v[1]))
                for k, v in raw.items()
                if isinstance(v, (list, tuple)) and len(v) == 2
            }
        except (TypeError, ValueError):
            return {}

    def _ordered_join_paths(self, paths: tuple[str, ...]) -> tuple[str, ...]:
        if not self._join_order:
            return paths
        known = set(paths)
        ordered = [p for p in self._join_order if p in known]
        seen = set(ordered)
        ordered.extend(p for p in paths if p not in seen)
        return tuple(ordered)

    def _join_ranges_json(self, selected: tuple[str, ...]) -> str:
        import json
        if not self._join_ranges:
            return ""
        subset = {
            path: [round(span[0], 6), round(span[1], 6)]
            for path in selected
            if (span := self._join_ranges.get(path)) is not None
        }
        return json.dumps(subset) if subset else ""

    def _paths(self) -> tuple[str, ...]:
        return tuple(self.session.inputs)

    def _plan_paths(self) -> tuple[str, ...]:
        paths = tuple(path for path in self._paths() if path in self._selected)
        if self._action() == "join":
            return self._ordered_join_paths(paths)
        return paths

    def _supported(self, path: str) -> bool:
        return Path(path).suffix.casefold() in AUDIO_SUFFIXES

    def _ui_settings(self) -> dict[str, Any]:
        quality = QUALITY_VALUES[_clamp(self.quality.select.currentIndex(), 0,
                                        len(QUALITY_VALUES) - 1)]
        bitrate = BITRATES[_clamp(self.bitrate.select.currentIndex(), 0, len(BITRATES) - 1)]
        sample = SAMPLE_RATES[_clamp(self.sample_rate.select.currentIndex(), 0,
                                     len(SAMPLE_RATES) - 1)]
        channels = CHANNELS[_clamp(self.channels.select.currentIndex(), 0,
                                   len(CHANNELS) - 1)]
        tags = {f"audio_tag_{key}": field.edit.text().strip()
                for key, field in self.tag_fields.items()}
        return {
            "destination": self.destination.edit.text().strip(),
            "extension": self._format(),
            "audio_action": self._action(),
            "audio_mode": self._mode(),
            "audio_tracks_mode": self._tracks_mode(),
            "audio_tracks": self.track_list.edit.text().strip(),
            "audio_rate_mode": self._rate_mode(),
            "audio_quality": quality,
            "audio_bitrate": bitrate,
            "audio_sample_rate": sample,
            "audio_channels": channels,
            "audio_start": self.trim_start.edit.text().strip() or "0",
            "audio_end": self.trim_end.edit.text().strip(),
            "audio_ranges": self.split_ranges.edit.toPlainText().strip(),
            "audio_join_order": (
                self._ordered_join_paths(
                    tuple(p for p in self._paths() if p in self._selected))
                if self._action() == "join" and len(self._selected) >= 2
                else ()
            ),
            "audio_join_ranges": (
                self._join_ranges_json(
                    tuple(p for p in self._paths() if p in self._selected))
                if self._action() == "join"
                else ""
            ),
            "audio_gain": max(-60.0, min(24.0, _number(self.gain.edit.text(), 0.0))),
            "audio_lufs": max(-70.0, min(-5.0, _number(self.lufs.edit.text(), -16.0))),
            "audio_true_peak": max(-9.0, min(0.0,
                                             _number(self.true_peak.edit.text(), -1.5))),
            "audio_fade_in": max(0.0, min(3600.0,
                                          _number(self.fade_in.edit.text(), 0.0))),
            "audio_fade_out": max(0.0, min(3600.0,
                                           _number(self.fade_out.edit.text(), 0.0))),
            "audio_tag_mode": self._choice(self.tag_mode, TAG_MODES),
            **tags,
            "audio_cover_mode": self._choice(self.cover_mode, COVER_MODES),
            "audio_cover_path": self.cover_path.edit.text().strip(),
            "keep_originals": True,
            "collision": "unique" if self.unique.switch.isChecked() else "skip",
        }

    def _engine_settings(self) -> dict[str, Any]:
        """The draft as the planner may see it.

        Copy mode never changes sample rate, channels or fades, and the task
        decides whether it encodes or copies. The visible controls keep their
        values, so switching back to Convert restores the draft exactly.
        """
        values = self._ui_settings()
        action = values["audio_action"]
        if action in ("volume", "normalize"):
            values["audio_mode"] = "encode"
        elif action == "tags":
            values["audio_mode"] = "copy"
        if values["audio_mode"] == "copy":
            values["audio_sample_rate"] = 0
            values["audio_channels"] = "preserve"
        if (values["audio_mode"] == "copy"
                or action in ("volume", "normalize", "tags")):
            values["audio_fade_in"] = 0.0
            values["audio_fade_out"] = 0.0
        if action == "join" and values["audio_tracks_mode"] == "all":
            values["audio_tracks_mode"] = "single"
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
        action = self._action()
        extension = self._format().upper()
        label = ACTION_LABELS[ACTIONS.index(action)] if action in ACTIONS else "Convert"
        self.task_group.set_summary(f"{extension} · {label}")

        if not self.encoding_group.header.property("unavailable"):
            if self._format() == "mp3" and self._rate_mode() == "quality":
                self.encoding_group.set_summary(
                    f"{extension} · {self.quality.select.currentText()}")
            elif self._format() in LOSSY:
                self.encoding_group.set_summary(
                    f"{extension} · {self.bitrate.select.currentText()}")
            else:
                self.encoding_group.set_summary(extension)
        if not self.edit_group.header.property("unavailable"):
            self.edit_group.set_summary(label)
        if not self.levels_group.header.property("unavailable"):
            self.levels_group.set_summary(
                "Gain" if action == "volume" else "Loudness")
        if not self.tags_group.header.property("unavailable"):
            self.tags_group.set_summary(self.tag_mode.select.currentText())
        destination = self.destination.edit.text().strip()
        self.output_group.set_summary(destination or "Beside each source")

    # -- control coupling ------------------------------------------------
    def _set_mode_silently(self, index: int) -> None:
        previous = self._updating
        self._updating = True
        try:
            self.mode_select.select.blockSignals(True)
            self.mode_select.select.setCurrentIndex(index)
            self.mode_select.select.blockSignals(False)
        finally:
            self._updating = previous

    def _set_tracks_silently(self, index: int) -> None:
        previous = self._updating
        self._updating = True
        try:
            self.tracks_select.select.blockSignals(True)
            self.tracks_select.select.setCurrentIndex(index)
            self.tracks_select.select.blockSignals(False)
        finally:
            self._updating = previous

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

    def _format_changed(self, *_args) -> None:
        if self._updating:
            return
        with self._anchor(self.format_select):
            self._sync_controls()
            self._changed()

    def _mode_changed(self, *_args) -> None:
        if self._updating:
            return
        with self._anchor(self.mode_select):
            self._sync_controls()
            self._changed()

    def _tracks_changed(self, *_args) -> None:
        if self._updating:
            return
        with self._anchor(self.tracks_select):
            self._sync_controls()
            self._changed()

    def _rate_changed(self, *_args) -> None:
        if self._updating:
            return
        with self._anchor(self.rate_mode):
            self._sync_controls()
            self._changed()

    def _tag_changed(self, *_args) -> None:
        if self._updating:
            return
        with self._anchor(self.tag_mode):
            self._sync_controls()
            self._changed()

    def _sync_controls(self) -> None:
        if not hasattr(self, "action_select"):
            return
        action = self._action()
        extension = self._format()

        forced = None
        if action == "tags":
            forced = MODES.index("copy")
        elif action in ("volume", "normalize"):
            forced = MODES.index("encode")
        if forced is not None and self.mode_select.select.currentIndex() != forced:
            self._set_mode_silently(forced)
        if action == "join" and self._tracks_mode() == "all":
            self._set_tracks_silently(TRACK_MODES.index("single"))

        editing = action in ("trim", "split", "join")
        copy_item = self.mode_select.select.model().item(MODES.index("copy"))
        copy_allowed = not editing or extension in ("mp3", "m4a")
        if copy_item is not None:
            copy_item.setEnabled(copy_allowed)
        if not copy_allowed and self._mode() == "copy":
            self._set_mode_silently(MODES.index("encode"))

        mode_locked = action in ("volume", "normalize", "tags")
        self.mode_select.setVisible(not mode_locked)
        set_available(
            self.mode_select, not mode_locked,
            "Fixed by this task" if mode_locked else "")
        copying = self._mode() == "copy"

        self.track_list.setVisible(self._tracks_mode() == "custom")
        set_available(
            self.track_list, self._tracks_mode() == "custom", "Choose tracks only")
        self.join_note.setVisible(action == "join")

        mp3 = extension == "mp3"
        lossy = extension in LOSSY
        quality_mode = self._rate_mode() == "quality"
        self.rate_mode.setVisible(not copying and mp3)
        set_available(self.rate_mode, not copying and mp3, "MP3 only")
        if not copying and mp3 and quality_mode:
            self.rate_slot.reveal(self.quality)
        elif not copying and lossy and (not mp3 or not quality_mode):
            self.rate_slot.reveal(self.bitrate)
        else:
            self.rate_slot.reveal(None)
        self.rate_slot.setVisible(not copying and lossy)
        self.quality.setVisible(not copying and mp3 and quality_mode)
        set_available(
            self.quality, not copying and mp3 and quality_mode,
            "VBR quality only" if not copying and mp3 else
            ("Copy keeps the stream" if copying else "MP3 only"))
        self.bitrate.setVisible(not copying and lossy and (not mp3 or not quality_mode))
        set_available(
            self.bitrate, not copying and lossy and (not mp3 or not quality_mode),
            "Bitrate only" if not copying and lossy else
            ("Copy keeps the stream" if copying else "Lossy formats only"))
        self.sample_rate.setVisible(not copying)
        set_available(self.sample_rate, not copying, "Copy keeps the stream")
        self.channels.setVisible(not copying)
        set_available(self.channels, not copying, "Copy keeps the stream")
        self.encoding_group.set_available(not copying, reason="Copy keeps the stream")
        self.copy_note.setVisible(copying)

        self.trim_start.setVisible(action == "trim")
        set_available(self.trim_start, action == "trim", "Trim only")
        self.trim_end.setVisible(action == "trim")
        set_available(self.trim_end, action == "trim", "Trim only")
        self.split_ranges.setVisible(action == "split")
        set_available(self.split_ranges, action == "split", "Split only")
        show_fades = not copying and action in ("convert", "trim", "split", "join")
        self.fade_in.setVisible(show_fades)
        set_available(
            self.fade_in, show_fades,
            "Copy keeps the stream" if copying else "Not used by this task")
        self.fade_out.setVisible(show_fades)
        set_available(
            self.fade_out, show_fades,
            "Copy keeps the stream" if copying else "Not used by this task")
        self.edit_group.set_available(
            action == "join" or (not copying and action in ("convert", "trim", "split")),
            reason="Copy keeps the stream" if copying else "Not used by this task")

        self.levels_group.set_available(
            action in ("volume", "normalize"), reason="Volume or Normalize only")
        self.gain.setVisible(action == "volume")
        set_available(self.gain, action == "volume", "Volume only")
        self.lufs.setVisible(action == "normalize")
        set_available(self.lufs, action == "normalize", "Normalize only")
        self.true_peak.setVisible(action == "normalize")
        set_available(self.true_peak, action == "normalize", "Normalize only")

        self.tags_group.set_available(action == "tags", reason="Tags task only")
        editing_tags = self._choice(self.tag_mode, TAG_MODES) == "edit"
        for field in self.tag_fields.values():
            field.setVisible(editing_tags)
            set_available(field, editing_tags, "Edit tags only")
        replacing = self._choice(self.cover_mode, COVER_MODES) == "replace"
        self.cover_path.setVisible(replacing)
        set_available(self.cover_path, replacing, "Replace cover only")
        self.cover_browse.setVisible(replacing)
        set_available(self.cover_browse, replacing, "Replace cover only")
        self._sync_waveform()

        if hasattr(self, "mode_crumb"):
            self.mode_crumb.setText(ACTION_CRUMBS[ACTIONS.index(action)])
        if hasattr(self, "mode_chip"):
            self.mode_chip.set_values(
                f"{FORMAT_NAMES[extension]} · {ACTION_CRUMBS[ACTIONS.index(action)]}")
        if hasattr(self, "runbar"):
            self.runbar.primary.setText(
                f"Start {ACTION_VERBS[ACTIONS.index(action)]}")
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
                    meta.get("codec", "—"),
                    meta.get("bitrate", "—"),
                    meta.get("sample_rate", "—"),
                    meta.get("channels", "—"),
                    meta.get("artist", "—"),
                    meta.get("album", "—"),
                    meta.get("title", "—"),
                    meta.get("year", "—"),
                    folder,
                    modified,
                    created,
                ),
            ))
        wave_paths = self._ordered_join_paths(paths) if self._action() == "join" else paths
        wave_items = []
        for path in wave_paths:
            row_meta = self._meta_cache.get(str(Path(path)), {})
            saved_ranges = (
                [self._join_ranges[path]]
                if self._action() == "join" and path in self._join_ranges
                else None
            )
            wave_items.append({
                "path": path,
                "name": Path(path).name or path,
                "extension": (Path(path).suffix.lstrip(".") or "file")[:5],
                "duration": row_meta.get("duration") or self._durations.get(str(Path(path)), "—"),
                "selected": path in self._selected,
                "supported": Path(path).is_file() and self._supported(path),
                "thumbnail": self._thumbs.get(path),
                "ranges": saved_ranges,
                "on_remove": lambda value=path: self.remove(value),
                "on_toggle": lambda value, key=path: self.toggle(key, value),
            })
        self._wave_items = wave_items
        if hasattr(self, "wave_list") and self._action() in ("trim", "split", "join"):
            self.wave_list.set_mode(self._action())
            self.wave_list.set_items(wave_items)
        self._row_index = {path: idx for idx, path in enumerate(paths)}
        self.table.set_rows(rows)
        live = [p for p in paths if Path(p).is_file() and self._supported(p)]
        self._thumbs.load(live)
        self._load_audio_meta(live)
        self.files_chip.set_values(f"{len(paths)} files", readable_size(total))
        self.selected_chip.set_values(num=str(len(self._selected)))
        self.ready_label.setText(str(ready))
        if not paths:
            self.attention_label.setText("add audio or video to begin")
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

    def _load_audio_meta(self, paths: list[str]) -> None:
        self._stop_meta_worker()
        if not self.isVisible():
            return
        missing = [p for p in paths if str(Path(p)) not in self._meta_cache]
        if not missing:
            return
        from .thumbnails import AudioMetaWorker

        worker = AudioMetaWorker(missing, self)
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
                    meta.get("codec", "—"),
                    meta.get("bitrate", "—"),
                    meta.get("sample_rate", "—"),
                    meta.get("channels", "—"),
                    meta.get("artist", "—"),
                    meta.get("album", "—"),
                    meta.get("title", "—"),
                    meta.get("year", "—"),
                    folder,
                    modified,
                    created,
                ),
                detail=meta.get("duration", "—"),
            )

    def _thumb_ready(self, path: str, pixmap) -> None:
        index = self._row_index.get(path)
        if index is not None:
            self.table.update_thumbnail(index, pixmap)
        if hasattr(self, "wave_list"):
            self.wave_list.update_thumbnail(path, pixmap)

    def _wave_edited(self, path: str, start: float, end: float) -> None:
        from ..waveform_ui import stamp
        action = self._action()
        if action == "trim":
            self.trim_start.edit.setText(stamp(start))
            self.trim_end.edit.setText(stamp(end))
        elif action == "join":
            self._join_ranges[path] = (float(start), float(end))
            self._changed()

    def _wave_ranges_edited(self, _path: str, ranges: list) -> None:
        from ..waveform_ui import stamp
        if self._action() != "split" or self._syncing_wave:
            return
        self._syncing_wave = True
        try:
            text = "\n".join(f"{stamp(start)} - {stamp(end)}" for start, end in ranges)
            self.split_ranges.edit.setPlainText(text)
        finally:
            self._syncing_wave = False

    def _split_text_to_wave(self, *_args) -> None:
        if self._updating or self._syncing_wave or self._action() != "split":
            return
        if not hasattr(self, "wave_list"):
            return
        from ..audio_edit import parse_ranges
        from ..planning import PlanRequest
        text = self.split_ranges.edit.toPlainText().strip()
        if not text:
            return
        try:
            parsed = parse_ranges(PlanRequest("audio", audio_action="split", audio_ranges=text))
        except ValueError:
            return
        self._syncing_wave = True
        try:
            for path in self._paths():
                row = self.wave_list._rows.get(path)
                if row is None or row.canvas.data is None:
                    continue
                duration = float(row.canvas.data.get("duration") or 0)
                if duration <= 0:
                    continue
                spans = [(s, duration if e is None else e) for s, e in parsed]
                if all(0 <= s < e <= duration + 0.05 for s, e in spans):
                    self.wave_list.set_row_ranges(path, spans)
        finally:
            self._syncing_wave = False

    def _join_order_changed(self, order: list) -> None:
        self._join_order = tuple(order)
        self._changed()

    def _sync_waveform(self) -> None:
        if not hasattr(self, "wave_list"):
            return
        action = self._action()
        use_wave = action in ("trim", "split", "join")
        self.table.setVisible(not use_wave)
        self.wave_list.setVisible(use_wave)
        if use_wave:
            self.wave_list.set_mode(action)
            items = getattr(self, "_wave_items", None)
            if items is not None:
                if action == "join":
                    by_path = {item["path"]: item for item in items}
                    items = [by_path[p] for p in self._ordered_join_paths(tuple(by_path))]
                self.wave_list.set_items(items)
            self.wave_list.resume()
        else:
            self.wave_list.stop_all()

    def hideEvent(self, event) -> None:  # noqa: N802
        self._thumbs.stop()
        self._stop_meta_worker()
        if hasattr(self, "wave_list"):
            self.wave_list.stop_all()
        super().hideEvent(event)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._thumbs.resume()
        if hasattr(self, "_shown"):
            live = [p for p in self._shown if Path(p).is_file() and self._supported(p)]
            self._load_audio_meta(live)
        self._sync_waveform()

    def _summary(self) -> tuple[tuple[str, str], ...]:
        count = len(self._selected)
        settings = self._ui_settings() if hasattr(self, "destination") else self.settings
        extension = str(settings.get("extension", "mp3"))
        fmt = FORMAT_NAMES.get(extension, "MP3")
        action = str(settings.get("audio_action", "convert"))
        mode = str(settings.get("audio_mode", "encode"))
        if mode == "copy":
            sound = "stream copy"
        elif extension == "mp3" and settings.get("audio_rate_mode") == "quality":
            sound = f"VBR q{int(settings.get('audio_quality', 2))}"
        elif extension in LOSSY:
            sound = f"{int(settings.get('audio_bitrate', 192))} kb/s"
        else:
            sound = "lossless"
        detail = fmt if action == "convert" else f"{fmt} · {ACTION_CRUMBS[ACTIONS.index(action)]}"
        detail += f" · {sound}"
        sample = int(settings.get("audio_sample_rate", 0) or 0)
        if sample and mode != "copy":
            detail += f" · {sample / 1000:g} kHz"
        channels = str(settings.get("audio_channels", "preserve"))
        if channels != "preserve" and mode != "copy":
            detail += f" · {channels}"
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
            self, "Add audio or video", "", AUDIO_FILTER)
        if paths:
            self._add(paths)

    def add_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Add a folder of audio")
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

    def browse_cover(self) -> None:
        current = self.cover_path.edit.text().strip()
        path, _filter = QFileDialog.getOpenFileName(
            self, "Choose cover", current, "Images (*.jpg *.jpeg *.png)")
        if path:
            self.cover_path.edit.setText(path)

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
                "Audio engine unavailable",
                "This window was started without an engine registry. Launch Media Tool "
                "normally to convert audio.",
            )
            return None
        try:
            return loader.get("audio")
        except Exception as error:
            self.view.notify("Audio engine unavailable", str(error))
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
                             "Add audio or video, and keep at least one selected.")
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
            if not isinstance(spec, dict) or not spec.get("duration"):
                continue
            # Trim, split and join specs carry the length of the output, not the
            # source. Only whole-track plans describe the file in the table.
            if spec.get("edit") or spec.get("sources"):
                continue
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

    def _start_plan(self, plan) -> None:
        specs = self._specs(plan)
        if not specs:
            self._show_plan(plan)
            return
        settings = self._ui_settings()
        extension = str(settings.get("extension", "mp3")).upper()
        action = ACTION_CRUMBS[ACTIONS.index(str(settings.get("audio_action", "convert")))]
        title = (f"{len(specs)} track{'s' if len(specs) != 1 else ''} → "
                 f"{extension} {action.lower()}")
        self.view.start_job(title, "audio", specs)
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
                "or browse — MP3, M4A, FLAC, WAV, Opus, video" if compact else
                "or browse — MP3, M4A, FLAC, WAV, Opus, video · folders are scanned")

    def theme_changed(self, theme) -> None:
        """The pane is rebuilt on a theme switch; this hook exists for parity."""
        return None
