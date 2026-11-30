"""The engine manager: what is installed, what it may touch, and what it needs.

The list is built from registry records only; opening an engine does not import
its code. Built-ins keep their hand-written screens, script engines open the
schema screen, and a disabled or broken manifest explains itself instead of
disappearing. Changing anything writes the small engine preferences file and
reloads the registry synchronously, so no watcher or timer is needed.
"""
from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QVBoxLayout,
    QWidget,
)

from ..design import icons
from ..design.primitives import Button, IconButton, Switch, label
from ..engines import samples_root
from ..engines.schema import describe_setting, setting_label

if TYPE_CHECKING:  # pragma: no cover - typing only
    from ..sessions.window import SessionShell, SessionWindow

STATUS_TEXT = {"ready": "ready", "disabled": "off", "broken": "broken"}


def _permission_label(value: str) -> str:
    return {
        "fs.read": "read files",
        "fs.write": "write files",
        "process.spawn:ffmpeg": "use FFmpeg",
        "process.spawn:ffprobe": "use FFprobe",
        "process.spawn:7z": "use 7-Zip",
    }.get(value, value)


class EngineManager(QWidget):
    """A scrollable list of engine cards plus the two problems lists."""

    def __init__(self, shell: "SessionShell", window: "SessionWindow"):
        super().__init__()
        self.shell = shell
        self.window = window
        self.theme = shell.theme
        self.setObjectName("EngineManager")
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(12)
        toolbar = QHBoxLayout()
        toolbar.setContentsMargins(0, 0, 0, 0)
        toolbar.setSpacing(8)
        add = Button(self.theme, "Add engine folder…", variant="ghost", small=True)
        add.clicked.connect(self._add_root)
        toolbar.addWidget(add)
        self._samples_button = Button(self.theme, "Add sample engines",
                                      variant="ghost", small=True)
        self._samples_button.clicked.connect(self._add_samples)
        toolbar.addWidget(self._samples_button)
        reload_button = Button(self.theme, "Reload manifests", variant="ghost", small=True)
        reload_button.clicked.connect(self._reload)
        toolbar.addWidget(reload_button)
        toolbar.addStretch(1)
        column.addLayout(toolbar)
        self._summary = label("", size=12, color=self.theme.text_2, wrap=True)
        column.addWidget(self._summary)
        self._cards = QVBoxLayout()
        self._cards.setContentsMargins(0, 0, 0, 0)
        self._cards.setSpacing(8)
        column.addLayout(self._cards)
        self._problems = QVBoxLayout()
        self._problems.setContentsMargins(0, 0, 0, 0)
        self._problems.setSpacing(4)
        column.addLayout(self._problems)
        self._roots = QVBoxLayout()
        self._roots.setContentsMargins(0, 0, 0, 0)
        self._roots.setSpacing(4)
        column.addLayout(self._roots)
        column.addStretch(1)
        self._fill()

    # -- content ---------------------------------------------------------
    def _clear(self, layout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()

    def _fill(self) -> None:
        self._clear(self._cards)
        self._clear(self._problems)
        self._clear(self._roots)
        available = self._samples_available()
        self._samples_button.setEnabled(available)
        self._samples_button.setToolTip(
            "Add the two bundled example script engines" if available
            else "The samples folder is already added")
        registry = getattr(self.shell, "registry", None)
        if registry is None:
            self._summary.setText("No engine registry is attached to this window.")
            return
        records = list(registry.records())
        ready = sum(record.usable for record in records)
        broken = sum(record.status == "broken" for record in records)
        off = sum(record.status == "disabled" for record in records)
        parts = [f"{ready} ready"]
        if off:
            parts.append(f"{off} off")
        if broken:
            parts.append(f"{broken} broken")
        self._summary.setText(
            f"{len(records)} engine{'s' if len(records) != 1 else ''} · "
            + " · ".join(parts)
            + (f" · {len(self.shell.preferences.roots)} extra root"
               f"{'s' if len(self.shell.preferences.roots) != 1 else ''}"
               if getattr(self.shell, 'preferences', None) is not None
               and self.shell.preferences.roots else "")
            + ". Script engines speak the JSON Lines bridge; built-ins keep their own screens.")
        for record in self._ordered(records):
            self._cards.addWidget(self._card(record))
        if not records:
            self._cards.addWidget(label("No manifests were found.", size=12,
                                        color=self.theme.text_3))
        for problem in registry.problems:
            self._problems.addWidget(self._problem(
                f"Manifest problem · {Path(problem.path).name}: {problem.message}"))
        for conflict in registry.conflicts:
            self._problems.addWidget(self._problem(f"Conflict · {conflict}"))
        preferences = getattr(self.shell, "preferences", None)
        roots = preferences.roots if preferences is not None else ()
        if roots:
            self._roots.addWidget(label("EXTRA MANIFEST FOLDERS", size=10.5, weight=700,
                                        name="HomeSection", color=self.theme.text_3,
                                        spacing=0.6))
        for root in roots:
            row = QFrame()
            row.setObjectName("SheetRow")
            line = QHBoxLayout(row)
            line.setContentsMargins(10, 6, 10, 6)
            line.setSpacing(8)
            line.addWidget(label(root, size=10.5, mono=True, color=self.theme.text_2,
                                 wrap=True), 1)
            remove = Button(self.theme, "Remove", variant="ghost", small=True)
            remove.clicked.connect(lambda _=False, value=root: self._remove_root(value))
            line.addWidget(remove)
            self._roots.addWidget(row)

    def _ordered(self, records) -> list:
        """Built-ins in rail order, then extras and unavailable engines by name."""
        by_id = {record.id: record for record in records}
        ordered = [by_id.pop(engine_id) for engine_id in self.shell.all_engine_ids()
                   if engine_id in by_id]
        ordered.extend(sorted(by_id.values(),
                              key=lambda record: (record.name.casefold(), record.id)))
        return ordered

    def _problem(self, message: str) -> QWidget:
        box = QFrame()
        box.setObjectName("SheetIssueBox")
        row = QHBoxLayout(box)
        row.setContentsMargins(12, 8, 12, 8)
        row.addWidget(label(message, size=11, color=self.theme.warn, wrap=True), 1)
        return box

    # -- one card --------------------------------------------------------
    def _card(self, record) -> QWidget:
        card = QFrame()
        card.setObjectName("EngineCard")
        column = QVBoxLayout(card)
        column.setContentsMargins(12, 10, 12, 10)
        column.setSpacing(6)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(10)
        glyph = label("", size=12)
        glyph.setPixmap(icons.pixmap(self.shell.engine_icon(record.id),
                                     self.theme.accent if record.usable
                                     else self.theme.text_3, 18))
        glyph.setFixedSize(18, 18)
        top.addWidget(glyph)
        titles = QVBoxLayout()
        titles.setContentsMargins(0, 0, 0, 0)
        titles.setSpacing(1)
        name_row = QHBoxLayout()
        name_row.setContentsMargins(0, 0, 0, 0)
        name_row.setSpacing(8)
        name_row.addWidget(label(record.name, size=12.5, weight=600,
                                 color=self.theme.text))
        name_row.addWidget(label(f"{record.id} · {record.version}", size=10.5,
                                 mono=True, color=self.theme.text_3))
        name_row.addStretch(1)
        titles.addLayout(name_row)
        detail = [f"{record.kind.value} · {record.runtime}"]
        if record.accepts:
            detail.append("accepts " + ", ".join(record.accepts))
        titles.addWidget(label(" · ".join(detail), size=10.5, color=self.theme.text_3))
        top.addLayout(titles, 1)

        status = record.status
        color = {"ready": self.theme.ok, "disabled": self.theme.text_3,
                 "broken": self.theme.danger}.get(status, self.theme.text_3)
        top.addWidget(label(STATUS_TEXT.get(status, status), size=10.5, mono=True,
                            color=color))
        switch = Switch(self.theme, record.status != "disabled")
        switch.setEnabled(record.status != "broken")
        switch.setToolTip("Enable this engine" if record.status == "disabled"
                          else "Disable this engine")
        switch.toggled.connect(
            lambda checked, engine_id=record.id: self._toggle(engine_id, checked))
        top.addWidget(switch)
        open_button = Button(self.theme, "Open", variant="ghost", small=True)
        open_button.setEnabled(record.usable)
        open_button.setToolTip("Open this engine" if record.usable
                               else "Enable the engine before opening it")
        open_button.clicked.connect(lambda _=False, engine_id=record.id:
                                    self._open(engine_id))
        top.addWidget(open_button)
        chevron = IconButton(self.theme, "chev", size=12, box=24, tooltip="Details")
        top.addWidget(chevron)
        column.addLayout(top)

        details = QWidget()
        details.setObjectName("EngineDetail")
        rows = QVBoxLayout(details)
        rows.setContentsMargins(28, 0, 0, 0)
        rows.setSpacing(4)
        if record.diagnostic:
            rows.addWidget(label(record.diagnostic, size=11,
                                 color=self.theme.danger if record.status == "broken"
                                 else self.theme.text_3, wrap=True))
        rows.addWidget(label(
            f"Root · {record.root}", size=10.5, mono=True,
            color=self.theme.text_3, wrap=True))
        if record.permissions:
            rows.addWidget(label(
                "Permissions · " + ", ".join(_permission_label(item)
                                             for item in record.permissions),
                size=10.5, color=self.theme.text_3, wrap=True))
        if record.settings:
            rows.addWidget(label(
                "Settings · " + ", ".join(
                    f"{setting_label(name)} ({describe_setting(spec)})"
                    for name, spec in list(record.settings.items())[:6])
                + (" …" if len(record.settings) > 6 else ""),
                size=10.5, color=self.theme.text_3, wrap=True))
        if record.fingerprint:
            seen = self.shell.preferences.fingerprint(record.id) if self.shell.preferences else ""
            if seen and seen != record.fingerprint:
                row = QHBoxLayout()
                row.setContentsMargins(0, 0, 0, 0)
                row.setSpacing(8)
                row.addWidget(label(
                    "Engine changed since it was trusted. Review the script before running it.",
                    size=10.5, color=self.theme.warn, wrap=True), 1)
                trust = Button(self.theme, "Trust this version", variant="ghost", small=True)
                trust.clicked.connect(lambda _=False, engine_id=record.id,
                                      digest=record.fingerprint:
                                      self._trust(engine_id, digest))
                row.addWidget(trust)
                rows.addLayout(row)
            else:
                rows.addWidget(label(f"Script · SHA-256 {record.fingerprint[:16]}…",
                                     size=10.5, mono=True, color=self.theme.text_3))
        details.setVisible(False)
        chevron.clicked.connect(lambda _=False, panel=details: panel.setVisible(
            not panel.isVisible()))
        column.addWidget(details)
        return card

    # -- actions ---------------------------------------------------------
    def _samples_available(self) -> bool:
        preferences = getattr(self.shell, "preferences", None)
        registry = getattr(self.shell, "registry", None)
        if preferences is None or registry is None:
            return False
        present = {str(path) for path in registry.roots}
        return str(samples_root()) not in present

    def _add_samples(self) -> None:
        self.shell.add_engine_root(str(samples_root()))
        self._fill()

    def _remove_root(self, path: str) -> None:
        self.shell.remove_engine_root(path)
        self._fill()

    def _add_root(self) -> None:
        folder = QFileDialog.getExistingDirectory(
            self, "Choose a folder with .engine.json manifests")
        if not folder:
            return
        self.shell.add_engine_root(folder)
        self._fill()

    def _reload(self) -> None:
        self.shell.reload_engines()
        self._fill()

    def _toggle(self, engine_id: str, enabled: bool) -> None:
        self.shell.set_engine_enabled(engine_id, enabled)
        self._fill()

    def _trust(self, engine_id: str, digest: str) -> None:
        if self.shell.preferences is not None:
            self.shell.preferences.note_fingerprint(engine_id, digest)
        self._fill()

    def _open(self, engine_id: str) -> None:
        tab = self.window.current_tab()
        if tab:
            self.shell.open_in_tab(tab, engine_id)
        else:
            self.shell.open(engine_id, window=self.window)
        self.window.sheet.close_sheet()
