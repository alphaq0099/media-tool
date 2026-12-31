"""Live Archive: the watcher screen.

The mock's Live Archive dashboard, wired to a real ``WatcherLane``. The screen
never polls: it paints from the lane's last snapshot and repaints only when the
lane posts a state, stats or journal event. An idle, stopped tab therefore has
no thread and no timer.

The inspector edits exactly the manifest settings. The folder paths are the
only inputs; a watcher has no file table because it archives whatever arrives.
"""
from __future__ import annotations

import html
import os
import shutil
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..design.fonts import font
from ..design.primitives import (
    Button,
    Chip,
    IconButton,
    ProgressBar,
    RangeField,
    SelectField,
    SwitchRow,
    TextField,
    icon_label,
    label,
)
from ..design.settings import set_available
from ..design.shell import DropZone, Inspector, RunBar
from ..design.tokens import SIZES
from ..private_values import forget, remember, resolve
from .base import readable_size

if TYPE_CHECKING:  # pragma: no cover - typing only
    from ..sessions.window import SessionView


DEFAULTS: dict[str, Any] = {
    "watch_folder": "",
    "destination": "",
    "archive_name": "Inbox",
    "archive_format": "zip",
    "archive_level": 0,
    "limit_mb": 0,
    "archive_encrypt": False,
    "archive_encrypt_names": True,
    "password": "",
    "keep_originals": True,
    "delete_permanently": False,
    "skip_existing": True,
    "settle_seconds": 2,
}

FORMATS = ("zip", "7z", "cbz")
FORMAT_LABELS = ("ZIP", "7z", "CBZ — comic")
LEVELS = (0, 1, 6, 9)
LEVEL_LABELS = ("Store (fastest)", "Fast", "Balanced (normal)", "Maximum (slowest)")
LEVEL_SHORT = {0: "store", 1: "fast", 6: "balanced", 9: "maximum"}
LIVE_MODE_LABELS = (
    "One combined archive",
    "One archive per input",
    "Live archive (watch folder)",
)
MAX_FEED = 100
ARCHIVE_SUBFOLDER = "Archives"


def _same_folder(left: Path, right: Path) -> bool:
    """True when two paths name the same folder, ignoring case on Windows."""
    try:
        return (os.path.normcase(os.fspath(left.resolve()))
                == os.path.normcase(os.fspath(right.resolve())))
    except (OSError, ValueError):
        return False


def _stamp(row: dict[str, Any]) -> str:
    at = str(row.get("at") or "")
    return at[11:16] if len(at) >= 16 else ""


class LiveArchiveScreen(QWidget):
    def __init__(self, view: "SessionView"):
        super().__init__()
        self.view = view
        self.theme = view.shell.theme
        self.session = view.state
        self.settings = dict(DEFAULTS)
        self.settings.update({key: value for key, value in self.session.settings.items()
                              if key in DEFAULTS or key == "_live_password_token"})
        self._password_token = str(self.session.settings.get("_live_password_token", ""))
        # Before the Security controls were real, a stored password implied
        # encryption. Keep those tabs encrypting after the upgrade.
        if self._password_token and "archive_encrypt" not in self.session.settings:
            self.settings["archive_encrypt"] = True
        self._feed_signature: tuple = ()
        self._archives_signature: tuple = ()
        self._state = "stopped"
        self._snapshot: dict[str, Any] = {}
        self._compact = False
        self._stacked: bool | None = None
        self._build()
        self._sync()

    # -- construction ----------------------------------------------------
    def _build(self) -> None:
        self.setObjectName("LiveArchiveScreen")
        self.setAcceptDrops(True)
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        column.addWidget(self._head())
        column.addWidget(self._body(), 1)
        self.runbar = RunBar(
            self.theme,
            summary=self._summary(),
            estimate="",
            primary="Start watching",
            secondary="Stop",
        )
        self.runbar.primary.clicked.connect(self.toggle_run)
        self.runbar.secondary.clicked.connect(self.stop)
        column.addWidget(self.runbar)

    def _head(self) -> QWidget:
        head = QFrame()
        head.setObjectName("SessionHead")
        head.setFixedHeight(SIZES["session_head"])
        self._head_frame = head
        row = QHBoxLayout(head)
        row.setContentsMargins(18, 0, 18, 0)
        row.setSpacing(12)
        self.crumb = QPushButton("Archives")
        self.crumb.setObjectName("CrumbLink")
        self.crumb.setFont(font(13))
        self.crumb.setCursor(Qt.CursorShape.PointingHandCursor)
        self.crumb.setFixedHeight(22)
        self.crumb.clicked.connect(self._open_archives)
        row.addWidget(self.crumb)
        row.addWidget(label("/", size=13, color=self.theme.text_3, name="CrumbSep"))
        row.addWidget(label("Live Archive", size=14.5, weight=600,
                            color=self.theme.text, name="CrumbStrong"))
        row.addStretch(1)
        self.state_chip = Chip(self.theme, "Stopped", icon="archive")
        row.addWidget(self.state_chip)
        self.log_button = Button(self.theme, "Activity log", icon="eye")
        self.log_button.clicked.connect(self.show_log)
        row.addWidget(self.log_button)
        return head

    def _open_archives(self) -> None:
        """Return to the Archives session that opened this watcher, in this tab.

        The watcher is a door, not a mode: the Archives draft, its Mode select
        and its inputs are still in the tab's session list, so this reactivates
        that page instead of building a new one.
        """
        tab = str(getattr(self.session, "tab", "") or "")
        if tab:
            self.view.shell.open_in_tab(tab, "archives")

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
        scroll = QScrollArea()
        scroll.setObjectName("ArchiveScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body = QWidget()
        body.setObjectName("ArchiveBody")
        outer = QVBoxLayout(body)
        outer.setContentsMargins(16, 14, 16, 18)
        outer.setSpacing(14)
        outer.addWidget(self._intake())
        # Put the three KPI stat cards in a single balanced header row spanning
        # both columns, then pair Current archive + Archives (left) with a
        # full-height Live feed card (right).
        outer.addWidget(self._stats())
        self._grid = QGridLayout()
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setHorizontalSpacing(14)
        self._grid.setVerticalSpacing(14)
        self._grid.setColumnStretch(0, 1)
        self._grid.setColumnStretch(1, 1)
        self._grid.setRowStretch(0, 1)
        outer.addLayout(self._grid, 1)
        self._left = QVBoxLayout()
        self._left.setContentsMargins(0, 0, 0, 0)
        self._left.setSpacing(14)
        self._right = QVBoxLayout()
        self._right.setContentsMargins(0, 0, 0, 0)
        self._right.setSpacing(14)
        self._left_panel = QWidget()
        self._left_panel.setObjectName("ArchiveLeft")
        self._left_panel.setLayout(self._left)
        self._left_panel.setSizePolicy(QSizePolicy.Policy.Expanding,
                                       QSizePolicy.Policy.Expanding)
        self._right_panel = QWidget()
        self._right_panel.setObjectName("ArchiveRight")
        self._right_panel.setLayout(self._right)
        self._right_panel.setSizePolicy(QSizePolicy.Policy.Expanding,
                                        QSizePolicy.Policy.Expanding)
        self._grid.addWidget(self._left_panel, 0, 0)
        self._grid.addWidget(self._right_panel, 0, 1)

        self._left.addWidget(self._current_card())
        self._left.addWidget(self._archives_card(), 1)
        self._right.addWidget(self._feed_card(), 1)

        scroll.setWidget(body)
        scroll.viewport().installEventFilter(self)
        self._scroll = scroll
        return scroll

    def _intake(self) -> QWidget:
        """The canvas intake card: drop files, add files, pick the watch folder.

        Live Archive has no inputs table because it archives whatever arrives,
        so the drop-zone doubles as its Source control. Dropped or picked files
        are copied into the watch folder, where the real watcher sees them as
        new arrivals; the chooser under the drop line sets that folder.
        """
        add = Button(self.theme, "Add files", icon="plus")
        add.clicked.connect(self.add_files)

        self.watch_field = TextField(
            self.theme, "Watch folder", value=str(self.settings.get("watch_folder", "")),
            mono=True)
        self.watch_field.edit.setPlaceholderText("The folder new files arrive in")
        self.watch_field.edit.editingFinished.connect(self._watch_changed)

        footer = QWidget()
        footer.setObjectName("IntakeFooter")
        footer_column = QVBoxLayout(footer)
        footer_column.setContentsMargins(0, 0, 0, 0)
        footer_column.setSpacing(7)
        footer_row = QHBoxLayout()
        footer_row.setContentsMargins(0, 0, 0, 0)
        footer_row.setSpacing(8)
        footer_row.addWidget(self.watch_field, 1)
        choose = IconButton(self.theme, "folder", box=32,
                            tooltip="Choose the folder to watch")
        choose.clicked.connect(self.browse_watch)
        self.choose_watch_button = choose
        footer_row.addWidget(choose, 0, Qt.AlignmentFlag.AlignBottom)
        footer_column.addLayout(footer_row)
        footer_column.addWidget(label(
            "A subfolder of the watched folder is fine; the folder itself is not.",
            size=10.5, color=self.theme.text_3, wrap=True))

        self.drop_zone = DropZone(
            self.theme,
            "Drop files to archive",
            "or browse — files are copied into the watch folder",
            (add,),
            footer=footer,
        )
        return self.drop_zone

    def _stats(self) -> QWidget:
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        self.stat_archived = self._stat(layout, "Archived", "0", "items")
        self.stat_bytes = self._stat(layout, "Stored", "0 B", "")
        self.stat_rolls = self._stat(layout, "Rollovers", "0", "")
        return row

    def _stat(self, layout: QHBoxLayout, title: str, value: str,
              unit: str) -> QLabel:
        card = QFrame()
        card.setObjectName("StatCard")
        column = QVBoxLayout(card)
        column.setContentsMargins(13, 10, 13, 10)
        column.setSpacing(4)
        column.addWidget(label(title, size=11, weight=600,
                               color=self.theme.text_3, name="StatKey"))
        number = label(value, size=19, weight=650, color=self.theme.text,
                       mono=True, name="StatValue")
        if unit:
            line = QHBoxLayout()
            line.setContentsMargins(0, 0, 0, 0)
            line.setSpacing(5)
            line.addWidget(number)
            line.addWidget(label(unit, size=10.5, color=self.theme.text_3),
                           alignment=Qt.AlignmentFlag.AlignBottom)
            line.addStretch(1)
            column.addLayout(line)
        else:
            column.addWidget(number)
        layout.addWidget(card, 1)
        return number

    def _feed_card(self) -> QFrame:
        card = QFrame()
        card.setObjectName("HomeCard")
        column = QVBoxLayout(card)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        head = QWidget()
        head_row = QHBoxLayout(head)
        head_row.setContentsMargins(14, 10, 10, 10)
        head_row.setSpacing(8)
        head_row.addWidget(label("Live feed", size=12.5, weight=650,
                                 color=self.theme.text, name="CardTitle"))
        self.feed_sub = label("last 100 events", size=10.5,
                              color=self.theme.text_3, name="CardSub")
        head_row.addWidget(self.feed_sub)
        head_row.addStretch(1)
        clear = IconButton(self.theme, "trash", size=13, box=26, tooltip="Clear the feed")
        clear.clicked.connect(self.clear_feed)
        head_row.addWidget(clear)
        column.addWidget(head)

        self.feed_scroll = QScrollArea()
        self.feed_scroll.setObjectName("FeedScroll")
        self.feed_scroll.setWidgetResizable(True)
        self.feed_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.feed_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        feed_body = QWidget()
        feed_body.setObjectName("FeedBody")
        self.feed_column = QVBoxLayout(feed_body)
        self.feed_column.setContentsMargins(12, 2, 12, 10)
        self.feed_column.setSpacing(1)
        self.feed_column.addStretch(1)
        self.feed_scroll.setWidget(feed_body)
        column.addWidget(self.feed_scroll, 1)

        self.feed_empty = label(
            "Nothing yet. New files appear here as they settle and archive.",
            size=11.5, color=self.theme.text_3, wrap=True, name="FeedEmpty")
        self.feed_column.insertWidget(0, self.feed_empty)
        return card

    def _current_card(self) -> QFrame:
        card = QFrame()
        card.setObjectName("HomeCard")
        column = QVBoxLayout(card)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        head = QWidget()
        head_row = QHBoxLayout(head)
        head_row.setContentsMargins(14, 10, 14, 10)
        head_row.addWidget(label("Current archive", size=12.5, weight=650,
                                 color=self.theme.text, name="CardTitle"))
        head_row.addStretch(1)
        self.current_tag = label("idle", size=10.5, weight=600,
                                 color=self.theme.text_3, name="Tag")
        head_row.addWidget(self.current_tag)
        column.addWidget(head)

        body = QWidget()
        body_column = QVBoxLayout(body)
        body_column.setContentsMargins(14, 10, 14, 14)
        body_column.setSpacing(9)
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        self.current_name = label("Inbox.zip", size=12, weight=600,
                                  color=self.theme.text, mono=True)
        top.addWidget(self.current_name)
        top.addStretch(1)
        self.current_size = label("0 B / no limit", size=11, mono=True,
                                  color=self.theme.text_3)
        top.addWidget(self.current_size)
        body_column.addLayout(top)
        self.current_bar = ProgressBar(self.theme, 5)
        body_column.addWidget(self.current_bar)

        details = QVBoxLayout()
        details.setContentsMargins(0, 0, 0, 0)
        details.setSpacing(6)
        self.detail_password = self._usage_row(details, "Password", "not set")
        self.detail_format = self._usage_row(details, "Compression", "zip · store")
        self.detail_originals = self._usage_row(details, "Originals", "kept after verify")
        body_column.addSpacing(5)
        body_column.addLayout(details)

        actions = QHBoxLayout()
        actions.setContentsMargins(0, 14, 0, 0)
        actions.setSpacing(7)
        open_button = Button(self.theme, "Open folder", icon="external", small=True)
        open_button.clicked.connect(self.open_destination)
        test_button = Button(self.theme, "Test archive", icon="shield", small=True)
        test_button.clicked.connect(self.test_archive)
        actions.addWidget(open_button, 1)
        actions.addWidget(test_button, 1)
        body_column.addLayout(actions)
        column.addWidget(body)
        return card

    def _usage_row(self, layout: QVBoxLayout, key: str, value: str) -> QLabel:
        """One mock-style key/value line inside the current-archive card."""
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        row.addWidget(label(key, size=11.5, color=self.theme.text_2))
        row.addStretch(1)
        text = label(value, size=11, mono=True, color=self.theme.text_3,
                     name="UsageValue")
        row.addWidget(text)
        layout.addLayout(row)
        return text

    def _archives_card(self) -> QFrame:
        card = QFrame()
        card.setObjectName("HomeCard")
        column = QVBoxLayout(card)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        head = QWidget()
        head_row = QHBoxLayout(head)
        head_row.setContentsMargins(14, 10, 14, 10)
        head_row.addWidget(label("Archives", size=12.5, weight=650,
                                 color=self.theme.text, name="CardTitle"))
        head_row.addWidget(label("this session", size=10.5,
                                 color=self.theme.text_3), 1)
        self.archive_count = Chip(self.theme, "0")
        head_row.addWidget(self.archive_count)
        column.addWidget(head)

        self.archive_body = QWidget()
        self.archive_column = QVBoxLayout(self.archive_body)
        self.archive_column.setContentsMargins(14, 0, 14, 0)
        self.archive_column.setSpacing(0)
        self.archive_empty = label("No archives yet.", size=11.5,
                                   color=self.theme.text_3, name="FeedEmpty")
        self.archive_column.addWidget(self.archive_empty)
        column.addWidget(self.archive_body, 1)

        foot = QWidget()
        foot_row = QHBoxLayout(foot)
        foot_row.setContentsMargins(14, 10, 14, 10)
        foot_row.setSpacing(6)
        self.roll_chip = Chip(self.theme, "no rollover")
        self.settle_chip = Chip(self.theme, "settle 2 s")
        self.scope_chip = Chip(self.theme, "no subfolders")
        foot_row.addWidget(self.roll_chip)
        foot_row.addWidget(self.settle_chip)
        foot_row.addWidget(self.scope_chip)
        foot_row.addStretch(1)
        edit = Button(self.theme, "Edit watch", variant="ghost", small=True)
        edit.clicked.connect(self.focus_watch_folder)
        foot_row.addWidget(edit)
        column.addWidget(foot)
        return card

    def _inspector(self) -> Inspector:
        inspector = Inspector(self.theme)
        inspector.reset_button.clicked.connect(self.reset)

        # The watch folder is chosen in the canvas intake card, not here. The
        # panel keeps the same shared headers as batch Archives, starting at
        # Archive.
        archive = inspector.add_group("Archive")
        self.archive_group = archive
        self.mode_select = SelectField(
            self.theme, "Mode", LIVE_MODE_LABELS, index=2)
        self.mode_select.select.currentIndexChanged.connect(self._mode_changed)
        archive.add(self.mode_select)
        self.name_field = TextField(
            self.theme, "Archive name",
            value=str(self.settings.get("archive_name", "Inbox")), mono=True)
        self.name_field.edit.setPlaceholderText("Inbox")
        self.name_field.edit.editingFinished.connect(self._archive_name_changed)
        archive.add(self.name_field)

        fmt = str(self.settings.get("archive_format", "zip"))
        self.format_select = SelectField(
            self.theme, "Format", FORMAT_LABELS,
            index=FORMATS.index(fmt) if fmt in FORMATS else 0)
        self.format_select.select.currentIndexChanged.connect(self._format_changed)
        archive.add(self.format_select)

        compression = inspector.add_group("Compression")
        self.compression_group = compression
        level = int(self.settings.get("archive_level", 0) or 0)
        self.level_select = SelectField(
            self.theme, "Level", LEVEL_LABELS,
            index=LEVELS.index(level) if level in LEVELS else 0)
        self.level_select.select.currentIndexChanged.connect(self._level_changed)
        compression.add(self.level_select)

        self.limit_field = TextField(
            self.theme, "Rollover size",
            value=self._number_text(self.settings.get("limit_mb", 0)), mono=True,
            suffix="MB")
        self.limit_field.edit.setPlaceholderText("0")
        self.limit_field.edit.editingFinished.connect(self._limit_changed)
        compression.add(self.limit_field)

        settle = int(float(self.settings.get("settle_seconds", 2) or 2))
        self.settle_field = RangeField(
            self.theme, "Settle window", hint="quiet time", minimum=1, maximum=60,
            value=max(1, min(60, settle)), suffix="s")
        self.settle_field.slider.valueChanged.connect(self._settle_changed)
        compression.add(self.settle_field)
        compression.add(label(
            "At this size the next batch starts Inbox1, Inbox2, and so on. "
            "0 keeps one archive per settled batch.",
            size=10.5, color=self.theme.text_3, wrap=True))

        security = inspector.add_group("Security")
        self.security_group = security
        self.encrypt = SwitchRow(
            self.theme, "Encrypt archive",
            note="ZIP and 7z only; CBZ readers cannot open encrypted pages",
            checked=bool(self.settings.get("archive_encrypt", False)))
        self.encrypt.switch.toggled.connect(self._encrypt_changed)
        security.add(self.encrypt)

        self.password_field = TextField(self.theme, "Password", value="", mono=True)
        self.password_field.edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.password_field.edit.setPlaceholderText(self._password_placeholder())
        self.password_field.edit.editingFinished.connect(self._store_password)
        security.add(self.password_field)
        self.password_note = label("", size=10.5, color=self.theme.warn, wrap=True)
        self.password_note.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        security.add(self.password_note)

        self.encrypt_names = SwitchRow(
            self.theme, "Encrypt file names",
            note="7z only; names are visible in encrypted ZIP files",
            checked=bool(self.settings.get("archive_encrypt_names", True)))
        self.encrypt_names.switch.toggled.connect(self._encrypt_names_changed)
        security.add(self.encrypt_names, gap=2)

        output = inspector.add_group("Output")
        self.output_group = output
        self.destination_field = TextField(
            self.theme, "Destination", value=str(self.settings.get("destination", "")),
            mono=True)
        self.destination_field.edit.setPlaceholderText("Where archives are written")
        self.destination_field.edit.editingFinished.connect(self._destination_changed)
        output.add(self.destination_field)
        browse_destination = Button(self.theme, "Choose folder…", variant="ghost",
                                    small=True)
        browse_destination.clicked.connect(self.browse_destination)
        output.add(browse_destination)
        unique = SwitchRow(
            self.theme, "Unique name on conflict",
            note="Watcher appends instead", checked=True)
        set_available(unique, False, "Watcher appends instead")
        output.add(unique, gap=2)

        keep = inspector.add_group("After archiving")
        self.after_group = keep
        self.delete_switch = SwitchRow(
            self.theme, "Delete original",
            note="When on, verified source files are removed after archiving",
            checked=not bool(self.settings.get("keep_originals", True)))
        self.delete_switch.switch.toggled.connect(self._delete_changed)
        keep.add(self.delete_switch)
        self.permanent_switch = SwitchRow(
            self.theme, "Delete permanently",
            note="Skips the Recycle Bin; the archive becomes the only copy",
            checked=bool(self.settings.get("delete_permanently", False)))
        self.permanent_switch.switch.toggled.connect(self._permanent_changed)
        keep.add(self.permanent_switch)
        self.permanent_switch.setVisible(self.delete_switch.switch.isChecked())
        self.skip_switch = SwitchRow(
            self.theme, "Skip files already present",
            note="Only files that arrive while watching are archived",
            checked=bool(self.settings.get("skip_existing", True)))
        self.skip_switch.switch.toggled.connect(self._skip_changed)
        keep.add(self.skip_switch, gap=2)

        # Mirrors batch Archives: content rules sit at the bottom, after the
        # output and retention choices they qualify.
        contents = inspector.add_group("Contents")
        self.contents_group = contents
        contents.add(label(
            "Only settled files that arrive while watching are added.",
            size=10.5, color=self.theme.text_3, wrap=True))
        contents.set_available(False, reason="Only settled files are added")

        self._sync_security_availability()
        return inspector

    # -- settings --------------------------------------------------------
    @staticmethod
    def _number_text(value: Any) -> str:
        try:
            number = float(value)
        except (TypeError, ValueError):
            return "0"
        return str(int(number)) if number.is_integer() else f"{number:g}"

    def _watch_changed(self) -> None:
        self.settings["watch_folder"] = self.watch_field.edit.text().strip()
        self._remember()
        self._keep_destination_out_of_watch()

    def _destination_changed(self) -> None:
        self.settings["destination"] = self.destination_field.edit.text().strip()
        self._remember()
        self._keep_destination_out_of_watch()

    def _keep_destination_out_of_watch(self) -> bool:
        """Point the destination at a subfolder when the watched folder is chosen.

        The watcher only looks at files directly in the watched folder, so an
        archive written below it is never seen again. Writing into the folder
        itself would feed every archive back in; instead of refusing the
        choice, archives go to an ``Archives`` subfolder.
        """
        watch_text = str(self.settings.get("watch_folder") or "").strip()
        destination_text = str(self.settings.get("destination") or "").strip()
        if not watch_text or not destination_text:
            return False
        watch = Path(watch_text)
        destination = Path(destination_text)
        if not _same_folder(watch, destination) or not watch.is_dir():
            return False
        subfolder = watch / ARCHIVE_SUBFOLDER
        try:
            subfolder.mkdir(exist_ok=True)
        except OSError as error:
            self.view.notify("Choose another destination", str(error))
            return False
        self.settings["destination"] = str(subfolder)
        self.destination_field.edit.setText(str(subfolder))
        self._remember()
        self.view.notify(
            "Destination moved into a subfolder",
            f"Archives are written to the {ARCHIVE_SUBFOLDER} subfolder, so the "
            "watcher never archives its own output.")
        return True

    def _archive_name_changed(self) -> None:
        text = self.name_field.edit.text().strip() or "Inbox"
        self.settings["archive_name"] = text
        self._remember()

    def _mode_changed(self, *_args) -> None:
        """The Mode select is the door back to bid mode, kept on this screen.

        Live stays the shown choice; picking a batch mode returns to the
        Archives session that opened this watcher and applies that mode there.
        """
        index = int(self.mode_select.select.currentIndex())
        if index == 2:
            return
        self.mode_select.select.blockSignals(True)
        try:
            self.mode_select.select.setCurrentIndex(2)
        finally:
            self.mode_select.select.blockSignals(False)
        mode = ("combined", "separate")[max(0, min(index, 1))]
        tab = str(getattr(self.session, "tab", "") or "")
        self._open_archives()
        if not tab:
            return
        view = next(
            (item for item in self.view.shell.views.values()
             if item.state.tab == tab and item.state.engine_id == "archives"),
            None,
        )
        screen = getattr(view.pane, "screen", None) if view is not None else None
        setter = getattr(screen, "set_mode", None)
        if setter is not None:
            setter(mode)

    def _format_changed(self, *_args) -> None:
        self.settings["archive_format"] = FORMATS[
            max(0, min(len(FORMATS) - 1, self.format_select.select.currentIndex()))]
        if self.settings["archive_format"] == "cbz":
            self.settings["archive_encrypt"] = False
            self.encrypt.switch.blockSignals(True)
            try:
                self.encrypt.switch.setChecked(False)
            finally:
                self.encrypt.switch.blockSignals(False)
            self._forget_password()
        self._sync_security_availability()
        self._remember()

    def _encrypt_changed(self, checked: bool) -> None:
        self.settings["archive_encrypt"] = bool(checked)
        if not checked:
            self._forget_password()
        self._sync_security_availability()
        self._remember()

    def _encrypt_names_changed(self, checked: bool) -> None:
        self.settings["archive_encrypt_names"] = bool(checked)
        self._remember()

    def _level_changed(self, *_args) -> None:
        self.settings["archive_level"] = LEVELS[
            max(0, min(len(LEVELS) - 1, self.level_select.select.currentIndex()))]
        self._remember()

    def _limit_changed(self) -> None:
        text = self.limit_field.edit.text().strip()
        try:
            value = max(0, min(1_000_000, int(float(text or 0))))
        except ValueError:
            value = 0
        self.settings["limit_mb"] = value
        self.limit_field.edit.setText(str(value))
        self._remember()

    def _settle_changed(self, value: int) -> None:
        self.settings["settle_seconds"] = int(value)
        self._remember()

    def _delete_changed(self, checked: bool) -> None:
        self.settings["keep_originals"] = not bool(checked)
        # Turning Delete original off also retires a permanent delete that was
        # only chosen to qualify it, so a later re-enable starts restorable.
        # The switch does not emit toggled for a programmatic change, so clear
        # the saved setting here too rather than relying on another handler.
        if not checked:
            self.permanent_switch.switch.setChecked(False)
            self.settings["delete_permanently"] = False
        self.permanent_switch.setVisible(bool(checked))
        self._remember()

    def _permanent_changed(self, checked: bool) -> None:
        # A permanent delete only means anything while Delete original is on.
        self.settings["delete_permanently"] = bool(checked) and bool(
            self.delete_switch.switch.isChecked())
        self._remember()

    def _skip_changed(self, checked: bool) -> None:
        self.settings["skip_existing"] = bool(checked)
        self._remember()

    def _store_password(self) -> None:
        if not self.settings.get("archive_encrypt"):
            return
        if self.settings.get("archive_format") == "cbz":
            return
        text = self.password_field.edit.text()
        if not text:
            return
        for token in (self._password_token,
                      str(self.settings.get("password") or "")):
            if token:
                forget(token)
        try:
            token = remember(text)
        except ValueError as error:
            self.view.notify("Password not stored", str(error))
            return
        self._password_token = token
        self.settings["password"] = token
        self.password_field.edit.clear()
        self.password_field.edit.setPlaceholderText(self._password_placeholder())
        self._sync_security_availability()
        self._remember()

    def _forget_password(self) -> None:
        for token in (self._password_token,
                      str(self.settings.get("password") or "")):
            if token:
                forget(token)
        self._password_token = ""
        self.settings["password"] = ""
        if hasattr(self, "password_field"):
            self.password_field.edit.clear()
            self.password_field.edit.setPlaceholderText(self._password_placeholder())

    def _password_placeholder(self) -> str:
        if self._password_token:
            return "Saved for this session"
        encrypting = bool(self.settings.get("archive_encrypt"))
        return "Required while encryption is on" if encrypting else "Not set"

    def _sync_security_availability(self) -> None:
        """Show only the security controls the current format and mode read.

        The password block has no meaning until encryption is on, and file-name
        encryption is 7z-only, so both leave the form instead of sitting there
        greyed out. The group reflows around what remains.
        """
        fmt = str(self.settings.get("archive_format") or "zip")
        cbz = fmt == "cbz"
        encrypting = bool(self.settings.get("archive_encrypt")) and not cbz
        cbz_reason = "CBZ readers cannot open encrypted pages"
        set_available(self.encrypt, not cbz, cbz_reason)
        self.password_field.setVisible(encrypting)
        self.password_note.setVisible(encrypting)
        self.encrypt_names.setVisible(encrypting and fmt == "7z")
        self.security_group.set_available(not cbz, reason=cbz_reason)
        self.password_field.edit.setPlaceholderText(self._password_placeholder())
        problem = self._password_problem()
        self.password_note.setText(problem)
        self.password_note.setVisible(encrypting and bool(problem))
        self.security_group.set_summary(self._security_summary())

    def _security_summary(self) -> str:
        if not self.settings.get("archive_encrypt"):
            return "Off"
        return "On · AES-256" if self._password_token else "Needs password"

    def _password_problem(self) -> str:
        if not self.settings.get("archive_encrypt"):
            return ""
        if self.settings.get("archive_format") == "cbz":
            return "CBZ readers cannot open encrypted pages. Choose ZIP or 7z."
        token = str(self.settings.get("password") or "")
        if not token:
            return "Enter an archive password to encrypt this archive."
        try:
            resolve(token)
        except ValueError:
            return ("Re-enter the archive password: the saved value is no longer "
                    "in memory.")
        return ""

    def _ui_settings(self) -> dict[str, Any]:
        values = {key: self.settings.get(key) for key in DEFAULTS}
        values["_live_password_token"] = self._password_token
        return values

    def _remember(self, **changes: Any) -> None:
        self.settings.update(changes)
        self.view.remember(settings=self._ui_settings())
        self.view.persist()
        self._sync_summary()

    def reset(self) -> None:
        old = self._password_token or str(self.settings.get("password") or "")
        if old:
            forget(old)
        self.settings = dict(DEFAULTS)
        self._password_token = ""
        self.view.remember(settings=self._ui_settings())
        self.view.persist()
        self.view.rebuild_pane()

    def focus_watch_folder(self) -> None:
        scroll = getattr(self, "_scroll", None)
        if scroll is not None:
            scroll.verticalScrollBar().setValue(0)
        self.watch_field.edit.setFocus()
        self.watch_field.edit.selectAll()

    # -- intake ----------------------------------------------------------
    def add_files(self) -> None:
        paths, _filter = QFileDialog.getOpenFileNames(
            self, "Add files to archive", "", "All files (*)")
        if paths:
            self.intake(paths)

    def intake(self, paths) -> None:
        """Copy dropped or picked files into the watched folder.

        A watcher only archives files that arrive in its folder, so the canvas
        drop-zone feeds it instead of holding a list of its own. A dropped
        folder is flattened to its files: the watcher never descends, so a
        nested file would otherwise be invisible forever.
        """
        watch = str(self.settings.get("watch_folder") or "").strip()
        if not watch:
            self.view.notify(
                "Choose a folder to watch",
                "Live Archive watches one folder. Choose it in the drop card, "
                "then drop files again.")
            return
        folder = Path(watch)
        try:
            if not folder.is_dir():
                folder.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            self.view.notify("The watched folder is not available", str(error))
            return
        sources: list[Path] = []
        for raw in paths:
            item = Path(str(raw))
            if item.is_dir():
                try:
                    sources.extend(sorted(path for path in item.rglob("*")
                                           if path.is_file()))
                except OSError:
                    continue
            elif item.is_file():
                sources.append(item)
        if not sources:
            self.view.notify("No files found",
                             "The dropped selection did not contain any ordinary files.")
            return
        # Start before copying. The watcher treats files that already exist as
        # history, so a stopped watcher would otherwise ignore the very files
        # the drop was meant to archive. An errored watcher also restarts: its
        # last failure is usually the setting this drop just changed.
        state = str((self.view.watcher_snapshot() or {}).get("state") or "stopped")
        if state not in ("watching", "paused"):
            self.start()
            state = str((self.view.watcher_snapshot() or {}).get("state") or "stopped")
            if state not in ("watching", "paused"):
                return
        copied: list[Path] = []
        failed: list[str] = []
        for source in sources:
            target = self._free_name(folder, source.name)
            try:
                shutil.copy2(source, target)
            except OSError as error:
                failed.append(f"{source.name}: {error.strerror or error}")
                continue
            copied.append(target)
        count = len(copied)
        self.drop_zone.set_subtitle(
            f"or browse — {count} file{'s' if count != 1 else ''} copied into "
            "the watch folder"
            if copied else "or browse — files are copied into the watch folder")
        if failed:
            self.view.notify(
                "Some files were not copied",
                "\n".join(failed[:8]) if failed else "")

    @staticmethod
    def _free_name(folder: Path, name: str) -> Path:
        """Never overwrite a file already waiting in the watch folder."""
        target = folder / name
        if not target.exists():
            return target
        stem, suffix = target.stem, target.suffix
        for counter in range(2, 10_000):
            candidate = folder / f"{stem} ({counter}){suffix}"
            if not candidate.exists():
                return candidate
        return folder / f"{stem}-{os.getpid()}{suffix}"

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:  # noqa: N802
        paths = [url.toLocalFile() for url in event.mimeData().urls()
                 if url.isLocalFile()]
        if paths:
            self.intake(paths)
            event.acceptProposedAction()

    # -- browsing --------------------------------------------------------
    def browse_watch(self) -> None:
        start = self.settings.get("watch_folder") or str(Path.home())
        chosen = QFileDialog.getExistingDirectory(self, "Folder to watch", str(start))
        if chosen:
            self.watch_field.edit.setText(chosen)
            self._watch_changed()

    def browse_destination(self) -> None:
        start = self.settings.get("destination") or str(Path.home())
        chosen = QFileDialog.getExistingDirectory(self, "Archive destination", str(start))
        if chosen:
            self.destination_field.edit.setText(chosen)
            self._destination_changed()

    def open_destination(self) -> None:
        destination = str(self.settings.get("destination") or "")
        if not destination or not Path(destination).is_dir():
            self.view.notify("No destination yet",
                             "Choose a destination folder before opening it.")
            return
        from PySide6.QtGui import QDesktopServices
        from PySide6.QtCore import QUrl

        QDesktopServices.openUrl(QUrl.fromLocalFile(destination))

    def test_archive(self) -> None:
        snapshot = self._snapshot or self.view.watcher_snapshot()
        archives = snapshot.get("archives") or []
        if not archives:
            self.view.notify("Nothing to test",
                             "An archive appears here after the first batch is committed.")
            return
        name = str(archives[-1].get("name") or "")
        destination = str(self.settings.get("destination") or "").strip()
        target = Path(destination) / name if destination and name else None
        if target is None or not target.is_file():
            self.view.notify(
                "Archive missing",
                f"{name or 'The latest archive'} is no longer at the destination folder.")
            return
        if target.suffix.lower() in (".zip", ".cbz") and not self.settings.get("archive_encrypt"):
            import zipfile
            try:
                with zipfile.ZipFile(target, "r") as handle:
                    bad = handle.testzip()
            except Exception as error:
                self.view.notify("Archive check failed", f"{name} could not be read: {error}")
                return
            if bad:
                self.view.notify("Archive damaged", f"{name} failed CRC check at {bad!r}.")
                return
            self.view.notify("Archive verified", f"{name} passed a full CRC check on disk.")
            return
        self.view.notify(
            "Last verification",
            f"{name} exists on disk ({readable_size(target.stat().st_size)}) and passed "
            "verification when it was last committed.")

    def clear_feed(self) -> None:
        self.view.watcher_clear_journal()
        self._feed_signature = ()
        self._sync_feed(())

    # -- actions ---------------------------------------------------------
    def toggle_run(self) -> None:
        state = self._state
        if state in ("watching", "paused"):
            self.toggle_pause()
            return
        self.start()

    def start(self, *, confirmed: bool = False) -> None:
        if hasattr(self, "password_field") and self.password_field.edit.text():
            self._store_password()
        self._keep_destination_out_of_watch()
        if not self.settings.get("watch_folder") or not self.settings.get("destination"):
            self.view.notify("Choose two folders",
                             "Live Archive needs a folder to watch and a destination.")
            return
        problem = self._password_problem()
        if problem:
            self.view.notify("Password needed", problem)
            return
        if (not confirmed
                and not self.settings.get("keep_originals", True)
                and self.settings.get("delete_permanently", False)):
            from .base import confirm_delete_permanently

            if not confirm_delete_permanently(
                self.view,
                self.theme,
                message=(
                    "Live Archive will permanently delete each source file after it is "
                    "archived and verified. This cannot be undone."
                ),
                note="Turn off Delete permanently to move verified originals to the Recycle Bin instead.",
                confirm_label="Delete permanently",
                on_confirm=lambda: self.start(confirmed=True),
            ):
                return
        state = str((self.view.watcher_snapshot() or {}).get("state") or "stopped")
        if state not in ("stopped", ""):
            self.view.stop_watcher()
        try:
            self.view.start_watcher(self._engine_settings())
        except Exception as error:
            self.view.notify("Live Archive did not start", str(error))
            return
        self._sync()

    def toggle_pause(self) -> None:
        state = self._state
        try:
            if state == "paused":
                self.view.resume_watcher()
            elif state == "watching":
                self.view.pause_watcher()
            else:
                return
        except Exception as error:
            self.view.notify("Live Archive", str(error))
            return
        self._sync()

    def stop(self) -> None:
        if self._state in ("stopped", ""):
            return
        self.view.stop_watcher()
        self._sync()

    def _engine_settings(self) -> dict[str, Any]:
        values = {key: self.settings.get(key) for key in DEFAULTS}
        values["password"] = self.settings.get("password") or ""
        return values

    # -- painting --------------------------------------------------------
    def refresh(self) -> None:
        self.session = self.view.state
        self._sync()

    def service_event(self, event) -> None:
        self._sync()

    def _sync(self) -> None:
        snapshot = self.view.watcher_snapshot() or {}
        self._snapshot = snapshot
        self._state = str(snapshot.get("state") or "stopped")
        stats = snapshot.get("stats") or {}
        pending = int(snapshot.get("pending") or stats.get("pending") or 0)
        error = str(snapshot.get("error") or "")

        self.state_chip.set_values(text=self._chip_text())
        watching = self._state in ("watching", "paused")
        self.runbar.secondary.setVisible(watching or self._state == "error")

        archived = int(stats.get("archived") or 0)
        stored = int(stats.get("bytes") or 0)
        rolls = int(stats.get("rolls") or 0)
        self.stat_archived.setText(f"{archived:,}")
        self.stat_bytes.setText(readable_size(stored))
        self.stat_rolls.setText(str(rolls))
        self.feed_sub.setText(f"{pending} settling" if pending else "last 100 events")
        limit = int(float(self.settings.get("limit_mb") or 0) * 1_000_000)
        current = dict(snapshot.get("current") or {})
        if current.get("limit") is not None:
            limit = int(current.get("limit") or 0)
        settle = int(float(self.settings.get("settle_seconds") or 2))
        self.roll_chip.set_values(
            text=f"{readable_size(limit)} rollover" if limit else "no rollover")
        self.settle_chip.set_values(text=f"settle {settle} s")
        staged = int(current.get("bytes") or 0)
        buffering = staged > 0
        archives = snapshot.get("archives") or []
        if not staged and archives:
            # Between batches the newest archive is the one on screen.
            last = archives[-1]
            current = {"name": last.get("name"), "bytes": last.get("size"),
                       "limit": limit or None}
            staged = int(last.get("size") or 0)
        self.current_name.setText(str(current.get("name") or self._next_name()))
        self.current_size.setText(
            f"{readable_size(staged)} / {readable_size(limit)}" if limit
            else f"{readable_size(staged)} / no limit")
        self.current_bar.set_value((staged / limit) if limit else 0.0)
        fmt = str(self.settings.get("archive_format") or "zip")
        level = LEVEL_SHORT.get(int(self.settings.get("archive_level", 0) or 0), "store")
        tag = "idle"
        if watching:
            tag = "writing" if buffering else "active"
        self.current_tag.setText(tag)
        self.current_tag.setProperty("active", watching)
        self._retint(self.current_tag)
        self.detail_password.setText(
            "AES-256 · enabled"
            if self.settings.get("archive_encrypt") and self.settings.get("password")
            else "not set")
        self.detail_format.setText(f"{fmt.upper()} · {level}")
        self.detail_originals.setText(
            self._retention_detail())

        self._sync_inspector_summaries()
        self._sync_archives(snapshot.get("archives") or [])
        self._sync_feed(self.view.watcher_recent(MAX_FEED))
        self._sync_summary()
        if error:
            self.password_note.setText(error)
            self.password_note.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        else:
            self.password_note.setText(self._password_problem())

    def _sync_inspector_summaries(self) -> None:
        if not hasattr(self, "archive_group"):
            return
        destination = Path(str(self.settings.get("destination", "") or ""))
        fmt = str(self.settings.get("archive_format") or "zip").upper()
        level = int(self.settings.get("archive_level", 0) or 0)
        level_label = LEVEL_LABELS[LEVELS.index(level)] if level in LEVELS else LEVEL_LABELS[0]
        limit = self._number_text(self.settings.get("limit_mb", 0))
        self.archive_group.set_summary(f"{fmt} · Live")
        self.compression_group.set_summary(
            f"{level_label.split(' (')[0]} · {limit} MB")
        self.security_group.set_summary(self._security_summary())
        self.output_group.set_summary(destination.name or "Archives subfolder")
        self.after_group.set_summary(self._retention_summary())

    def _retention_detail(self) -> str:
        if self.settings.get("keep_originals", True):
            return "kept after verify"
        if self.settings.get("delete_permanently", False):
            return "deleted permanently after verify"
        return "moved to Trash after verify"

    def _retention_summary(self) -> str:
        if self.settings.get("keep_originals", True):
            return "Keep originals"
        if self.settings.get("delete_permanently", False):
            return "Delete permanently"
        return "Move to Trash"

    def _sync_summary(self) -> None:
        if not hasattr(self, "runbar"):
            return
        text = "Start watching" if self._state in ("stopped", "") else (
            "Resume" if self._state == "paused" else "Pause")
        self.runbar.primary.setText(text)
        summary = self._summary()
        self.runbar.set_summary(summary, "")

    def _summary(self) -> tuple[tuple[str, str], ...]:
        if self._state == "watching":
            status = "Watching"
        elif self._state == "paused":
            status = "Paused"
        elif self._state == "error":
            status = "Stopped with an error"
        else:
            status = "Stopped"
        limit = int(float(self.settings.get("limit_mb") or 0) * 1_000_000)
        detail = (f"{readable_size(limit)} rollover" if limit
                  else "one archive per batch")
        detail += f" · settle {int(float(self.settings.get('settle_seconds') or 2))} s"
        if self._state in ("stopped", ""):
            detail = "choose a folder, then start"
        return ((status, "strong"), ("·", "sep"), (detail, "normal"))

    def _chip_text(self) -> str:
        if self._state == "watching":
            return "Watching"
        if self._state == "paused":
            return "Paused"
        if self._state == "error":
            return "Error"
        return "Stopped"

    def _next_name(self) -> str:
        base = str(self.settings.get("archive_name") or "Inbox").strip() or "Inbox"
        fmt = str(self.settings.get("archive_format") or "zip")
        return f"{base}.{fmt}"

    def _retint(self, widget: QLabel) -> None:
        widget.style().unpolish(widget)
        widget.style().polish(widget)

    def _sync_archives(self, archives: list[dict[str, Any]]) -> None:
        signature = tuple((row.get("name"), row.get("size"), row.get("state"))
                          for row in archives)
        self.archive_count.set_values(text=str(len(archives)))
        if signature == self._archives_signature:
            return
        self._archives_signature = signature
        for widget in list(getattr(self, "_archive_rows", [])):
            widget.setParent(None)
            widget.deleteLater()
        self._archive_rows: list[QWidget] = []
        self.archive_empty.setVisible(not archives)
        for row in archives[-8:]:
            line = QFrame()
            line.setObjectName("ArchRow")
            line_row = QHBoxLayout(line)
            line_row.setContentsMargins(0, 7, 0, 7)
            line_row.setSpacing(8)
            line_row.addWidget(icon_label(self.theme, "archive", 13, self.theme.ok))
            name = label(str(row.get("name") or "Archive"), size=12, mono=True,
                         color=self.theme.text, name="ArchName")
            name.setMinimumWidth(0)
            name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            line_row.addWidget(name, 1)
            state_text = str(row.get("state") or "full")
            active = state_text == "active"
            state = label(state_text, size=10, weight=700,
                          color=self.theme.accent if active else self.theme.text_3,
                          name="Tag")
            state.setProperty("active", active)
            state.setProperty("full", state_text == "full")
            line_row.addWidget(state)
            size = label(readable_size(int(row.get("size") or 0)), size=11,
                         mono=True, color=self.theme.text_3, name="ArchSize")
            line_row.addWidget(size)
            self.archive_column.addWidget(line)
            self._archive_rows.append(line)

    @staticmethod
    def _visible_rows(rows) -> list[dict[str, Any]]:
        """Show one row per file once it has a result.

        A file writes two journal rows by design — settled, then archived — but
        the feed and the log answer "what happened to my files", so the waiting
        row steps aside as soon as the same file is archived or fails.
        """
        terminal: set[str] = set()
        hidden: set[int] = set()
        for index in range(len(rows) - 1, -1, -1):
            row = rows[index]
            action = str(row.get("action") or "")
            source = str(row.get("source") or "")
            if action == "settled":
                if source in terminal:
                    hidden.add(index)
            elif action in ("archived", "failed"):
                terminal.add(source)
        return [row for index, row in enumerate(rows) if index not in hidden]

    def _sync_feed(self, rows) -> None:
        rows = self._visible_rows(rows)
        signature = tuple((row.get("at"), row.get("action"), row.get("source"),
                           row.get("target"), row.get("message")) for row in rows)
        if signature == self._feed_signature:
            return
        self._feed_signature = signature
        for widget in list(getattr(self, "_feed_rows", [])):
            widget.setParent(None)
            widget.deleteLater()
        self._feed_rows: list[QWidget] = []
        self.feed_empty.setVisible(not rows)
        for row in rows:
            item = self._feed_row(row)
            self.feed_column.insertWidget(0, item)
            self._feed_rows.append(item)
        height = 20 + sum(item.sizeHint().height() for item in self._feed_rows)
        self.feed_scroll.setFixedHeight(max(150, min(290, height)))

    def _feed_row(self, row: dict[str, Any]) -> QWidget:
        item = QFrame()
        item.setObjectName("FeedRow")
        line = QHBoxLayout(item)
        line.setContentsMargins(2, 5, 2, 5)
        line.setSpacing(8)
        line.addWidget(label(_stamp(row), size=10.5, mono=True,
                             color=self.theme.text_3, name="FeedTime"))
        action = str(row.get("action") or "")
        glyph, colour = {
            "archived": ("check", self.theme.ok),
            "failed": ("alert", self.theme.danger),
            "rollover": ("alert", self.theme.warn),
            "settled": ("clock", self.theme.text_3),
            "trashed": ("check", self.theme.text_3),
            "deleted": ("check", self.theme.text_3),
            "kept": ("alert", self.theme.warn),
        }.get(action, ("clock", self.theme.text_3))
        line.addWidget(icon_label(self.theme, glyph, 13, colour))
        source = str(row.get("source") or "")
        name = Path(source).name if source else "Archive"
        text = QLabel()
        text.setObjectName("FeedMsg")
        text.setTextFormat(Qt.TextFormat.RichText)
        text.setFont(self.feed_empty.font())
        text.setMinimumWidth(0)
        text.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        muted = f'<span style="color:{self.theme.text_3}">'
        safe_name = html.escape(name)
        safe_action = html.escape(action)
        safe_msg = html.escape(str(row.get("message") or ""))
        detail = ""
        if action == "archived":
            target = str(row.get("target") or "")
            if target:
                detail = f" {muted}→ {html.escape(Path(target).name)}</span>"
            detail += f" {muted}· {readable_size(int(row.get('size') or 0))}</span>"
            text.setText(f"<b>{safe_name}</b> archived{detail}")
        elif action == "settled":
            text.setText(f"<b>{safe_name}</b> settled {muted}· queued for the archive</span>")
        elif action == "trashed":
            text.setText(f"<b>{safe_name}</b> trashed")
        elif action == "deleted":
            text.setText(f"<b>{safe_name}</b> deleted permanently")
        elif action == "kept":
            text.setText(f"<b>{safe_name}</b> kept "
                         f'<span style="color:{self.theme.warn}">'
                         f"{safe_msg}</span>")
        elif action == "rollover":
            target = str(row.get("target") or "")
            text.setText(f"<b>{safe_msg or 'Archive full'}</b> "
                         f"{muted}· rolling to {html.escape(Path(target).name)}</span>")
        elif action == "failed":
            text.setText(f"<b>{safe_name}</b> failed "
                         f'<span style="color:{self.theme.danger}">'
                         f"{safe_msg}</span>")
        else:
            text.setText(f"<b>{safe_name}</b> {safe_action}")
        text.setWordWrap(False)
        line.addWidget(text, 1)
        return item

    def show_log(self) -> None:
        page = QWidget()
        column = QVBoxLayout(page)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(6)
        rows = self._visible_rows(self.view.watcher_recent(MAX_FEED))
        if not rows:
            column.addWidget(label("No events yet. Start the watcher and drop a file "
                                   "into the watched folder.", size=12,
                                   color=self.theme.text_2, wrap=True))
        for row in reversed(rows):
            line = QWidget()
            row_layout = QHBoxLayout(line)
            row_layout.setContentsMargins(0, 4, 0, 4)
            row_layout.setSpacing(10)
            row_layout.addWidget(label(_stamp(row), size=10.5, mono=True,
                                       color=self.theme.text_3))
            row_layout.addWidget(label(str(row.get("action") or ""), size=11,
                                       weight=600, color=self.theme.text_2))
            source = str(row.get("source") or "")
            row_layout.addWidget(label(Path(source).name, size=11, mono=True,
                                       color=self.theme.text), 1)
            row_layout.addWidget(label(str(row.get("message") or ""), size=10.5,
                                       color=self.theme.text_3))
            column.addWidget(line)
        column.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(page)
        self.view.show_sheet(
            "Activity log",
            f"{len(rows)} recorded decisions for this session",
            scroll,
            "The journal is kept for this session; a long run is trimmed to the last 500 rows.",
            [("Close", self.view.close_sheet, False)],
        )

    def set_compact(self, compact: bool) -> None:
        self._compact = compact
        self.feed_sub.setVisible(not compact)
        self.scope_chip.setVisible(not compact)
        if hasattr(self, "drop_zone"):
            self.drop_zone.set_compact(compact)
        self._apply_stack()

    def _apply_stack(self) -> None:
        viewport = self._scroll.viewport().width()
        if not viewport:
            return
        stacked = self._compact or viewport < 720
        if stacked == self._stacked:
            return
        self._stacked = stacked
        self._grid.removeWidget(self._left_panel)
        self._grid.removeWidget(self._right_panel)
        if stacked:
            self._grid.addWidget(self._left_panel, 0, 0, 1, 2)
            self._grid.addWidget(self._right_panel, 1, 0, 1, 2)
            self._grid.setColumnStretch(0, 100)
            self._grid.setColumnStretch(1, 0)
            self._grid.setRowStretch(0, 1)
            self._grid.setRowStretch(1, 0)
        else:
            self._grid.addWidget(self._left_panel, 0, 0)
            self._grid.addWidget(self._right_panel, 0, 1)
            self._grid.setColumnStretch(0, 1)
            self._grid.setColumnStretch(1, 1)
            self._grid.setRowStretch(0, 1)
            self._grid.setRowStretch(1, 0)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        if getattr(self, "_scroll", None) is not None:
            self._apply_stack()

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if getattr(self, "_scroll", None) is not None and obj is self._scroll.viewport():
            if event.type() == QEvent.Type.Resize:
                self._apply_stack()
        return super().eventFilter(obj, event)

    def reset_feed(self) -> None:
        self._sync_feed(())
