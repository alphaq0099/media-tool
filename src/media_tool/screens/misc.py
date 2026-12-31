"""Misc: combined Rename and Folders workspace in the v2 shell.

Wraps the real ``RenameScreen`` and ``FoldersScreen`` behind a clean segmented
mode switcher so both tools stay side by side under a single rail entry without
duplicating any planning, preview, or job logic.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QStackedWidget, QVBoxLayout, QWidget

from ..design.primitives import Segmented, label
from ..design.tokens import SIZES
from .folders import FoldersScreen
from .rename import RenameScreen

if TYPE_CHECKING:  # pragma: no cover - typing only
    from ..sessions.window import SessionView

TOOLS = ("rename", "folders")
TOOL_LABELS = ("Rename", "Folders")


class MiscScreen(QWidget):
    """Combined Rename + Folders screen sharing one rail slot."""

    def __init__(self, view: "SessionView"):
        super().__init__()
        self.view = view
        self.theme = view.shell.theme
        self.session = view.state
        self.setObjectName("MiscScreen")

        initial = str(self.session.settings.get("misc_tool", "rename"))
        index = TOOLS.index(initial) if initial in TOOLS else 0

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        bar = QFrame()
        bar.setObjectName("MiscSwitcherBar")
        bar.setFixedHeight(42)
        bar.setStyleSheet(
            f"QFrame#MiscSwitcherBar {{ background: {self.theme.surface}; "
            f"border-bottom: 1px solid {self.theme.border}; }}"
        )
        bar_row = QHBoxLayout(bar)
        bar_row.setContentsMargins(18, 0, 18, 0)
        bar_row.setSpacing(12)
        bar_row.addWidget(label("MISC TOOL", size=10.5, weight=700,
                                color=self.theme.text_3, spacing=0.6))
        self.switcher = Segmented(
            self.theme, TOOL_LABELS, index=index, on_change=self._switched)
        bar_row.addWidget(self.switcher)
        bar_row.addStretch(1)
        self._bar = bar
        root.addWidget(bar)

        self.stack = QStackedWidget()
        self.rename_screen = RenameScreen(view)
        self.folders_screen = FoldersScreen(view)
        self.stack.addWidget(self.rename_screen)
        self.stack.addWidget(self.folders_screen)
        self.stack.setCurrentIndex(index)
        root.addWidget(self.stack, 1)

    def current_screen(self) -> QWidget:
        return self.stack.currentWidget()

    def _switched(self, index: int) -> None:
        if not (0 <= index < len(TOOLS)):
            return
        self.stack.setCurrentIndex(index)
        settings = dict(self.view.state.settings)
        settings["misc_tool"] = TOOLS[index]
        self.view.remember(settings=settings)
        current = self.current_screen()
        if hasattr(current, "refresh"):
            current.refresh()

    def refresh(self) -> None:
        current = self.current_screen()
        if hasattr(current, "refresh"):
            current.refresh()

    def set_compact(self, compact: bool) -> None:
        self._bar.setFixedHeight(38 if compact else 42)
        for screen in (self.rename_screen, self.folders_screen):
            if hasattr(screen, "set_compact"):
                screen.set_compact(compact)

    def theme_changed(self, theme: Any) -> None:
        self.theme = theme
        self._bar.setStyleSheet(
            f"QFrame#MiscSwitcherBar {{ background: {theme.surface}; "
            f"border-bottom: 1px solid {theme.border}; }}"
        )
        for screen in (self.rename_screen, self.folders_screen):
            if hasattr(screen, "theme_changed"):
                screen.theme_changed(theme)
