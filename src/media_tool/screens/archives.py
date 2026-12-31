"""Archives: the fifth real engine screen.

The layout is the same head / canvas / inspector / run bar as Images, Video,
Audio and Documents. The legacy Archive form changed whole groups with the
format; this screen keeps the draft alive and hides the few controls a format
cannot use, so switching ZIP -> 7z -> CBZ and back never loses a choice.

Archive passwords never enter the session settings as text. The field remembers
a ``private_values`` handle; the handle is stored under the view-only
``_archive_password_token`` key, is stripped before an engine sees the settings,
and is exchanged for the archive runner's own handle only when a plan starts.
A saved tab whose handle expired fails with a plain "enter it again" message.
"""
from __future__ import annotations

import os
from collections import Counter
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
    SelectField,
    SwitchRow,
    TextField,
    label,
)
from ..design.settings import set_available
from ..design.shell import DropZone, FileTable, Inspector, RunBar
from ..design.tokens import SIZES
from ..private_values import forget, remember, resolve
from .base import (
    IMAGE_SUFFIXES,
    PlanTask,
    ordered_selection,
    readable_size,
    without_ui_keys,
)

if TYPE_CHECKING:  # pragma: no cover - typing only
    from ..sessions.window import SessionView


DEFAULTS: dict[str, Any] = {
    "destination": "",
    "archive_mode": "combined",
    "archive_name": "Archive",
    "archive_level": 6,
    "archive_exclusions": "",
    "archive_hidden": True,
    "archive_hidden_folders": True,
    "archive_empty_dirs": True,
    "archive_format": "zip",
    "archive_number_pages": True,
    "archive_encrypt": False,
    "archive_encrypt_names": True,
    "keep_originals": True,
    "delete_permanently": False,
    "collision": "unique",
}

FORMATS = ("zip", "7z", "cbz")
FORMAT_LABELS = ("ZIP", "7z", "CBZ — comic")
FORMAT_SHORT = {"zip": "ZIP", "cbz": "CBZ", "7z": "7z"}
MODES = ("combined", "separate", "live")
MODE_LABELS = ("One combined archive", "One archive per input",
               "Live archive (watch folder)")
MODE_CRUMBS = ("One archive", "One per input", "Live archive")
LEVELS = (0, 1, 6, 9)
LEVEL_LABELS = ("Store (fastest)", "Fast", "Balanced (normal)", "Maximum (slowest)")
LEVEL_SHORT = ("store", "fast", "balanced", "maximum")
MAX_SHEET_ROWS = 300


def _clamp(value: int, minimum: int, maximum: int) -> int:
    return max(minimum, min(maximum, value))


def _norm(path: str) -> str:
    try:
        return os.path.normcase(os.path.abspath(str(path)))
    except (OSError, ValueError):
        return os.path.normcase(str(path))


class ArchivesScreen(QWidget):
    def __init__(self, view: "SessionView"):
        super().__init__()
        self.view = view
        self.theme = view.shell.theme
        self.session = view.state
        self.settings = dict(DEFAULTS)
        self.settings.update({key: value for key, value in self.session.settings.items()
                              if key in DEFAULTS or key in (
                                  "_selection_known", "_archive_password_token")})
        selected = set(self.session.selected)
        if not selected and not self.settings.get("_selection_known"):
            selected = set(self.session.inputs)
        self._selected = selected
        self._contents: dict[str, str] = {}
        self._password_token = str(self.settings.get("_archive_password_token", ""))
        self._dependency_key: tuple[str, bool] | None = None
        self._dependency_missing = False
        self._plan: Any = None
        self._plan_task: PlanTask | None = None
        self._start_when_planned = False
        self._updating = True
        self._build()
        self._updating = False
        self._sync_controls()
        self.settings.update(self._ui_settings())
        self._refresh()

    # -- construction ----------------------------------------------------
    def _build(self) -> None:
        self.setObjectName("ArchivesScreen")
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
            primary="Start archiving",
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
        row.addWidget(label("Archives", size=13, color=self.theme.text_3, name="Crumb"))
        row.addWidget(label("/", size=13, color=self.theme.text_3, name="CrumbSep"))
        self.mode_crumb = label("ZIP · One archive", size=14.5, weight=600,
                                color=self.theme.text, name="CrumbStrong")
        row.addWidget(self.mode_crumb)
        row.addStretch(1)
        self.files_chip = Chip(self.theme, "0 files", num="0 B", icon="archive")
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

        self.drop_zone = DropZone(
            self.theme,
            "Drop files or folders to archive",
            "or browse — folders are archived whole · files keep their paths",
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
        # Only shown when a selected input cannot be archived in the current
        # format. A permanent "all supported" strip was pure duplication.
        self.attention_label = label("", size=11, name="ListFootWarn",
                                     color=self.theme.warn)
        self.attention_label.setVisible(False)
        head_row.addWidget(self.attention_label)
        head_row.addStretch(1)
        self.mode_chip = Chip(self.theme, "ZIP · One archive", icon="archive")
        head_row.addWidget(self.mode_chip)
        list_head.setFixedHeight(30)
        column.addWidget(list_head)

        self.table = FileTable(self.theme, ("File", "Size", "Contents"), (),
                               padding=10)
        column.addWidget(self.table, 1)
        column.addSpacing(14)
        return canvas

    def _inspector(self) -> Inspector:
        inspector = Inspector(self.theme)
        inspector.reset_button.clicked.connect(self.reset)

        # Batch Archives chooses its inputs in the canvas drop-zone, so the
        # panel begins at Archive; a Source group here was a duplicate.
        archive = inspector.add_group("Archive")
        self.archive_group = archive
        mode = str(self.settings.get("archive_mode", "combined"))
        self.mode_select = SelectField(
            self.theme, "Mode", MODE_LABELS,
            index=MODES.index(mode) if mode in MODES else 0)
        self.mode_select.select.currentIndexChanged.connect(self._coupling_changed)
        archive.add(self.mode_select)

        self.name = TextField(
            self.theme, "Archive name",
            value=str(self.settings.get("archive_name", "Archive")), mono=True)
        self.name.edit.setPlaceholderText("Archive")
        self.name.edit.textChanged.connect(self._changed)
        archive.add(self.name)

        archive_format = str(self.settings.get("archive_format", "zip"))
        self.format_select = SelectField(
            self.theme, "Format", FORMAT_LABELS,
            index=FORMATS.index(archive_format) if archive_format in FORMATS else 0)
        self.format_select.select.currentIndexChanged.connect(self._format_changed)
        archive.add(self.format_select)

        self.dependency_note = label(
            "7-Zip is required for 7z and encrypted ZIP files. Install 7-Zip, "
            "or choose an unencrypted ZIP or CBZ.",
            size=10.5, color=self.theme.warn, wrap=True)
        archive.add(self.dependency_note, gap=2)

        compression = inspector.add_group("Compression")
        self.compression_group = compression
        level = self.settings.get("archive_level", 6)
        index = LEVELS.index(level) if level in LEVELS else LEVELS.index(6)
        self.level = SelectField(self.theme, "Level", LEVEL_LABELS, index=index)
        self.level.select.currentIndexChanged.connect(self._changed)
        compression.add(self.level)
        compression.add(label(
            "Already compressed media may not shrink. Store is fastest and "
            "needs no extra processing.",
            size=10.5, color=self.theme.text_3, wrap=True))

        security = inspector.add_group("Security")
        self.security_group = security
        self.encrypt = SwitchRow(
            self.theme, "Encrypt archive",
            note="ZIP and 7z only; CBZ readers cannot open encrypted pages",
            checked=bool(self.settings.get("archive_encrypt", False)))
        self.encrypt.switch.toggled.connect(self._encrypt_changed)
        security.add(self.encrypt)

        self.password = TextField(self.theme, "Password", value="", mono=True)
        self.password.edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.password.edit.setPlaceholderText("Required while encryption is on")
        self.password.edit.textChanged.connect(self._password_changed)
        self.password.edit.textEdited.connect(self._password_cleared)
        security.add(self.password)

        self.confirm = TextField(self.theme, "Confirm password", value="", mono=True)
        self.confirm.edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.confirm.edit.textChanged.connect(self._confirm_changed)
        security.add(self.confirm)

        self.show_password = SwitchRow(
            self.theme, "Show password", checked=False,
            on_change=self._show_password)
        security.add(self.show_password, gap=2)

        self.encrypt_names = SwitchRow(
            self.theme, "Encrypt file names",
            note="7z only; names are visible in encrypted ZIP files",
            checked=bool(self.settings.get("archive_encrypt_names", True)))
        self.encrypt_names.switch.toggled.connect(self._changed)
        security.add(self.encrypt_names, gap=2)

        self.password_note = label("", size=10.5, color=self.theme.warn, wrap=True)
        security.add(self.password_note, gap=2)

        output = inspector.add_group("Output")
        self.output_group = output
        self.destination = TextField(
            self.theme, "Destination", value=str(self.settings.get("destination", "")),
            mono=True)
        self.destination.edit.setPlaceholderText("Beside the first input")
        self.destination.edit.textChanged.connect(self._changed)
        output.add(self.destination)
        browse = Button(self.theme, "Browse folder…", variant="ghost", small=True)
        browse.clicked.connect(self.browse_destination)
        output.add(browse)
        # The old "Keep originals" switch was decorative: the engine always
        # kept sources. This switch is real and runs only after the archive is
        # verified. It moves included files to the Recycle Bin, or deletes them
        # outright when the permanent switch is on; folders and excluded files
        # stay where they are.
        self.remove_originals = SwitchRow(
            self.theme, "Delete original",
            note="Moves verified source files to the Recycle Bin. "
                 "Folders and excluded files stay.",
            checked=not bool(self.settings.get("keep_originals", True)))
        self.remove_originals.switch.toggled.connect(self._remove_changed)
        output.add(self.remove_originals, gap=0)
        self.delete_permanently = SwitchRow(
            self.theme, "Delete permanently",
            note="Skips the Recycle Bin; the archive becomes the only copy",
            checked=bool(self.settings.get("delete_permanently", False)))
        self.delete_permanently.switch.toggled.connect(self._permanent_changed)
        output.add(self.delete_permanently)
        self.delete_permanently.setVisible(
            self.remove_originals.switch.isChecked())
        self.unique = SwitchRow(
            self.theme, "Unique name on conflict",
            note="Never overwrite an existing archive",
            checked=str(self.settings.get("collision", "unique")) == "unique")
        self.unique.switch.toggled.connect(self._changed)
        output.add(self.unique, gap=2)

        # The Contents rules sit below Output per review feedback: they are
        # archive housekeeping, not another format control. CBZ-only Number
        # pages is hidden rather than disabled for ZIP/7z; a format change is
        # deliberate, and the short reflow is less confusing than a dead switch.
        contents = inspector.add_group("Contents")
        self.contents_group = contents
        self.hidden = SwitchRow(
            self.theme, "Include hidden files",
            checked=bool(self.settings.get("archive_hidden", True)))
        self.hidden.switch.toggled.connect(self._changed)
        contents.add(self.hidden)

        self.hidden_folders = SwitchRow(
            self.theme, "Include hidden folders",
            note="Applies while a selected folder is walked",
            checked=bool(self.settings.get("archive_hidden_folders", True)))
        self.hidden_folders.switch.toggled.connect(self._changed)
        contents.add(self.hidden_folders)

        self.empty = SwitchRow(
            self.theme, "Include empty folders",
            checked=bool(self.settings.get("archive_empty_dirs", True)))
        self.empty.switch.toggled.connect(self._changed)
        contents.add(self.empty)

        self.exclusions = TextField(
            self.theme, "Exclude patterns",
            value=str(self.settings.get("archive_exclusions", "")), mono=True)
        self.exclusions.edit.setPlaceholderText("*.tmp; cache; build/*")
        self.exclusions.edit.textChanged.connect(self._changed)
        contents.add(self.exclusions)
        contents.add(label(
            "Separate patterns with semicolons. They match names or relative "
            "paths at any depth and are case-insensitive.",
            size=10.5, color=self.theme.text_3, wrap=True))

        self.number_pages = SwitchRow(
            self.theme, "Number pages (0001, 0002…)",
            note="CBZ readers show pages in filename order",
            checked=bool(self.settings.get("archive_number_pages", True)))
        self.number_pages.switch.toggled.connect(self._changed)
        contents.add(self.number_pages, gap=2)

        return inspector

    # -- state -----------------------------------------------------------
    def _format(self) -> str:
        return FORMATS[_clamp(self.format_select.select.currentIndex(), 0, len(FORMATS) - 1)]

    def _mode(self) -> str:
        return MODES[_clamp(self.mode_select.select.currentIndex(), 0, len(MODES) - 1)]

    def set_mode(self, mode: str) -> None:
        """Set the batch mode from the Live Archive screen, without the door."""
        if mode not in ("combined", "separate"):
            return
        self._updating = True
        try:
            self.mode_select.select.setCurrentIndex(MODES.index(mode))
        finally:
            self._updating = False
        self._sync_controls()
        self._changed()

    def _level(self) -> int:
        return LEVELS[_clamp(self.level.select.currentIndex(), 0, len(LEVELS) - 1)]

    def _encrypting(self) -> bool:
        return self._format() != "cbz" and self.encrypt.switch.isChecked()

    def _paths(self) -> tuple[str, ...]:
        return tuple(self.session.inputs)

    def _plan_paths(self) -> tuple[str, ...]:
        return tuple(path for path in self._paths() if path in self._selected)

    def _supported(self, path: str) -> bool:
        try:
            if Path(path).is_dir():
                return True
        except OSError:
            return False
        if self._format() == "cbz":
            return Path(path).suffix.casefold() in IMAGE_SUFFIXES
        return True

    @staticmethod
    def _requirement() -> str:
        return "image page"

    def _ui_settings(self) -> dict[str, Any]:
        return {
            "destination": self.destination.edit.text().strip(),
            "archive_mode": self._mode(),
            "archive_name": self.name.edit.text().strip() or "Archive",
            "archive_level": self._level(),
            "archive_exclusions": self.exclusions.edit.text().strip(),
            "archive_hidden": self.hidden.switch.isChecked(),
            "archive_hidden_folders": self.hidden_folders.switch.isChecked(),
            "archive_empty_dirs": self.empty.switch.isChecked(),
            "archive_format": self._format(),
            "archive_number_pages": self.number_pages.switch.isChecked(),
            "archive_encrypt": self.encrypt.switch.isChecked(),
            "archive_encrypt_names": self.encrypt_names.switch.isChecked(),
            "keep_originals": not self.remove_originals.switch.isChecked(),
            "delete_permanently": (self.remove_originals.switch.isChecked()
                                   and self.delete_permanently.switch.isChecked()),
            "collision": "unique" if self.unique.switch.isChecked() else "skip",
            "_archive_password_token": self._password_token,
        }

    def _engine_settings(self) -> dict[str, Any]:
        """Reduce the draft to the combinations the archive planner accepts.

        The visible controls keep every choice, so switching CBZ -> ZIP -> CBZ
        restores the form. Only the copy handed to the engine is narrowed:
        CBZ cannot encrypt, ZIP cannot encrypt names, and empty folders are
        meaningless for a comic archive (the planner drops them itself).
        """
        values = self._ui_settings()
        fmt = values["archive_format"]
        if fmt == "cbz":
            values["archive_encrypt"] = False
            values["archive_encrypt_names"] = False
            values["archive_empty_dirs"] = False
        elif not values["archive_encrypt"]:
            values["archive_encrypt_names"] = False
        values.pop("_archive_password_token", None)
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
        self._update_summary()

    def _remove_changed(self, checked: bool) -> None:
        # Retire a permanent delete that was only chosen to qualify the switch
        # being turned off, so re-enabling it starts restorable again.
        if not checked:
            self.delete_permanently.switch.setChecked(False)
        self.delete_permanently.setVisible(bool(checked))
        self._changed()

    def _permanent_changed(self, *_args) -> None:
        self._changed()

    # -- passwords -------------------------------------------------------
    def _password_changed(self, *_args) -> None:
        if self._updating or not hasattr(self, "password"):
            return
        text = self.password.edit.text()
        if text:
            try:
                self._password_token = remember(
                    text, self._password_token or None)
            except ValueError:
                self._password_token = ""
        self._sync_controls()
        self._sync_settings()
        self._update_summary()

    def _password_cleared(self, *_args) -> None:
        if hasattr(self, "password") and not self.password.edit.text():
            if self._password_token:
                forget(self._password_token)
            self._password_token = ""
            if not self._updating:
                self._sync_settings()

    def _confirm_changed(self, *_args) -> None:
        if self._updating or not hasattr(self, "confirm"):
            return
        self._sync_controls()
        self._sync_settings()

    def _show_password(self, visible: bool) -> None:
        mode = QLineEdit.EchoMode.Normal if visible else QLineEdit.EchoMode.Password
        self.password.edit.setEchoMode(mode)
        self.confirm.edit.setEchoMode(mode)
        if not self._updating:
            self._sync_controls()
            self._sync_settings()

    def _password_problem(self) -> str:
        if not hasattr(self, "encrypt") or not self._encrypting():
            return ""
        text = self.password.edit.text()
        if not text and not self._password_token:
            return "Enter an archive password."
        if (not self.show_password.switch.isChecked() and text
                and text != self.confirm.edit.text()):
            return "Archive passwords do not match."
        return ""

    def _authorize(self, specs: list[dict]) -> list[dict]:
        """Give the archive runner its own password handle at start time."""
        if not any(spec.get("encrypted") for spec in specs):
            return specs
        problem = self._password_problem()
        if problem:
            raise ValueError(problem)
        try:
            value = resolve(self._password_token)
        except ValueError as error:
            raise ValueError(
                "Enter the archive password again for this session.") from error
        from ..seven_archive import remember_password

        token = remember_password(value)
        return [dict(spec, password_token=token) if spec.get("encrypted") else spec
                for spec in specs]

    # -- control coupling ------------------------------------------------
    def _coupling_changed(self, *_args) -> None:
        if self._updating:
            return
        if self._mode() == "live":
            self._open_live_archive()
            return
        with self.inspector.anchor_scroll(self.mode_select):
            self._sync_controls()
            self._changed()

    def _open_live_archive(self) -> None:
        """Open the watcher in this tab; "live" is a door, not a saved mode.

        The mode select stays on the tab's batch choice so returning to this
        screen never bounces the user back to the watcher.
        """
        current = str(self.settings.get("archive_mode", "combined"))
        index = MODES.index(current) if current in ("combined", "separate") else 0
        self._updating = True
        try:
            self.mode_select.select.setCurrentIndex(index)
        finally:
            self._updating = False
        self._sync_controls()
        self._update_summary()
        tab = str(getattr(self.view.state, "tab", ""))
        if tab:
            self.view.shell.open_in_tab(tab, "live_archive")

    def _format_changed(self, *_args) -> None:
        if self._updating:
            return
        with self.inspector.anchor_scroll(self.format_select):
            self._sync_controls()
            self._changed()
        # CBZ accepts only image pages, so the ready/attention counts follow.
        self._refresh()

    def _encrypt_changed(self, *_args) -> None:
        if self._updating:
            return
        with self.inspector.anchor_scroll(self.encrypt):
            self._sync_controls()
            self._changed()

    def _seven_missing(self) -> bool:
        key = (self._format(), self._encrypting())
        if key != self._dependency_key:
            self._dependency_key = key
            from ..tool_paths import resolve_tool

            self._dependency_missing = resolve_tool("7z") is None
        return self._dependency_missing

    def _sync_controls(self) -> None:
        if not hasattr(self, "format_select"):
            return
        fmt = self._format()
        mode = self._mode()
        cbz = fmt == "cbz"
        encrypting = self._encrypting()
        showing = self.show_password.switch.isChecked()

        # Group order never changes, but a control the current format or mode
        # cannot read leaves the form and the group reflows. Only the whole
        # Security section, which has nothing to show for CBZ, still collapses.
        self.name.setVisible(mode == "combined")
        self.number_pages.setVisible(cbz)
        self.empty.setVisible(not cbz)
        set_available(
            self.encrypt, not cbz,
            "CBZ readers cannot open encrypted pages")
        # The password sub-section only exists while encryption is on. It is
        # mounted once and shown/hidden, so its draft token survives.
        for widget in (self.password, self.show_password):
            widget.setVisible(encrypting and not cbz)
        self.confirm.setVisible(encrypting and not cbz and not showing)
        self.encrypt_names.setVisible(encrypting and fmt == "7z")
        self.delete_permanently.setVisible(
            self.remove_originals.switch.isChecked())
        self.security_group.set_available(
            not cbz, reason="CBZ readers cannot open encrypted pages")

        problem = self._password_problem()
        self.password_note.setText(problem)
        self.password_note.setVisible(bool(problem) and encrypting)

        external = fmt == "7z" or encrypting
        missing = external and self._seven_missing()
        self.dependency_note.setVisible(missing)

        level_index = _clamp(self.level.select.currentIndex(), 0, len(LEVEL_SHORT) - 1)
        mode_short = MODE_CRUMBS[MODES.index(mode)] if mode in MODES else "One archive"
        self.archive_group.set_summary(f"{FORMAT_SHORT[fmt]} · {mode_short}")
        self.contents_group.set_summary(
            "CBZ page order" if cbz else "Hidden included")
        self.compression_group.set_summary(LEVEL_SHORT[level_index].title())
        self.security_group.set_summary(
            "Unavailable" if cbz else
            ("On" if encrypting else "Off"))
        destination = self.destination.edit.text().strip()
        target = os.path.basename(destination) if destination else "Beside inputs"
        self.output_group.set_summary(
            f"{target} · remove originals" if self.remove_originals.switch.isChecked()
            else target)

        self.mode_crumb.setText(f"{FORMAT_SHORT[fmt]} · {MODE_CRUMBS[MODES.index(mode)]}")
        self.mode_chip.set_values(f"{FORMAT_SHORT[fmt]} · {MODE_CRUMBS[MODES.index(mode)]}")
        self.runbar.primary.setText("Start archiving")

    # -- rows ------------------------------------------------------------
    def _refresh(self) -> None:
        paths = self._paths()
        self._shown = paths
        known = set(paths)
        self._selected &= known
        rows = []
        issues = 0
        total = 0
        folders = 0
        for path in paths:
            item = Path(path)
            try:
                is_dir = item.is_dir()
                size = item.stat().st_size
                exists = True
            except OSError:
                is_dir = False
                size = 0
                exists = False
            if is_dir:
                folders += 1
            elif exists:
                total += size
            supported = exists and self._supported(path)
            if not supported:
                issues += 1
            note = "" if supported else (
                "· missing" if not exists else f"· needs {self._requirement()}")
            rows.append(dict(
                name=item.name or path,
                extension=("DIR" if is_dir else
                           (item.suffix.lstrip(".") or "file")[:5]),
                # A folder's stat size is its directory entry, not its contents;
                # the payload is only known once the plan has walked it.
                size=("—" if is_dir else readable_size(size)) if exists else "—",
                detail=self._contents.get(path, "—"),
                selected=path in self._selected,
                note=note,
                on_remove=lambda _checked=False, value=path: self.remove(value),
                on_toggle=lambda value, key=path: self.toggle(key, value),
            ))
        self.table.set_rows(rows)
        folder_word = "folder" if folders == 1 else "folders"
        if folders and total:
            bytes_text = f"{readable_size(total)} + {folder_word}"
        elif folders:
            bytes_text = folder_word
        else:
            bytes_text = readable_size(total)
        self.files_chip.set_values(f"{len(paths)} inputs", bytes_text)
        self.selected_chip.set_values(num=str(len(self._selected)))
        if issues:
            self.attention_label.setText(f"{issues} need attention")
        self.attention_label.setVisible(bool(issues))
        self._update_summary()

    def _selection_stats(self) -> tuple[int, int, int, int]:
        """Ready / attention counts and known bytes for the selected inputs."""
        ready = issues = total = folders = 0
        for path in self._plan_paths():
            item = Path(path)
            try:
                is_dir = item.is_dir()
                exists = item.exists()
                size = 0 if is_dir else item.stat().st_size
            except OSError:
                is_dir, exists, size = False, False, 0
            if is_dir:
                folders += 1
            elif exists:
                total += size
            if exists and self._supported(path):
                ready += 1
            else:
                issues += 1
        return ready, issues, total, folders

    @staticmethod
    def _size_text(size: int, folders: int) -> str:
        if folders and size:
            return f"{readable_size(size)} + {folders} folder{'s' if folders != 1 else ''}"
        if folders:
            return f"{folders} folder{'s' if folders != 1 else ''}"
        return readable_size(size)

    def _summary(self) -> tuple[tuple[str, str], ...]:
        """One complete sentence: readiness, target, level, retention, size, place."""
        ready, _issues, size, folders = self._selection_stats()
        total = len(self._plan_paths())
        settings = self._ui_settings() if hasattr(self, "destination") else self.settings
        fmt = str(settings.get("archive_format", "zip"))
        mode = str(settings.get("archive_mode", "combined"))
        level = settings.get("archive_level", 6)
        level_index = LEVELS.index(level) if level in LEVELS else 2
        destination = str(settings.get("destination") or "").strip()
        place = Path(destination).name if destination else "Same folder"
        retention = ("Originals kept" if settings.get("keep_originals", True)
                     else "Originals deleted permanently"
                     if settings.get("delete_permanently", False)
                     else "Originals removed")
        detail = " · ".join((
            FORMAT_SHORT.get(fmt, "ZIP"),
            MODE_CRUMBS[MODES.index(mode)] if mode in MODES else "One archive",
            LEVEL_SHORT[level_index].title(),
            retention,
            self._size_text(size, folders),
            place,
        ))
        return (
            (f"{ready}/{total} Ready", "strong"),
            ("·", "sep"),
            (detail, "normal"),
        )

    def _update_summary(self) -> None:
        if hasattr(self, "runbar"):
            # The whole sentence lives in the summary now; the estimate label
            # would only repeat the size or place already in it.
            self.runbar.set_summary(self._summary(), "")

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
            self, "Add files", "", "All files (*)")
        if paths:
            self._add(paths)

    def add_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Add a folder to archive")
        if folder:
            self._add([folder])

    def _add(self, paths) -> None:
        existing = [str(path) for path in paths if Path(str(path)).exists()]
        if not existing:
            return
        # A folder is an archive root, not a scan request: adding it must keep
        # the folder itself, exactly as the legacy Archives form did.
        self.view.add_inputs(existing, persist=True)
        self._selected.update(existing)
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
        """Called when another part of the session changed the inputs."""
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
                "Archives engine unavailable",
                "This window was started without an engine registry. Launch Media Tool "
                "normally to create archives.",
            )
            return None
        try:
            return loader.get("archives")
        except Exception as error:
            self.view.notify("Archives engine unavailable", str(error))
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
                             "Add files or folders, and keep at least one selected.")
            return
        problem = self._password_problem()
        if problem:
            self.view.notify("Check the password", problem)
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
        self._learn_contents(plan)
        self._refresh()
        if self._start_when_planned:
            self._start_when_planned = False
            self._start_plan(plan)
            return
        self._show_plan(plan)

    def _learn_contents(self, plan) -> None:
        """Fill the Contents column from the frozen manifests.

        A combined archive has one manifest for all roots, so each selected
        root is counted by its ``root`` ordinal. A descendant that a selected
        folder already covers is not a root and keeps the honest em dash.
        """
        for item in plan.items:
            data = item.data if isinstance(item.data, dict) else {}
            spec = data.get("spec")
            if not isinstance(spec, dict):
                continue
            manifest = spec.get("manifest") or {}
            entries = [entry for entry in manifest.get("entries", ())
                       if isinstance(entry, dict) and not entry.get("folder")]
            roots = [root for root in spec.get("roots", ()) if isinstance(root, dict)]
            counts = Counter(entry.get("root") for entry in entries)
            by_path = {}
            for index, root in enumerate(roots):
                by_path[_norm(str(root.get("path", "")))] = index
            known = set(self._paths())
            for entry in spec.get("inputs", ()):
                if not isinstance(entry, dict):
                    continue
                source = str(entry.get("source", ""))
                if not source:
                    continue
                index = by_path.get(_norm(source))
                if index is None:
                    try:
                        index = by_path.get(_norm(str(Path(source).resolve())))
                    except OSError:
                        index = None
                if index is None:
                    continue
                if source in known:
                    self._contents[source] = f"{counts.get(index, 0):,}"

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
                subtitle=f"{len(specs)} archive{'s' if len(specs) != 1 else ''} will delete verified sources permanently",
                message=(
                    "Verified source files will be deleted permanently (skipping the Recycle Bin) "
                    "after the archive is committed. This cannot be undone."
                ),
                note="Turn off Delete permanently to keep a Recycle Bin copy instead.",
                confirm_label="Delete permanently",
                on_confirm=lambda: self._start_plan(plan, confirmed=True),
            ):
                return
        try:
            specs = self._authorize(specs)
        except ValueError as error:
            self.view.notify("Check the password", str(error))
            return
        fmt = FORMAT_SHORT.get(str(settings.get("archive_format", "zip")), "ZIP")
        title = f"{len(specs)} archive{'s' if len(specs) != 1 else ''} · {fmt}"
        self.view.start_job(title, "archives", specs)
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
            actions.append((f"Start {len(specs)} archive{'s' if len(specs) != 1 else ''}",
                            lambda: self._start_plan(plan), True))
        subtitle = (f"{len(specs)} archive{'s' if len(specs) != 1 else ''} · "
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
            spec = item.data.get("spec") if isinstance(item.data, dict) else None
            count = spec.get("file_count") if isinstance(spec, dict) else None
            row = QFrame()
            row.setObjectName("SheetRow")
            line = QHBoxLayout(row)
            line.setContentsMargins(10, 8, 10, 8)
            line.setSpacing(10)
            source_name = (str(spec.get("name")) if isinstance(spec, dict)
                           and spec.get("name") else item.source.name)
            source = label(source_name, size=12, color=self.theme.text)
            source.setMinimumWidth(120)
            line.addWidget(source, 1)
            line.addWidget(label("→", size=12, color=self.theme.text_3))
            target = label(item.target.name, size=12, mono=True, color=self.theme.text_2)
            target.setMinimumWidth(120)
            target.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            line.addWidget(target, 1)
            note_text = f"{int(count):,} files" if count is not None else "planned"
            note = label(note_text, size=10.5, color=self.theme.ok)
            note.setFixedWidth(84)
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
        if self._password_token:
            forget(self._password_token)
        self._password_token = ""
        self.settings = dict(DEFAULTS)
        self.settings["_selection_known"] = True
        self._contents = {}
        self._dependency_key = None
        self.view.remember(settings=dict(self.settings), selected=self._selection())
        self.view.rebuild_pane()

    def set_compact(self, compact: bool) -> None:
        if hasattr(self, "_head_frame"):
            self._head_frame.setFixedHeight(
                SIZES["session_head_compact" if compact else "session_head"])
        if hasattr(self, "drop_zone"):
            self.drop_zone.set_compact(compact)
            self.drop_zone.set_subtitle(
                "or browse — folders are archived whole" if compact else
                "or browse — folders are archived whole · files keep their paths")

    def theme_changed(self, theme) -> None:
        """The pane is rebuilt on a theme switch; this hook exists for parity."""
        return None
