"""The first real engine screen: composition, state and the plan hand-off.

These run offscreen and use real PNG headers for dimensions; the execution test
converts two tiny images end to end, which is the only way to prove that the
preview and the queued job share the same frozen specs.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

import test_foundation  # noqa: F401 - shared session-scoped QApplication

from media_tool.engines import default_registry
from media_tool.jobs import Store
from media_tool.screens.archives import (
    FORMATS as ARCHIVE_FORMATS,
    LEVELS as ARCHIVE_LEVELS,
    MODES as ARCHIVE_MODES,
    ArchivesScreen,
)
from media_tool.screens.audio import (
    ACTIONS,
    CHANNELS,
    COVER_MODES,
    DEFAULTS as AUDIO_DEFAULTS,
    FORMATS,
    MODES,
    SAMPLE_RATES,
    TAG_MODES,
    AudioScreen,
)
from media_tool.screens.documents import (
    METADATA_MODES,
    PROTECTIONS,
    SPLIT_MODES,
    TASKS as DOCUMENT_TASKS,
    DocumentsScreen,
)
from media_tool.screens.folders import (
    COLLISIONS as FOLDER_COLLISIONS,
    SCOPES as FOLDER_SCOPES,
    FoldersScreen,
)
from media_tool.screens.images import ImagesScreen
from media_tool.screens.rename import (
    PADDINGS as RENAME_PADDINGS,
    STYLES as RENAME_STYLES,
    RenameScreen,
)
from media_tool.screens.video import VideoScreen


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
def videos(tmp_path):
    root = tmp_path / "videos"
    root.mkdir()
    paths = []
    for name, size in (("trip.mp4", 2_900_000), ("drone.mkv", 2_400_000),
                       ("lecture.mov", 1_500_000)):
        path = root / name
        path.write_bytes(b"\0" * min(size, 4096))
        paths.append(str(path))
    return paths


@pytest.fixture()
def audio_inputs(tmp_path):
    root = tmp_path / "audio"
    root.mkdir()
    paths = []
    for name, size in (("voice.mp3", 1_200_000), ("theme.flac", 3_400_000),
                       ("interview.m4a", 900_000), ("lecture.mp4", 2_000_000)):
        path = root / name
        path.write_bytes(b"\0" * min(size, 4096))
        paths.append(str(path))
    return paths


@pytest.fixture()
def documents(tmp_path):
    root = tmp_path / "documents"
    root.mkdir()
    paths = []
    for name, size in (("quarterly.pdf", 2_400_000), ("contract.pdf", 1_100_000),
                       ("brief.docx", 640_000), ("scan.png", 820_000)):
        path = root / name
        path.write_bytes(b"\0" * min(size, 4096))
        paths.append(str(path))
    return paths


@pytest.fixture()
def archive_inputs(tmp_path):
    root = tmp_path / "archives"
    root.mkdir()
    project = root / "project"
    project.mkdir()
    (project / "main.py").write_text("print('hi')", encoding="utf-8")
    notes = root / "notes.txt"
    notes.write_text("notes\n", encoding="utf-8")
    report = root / "report.pdf"
    report.write_bytes(b"\0" * 4096)
    return [str(notes), str(report), str(project)]


@pytest.fixture()
def rename_inputs(tmp_path):
    root = tmp_path / "rename"
    root.mkdir()
    paths = []
    for name, body in (("delta.txt", "delta"), ("alpha.txt", "alpha"),
                       ("notes.md", "notes")):
        path = root / name
        path.write_text(body, encoding="utf-8")
        paths.append(str(path))
    return paths


@pytest.fixture()
def folders_tree(tmp_path):
    root = tmp_path / "folders"
    root.mkdir()
    holiday = root / "Holiday"
    holiday.mkdir()
    (holiday / "beach.jpg").write_bytes(b"beach")
    (holiday / "sunset.jpg").write_bytes(b"sunset")
    work = root / "Work"
    work.mkdir()
    (work / "report.pdf").write_bytes(b"report")
    (root / "loose.txt").write_text("loose", encoding="utf-8")
    return root


@pytest.fixture(scope="module")
def real_audio(tmp_path_factory):
    """One short real track for the preview → encode hand-off."""
    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg is not installed")
    target = tmp_path_factory.mktemp("audio") / "tone.wav"
    result = subprocess.run(
        [
            "ffmpeg", "-hide_banner", "-v", "error",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=0.6",
            "-c:a", "pcm_s16le",
            str(target),
        ],
        capture_output=True,
        timeout=60,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if result.returncode != 0:
        pytest.skip("ffmpeg cannot create the fixture track")
    return str(target)


@pytest.fixture(scope="module")
def real_clip(tmp_path_factory):
    """One tiny real clip for the preview → encode hand-off."""
    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg is not installed")
    target = tmp_path_factory.mktemp("video") / "clip.mp4"
    result = subprocess.run(
        [
            "ffmpeg", "-hide_banner", "-v", "error",
            "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=12",
            "-t", "0.8", "-c:v", "libx264", "-pix_fmt", "yuv420p",
            str(target),
        ],
        capture_output=True,
        timeout=60,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if result.returncode != 0:
        pytest.skip("ffmpeg cannot create the fixture clip")
    return str(target)


@pytest.fixture(scope="module")
def real_pdfs(tmp_path_factory):
    """Two real PDFs (2 and 3 pages) for the preview → merge hand-off."""
    from pypdf import PdfWriter

    root = tmp_path_factory.mktemp("pdfs")
    paths = []
    for index, pages in enumerate((2, 3)):
        writer = PdfWriter()
        for _page in range(pages):
            writer.add_blank_page(200, 300)
        path = root / f"part{index}.pdf"
        with path.open("wb") as handle:
            writer.write(handle)
        writer.close()
        paths.append(str(path))
    return paths


@pytest.fixture()
def opened(shell, images):
    view = shell.open("images", inputs=images)
    return shell, view, view.pane.screen


@pytest.fixture()
def opened_video(shell, videos):
    view = shell.open("video", inputs=videos)
    return shell, view, view.pane.screen


@pytest.fixture()
def opened_audio(shell, audio_inputs):
    view = shell.open("audio", inputs=audio_inputs)
    return shell, view, view.pane.screen


@pytest.fixture()
def opened_documents(shell, documents):
    view = shell.open("documents", inputs=documents)
    return shell, view, view.pane.screen


@pytest.fixture()
def opened_archives(shell, archive_inputs):
    view = shell.open("archives", inputs=archive_inputs)
    return shell, view, view.pane.screen


@pytest.fixture()
def opened_rename(shell, rename_inputs):
    view = shell.open("rename", inputs=rename_inputs)
    return shell, view, view.pane.screen


@pytest.fixture()
def opened_folders(shell, folders_tree):
    view = shell.open("folders", inputs=[str(folders_tree)])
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


def test_every_builtin_engine_has_a_real_screen(shell):
    expected = {
        "images": ImagesScreen,
        "video": VideoScreen,
        "audio": AudioScreen,
        "documents": DocumentsScreen,
        "archives": ArchivesScreen,
        "rename": RenameScreen,
        "folders": FoldersScreen,
    }
    for engine_id, screen_class in expected.items():
        assert isinstance(shell.open(engine_id).pane.screen, screen_class), engine_id


def test_every_inspector_fits_its_panel(shell):
    """A long switch note must not push the form past the inspector edge."""
    from PySide6.QtWidgets import QScrollArea

    for engine in shell.engine_order():
        view = shell.open(engine)
        window = shell.window_with_session(view.state.id)
        assert window is not None
        window.show()
        scroll = view.pane.findChild(QScrollArea, "InspectorScroll")
        if scroll is None:
            continue
        assert pump(lambda: scroll.viewport().width() > 0), engine
        assert (scroll.widget().minimumSizeHint().width()
                <= scroll.viewport().width()), engine


def test_video_screen_matches_the_session(opened_video):
    from media_tool.screens.base import readable_size

    _shell, view, screen = opened_video
    total = sum(Path(path).stat().st_size for path in view.state.inputs)
    assert isinstance(screen, VideoScreen)
    assert view.pane.screen is screen
    assert len(screen.table._rows) == 3
    assert screen.files_chip._num_label.text() == readable_size(total)
    assert screen.selected_chip._num_label.text() == "3"
    assert screen.ready_label.text() == "3"
    assert "MP4 · H.264 · CRF 23" in screen.runbar._summary_labels[2][0].text()
    assert screen.mode_chip._text_label.text() == "MP4 · H.264"
    assert screen.runbar.primary.isEnabled()


def test_video_container_and_codec_stay_compatible(opened_video):
    _shell, view, screen = opened_video
    screen.container_seg.set_index(2)  # WebM
    assert view.state.settings["extension"] == "webm"
    assert view.state.settings["video_codec"] == "vp9"
    assert screen.codec_seg.current() == 2
    assert screen.quality_select.select.itemText(0) == "Low (40)"
    assert screen.quality_select.hint_label.text() == "VP9 levels"
    # VP9 has no target-size mode.
    assert screen.mode_seg._buttons[1].isEnabled() is False

    screen.container_seg.set_index(1)  # MKV
    assert view.state.settings["extension"] == "mkv"
    assert screen.codec_seg.current() == 0  # H.264 is the safe default

    screen.codec_seg.set_index(1)  # H.265
    assert view.state.settings["video_codec"] == "hevc"
    # The preset list shows the CRF H.265 will actually use, not the H.264 key.
    assert [screen.quality_select.select.itemText(index) for index in range(4)] == [
        "Low (32)", "Balanced (28)", "High (24)", "Best (20)"]
    assert screen.quality_select.hint_label.text() == "H.265 levels"
    # H.265 has four quality levels; the slider snaps to the nearest one.
    screen.quality_range.slider.setValue(24)
    screen._codec_changed()
    assert view.state.settings["video_crf"] == 23
    screen.quality_select.select.setCurrentIndex(0)
    assert view.state.settings["video_crf"] == 28
    # The run bar shows the H.265 CRF that level (28) maps to, not the key.
    assert "MKV · H.265 · CRF 32" in screen.runbar._summary_labels[2][0].text()


def test_video_remux_disables_reencoding_but_keeps_the_convert_draft(opened_video):
    _shell, view, screen = opened_video
    screen.resize_mode.select.setCurrentIndex(1)  # Fit within 1920×1080
    screen.mode_seg.set_index(1)  # Target size
    screen.action_seg.set_index(1)  # Remux
    assert view.state.settings["video_action"] == "remux"
    # The visible choices stay in the draft; only the engine copy is reduced.
    assert view.state.settings["video_mode"] == "target_size"
    assert view.state.settings["resize_mode"] == "dimensions"
    engine = screen._engine_settings()
    assert engine["video_mode"] == "quality"
    assert engine["resize_mode"] == "none"
    assert screen.mode_seg._buttons[0].isEnabled() is False
    assert screen.speed.select.isEnabled() is False
    assert screen.mode_crumb.text() == "Remux"
    assert screen.mode_chip._text_label.text() == "MP4 · remux"
    assert screen.runbar.primary.text() == "Start remux"
    assert "remux, no re-encode" in screen.runbar._summary_labels[2][0].text()
    assert not screen.fit_width.isVisibleTo(screen)

    view.retheme(view.shell.theme)
    rebuilt = view.pane.screen
    assert rebuilt is not screen
    assert rebuilt.action_seg.current() == 1
    assert rebuilt.mode_seg.current() == 1
    assert rebuilt.resize_mode.select.currentIndex() == 1
    assert rebuilt.mode_seg.isEnabled() is False
    assert rebuilt.speed.select.isEnabled() is False
    assert not rebuilt.fit_width.isVisibleTo(rebuilt)

    rebuilt.action_seg.set_index(0)  # Back to Convert
    assert view.state.settings["video_action"] == "convert"
    assert view.state.settings["video_mode"] == "target_size"
    assert view.state.settings["resize_mode"] == "dimensions"
    assert rebuilt.mode_seg.isEnabled() is True
    assert rebuilt.target_size.isVisibleTo(rebuilt)
    assert rebuilt.fit_width.isVisibleTo(rebuilt)


def test_video_resize_audio_and_subtitle_drafts_persist(opened_video):
    _shell, view, screen = opened_video
    screen.resize_mode.select.setCurrentIndex(1)
    screen.fit_width.edit.setText("1280")
    screen.fit_height.edit.setText("720")
    screen.audio_mode.select.setCurrentIndex(3)  # No audio
    screen.subtitle_mode.select.setCurrentIndex(2)  # Choose tracks
    screen.subtitle_tracks.edit.setText("1, 2")
    screen.omissions.switch.setChecked(True)
    screen.reuse.switch.setChecked(True)
    screen._changed()
    assert view.state.settings["resize_mode"] == "dimensions"
    assert view.state.settings["resize_width"] == 1280
    assert view.state.settings["video_audio_mode"] == "none"
    assert view.state.settings["video_subtitle_mode"] == "custom"
    assert view.state.settings["video_subtitle_tracks"] == "1, 2"
    assert view.state.settings["video_allow_omissions"] is True
    assert view.state.settings["video_reuse_analysis"] is True
    assert screen.fit_width.isVisibleTo(screen)
    assert not screen.scale.isVisibleTo(screen)

    view.retheme(view.shell.theme)
    rebuilt = view.pane.screen
    assert rebuilt.resize_mode.select.currentIndex() == 1
    assert rebuilt.fit_width.edit.text() == "1280"
    assert rebuilt.audio_mode.select.currentIndex() == 3
    assert rebuilt.subtitle_tracks.edit.text() == "1, 2"
    assert rebuilt.omissions.switch.isChecked() is True


def test_video_selection_and_removal_are_view_state_only(opened_video):
    _shell, view, screen = opened_video
    first, second, third = view.state.inputs
    screen.toggle(first, False)
    screen.toggle(second, False)
    assert view.state.selected == (third,)
    assert screen.selected_chip._num_label.text() == "1"
    screen.remove(second)
    assert second not in view.state.inputs
    assert len(screen.table._rows) == 2
    assert view.state.selected == (third,)
    assert view.state.plan_summary == ""


def test_quality_and_format_are_saved_in_the_session(opened):
    _shell, view, screen = opened
    screen.quality.slider.setValue(72)
    screen.format_seg.set_index(2)
    screen.delete_original.switch.setChecked(True)
    screen._changed()
    assert view.state.settings["image_quality"] == 72
    assert view.state.settings["extension"] == "png"
    assert view.state.settings["keep_originals"] is False
    assert view.state.settings["delete_permanently"] is False
    assert not screen.delete_permanently.isHidden()
    assert screen.delete_permanently.isEnabled()
    assert screen.runbar._summary_labels[2][0].text() == "PNG · quality 72 · original size"

    # A theme switch rebuilds the pane; the draft must come back unchanged.
    view.retheme(view.shell.theme)
    rebuilt = view.pane.screen
    assert rebuilt is not screen
    assert rebuilt.format_seg.current() == 2
    assert rebuilt.quality.slider.value() == 72
    assert rebuilt.delete_original.switch.isChecked() is True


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


def test_video_preview_fills_durations_and_start_queues_the_frozen_plan(
        shell, real_clip):
    view = shell.open("video", inputs=[real_clip])
    screen = view.pane.screen
    window = shell.window_with_session(view.state.id)
    assert isinstance(screen, VideoScreen)
    assert window is not None
    window.show()

    screen.preview()
    assert pump(lambda: window.sheet.isVisible() and screen._plan is not None, timeout=60)
    plan = screen._plan
    assert len(plan.items) == 1
    spec = plan.items[0].data["spec"]
    assert spec["container"] == "mp4"
    assert spec["codec"] == "h264"
    assert screen._durations[str(Path(real_clip))] != "—"
    assert len(screen.table._rows) == 1

    screen.start()
    assert pump(lambda: view.lane.status().done == 1, timeout=120)
    jobs = shell.store.session_jobs(view.state.id)
    assert jobs and jobs[0]["adapter"] == "video"
    assert Path(plan.items[0].target).exists()
    assert not window.sheet.isVisible()


def test_video_target_size_plan_uses_the_selected_unit(shell, real_clip):
    view = shell.open("video", inputs=[real_clip])
    screen = view.pane.screen
    window = shell.window_with_session(view.state.id)
    assert window is not None
    window.show()

    screen.mode_seg.set_index(1)
    screen.target_unit.set_index(1)  # MiB, not a decimal MB
    screen.target_size.edit.setText("2")
    screen._changed()
    assert view.state.settings["video_mode"] == "target_size"
    assert view.state.settings["video_target_unit"] == "MiB"
    assert screen.runbar.primary.text() == "Start compress"

    screen.preview()
    assert pump(lambda: screen._plan is not None, timeout=60)
    budget = screen._plan.items[0].data["spec"]["budget"]
    assert budget["unit"] == "MiB"
    assert float(budget["amount"]) == 2.0
    assert budget["target_bytes"] == 2 * 1_048_576
    view.close_sheet()


def test_video_review_items_are_listed_and_do_not_hide_the_rest(opened_video):
    from PySide6.QtWidgets import QLabel

    from media_tool.core.contracts import Issue, Plan, PlanItem, Severity

    _shell, view, screen = opened_video
    window = view.shell.window_with_session(view.state.id)
    assert window is not None
    window.show()
    review = view.state.inputs[0]
    planned = view.state.inputs[1]
    plan = Plan(
        items=(PlanItem(source=Path(planned), target=Path(planned + ".out"),
                        data={"spec": {"source": planned}}),),
        issues=(Issue(f"{Path(review).name}: extra tracks", Severity.WARNING,
                      Path(review), "review"),),
        summary="1 planned · 1 review",
        estimated_bytes=1000,
    )
    screen._show_plan(plan)
    assert "1 output ·" in window.sheet.subtitle.text()
    assert "1 needs review" in window.sheet.subtitle.text()
    texts = [item.text() for item in window.sheet.findChildren(QLabel)]
    assert any("Needs review" in text for text in texts)
    assert any("extra tracks" in text for text in texts)
    assert any("Allow omitted tracks" in text for text in texts)
    view.close_sheet()


def test_audio_screen_matches_the_session(opened_audio):
    from media_tool.screens.base import readable_size

    _shell, view, screen = opened_audio
    total = sum(Path(path).stat().st_size for path in view.state.inputs)
    assert isinstance(screen, AudioScreen)
    assert view.pane.screen is screen
    assert len(screen.table._rows) == 4
    assert screen.files_chip._num_label.text() == readable_size(total)
    assert screen.selected_chip._num_label.text() == "4"
    assert screen.ready_label.text() == "4"  # a video is a valid audio source
    assert "MP3 · VBR q2" in screen.runbar._summary_labels[2][0].text()
    assert screen.mode_chip._text_label.text() == "MP3 · Convert"
    assert screen.runbar.primary.text() == "Start audio"
    assert screen.runbar.primary.isEnabled()


def test_audio_task_reveals_only_the_fields_it_uses(opened_audio):
    _shell, view, screen = opened_audio

    screen.action_select.select.setCurrentIndex(ACTIONS.index("trim"))
    assert view.state.settings["audio_action"] == "trim"
    assert screen.edit_group.isVisibleTo(screen)
    assert not screen.edit_group.header._collapsed
    assert screen.trim_start.isEnabled()
    # Inapplicable fields are hidden so only the active task's controls remain visible.
    assert not screen.split_ranges.isEnabled()
    assert screen.split_ranges.isHidden()
    assert screen.fade_in.isEnabled()
    assert screen.levels_group.header._collapsed
    assert screen.runbar.primary.text() == "Start trim"

    screen.action_select.select.setCurrentIndex(ACTIONS.index("split"))
    assert screen.split_ranges.isEnabled()
    assert not screen.trim_start.isEnabled()
    assert screen.runbar.primary.text() == "Start split"

    screen.action_select.select.setCurrentIndex(ACTIONS.index("join"))
    assert view.state.settings["audio_tracks_mode"] == "single"
    assert screen.join_note.isVisibleTo(screen)
    assert not screen.track_list.isEnabled()
    assert screen.track_list.toolTip() == "Choose tracks only"

    screen.action_select.select.setCurrentIndex(ACTIONS.index("tags"))
    assert view.state.settings["audio_mode"] == "copy"
    assert screen.mode_select.isEnabled() is False
    assert screen.tags_group.isVisibleTo(screen)
    assert screen.edit_group.header._collapsed
    assert not screen.fade_in.isEnabled()
    assert screen.runbar.primary.text() == "Start tagging"

    screen.action_select.select.setCurrentIndex(ACTIONS.index("volume"))
    assert view.state.settings["audio_mode"] == "encode"
    assert screen.gain.isEnabled()
    assert not screen.lufs.isEnabled()
    assert screen.edit_group.header._collapsed
    assert screen.tags_group.header._collapsed

    screen.action_select.select.setCurrentIndex(ACTIONS.index("normalize"))
    assert screen.lufs.isEnabled()
    assert screen.true_peak.isEnabled()
    assert not screen.gain.isEnabled()
    assert screen.runbar.primary.text() == "Start normalize"


def test_audio_format_drives_the_rate_controls(opened_audio):
    _shell, view, screen = opened_audio
    assert screen.rate_mode.isEnabled()
    assert screen.rate_slot.current() is screen.quality
    assert screen.quality.isEnabled()
    assert screen.bitrate.isHidden()

    screen.rate_mode.set_index(1)  # Bitrate
    assert view.state.settings["audio_rate_mode"] == "bitrate"
    assert screen.rate_slot.current() is screen.bitrate
    assert screen.bitrate.isEnabled()
    assert screen.quality.isHidden()

    screen.format_select.select.setCurrentIndex(FORMATS.index("flac"))
    assert view.state.settings["extension"] == "flac"
    assert not screen.rate_mode.isEnabled()
    assert screen.rate_slot.current() is None
    assert screen.quality.isHidden()
    assert screen.bitrate.isHidden()

    screen.format_select.select.setCurrentIndex(FORMATS.index("m4a"))
    assert screen.rate_slot.current() is screen.bitrate
    assert screen.bitrate.isEnabled()
    screen.sample_rate.select.setCurrentIndex(SAMPLE_RATES.index(48000))
    assert view.state.settings["audio_sample_rate"] == 48000
    assert "48 kHz" in screen.runbar._summary_labels[2][0].text()


def test_audio_copy_keeps_the_encode_draft_but_plans_a_copy(opened_audio):
    _shell, view, screen = opened_audio
    screen.sample_rate.select.setCurrentIndex(SAMPLE_RATES.index(44100))
    screen.channels.select.setCurrentIndex(CHANNELS.index("stereo"))
    screen.fade_in.edit.setText("1.5")
    screen.mode_select.select.setCurrentIndex(MODES.index("copy"))

    assert view.state.settings["audio_sample_rate"] == 44100
    assert view.state.settings["audio_channels"] == "stereo"
    assert view.state.settings["audio_fade_in"] == 1.5
    engine = screen._engine_settings()
    assert engine["audio_sample_rate"] == 0
    assert engine["audio_channels"] == "preserve"
    assert engine["audio_fade_in"] == 0
    assert screen.sample_rate.isEnabled() is False
    assert screen.channels.isEnabled() is False
    assert screen.encoding_group.header._collapsed
    assert screen.copy_note.isVisibleTo(screen)
    assert not screen.fade_in.isEnabled()
    assert "stream copy" in screen.runbar._summary_labels[2][0].text()

    screen.mode_select.select.setCurrentIndex(MODES.index("encode"))
    engine = screen._engine_settings()
    assert engine["audio_sample_rate"] == 44100
    assert engine["audio_channels"] == "stereo"
    assert engine["audio_fade_in"] == 1.5
    assert screen.sample_rate.isEnabled() is True
    assert not screen.encoding_group.header._collapsed
    assert not screen.copy_note.isVisibleTo(screen)
    assert screen.fade_in.isEnabled()


def test_audio_edit_copy_is_limited_to_mp3_and_m4a(opened_audio):
    _shell, view, screen = opened_audio
    screen.action_select.select.setCurrentIndex(ACTIONS.index("trim"))
    copy_item = screen.mode_select.select.model().item(MODES.index("copy"))
    assert copy_item.isEnabled() is True

    screen.mode_select.select.setCurrentIndex(MODES.index("copy"))
    assert view.state.settings["audio_mode"] == "copy"
    screen.format_select.select.setCurrentIndex(FORMATS.index("wav"))
    assert view.state.settings["audio_mode"] == "encode"
    assert copy_item.isEnabled() is False

    screen.format_select.select.setCurrentIndex(FORMATS.index("m4a"))
    assert copy_item.isEnabled() is True


def test_audio_task_and_tag_drafts_survive_a_theme_switch(opened_audio):
    _shell, view, screen = opened_audio
    screen.action_select.select.setCurrentIndex(ACTIONS.index("tags"))
    screen.tag_mode.select.setCurrentIndex(TAG_MODES.index("edit"))
    screen.tag_fields["artist"].edit.setText("Ada")
    screen.cover_mode.select.setCurrentIndex(COVER_MODES.index("remove"))

    view.retheme(view.shell.theme)
    rebuilt = view.pane.screen
    assert rebuilt is not screen
    assert rebuilt.action_select.select.currentIndex() == ACTIONS.index("tags")
    assert rebuilt.mode_select.select.currentIndex() == MODES.index("copy")
    assert rebuilt.mode_select.isEnabled() is False
    assert rebuilt.tag_mode.select.currentIndex() == TAG_MODES.index("edit")
    assert rebuilt.tag_fields["artist"].edit.text() == "Ada"
    assert rebuilt.cover_mode.select.currentIndex() == COVER_MODES.index("remove")
    assert not rebuilt.fade_in.isEnabled()
    assert rebuilt.edit_group.header._collapsed


def test_audio_selection_and_removal_are_view_state_only(opened_audio):
    _shell, view, screen = opened_audio
    first, second, third, fourth = view.state.inputs
    screen.toggle(first, False)
    screen.toggle(second, False)
    assert view.state.selected == (third, fourth)
    assert screen.selected_chip._num_label.text() == "2"
    screen.remove(second)
    assert second not in view.state.inputs
    assert len(screen.table._rows) == 3
    assert view.state.selected == (third, fourth)
    assert view.state.plan_summary == ""


def test_audio_preview_fills_duration_and_start_queues_the_frozen_plan(
        shell, real_audio):
    view = shell.open("audio", inputs=[real_audio])
    screen = view.pane.screen
    window = shell.window_with_session(view.state.id)
    assert isinstance(screen, AudioScreen)
    assert window is not None
    window.show()

    screen.preview()
    assert pump(lambda: window.sheet.isVisible() and screen._plan is not None, timeout=60)
    plan = screen._plan
    assert len(plan.items) == 1
    spec = plan.items[0].data["spec"]
    assert spec["extension"] == "mp3"
    assert spec["duration"] > 0
    assert screen._durations[str(Path(real_audio))] != "—"
    assert len(screen.table._rows) == 1

    screen.start()
    assert pump(lambda: view.lane.status().done == 1, timeout=120)
    jobs = shell.store.session_jobs(view.state.id)
    assert jobs and jobs[0]["adapter"] == "audio"
    assert Path(plan.items[0].target).exists()
    assert not window.sheet.isVisible()


def test_audio_split_keeps_the_source_duration_unknown(shell, real_audio):
    view = shell.open("audio", inputs=[real_audio])
    screen = view.pane.screen
    window = shell.window_with_session(view.state.id)
    assert window is not None
    window.show()
    screen.action_select.select.setCurrentIndex(ACTIONS.index("split"))
    screen.split_ranges.edit.setPlainText("0 - 0.3\n0.3 - end")

    screen.preview()
    assert pump(lambda: screen._plan is not None and window.sheet.isVisible(), timeout=60)
    assert len(screen._plan.items) == 2
    # A split spec's duration describes one segment, not the file, so the table
    # must not claim the source is 0.3 s long.
    assert screen._durations == {}


def test_documents_screen_matches_the_session(opened_documents):
    from media_tool.screens.base import readable_size

    _shell, view, screen = opened_documents
    total = sum(Path(path).stat().st_size for path in view.state.inputs)
    assert isinstance(screen, DocumentsScreen)
    assert view.pane.screen is screen
    assert len(screen.table._rows) == 4
    assert screen.files_chip._num_label.text() == readable_size(total)
    assert screen.selected_chip._num_label.text() == "4"
    assert screen.ready_label.text() == "2"  # merge needs PDFs
    assert "2 need attention" in screen.attention_label.text()
    assert "PDF · Merge" in screen.runbar._summary_labels[2][0].text()
    assert screen.mode_chip._text_label.text() == "PDF · Merge"
    assert screen.runbar.primary.text() == "Start merge"
    assert screen.runbar.primary.isEnabled()


def test_documents_task_reveals_only_the_fields_it_uses(opened_documents):
    _shell, view, screen = opened_documents

    screen.action_select.select.setCurrentIndex(DOCUMENT_TASKS.index("render"))
    assert view.state.settings["document_task"] == "render"
    assert view.state.settings["extension"] == "png"
    assert screen.format_select.select.currentText() == "PNG"
    assert screen.pages.isEnabled()
    assert screen.dpi.isEnabled()
    assert screen.quality.isEnabled()
    assert not screen.paper.isEnabled()
    assert screen.metadata_group.header._collapsed
    assert not screen.security_group.header._collapsed
    assert screen.runbar.primary.text() == "Start render"

    screen.action_select.select.setCurrentIndex(DOCUMENT_TASKS.index("office"))
    assert screen.office_note.isVisibleTo(screen)
    assert screen.pages_group.header._collapsed
    assert screen.security_group.header._collapsed
    assert screen.ready_label.text() == "1"  # the DOCX only

    screen.action_select.select.setCurrentIndex(DOCUMENT_TASKS.index("images_pdf"))
    assert screen.paper.isEnabled()
    assert screen.margin.isEnabled()
    assert not screen.pages.isEnabled()  # every image becomes one page
    assert screen.security_group.header._collapsed
    assert screen.ready_label.text() == "1"  # the PNG only


def test_documents_split_ranges_and_protection_coupling(opened_documents):
    _shell, view, screen = opened_documents

    screen.action_select.select.setCurrentIndex(DOCUMENT_TASKS.index("split"))
    assert screen.split_mode.isEnabled()
    assert screen.pages.isEnabled()
    assert not screen.ranges.isEnabled()

    screen.split_mode.select.setCurrentIndex(SPLIT_MODES.index("ranges"))
    assert not screen.pages.isEnabled()
    assert screen.ranges.isEnabled()

    screen.action_select.select.setCurrentIndex(DOCUMENT_TASKS.index("protect"))
    assert screen.metadata_group.isVisibleTo(screen)
    assert screen.protection.isEnabled()
    assert not screen.output_password.isEnabled()
    screen.protection.select.setCurrentIndex(PROTECTIONS.index("set"))
    assert screen.output_password.isEnabled()
    assert screen.confirm.isEnabled()
    assert screen.password_note.isVisibleTo(screen)
    assert screen.password_note.text() == "Enter a new PDF password."

    screen.show_password.switch.setChecked(True)
    screen._show_password(True)
    assert not screen.confirm.isEnabled()
    assert (screen.output_password.edit.echoMode()
            == screen.output_password.edit.EchoMode.Normal)


def test_documents_format_options_follow_the_task(opened_documents):
    _shell, view, screen = opened_documents

    screen.action_select.select.setCurrentIndex(DOCUMENT_TASKS.index("text"))
    assert view.state.settings["extension"] == "txt"
    assert [screen.format_select.select.itemText(index)
            for index in range(screen.format_select.select.count())] == ["TXT"]

    screen.action_select.select.setCurrentIndex(DOCUMENT_TASKS.index("ocr"))
    assert [screen.format_select.select.itemText(index)
            for index in range(screen.format_select.select.count())] == ["PDF", "TXT"]
    screen.format_select.select.setCurrentIndex(1)
    assert view.state.settings["extension"] == "txt"
    assert "TXT · OCR" in screen.runbar._summary_labels[2][0].text()

    screen.action_select.select.setCurrentIndex(DOCUMENT_TASKS.index("protect"))
    assert [screen.format_select.select.itemText(index)
            for index in range(screen.format_select.select.count())] == ["PDF"]
    assert view.state.settings["extension"] == "pdf"


def test_documents_metadata_and_pages_survive_a_rebuild(opened_documents):
    _shell, view, screen = opened_documents
    screen.action_select.select.setCurrentIndex(DOCUMENT_TASKS.index("metadata"))
    screen.metadata_mode.select.setCurrentIndex(METADATA_MODES.index("edit"))
    screen.metadata_fields["title"].edit.setText("Annual report")
    screen.metadata_fields["author"].edit.setText("Media Tool")
    screen.pages.edit.setText("2-4")
    assert view.state.settings["document_metadata_mode"] == "edit"

    view.retheme(view.shell.theme)
    rebuilt = view.pane.screen
    assert rebuilt is not screen
    assert rebuilt.action_select.select.currentIndex() == DOCUMENT_TASKS.index("metadata")
    assert rebuilt.metadata_mode.select.currentIndex() == METADATA_MODES.index("edit")
    assert rebuilt.metadata_fields["title"].edit.text() == "Annual report"
    assert rebuilt.metadata_fields["author"].edit.text() == "Media Tool"
    assert rebuilt.pages.edit.text() == "2-4"
    assert rebuilt.metadata_fields["title"].isVisibleTo(rebuilt)


def test_documents_passwords_are_session_tokens_not_text(opened_documents):
    from media_tool.private_values import resolve

    _shell, view, screen = opened_documents
    screen.action_select.select.setCurrentIndex(DOCUMENT_TASKS.index("protect"))
    screen.protection.select.setCurrentIndex(PROTECTIONS.index("set"))
    screen.output_password.edit.setText("open sesame")
    assert screen.password_note.text() == "New password and confirmation do not match."
    screen.confirm.edit.setText("wrong")
    assert screen.password_note.text() == "New password and confirmation do not match."
    screen.confirm.edit.setText("open sesame")
    assert screen.password_note.text() == ""
    assert not screen.password_note.isVisibleTo(screen)

    screen.input_password.edit.setText("reader")
    engine = screen._engine_settings()
    output_token = engine["document_output_secret"]
    input_token = engine["document_input_secret"]
    assert output_token and output_token != "open sesame"
    assert input_token and input_token != "reader"
    assert resolve(output_token) == "open sesame"
    assert resolve(input_token) == "reader"
    assert view.state.settings["document_output_secret"] == output_token
    assert view.state.settings["document_input_secret"] == input_token

    # The visible draft keeps the password policy, but Merge must not apply it.
    screen.action_select.select.setCurrentIndex(DOCUMENT_TASKS.index("merge"))
    assert view.state.settings["document_protection"] == "set"
    engine = screen._engine_settings()
    assert engine["document_protection"] == "keep"
    assert engine["document_output_secret"] == ""
    assert engine["document_input_secret"] == input_token


def test_documents_inputs_are_checked_against_the_task(opened_documents):
    _shell, view, screen = opened_documents
    assert screen.ready_label.text() == "2"
    assert "2 need attention" in screen.attention_label.text()

    screen.action_select.select.setCurrentIndex(DOCUMENT_TASKS.index("images_pdf"))
    assert screen.ready_label.text() == "1"
    assert "3 need attention" in screen.attention_label.text()

    screen.action_select.select.setCurrentIndex(DOCUMENT_TASKS.index("office"))
    assert screen.ready_label.text() == "1"
    assert "3 need attention" in screen.attention_label.text()

    screen.action_select.select.setCurrentIndex(DOCUMENT_TASKS.index("ocr"))
    assert screen.ready_label.text() == "3"  # two PDFs and the PNG


def test_documents_selection_and_removal_are_view_state_only(opened_documents):
    _shell, view, screen = opened_documents
    first, second, third, _fourth = view.state.inputs
    screen.toggle(first, False)
    screen.toggle(second, False)
    assert view.state.selected == (third, view.state.inputs[3])
    assert screen.selected_chip._num_label.text() == "2"
    screen.remove(second)
    assert second not in view.state.inputs
    assert len(screen.table._rows) == 3
    assert view.state.selected == (third, view.state.inputs[2])
    assert view.state.plan_summary == ""


def test_documents_preview_fills_pages_and_start_merges(shell, real_pdfs):
    view = shell.open("documents", inputs=real_pdfs)
    screen = view.pane.screen
    window = shell.window_with_session(view.state.id)
    assert isinstance(screen, DocumentsScreen)
    assert window is not None
    window.show()

    screen.preview()
    assert pump(lambda: window.sheet.isVisible() and screen._plan is not None, timeout=120)
    plan = screen._plan
    assert len(plan.items) == 1
    spec = plan.items[0].data["spec"]
    assert spec["task"] == "merge"
    assert spec["extension"] == "pdf"
    assert spec["page_count"] == 5
    assert screen._pages[str(Path(real_pdfs[0]))] == "2"
    assert screen._pages[str(Path(real_pdfs[1]))] == "3"

    screen.start()
    assert pump(lambda: view.lane.status().done == 1, timeout=180)
    jobs = shell.store.session_jobs(view.state.id)
    assert jobs and jobs[0]["adapter"] == "documents"
    assert Path(plan.items[0].target).exists()
    assert not window.sheet.isVisible()


def test_documents_split_keeps_the_source_page_count_unknown(shell, real_pdfs):
    view = shell.open("documents", inputs=[real_pdfs[0]])
    screen = view.pane.screen
    window = shell.window_with_session(view.state.id)
    assert window is not None
    window.show()
    screen.action_select.select.setCurrentIndex(DOCUMENT_TASKS.index("split"))
    screen.pages.edit.setText("1")

    screen.preview()
    assert pump(lambda: window.sheet.isVisible() and screen._plan is not None, timeout=120)
    assert len(screen._plan.items) == 1
    # A split spec counts one output page, not the file's two, so the table
    # must not claim the source is one page long.
    assert screen._pages == {}


def test_archives_screen_matches_the_session(opened_archives):
    from media_tool.screens.base import readable_size

    _shell, view, screen = opened_archives
    total = sum(Path(path).stat().st_size for path in view.state.inputs
                if Path(path).is_file())
    assert isinstance(screen, ArchivesScreen)
    assert view.pane.screen is screen
    assert len(screen.table._rows) == 3
    # The folder contributes an unknown payload, so its row shows a dash and
    # the chip marks the known bytes with a trailing "+".
    assert screen.files_chip._num_label.text() == f"{readable_size(total)} + folder"
    from PySide6.QtWidgets import QLabel

    cells = [cell.text() for cell in screen.table._rows[2].findChildren(QLabel)
             if cell.objectName() == "Cell"]
    assert cells == ["—", "—"]
    assert screen.selected_chip._num_label.text() == "3"
    assert screen.runbar._summary_labels[0][0].text() == "3/3 Ready"
    assert screen.runbar._summary_labels[2][0].text() == (
        f"ZIP · One archive · Balanced · Originals kept · "
        f"{readable_size(total)} + 1 folder · Same folder")
    assert screen.runbar.estimate_label.text() == ""
    assert screen.mode_chip._text_label.text() == "ZIP · One archive"
    assert screen.runbar.primary.text() == "Start archiving"
    assert screen.runbar.primary.isEnabled()


def test_archives_delete_permanently_only_appears_with_delete_original(opened_archives):
    _shell, view, screen = opened_archives
    assert screen.delete_permanently.isHidden()
    assert screen.settings["keep_originals"] is True
    assert "Originals kept" in screen.runbar._summary_labels[2][0].text()

    screen.remove_originals.switch.setChecked(True)
    screen._remove_changed(True)
    assert not screen.delete_permanently.isHidden()
    assert view.state.settings["keep_originals"] is False
    assert view.state.settings["delete_permanently"] is False
    assert "Originals removed" in screen.runbar._summary_labels[2][0].text()

    screen.delete_permanently.switch.setChecked(True)
    screen._permanent_changed(True)
    assert view.state.settings["delete_permanently"] is True
    assert "Originals deleted permanently" in screen.runbar._summary_labels[2][0].text()
    assert screen._engine_settings()["delete_permanently"] is True

    # Turning Delete original off retires the qualifying permanent choice.
    screen.remove_originals.switch.setChecked(False)
    screen._remove_changed(False)
    assert screen.delete_permanently.switch.isChecked() is False
    assert screen.delete_permanently.isHidden()
    assert view.state.settings["keep_originals"] is True
    assert view.state.settings["delete_permanently"] is False
    assert "Originals kept" in screen.runbar._summary_labels[2][0].text()


def test_archives_format_and_mode_coupling(opened_archives):
    _shell, view, screen = opened_archives

    screen.mode_select.select.setCurrentIndex(ARCHIVE_MODES.index("separate"))
    assert view.state.settings["archive_mode"] == "separate"
    # A field the current mode cannot read leaves the form; the group reflows
    # around it instead of keeping a dead control in place.
    assert not screen.name.isVisibleTo(screen)
    assert "One per input" in screen.mode_crumb.text()

    screen.format_select.select.setCurrentIndex(ARCHIVE_FORMATS.index("cbz"))
    assert view.state.settings["archive_format"] == "cbz"
    assert screen.number_pages.isVisibleTo(screen)
    assert screen.number_pages.isEnabled()
    assert screen.security_group.isVisibleTo(screen)
    assert screen.security_group.header._collapsed
    assert not screen.empty.isVisibleTo(screen)
    assert screen._engine_settings()["archive_encrypt"] is False
    assert screen.runbar._summary_labels[0][0].text() == "1/3 Ready"
    assert screen.attention_label.isVisibleTo(screen)
    assert "2 need attention" in screen.attention_label.text()

    screen.format_select.select.setCurrentIndex(ARCHIVE_FORMATS.index("7z"))
    assert not screen.security_group.header._collapsed
    assert screen.security_group.isVisibleTo(screen)
    assert not screen.number_pages.isVisibleTo(screen)
    assert screen.empty.isVisibleTo(screen) and screen.empty.isEnabled()
    assert screen.archive_group.header.summary_label.text() == "7z · One per input"


def test_every_engine_keeps_a_summary_on_every_group(
        opened, opened_video, opened_audio, opened_documents, opened_archives,
        opened_folders, opened_rename):
    from PySide6.QtWidgets import QLabel

    from media_tool.design.shell import Group

    screens = [item[2] for item in (
        opened, opened_video, opened_audio, opened_documents, opened_archives,
        opened_folders, opened_rename)]
    for screen in screens:
        groups = [screen.inspector.column.itemAt(index).widget()
                  for index in range(screen.inspector.column.count())]
        groups = [group for group in groups if isinstance(group, Group)]
        assert groups
        for group in groups:
            title = group.header.findChild(QLabel, "GroupTitle").text()
            assert group.header.summary_label.text().strip(), (screen, title)


def test_archive_family_shares_the_same_seven_headers(opened_archives):
    from PySide6.QtWidgets import QLabel

    from media_tool.design.shell import Group

    shell, view, screen = opened_archives
    tab = view.state.tab
    screen.mode_select.select.setCurrentIndex(ARCHIVE_MODES.index("live"))
    watcher = next(item for item in shell.views.values()
                   if item.state.tab == tab
                   and item.state.engine_id == "live_archive")
    watcher_screen = watcher.pane.screen

    def titles(controls):
        groups = [controls.inspector.column.itemAt(index).widget()
                  for index in range(controls.inspector.column.count())]
        return [group.header.findChild(QLabel, "GroupTitle").text()
                for group in groups if isinstance(group, Group)]

    # Source is chosen in the canvas for both archive screens: the batch table
    # card and the watcher intake card. The panel starts at Archive, and
    # Contents sits at the bottom, after Output, because it qualifies the
    # finished archive.
    batch = ["Archive", "Compression", "Security", "Output", "Contents"]
    live = ["Archive", "Compression", "Security", "Output",
            "After archiving", "Contents"]
    assert titles(screen) == batch
    assert titles(watcher_screen) == live
    assert not hasattr(screen, "source_group")
    assert not hasattr(watcher_screen, "source_group")
    assert screen.drop_zone.isVisibleTo(screen)
    assert watcher_screen.drop_zone.isVisibleTo(watcher_screen)
    # The watcher's folder control lives in the canvas intake card, not a panel
    # group, and its drop-zone copies files into that folder.
    assert watcher_screen.watch_field.isVisibleTo(watcher_screen)
    assert titles(screen).index("Contents") > titles(screen).index("Output")
    margins = screen.table.layout().contentsMargins()
    assert (margins.left(), margins.top(), margins.right(), margins.bottom()) == (
        10, 10, 10, 10)


def test_archive_form_hides_only_what_the_format_cannot_read(opened_archives):
    _shell, view, screen = opened_archives
    screen.encrypt.switch.setChecked(False)
    screen.encrypt.switch.toggled.emit(False)
    for mode in ("combined", "separate"):
        screen.mode_select.select.setCurrentIndex(ARCHIVE_MODES.index(mode))
        for fmt in ARCHIVE_FORMATS:
            screen.format_select.select.setCurrentIndex(ARCHIVE_FORMATS.index(fmt))
            combined, cbz = mode == "combined", fmt == "cbz"
            assert screen.name.isVisibleTo(screen) is combined, (mode, fmt)
            assert screen.empty.isVisibleTo(screen) is not cbz, (mode, fmt)
            assert screen.number_pages.isVisibleTo(screen) is cbz, (mode, fmt)
            # Encryption is off, so the whole password block is gone.
            for field in (screen.password, screen.confirm, screen.show_password,
                          screen.encrypt_names):
                assert not field.isVisibleTo(screen), (mode, fmt, field)
            assert screen.archive_group.header.summary_label.text()
            assert view.state.settings["archive_mode"] == mode
            assert view.state.settings["archive_format"] == fmt

    # Encryption is on and the format is 7z: the password block returns.
    screen.mode_select.select.setCurrentIndex(ARCHIVE_MODES.index("combined"))
    screen.format_select.select.setCurrentIndex(ARCHIVE_FORMATS.index("7z"))
    screen.encrypt.switch.setChecked(True)
    screen.encrypt.switch.toggled.emit(True)
    assert screen.password.isVisibleTo(screen)
    assert screen.confirm.isVisibleTo(screen)
    assert screen.show_password.isVisibleTo(screen)
    assert screen.encrypt_names.isVisibleTo(screen)

    screen.format_select.select.setCurrentIndex(ARCHIVE_FORMATS.index("zip"))
    assert screen.password.isVisibleTo(screen)
    assert not screen.encrypt_names.isVisibleTo(screen)


def test_live_archive_mode_keeps_the_shared_skeleton(opened_archives):
    shell, view, screen = opened_archives
    tab = view.state.tab
    screen.mode_select.select.setCurrentIndex(ARCHIVE_MODES.index("live"))
    watcher = next(item for item in shell.views.values()
                   if item.state.tab == tab
                   and item.state.engine_id == "live_archive")
    watcher_screen = watcher.pane.screen
    # Contents has nothing to offer a watcher, but its header keeps the slot
    # and collapses instead of disappearing from the panel.
    assert watcher_screen.contents_group.isVisibleTo(watcher_screen)
    assert watcher_screen.contents_group.header._collapsed
    # The password block exists only while encryption is on; file-name
    # encryption joins it only for 7z.
    assert not watcher_screen.password_field.isVisibleTo(watcher_screen)
    assert not watcher_screen.encrypt_names.isVisibleTo(watcher_screen)
    watcher_screen.encrypt.switch.setChecked(True)
    watcher_screen.encrypt.switch.toggled.emit(True)
    assert watcher_screen.password_field.isVisibleTo(watcher_screen)
    assert not watcher_screen.encrypt_names.isVisibleTo(watcher_screen)
    watcher_screen.format_select.select.setCurrentIndex(ARCHIVE_FORMATS.index("7z"))
    assert watcher_screen.encrypt_names.isVisibleTo(watcher_screen)


def test_archives_live_mode_opens_the_watcher_in_this_tab(opened_archives):
    shell, view, screen = opened_archives
    tab = view.state.tab
    screen.mode_select.select.setCurrentIndex(ARCHIVE_MODES.index("live"))

    watcher = next(item for item in shell.views.values()
                   if item.state.tab == tab
                   and item.state.engine_id == "live_archive")
    assert watcher is not view
    assert watcher.pane.screen.objectName() == "LiveArchiveScreen"
    assert shell.workspace.tab(tab).active == watcher.state.id

    # "Live" is a door, not a saved batch mode: the draft keeps its choice so
    # coming back to Archives does not bounce straight to the watcher again.
    assert view.state.settings.get("archive_mode", "combined") == "combined"
    assert screen.mode_select.select.currentIndex() == ARCHIVE_MODES.index("combined")

    shell.open_in_tab(tab, "archives")
    assert view.pane.screen is screen
    assert screen.mode_select.select.currentIndex() == ARCHIVE_MODES.index("combined")

    # And the watcher's breadcrumb is the return path: it reactivates the same
    # Archives page in this tab, Mode select included.
    shell.open_in_tab(tab, "live_archive")
    watcher.pane.screen.crumb.click()
    assert shell.workspace.tab(tab).active == view.state.id
    assert screen.mode_select.select.currentIndex() == ARCHIVE_MODES.index("combined")


def test_live_archive_mode_select_returns_to_the_archives_mode(opened_archives):
    shell, view, screen = opened_archives
    tab = view.state.tab
    screen.mode_select.select.setCurrentIndex(ARCHIVE_MODES.index("live"))
    watcher = next(item for item in shell.views.values()
                   if item.state.tab == tab
                   and item.state.engine_id == "live_archive")

    # The watcher carries the same door, so the choice is never out of reach.
    watcher_screen = watcher.pane.screen
    assert watcher_screen.mode_select.select.currentIndex() == 2
    watcher_screen.mode_select.select.setCurrentIndex(1)

    assert shell.workspace.tab(tab).active == view.state.id
    assert screen.mode_select.select.currentIndex() == ARCHIVE_MODES.index("separate")
    assert watcher_screen.mode_select.select.currentIndex() == 2


def test_archives_encryption_keeps_passwords_out_of_settings(opened_archives):
    from media_tool.private_values import resolve

    _shell, view, screen = opened_archives
    screen.encrypt.switch.setChecked(True)
    screen._encrypt_changed()
    assert view.state.settings["archive_encrypt"] is True
    assert screen.password.isVisibleTo(screen)
    assert screen.password_note.text() == "Enter an archive password."

    screen.password.edit.setText("hunter2")
    screen.confirm.edit.setText("wrong")
    assert screen.password_note.text() == "Archive passwords do not match."
    screen.confirm.edit.setText("hunter2")
    assert screen.password_note.text() == ""
    assert not screen.password_note.isVisibleTo(screen)

    token = screen._password_token
    assert token and token != "hunter2"
    engine = screen._engine_settings()
    assert "_archive_password_token" not in engine
    assert "password_token" not in engine
    assert view.state.settings["_archive_password_token"] == token
    assert resolve(token) == "hunter2"

    authorized = screen._authorize([{"encrypted": True}, {"encrypted": False}])
    assert authorized[0]["password_token"] != token
    assert "password_token" not in authorized[1]

    # CBZ cannot encrypt, but the visible draft keeps the password choice.
    screen.format_select.select.setCurrentIndex(ARCHIVE_FORMATS.index("cbz"))
    assert view.state.settings["archive_encrypt"] is True
    assert screen._engine_settings()["archive_encrypt"] is False


def test_archives_drafts_survive_a_rebuild(opened_archives):
    _shell, view, screen = opened_archives
    screen.mode_select.select.setCurrentIndex(ARCHIVE_MODES.index("separate"))
    screen.format_select.select.setCurrentIndex(ARCHIVE_FORMATS.index("7z"))
    screen.level.select.setCurrentIndex(ARCHIVE_LEVELS.index(9))
    screen.name.edit.setText("Backup")
    screen.exclusions.edit.setText("*.tmp")
    screen.hidden.switch.setChecked(False)
    screen.hidden_folders.switch.setChecked(False)
    screen.empty.switch.setChecked(False)
    screen.unique.switch.setChecked(False)
    screen._changed()
    assert view.state.settings["archive_level"] == 9

    view.retheme(view.shell.theme)
    rebuilt = view.pane.screen
    assert rebuilt is not screen
    assert rebuilt.mode_select.select.currentIndex() == ARCHIVE_MODES.index("separate")
    assert rebuilt.format_select.select.currentIndex() == ARCHIVE_FORMATS.index("7z")
    assert rebuilt.level.select.currentIndex() == ARCHIVE_LEVELS.index(9)
    assert rebuilt.name.edit.text() == "Backup"
    assert rebuilt.exclusions.edit.text() == "*.tmp"
    assert not rebuilt.hidden.switch.isChecked()
    assert not rebuilt.hidden_folders.switch.isChecked()
    assert not rebuilt.empty.switch.isChecked()
    assert rebuilt.unique.switch.isChecked() is False
    # Separate mode has no combined archive name to set, so the field is gone
    # from the form but its draft text survives the rebuild.
    assert not rebuilt.name.isVisibleTo(rebuilt)


def test_archives_selection_and_removal_are_view_state_only(opened_archives):
    _shell, view, screen = opened_archives
    first, second, third = view.state.inputs
    screen.toggle(first, False)
    screen.toggle(second, False)
    assert view.state.selected == (third,)
    assert screen.selected_chip._num_label.text() == "1"
    screen.remove(third)
    assert third not in view.state.inputs
    assert len(screen.table._rows) == 2
    assert view.state.selected == ()
    assert view.state.plan_summary == ""


def test_archives_preview_builds_manifest_and_start_writes_zip(shell, tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    one = root / "one.txt"
    one.write_text("one", encoding="utf-8")
    sub = root / "sub"
    sub.mkdir()
    (sub / "two.txt").write_text("two", encoding="utf-8")
    out = tmp_path / "out"
    out.mkdir()

    view = shell.open("archives", inputs=[str(one), str(sub)])
    screen = view.pane.screen
    window = shell.window_with_session(view.state.id)
    assert isinstance(screen, ArchivesScreen)
    assert window is not None
    window.show()
    screen.destination.edit.setText(str(out))

    screen.preview()
    assert pump(lambda: window.sheet.isVisible() and screen._plan is not None, timeout=120)
    plan = screen._plan
    assert len(plan.items) == 1
    spec = plan.items[0].data["spec"]
    assert spec["archive_format"] == "zip"
    assert spec["file_count"] == 2
    assert screen._contents[str(one)] == "1"
    assert screen._contents[str(sub)] == "1"

    screen.start()
    assert pump(lambda: view.lane.status().done == 1, timeout=180)
    jobs = shell.store.session_jobs(view.state.id)
    assert jobs and jobs[0]["adapter"] == "archives"
    archive = out / "Archive.zip"
    assert archive.is_file()
    import zipfile

    with zipfile.ZipFile(archive) as handle:
        names = set(handle.namelist())
    assert "one.txt" in names
    assert "sub/two.txt" in names
    assert not window.sheet.isVisible()


def test_rename_screen_matches_the_session(opened_rename):
    from media_tool.screens.base import readable_size

    _shell, view, screen = opened_rename
    total = sum(Path(path).stat().st_size for path in view.state.inputs)
    assert isinstance(screen, RenameScreen)
    assert view.pane.screen is screen
    assert len(screen.table._rows) == 3
    assert screen.files_chip._num_label.text() == readable_size(total)
    assert screen.selected_chip._num_label.text() == "3"
    assert screen.ready_label.text() == "3"
    assert screen.style_crumb.text() == "Sequential prefix"
    assert screen.example_label.text() == "Example: File_0001.jpg"
    assert screen.location_label.text() == "rename"
    assert screen.runbar._summary_labels[2][0].text() == "Sequential prefix · File_0001…"
    assert screen.runbar.primary.text() == "Start renaming"
    assert screen.runbar.primary.isEnabled()


def test_rename_style_coupling_and_example(opened_rename):
    _shell, view, screen = opened_rename

    screen.style_select.select.setCurrentIndex(RENAME_STYLES.index("random"))
    assert view.state.settings["rename_style"] == "random"
    assert screen.prefix.isEnabled()
    assert not screen.start_at.isEnabled()
    assert not screen.padding.isEnabled()
    assert not screen.separator.isEnabled()
    assert "9f2c41a0b7d8e3c5" in screen.example_label.text()

    screen.style_select.select.setCurrentIndex(RENAME_STYLES.index("clean"))
    assert not screen.prefix.isEnabled()
    assert not screen.start_at.isEnabled()
    assert screen.separator.isEnabled()
    screen.separator.select.setCurrentIndex(2)
    assert screen.example_label.text() == "Example: shoot-notes-v2.jpg"
    assert screen._engine_settings()["separator"] == "-"
    assert screen.style_crumb.text() == "Clean separators"


def test_rename_drafts_survive_a_rebuild(opened_rename):
    _shell, view, screen = opened_rename
    screen.style_select.select.setCurrentIndex(RENAME_STYLES.index("clean"))
    screen.separator.select.setCurrentIndex(1)
    screen.prefix.edit.setText("Shot_")
    screen.start_at.edit.setText("7")
    screen.padding.select.setCurrentIndex(RENAME_PADDINGS.index(3))
    screen.pattern.edit.setText("*.txt")
    screen.collision.select.setCurrentIndex(1)
    screen._changed()
    assert view.state.settings["pattern"] == "*.txt"

    view.retheme(view.shell.theme)
    rebuilt = view.pane.screen
    assert rebuilt is not screen
    assert rebuilt.style_select.select.currentIndex() == RENAME_STYLES.index("clean")
    assert rebuilt.separator.select.currentIndex() == 1
    assert rebuilt.prefix.edit.text() == "Shot_"
    assert rebuilt.start_at.edit.text() == "7"
    assert rebuilt.padding.select.currentIndex() == RENAME_PADDINGS.index(3)
    assert rebuilt.pattern.edit.text() == "*.txt"
    assert rebuilt.collision.select.currentIndex() == 1
    assert not rebuilt.prefix.isEnabled()
    assert rebuilt.separator.isEnabled()


def test_rename_selection_and_removal_are_view_state_only(opened_rename):
    _shell, view, screen = opened_rename
    first, second, third = view.state.inputs
    screen.toggle(first, False)
    screen.toggle(second, False)
    assert view.state.selected == (third,)
    assert screen.selected_chip._num_label.text() == "1"
    screen.remove(third)
    assert third not in view.state.inputs
    assert len(screen.table._rows) == 2
    assert view.state.selected == ()


def test_rename_preview_and_start_renames_in_place(shell, tmp_path):
    folder = tmp_path / "files"
    folder.mkdir()
    alpha = folder / "alpha.txt"
    alpha.write_text("alpha", encoding="utf-8")
    delta = folder / "delta.txt"
    delta.write_text("delta", encoding="utf-8")

    view = shell.open("rename", inputs=[str(delta), str(alpha)])
    screen = view.pane.screen
    window = shell.window_with_session(view.state.id)
    assert isinstance(screen, RenameScreen)
    assert window is not None
    window.show()
    screen.prefix.edit.setText("Shot_")
    screen.start_at.edit.setText("1")
    screen.padding.select.setCurrentIndex(RENAME_PADDINGS.index(3))

    screen.preview()
    assert pump(lambda: window.sheet.isVisible() and screen._plan is not None, timeout=120)
    plan = screen._plan
    entries = screen._preview_entries(plan)
    assert [entry["status"] for entry in entries] == ["Planned", "Planned"]
    assert sorted(Path(entry["target"]).name for entry in entries) == [
        "Shot_001.txt", "Shot_002.txt"]
    assert len(screen.table._rows) == 2

    screen.start()
    assert pump(lambda: view.lane.status().done == 1, timeout=180)
    assert pump(lambda: all(Path(path).is_file() for path in view.state.inputs)
                and any(Path(path).name == "Shot_002.txt" for path in view.state.inputs),
                timeout=30)
    # Input order is preserved, so the tab keeps showing its own files first.
    assert [Path(path).name for path in view.state.inputs] == [
        "Shot_002.txt", "Shot_001.txt"]
    assert (folder / "Shot_001.txt").read_text(encoding="utf-8") == "alpha"
    assert (folder / "Shot_002.txt").read_text(encoding="utf-8") == "delta"
    assert not window.sheet.isVisible()
    jobs = shell.store.session_jobs(view.state.id)
    assert jobs and jobs[0]["adapter"] == "rename"
    assert view.state.plan_summary == "Rename 2 files"


def test_rename_pattern_skips_nonmatching_names(shell, tmp_path):
    folder = tmp_path / "pattern"
    folder.mkdir()
    text = folder / "keep.txt"
    text.write_text("keep", encoding="utf-8")
    other = folder / "other.md"
    other.write_text("other", encoding="utf-8")

    view = shell.open("rename", inputs=[str(text), str(other)])
    screen = view.pane.screen
    window = shell.window_with_session(view.state.id)
    window.show()
    screen.pattern.edit.setText("*.txt")

    screen.preview()
    assert pump(lambda: window.sheet.isVisible() and screen._plan is not None, timeout=120)
    entries = screen._preview_entries(screen._plan)
    statuses = {Path(entry["source"]).name: entry["status"] for entry in entries}
    assert statuses == {"keep.txt": "Planned", "other.md": "Skipped"}
    assert any("does not match the pattern" in issue.message
               for issue in screen._plan.issues)


def test_folders_screen_matches_the_session(opened_folders):
    _shell, view, screen = opened_folders
    root = Path(view.state.inputs[0])
    assert isinstance(screen, FoldersScreen)
    assert view.pane.screen is screen
    assert [Path(path).name for path in screen._folders] == ["Holiday", "Work"]
    assert [Path(path).name for path in screen._loose] == ["loose.txt"]
    assert len(screen.table._rows) == 2
    assert screen._entry_counts[str(root / "Holiday")] == 2
    assert screen.root_chip._text_label.text() == "2 folders"
    assert screen.root_chip._num_label.text() == "1 loose"
    assert screen.selected_chip._num_label.text() == "2"
    assert screen.scope_chip._text_label.text() == "All parents"
    assert screen.folders_label.text() == "2"
    assert screen.loose_label.text() == "1 loose file"
    assert screen.root_label.text() == "folders"
    assert screen._estimate() == "2 to scan"
    assert screen._relative(root / "Holiday" / "beach.jpg") == "Holiday/beach.jpg"
    assert screen._relative(root / "beach.jpg") == "beach.jpg"
    assert screen.runbar._summary_labels[0][0].text() == "2 folders"
    assert screen.runbar.primary.text() == "Start flattening"
    assert screen.runbar.primary.isEnabled()


def test_folders_scope_selection_and_draft(opened_folders):
    _shell, view, screen = opened_folders
    holiday, work = screen._folders
    screen.toggle(holiday, False)
    # Unchecking a row in the all-parents view means "select every parent but
    # this one", so the scope follows the click instead of ignoring it.
    assert screen._scope() == "selected"
    assert view.state.selected == (work,)
    assert screen.scope_chip._text_label.text() == "Selected folders"
    assert screen.selected_chip._num_label.text() == "1"
    assert screen.scope_note.text() == (
        "1 of 2 parents selected; check the folders to flatten.")
    assert screen._engine_settings()["selected"] == [work]

    screen.toggle(holiday, True)
    assert view.state.selected == (holiday, work)
    screen.scope_select.select.setCurrentIndex(FOLDER_SCOPES.index("all"))
    assert screen._engine_settings()["selected"] is None
    assert screen.scope_note.text() == "Every immediate parent folder is flattened."


def test_folders_drafts_survive_a_rebuild(opened_folders):
    _shell, view, screen = opened_folders
    holiday, work = screen._folders
    screen.loose.switch.setChecked(True)
    screen.collision.select.setCurrentIndex(FOLDER_COLLISIONS.index("unique"))
    screen.remove_empty.switch.setChecked(False)
    screen._changed()
    screen.scope_select.select.setCurrentIndex(FOLDER_SCOPES.index("selected"))
    screen.toggle(holiday, False)
    assert view.state.selected == (work,)

    view.retheme(view.shell.theme)
    rebuilt = view.pane.screen
    assert rebuilt is not screen
    assert rebuilt.loose.switch.isChecked()
    assert rebuilt._collision() == "unique"
    assert not rebuilt.remove_empty.switch.isChecked()
    assert rebuilt._scope() == "selected"
    assert [Path(path).name for path in rebuilt._selected] == ["Work"]
    assert [row._selected for row in rebuilt.table._rows] == [False, True]
    assert rebuilt._engine_settings()["include_files"] is True
    assert rebuilt._engine_settings()["selected"] == [work]


def test_folders_adopts_a_new_root_from_a_drop(shell, folders_tree, tmp_path):
    other = tmp_path / "other"
    (other / "Inbox").mkdir(parents=True)
    (other / "Inbox" / "note.txt").write_text("note", encoding="utf-8")
    view = shell.open("folders", inputs=[str(folders_tree)])
    screen = view.pane.screen

    view.add_paths([str(other)])
    assert view.state.inputs == (str(other),)
    assert [Path(path).name for path in screen._folders] == ["Inbox"]
    assert screen._scope() == "all"

    # A file is not a root; the tab keeps the folder it already has.
    view.add_paths([str(folders_tree / "loose.txt")])
    assert view.state.inputs == (str(other),)
    assert [Path(path).name for path in screen._folders] == ["Inbox"]


def test_folders_reset_keeps_the_root(opened_folders):
    _shell, view, screen = opened_folders
    root = str(Path(view.state.inputs[0]))
    screen.loose.switch.setChecked(True)
    screen.scope_select.select.setCurrentIndex(FOLDER_SCOPES.index("selected"))

    screen.reset()
    rebuilt = view.pane.screen
    assert rebuilt is not screen
    assert rebuilt._root() == root
    assert not rebuilt.loose.switch.isChecked()
    assert rebuilt._scope() == "all"
    assert view.state.selected == ()


def test_folders_preview_and_start_flatten_one_level(shell, folders_tree):
    root = folders_tree
    view = shell.open("folders", inputs=[str(root)])
    screen = view.pane.screen
    window = shell.window_with_session(view.state.id)
    assert window is not None
    window.show()
    screen.loose.switch.setChecked(True)

    screen.preview()
    assert pump(lambda: window.sheet.isVisible() and screen._plan is not None, timeout=120)
    entries = screen._preview_entries(screen._plan)
    assert sorted(entry["status"] for entry in entries) == ["Ready", "Ready", "Ready"]
    assert sorted(screen._relative(Path(entry["source"])) for entry in entries) == [
        "Holiday/beach.jpg", "Holiday/sunset.jpg", "Work/report.pdf"]
    assert sum(screen._moves.values()) == 3
    assert screen._estimate() == "3 moves"

    screen.start()
    # The lane reports done before the queued change signal lets the screen
    # re-scan and adopt the flattened tree; wait for the screen, not just the lane.
    assert pump(lambda: view.lane.status().done == 1 and screen._folders == (),
                timeout=180)
    assert (root / "beach.jpg").is_file()
    assert (root / "sunset.jpg").is_file()
    assert (root / "report.pdf").is_file()
    assert not (root / "Holiday").exists()
    assert not (root / "Work").exists()
    assert (root / "loose.txt").is_file()
    assert screen._folders == ()
    assert [Path(path).name for path in view.state.inputs] == ["folders"]
    assert view.state.plan_summary == "Flatten 3 entries"
    assert not window.sheet.isVisible()
    jobs = shell.store.session_jobs(view.state.id)
    assert jobs and jobs[0]["adapter"] == "flatten"


def test_folders_selected_scope_limits_the_plan(shell, folders_tree):
    root = folders_tree
    view = shell.open("folders", inputs=[str(root)])
    screen = view.pane.screen
    window = shell.window_with_session(view.state.id)
    window.show()
    screen.scope_select.select.setCurrentIndex(FOLDER_SCOPES.index("selected"))
    screen.toggle(str(root / "Work"), False)
    screen.loose.switch.setChecked(True)
    assert screen._engine_settings()["selected"] == [str(root / "Holiday")]

    screen.preview()
    assert pump(lambda: window.sheet.isVisible() and screen._plan is not None, timeout=120)
    entries = screen._preview_entries(screen._plan)
    assert {Path(entry["source"]).parent.name for entry in entries} == {"Holiday"}

    screen.start()
    assert pump(lambda: view.lane.status().done == 1, timeout=180)
    assert (root / "beach.jpg").is_file()
    assert (root / "Work" / "report.pdf").is_file()
    assert (root / "Work").is_dir()


def test_segmented_selection_paints_the_accent(opened):
    _shell, _view, screen = opened
    segmented = screen.format_seg
    image = segmented.grab().toImage()
    selected = segmented.current()
    chosen = segmented._buttons[selected]
    middle = chosen.geometry().center().y()
    color = image.pixelColor(chosen.x() + 6, middle)
    assert color.name() == screen.theme.accent

    other = segmented._buttons[(selected + 1) % len(segmented._buttons)]
    rest = image.pixelColor(other.x() + 6, other.geometry().center().y())
    assert rest.name() != screen.theme.accent


def test_select_ignores_the_wheel_until_its_list_is_open(opened_audio):
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QWheelEvent
    from PySide6.QtWidgets import QApplication

    _shell, view, screen = opened_audio
    combo = screen.action_select.select
    combo.setCurrentIndex(ACTIONS.index("trim"))
    before = combo.currentIndex()
    combo.setFocus()
    QApplication.processEvents()

    def wheel(delta: int) -> None:
        event = QWheelEvent(
            QPointF(4, 4), QPointF(4, 4), QPoint(0, 0), QPoint(0, delta),
            Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase, False)
        QApplication.sendEvent(combo, event)

    wheel(-120)
    wheel(120)
    assert combo.currentIndex() == before
    assert view.state.settings["audio_action"] == "trim"


def test_delete_permanently_survives_a_theme_rebuild(opened):
    """A restored draft keeps Delete permanent; the pair is re-derived on build."""
    _shell, view, screen = opened
    screen.delete_original.switch.setChecked(True)
    screen._delete_changed(True)
    screen.delete_permanently.switch.setChecked(True)
    screen._changed()
    assert view.state.settings["delete_permanently"] is True

    view.retheme(view.shell.theme)
    rebuilt = view.pane.screen
    assert rebuilt is not screen
    assert rebuilt.delete_original.switch.isChecked() is True
    assert rebuilt.delete_permanently.switch.isChecked() is True
    assert not rebuilt.delete_permanently.isHidden()
    assert view.state.settings["delete_permanently"] is True


def test_reset_restores_manifest_defaults(opened):
    _shell, view, screen = opened
    screen.quality.slider.setValue(55)
    screen.reset()
    rebuilt = view.pane.screen
    assert rebuilt is not screen
    # The rebuilt pane is the one attached to the view; the old draft is gone.
    assert rebuilt.quality.slider.value() == 85
    assert rebuilt.format_seg.current() == 0


def test_rail_focuses_existing_engine_or_adds_it_to_the_tab(shell):
    main = shell.main
    tab_id = main.current_tab()
    shell.open_in_tab(tab_id, "images")
    first = main.current_id()
    main.show_home()
    assert shell.workspace.tab(tab_id).on_home
    main._rail_selected("images")
    assert main.current_id() == first
    main._rail_selected("video")
    assert len(main.views) == 2
    assert shell.views[main.current_id()].state.engine_id == "video"
    assert main.tabs == [tab_id]


def test_home_chooser_opens_an_engine_in_its_own_tab(shell):
    main = shell.main
    tab_id = main.current_tab()
    page = main.pages[tab_id]
    page.home.open_engine("audio")
    assert main.tabs == [tab_id]
    assert shell.views[main.current_id()].state.engine_id == "audio"
    page.home.open_engine("video")
    assert shell.views[main.current_id()].state.engine_id == "video"
    assert len(main.views) == 2


def test_dropping_files_on_home_fills_that_tab(shell, images):
    from PySide6.QtCore import QMimeData, QPointF, Qt, QUrl
    from PySide6.QtGui import QDropEvent

    main = shell.main
    tab_id = main.current_tab()
    home = main.pages[tab_id].home
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(path) for path in images])
    event = QDropEvent(QPointF(20, 20), Qt.DropAction.CopyAction, mime,
                       Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    home.dropEvent(event)
    assert main.tabs == [tab_id]
    view = shell.views[main.current_session()]
    assert view.state.engine_id == "images"
    assert [Path(path) for path in view.state.inputs] == [Path(path) for path in images]


def test_home_lists_this_tabs_engines(shell, images):
    main = shell.main
    tab_id = main.current_tab()
    home = main.pages[tab_id].home
    home.refresh()
    assert home._session_rows.count() == 1  # the empty-tab note
    shell.open_in_tab(tab_id, "images", inputs=images)
    shell.open_in_tab(tab_id, "video")
    home.refresh()
    assert home._session_rows.count() == 2
    assert "2 engines" in home.stat_sessions.text()


def test_reveal_from_home_shows_the_engine_page(shell, images):
    main = shell.main
    view = shell.open("images", inputs=images)
    tab = main.pages[main.current_tab()]
    main.show_home()
    shell.reveal(view.state.id)
    assert tab.pages.currentWidget() is view.pane
    assert main.current_id() == view.state.id
    assert main.windowTitle().endswith("— Media Tool")


def test_ui_only_keys_never_reach_the_engine():
    from media_tool.screens.base import without_ui_keys
    from media_tool.screens.images import DEFAULTS
    from media_tool.screens.video import DEFAULTS as VIDEO_DEFAULTS

    for defaults in (DEFAULTS, VIDEO_DEFAULTS, AUDIO_DEFAULTS):
        settings = dict(defaults, _selection_known=True)
        clean = without_ui_keys(settings)
        assert "_selection_known" not in clean
        assert set(clean) == set(defaults)
