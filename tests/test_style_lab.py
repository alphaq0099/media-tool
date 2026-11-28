"""Geometry and render checks for the v2 style lab.

The pixel comparison against the prototype is a manual script
(`scripts/capture_design_lab.py`) because it needs Chromium screenshots that
are not committed. These tests lock down the measurements that script found,
so a refactor cannot silently move the shell.
"""
from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QWidget

from test_foundation import app  # noqa: F401 - shared session-scoped QApplication

from media_tool.design.fonts import ensure_fonts
from media_tool.design.tokens import DARK, SIZES, qcolor
from media_tool.lab.window import LabWindow

ROOT = Path(__file__).resolve().parents[1]


def make_lab(size: tuple[int, int], theme: str = "dark") -> LabWindow:
    from PySide6.QtWidgets import QApplication

    from media_tool.design.fonts import font

    ensure_fonts()
    application = QApplication.instance()
    if application is not None:
        # The real app installs a global font and stylesheet; the lab owns its
        # own look, and tests that ran earlier may have left that state behind.
        application.setStyleSheet("")
        application.setFont(font(13))
    window = LabWindow(theme, size)
    window.show()
    QTest.qWait(30)
    return window


@pytest.fixture
def lab(app):  # noqa: F811 - requesting the shared QApplication
    window = make_lab((1440, 900))
    yield window
    window.close()
    window.deleteLater()
    QTest.qWait(10)


def by_name(window: QWidget, name: str) -> QWidget:
    found = window.findChild(QWidget, name)
    assert found is not None, f"no widget named {name}"
    return found


def test_shell_geometry_matches_prototype(lab):
    assert by_name(lab, "TitleBar").height() == SIZES["titlebar"]
    assert by_name(lab, "Rail").width() == SIZES["rail"]
    assert by_name(lab, "SessionHead").height() == SIZES["session_head"]
    assert lab.inspector.width() == SIZES["inspector"]
    assert by_name(lab, "TableHeader").height() == SIZES["table_header"]

    rows = lab.images.findChildren(QWidget, "FileRow")
    assert rows, "the Images table should have sample rows"
    assert {row.height() for row in rows} == {SIZES["row"]}

    # The activity strip is a 38 px row plus its top border and stays collapsed.
    activity = by_name(lab, "ActivityBar")
    assert activity.height() == SIZES["activity"] + 1
    assert not activity.body.isVisible()
    assert activity.live_row.itemAt(0).widget().isVisible()


def test_inspector_groups_keep_prototype_rhythm(lab):
    groups = lab.inspector.findChildren(QWidget, "Group")
    from PySide6.QtWidgets import QLabel

    titles = [group.header.findChild(QLabel, "GroupTitle").text() for group in groups]
    assert titles == ["Format", "Resize", "Metadata", "Output", "Advanced"]

    # Group rules land on the prototype's y positions (measured at 1440x900).
    bottoms = [lab.inspector.mapTo(lab, group.geometry().bottomLeft()).y() for group in groups[:3]]
    assert bottoms == [370, 573, 710]
    assert all(group.header.height() == 29 for group in groups)


def test_compact_mode_shortens_the_session_head(app):
    window = make_lab((1024, 760))
    try:
        assert by_name(window, "SessionHead").height() == SIZES["session_head_compact"]
        assert window.images.drop_zone.height() == SIZES["dropzone_compact"]
        assert window.inspector.width() == 278
    finally:
        window.close()
        window.deleteLater()
        QTest.qWait(10)


def test_render_is_not_blank(tmp_path, app):
    window = make_lab((1440, 900))
    try:
        target = tmp_path / "lab.png"
        width, height = window.render(target)
        assert (width, height) == (1440, 900)

        from PIL import Image

        image = Image.open(target).convert("RGB")
        colors = image.getcolors(maxcolors=1 << 20)
        assert colors is not None and len(colors) > 200, "render looks blank"

        # Spot-check the three large surfaces rather than a hash, which would
        # depend on font rasterisation.
        assert image.getpixel((5, 60)) == qcolor(DARK.surface).getRgb()[:3]
        assert image.getpixel((700, 200)) == qcolor(DARK.bg).getRgb()[:3]
    finally:
        window.close()
        window.deleteLater()
        QTest.qWait(10)


def test_theme_switch_rebuilds_with_light_tokens(lab):
    lab.set_theme("light")
    QTest.qWait(20)
    assert lab.theme.name == "light"
    assert lab.theme.accent == "#0f766e"
    assert by_name(lab, "SessionHead").height() == SIZES["session_head"]

    lab.set_theme("dark")
    QTest.qWait(20)
    assert lab.theme.name == "dark"


@pytest.mark.skipif(
    not (ROOT / "prototypes" / "redesign-v2" / "shots" / "01-images-dark.png").is_file(),
    reason="prototype screenshots are kept local (prototypes/ is not committed)",
)
def test_dark_render_passes_structure_gate(tmp_path):
    import json
    import subprocess
    import sys

    out = tmp_path / "dark.png"
    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "capture_design_lab.py"),
            "--theme", "dark",
            "--ref", str(ROOT / "prototypes" / "redesign-v2" / "shots" / "01-images-dark.png"),
            "--out", str(out),
            "--check",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads(out.with_suffix(".json").read_text(encoding="utf-8"))
    assert report["structure_pct"] <= report["gate_pct"]
