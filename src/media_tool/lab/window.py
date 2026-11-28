"""Style-lab window: the Images session inside the v2 shell.

Run it interactively with `python -m media_tool.lab`, or render a screenshot
with `python -m media_tool.lab --screenshot out.png --theme dark`.
"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ..design.fonts import ensure_fonts, font
from ..design.qss import build_qss
from ..design.shell import ActivityBar, Rail, Tab, TitleBar
from ..design.tokens import THEMES, Theme
from .images_session import ImagesSession


class LabWindow(QWidget):
    def __init__(self, theme: str = "dark", size: tuple[int, int] = (1440, 900)):
        super().__init__()
        ensure_fonts()
        self.theme_name = theme
        self.setObjectName("App")
        self.setMinimumSize(1024, 700)
        self.resize(*size)
        self.inspector = None
        self._build()

    # -- construction ------------------------------------------------------
    def _clear(self) -> None:
        layout = self.layout()
        if layout is not None:
            # Transfer ownership to a throwaway widget so the old tree is deleted.
            QWidget().setLayout(layout)

    def _build(self) -> None:
        self.theme = THEMES[self.theme_name]
        self.setStyleSheet(build_qss(self.theme))
        self.setFont(font(13))

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        title = TitleBar(self.theme)
        title.tabs.set_tabs(
            (
                Tab("images", "Images", "image", badge="24"),
                Tab("video", "Video", "film", badge="3"),
                Tab("archive", "Live Archive", "archive", dot=True),
            ),
            "images",
        )
        title.tabs.tabSelected.connect(self._select_tab)
        title.themeToggle.connect(self._deferred_theme_toggle)
        root.addWidget(title)

        workspace = QWidget()
        workspace_row = QHBoxLayout(workspace)
        workspace_row.setContentsMargins(0, 0, 0, 0)
        workspace_row.setSpacing(0)
        workspace_row.addWidget(Rail(self.theme))

        self.stage = QStackedWidget()
        self.images = ImagesSession(self.theme)
        self.inspector = self.images.inspector
        self.stage.addWidget(self.images)
        for name in ("Video", "Live Archive"):
            self.stage.addWidget(self._placeholder(name))
        workspace_row.addWidget(self.stage, 1)
        root.addWidget(workspace, 1)

        self.activity = ActivityBar(self.theme)
        root.addWidget(self.activity)
        self._apply_responsive()

    def _placeholder(self, name: str) -> QWidget:
        page = QWidget()
        column = QVBoxLayout(page)
        column.setContentsMargins(40, 40, 40, 40)
        column.addStretch(1)
        heading = QLabel(name)
        heading.setAlignment(Qt.AlignmentFlag.AlignCenter)
        heading.setFont(font(15, 600))
        heading.setStyleSheet(f"color:{self.theme.text_2};")
        column.addWidget(heading)
        hint = QLabel("This session arrives in M3. The Images screen is the style-lab target.")
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hint.setFont(font(12))
        hint.setStyleSheet(f"color:{self.theme.text_3};")
        column.addWidget(hint)
        column.addStretch(2)
        return page

    # -- behaviour ---------------------------------------------------------
    def _select_tab(self, tab_id: str) -> None:
        index = {"images": 0, "video": 1, "archive": 2}.get(tab_id)
        if index is None:
            return
        self.stage.setCurrentIndex(index)

    def _deferred_theme_toggle(self) -> None:
        # Rebuilding deletes the sender, so let its click handler return first.
        QTimer.singleShot(0, self.toggle_theme)

    def toggle_theme(self) -> None:
        self.set_theme("light" if self.theme_name == "dark" else "dark")

    def set_theme(self, name: str) -> None:
        if name == self.theme_name:
            return
        self._clear()
        self.theme_name = name
        self._build()

    def _apply_responsive(self) -> None:
        if self.inspector is not None:
            self.inspector.setFixedWidth(278 if self.width() < 1180 else 312)
        if getattr(self, "images", None) is not None:
            self.images.set_compact(self.height() <= 800)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._apply_responsive()

    # -- capture -----------------------------------------------------------
    def render(self, path: str | Path) -> tuple[int, int]:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        self.show()
        QApplication.processEvents()
        pixmap = self.grab()
        pixmap.save(str(target))
        return pixmap.width(), pixmap.height()
