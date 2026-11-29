"""The first real engine screen: composition, state and the plan hand-off.

These run offscreen and use real PNG headers for dimensions; the execution test
converts two tiny images end to end, which is the only way to prove that the
preview and the queued job share the same frozen specs.
"""
from __future__ import annotations

import os
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

import test_foundation  # noqa: F401 - shared session-scoped QApplication

from media_tool.engines import default_registry
from media_tool.jobs import Store
from media_tool.screens.images import ImagesScreen
from media_tool.screens.placeholder import PlaceholderScreen


def pump(predicate, timeout=8.0, step=0.01):
    from PySide6.QtWidgets import QApplication

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if predicate():
            return True
        time.sleep(step)
    QApplication.processEvents()
    return predicate()


@pytest.fixture(scope="session")
def qapp():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


@pytest.fixture()
def images(tmp_path, qapp):
    from PIL import Image

    root = tmp_path / "inputs"
    root.mkdir()
    sizes = ((800, 600), (1200, 400))
    paths = []
    for index, (width, height) in enumerate(sizes):
        path = root / f"photo{index}.png"
        Image.new("RGB", (width, height), (30, 120, 200)).save(path)
        paths.append(str(path))
    return paths


@pytest.fixture()
def shell(tmp_path, qapp):
    from media_tool.sessions.window import SessionShell

    store = Store(tmp_path / "history")
    controller = SessionShell(store, default_registry())
    controller.start(restore=False)
    yield controller
    for view in list(controller.views.values()):
        view.stop()
    for window in list(controller.windows.values()):
        window.deleteLater()
    store.close()


@pytest.fixture()
def opened(shell, images):
    view = shell.open("images", inputs=images)
    return shell, view, view.pane.screen


def test_images_screen_matches_the_session(opened):
    from media_tool.screens.base import readable_size

    _shell, view, screen = opened
    total = sum(Path(path).stat().st_size for path in view.state.inputs)
    assert isinstance(screen, ImagesScreen)
    assert view.pane.screen is screen
    assert screen.table._rows and len(screen.table._rows) == 2
    assert screen.files_chip._num_label.text() == readable_size(total)
    assert screen.selected_chip._num_label.text() == "2"
    assert screen.ready_label.text() == "2"
    assert "WebP" in screen.runbar._summary_labels[2][0].text()
    assert screen.runbar.primary.isEnabled()


def test_other_engines_keep_the_interim_screen(shell):
    view = shell.open("video")
    assert isinstance(view.pane.screen, PlaceholderScreen)
    assert "Video" in view.pane.screen.engine_name


def test_quality_and_format_are_saved_in_the_session(opened):
    _shell, view, screen = opened
    screen.quality.slider.setValue(72)
    screen.format_seg.set_index(2)
    screen.keep_originals.switch.setChecked(False)
    screen._changed()
    assert view.state.settings["image_quality"] == 72
    assert view.state.settings["extension"] == "png"
    assert view.state.settings["keep_originals"] is False
    assert screen.runbar._summary_labels[2][0].text() == "PNG · quality 72 · original size"

    # A theme switch rebuilds the pane; the draft must come back unchanged.
    view.retheme(view.shell.theme)
    rebuilt = view.pane.screen
    assert rebuilt is not screen
    assert rebuilt.format_seg.current() == 2
    assert rebuilt.quality.slider.value() == 72
    assert rebuilt.keep_originals.switch.isChecked() is False


def test_selection_and_removal_are_view_state_only(opened):
    _shell, view, screen = opened
    first = view.state.inputs[0]
    screen.toggle(first, False)
    assert view.state.selected == (view.state.inputs[1],)
    assert screen.selected_chip._num_label.text() == "1"

    screen.remove(view.state.inputs[1])
    assert view.state.inputs == (view.state.inputs[0],)
    assert len(screen.table._rows) == 1
    assert view.state.selected == ()
    # The tab keeps a view state, never a runnable plan.
    assert view.state.plan_summary == ""


def test_filter_switches_rows_without_losing_inputs(opened):
    _shell, view, screen = opened
    screen.filter_tabs.set_index(2)
    assert screen.table._rows == []
    assert len(view.state.inputs) == 2
    screen.filter_tabs.set_index(0)
    assert len(screen.table._rows) == 2


def test_preview_fills_the_sheet_and_start_queues_the_frozen_plan(opened):
    shell, view, screen = opened
    window = shell.window_with_session(view.state.id)
    assert window is not None
    window.show()

    screen.preview()
    assert pump(lambda: window.sheet.isVisible() and screen._plan is not None)
    plan = screen._plan
    assert len(plan.items) == 2
    assert all(item.data["spec"]["extension"] == "webp" for item in plan.items)
    assert screen._plan_key is not None

    screen.start()
    assert pump(lambda: view.lane.status().done == 1, timeout=20)
    jobs = shell.store.session_jobs(view.state.id)
    assert jobs and jobs[0]["adapter"] == "images"
    outputs = {Path(item.target) for item in plan.items}
    assert all(path.exists() for path in outputs)
    assert not window.sheet.isVisible()


def test_reset_restores_manifest_defaults(opened):
    _shell, view, screen = opened
    screen.quality.slider.setValue(55)
    screen.reset()
    rebuilt = view.pane.screen
    assert rebuilt is not screen
    # The rebuilt pane is the one attached to the view; the old draft is gone.
    assert rebuilt.quality.slider.value() == 85
    assert rebuilt.format_seg.current() == 0


def test_rail_focuses_existing_tab_or_opens_one(shell):
    main = shell.main
    first = main.current_id()
    engine = shell.views[first].state.engine_id
    main.show_home()
    main._rail_selected(engine)
    assert main.content.currentWidget() is main.stage
    assert main.current_id() == first
    main._rail_selected("video")
    assert len(main.views) == 2
    assert shell.views[main.current_id()].state.engine_id == "video"


def test_reveal_from_home_shows_the_stage(shell, images):
    main = shell.main
    view = shell.open("images", inputs=images)
    main.show_home()
    shell.reveal(view.state.id)
    assert main.content.currentWidget() is main.stage
    assert main.current_id() == view.state.id
    assert main.windowTitle().endswith("— Media Tool")


def test_ui_only_keys_never_reach_the_engine():
    from media_tool.screens.base import without_ui_keys
    from media_tool.screens.images import DEFAULTS

    settings = dict(DEFAULTS, _selection_known=True)
    clean = without_ui_keys(settings)
    assert "_selection_known" not in clean
    assert set(clean) == set(DEFAULTS)
