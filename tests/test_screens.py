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
from media_tool.screens.images import ImagesScreen
from media_tool.screens.placeholder import PlaceholderScreen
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
    view = shell.open("archives")
    assert isinstance(view.pane.screen, PlaceholderScreen)
    assert "Archives" in view.pane.screen.engine_name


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
    # VP9 has no target-size mode.
    assert screen.mode_seg._buttons[1].isEnabled() is False

    screen.container_seg.set_index(1)  # MKV
    assert view.state.settings["extension"] == "mkv"
    assert screen.codec_seg.current() == 0  # H.264 is the safe default

    screen.codec_seg.set_index(1)  # H.265
    assert view.state.settings["video_codec"] == "hevc"
    # H.265 has four quality levels; the slider snaps to the nearest one.
    screen.quality_range.slider.setValue(24)
    screen._codec_changed()
    assert view.state.settings["video_crf"] == 23
    screen.quality_select.select.setCurrentIndex(0)
    assert view.state.settings["video_crf"] == 28
    assert "MKV · H.265 · CRF 28" in screen.runbar._summary_labels[2][0].text()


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
    assert screen.trim_start.isVisibleTo(screen)
    assert not screen.split_ranges.isVisibleTo(screen)
    assert screen.fade_in.isVisibleTo(screen)
    assert not screen.levels_group.isVisibleTo(screen)
    assert screen.runbar.primary.text() == "Start trim"

    screen.action_select.select.setCurrentIndex(ACTIONS.index("split"))
    assert screen.split_ranges.isVisibleTo(screen)
    assert not screen.trim_start.isVisibleTo(screen)
    assert screen.runbar.primary.text() == "Start split"

    screen.action_select.select.setCurrentIndex(ACTIONS.index("join"))
    assert view.state.settings["audio_tracks_mode"] == "single"
    assert screen.join_note.isVisibleTo(screen)
    assert not screen.track_list.isVisibleTo(screen)

    screen.action_select.select.setCurrentIndex(ACTIONS.index("tags"))
    assert view.state.settings["audio_mode"] == "copy"
    assert screen.mode_select.isEnabled() is False
    assert screen.tags_group.isVisibleTo(screen)
    assert not screen.edit_group.isVisibleTo(screen)
    assert not screen.fade_in.isVisibleTo(screen)
    assert screen.runbar.primary.text() == "Start tagging"

    screen.action_select.select.setCurrentIndex(ACTIONS.index("volume"))
    assert view.state.settings["audio_mode"] == "encode"
    assert screen.gain.isVisibleTo(screen)
    assert not screen.lufs.isVisibleTo(screen)
    assert not screen.edit_group.isVisibleTo(screen)
    assert not screen.tags_group.isVisibleTo(screen)

    screen.action_select.select.setCurrentIndex(ACTIONS.index("normalize"))
    assert screen.lufs.isVisibleTo(screen)
    assert screen.true_peak.isVisibleTo(screen)
    assert not screen.gain.isVisibleTo(screen)
    assert screen.runbar.primary.text() == "Start normalize"


def test_audio_format_drives_the_rate_controls(opened_audio):
    _shell, view, screen = opened_audio
    assert screen.rate_mode.isVisibleTo(screen)
    assert screen.quality.isVisibleTo(screen)
    assert not screen.bitrate.isVisibleTo(screen)

    screen.rate_mode.set_index(1)  # Bitrate
    assert view.state.settings["audio_rate_mode"] == "bitrate"
    assert screen.bitrate.isVisibleTo(screen)
    assert not screen.quality.isVisibleTo(screen)

    screen.format_select.select.setCurrentIndex(FORMATS.index("flac"))
    assert view.state.settings["extension"] == "flac"
    assert not screen.rate_mode.isVisibleTo(screen)
    assert not screen.quality.isVisibleTo(screen)
    assert not screen.bitrate.isVisibleTo(screen)

    screen.format_select.select.setCurrentIndex(FORMATS.index("m4a"))
    assert screen.bitrate.isVisibleTo(screen)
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
    assert not screen.encoding_group.isVisibleTo(screen)
    assert screen.copy_note.isVisibleTo(screen)
    assert not screen.fade_in.isVisibleTo(screen)
    assert "stream copy" in screen.runbar._summary_labels[2][0].text()

    screen.mode_select.select.setCurrentIndex(MODES.index("encode"))
    engine = screen._engine_settings()
    assert engine["audio_sample_rate"] == 44100
    assert engine["audio_channels"] == "stereo"
    assert engine["audio_fade_in"] == 1.5
    assert screen.sample_rate.isEnabled() is True
    assert screen.encoding_group.isVisibleTo(screen)
    assert not screen.copy_note.isVisibleTo(screen)
    assert screen.fade_in.isVisibleTo(screen)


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
    assert not rebuilt.fade_in.isVisibleTo(rebuilt)
    assert not rebuilt.edit_group.isVisibleTo(rebuilt)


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
    assert screen.pages.isVisibleTo(screen)
    assert screen.dpi.isVisibleTo(screen)
    assert screen.quality.isVisibleTo(screen)
    assert not screen.paper.isVisibleTo(screen)
    assert not screen.metadata_group.isVisibleTo(screen)
    assert screen.security_group.isVisibleTo(screen)
    assert screen.runbar.primary.text() == "Start render"

    screen.action_select.select.setCurrentIndex(DOCUMENT_TASKS.index("office"))
    assert screen.office_note.isVisibleTo(screen)
    assert not screen.pages_group.isVisibleTo(screen)
    assert not screen.security_group.isVisibleTo(screen)
    assert screen.ready_label.text() == "1"  # the DOCX only

    screen.action_select.select.setCurrentIndex(DOCUMENT_TASKS.index("images_pdf"))
    assert screen.paper.isVisibleTo(screen)
    assert screen.margin.isVisibleTo(screen)
    assert not screen.pages.isVisibleTo(screen)  # every image becomes one page
    assert not screen.security_group.isVisibleTo(screen)
    assert screen.ready_label.text() == "1"  # the PNG only


def test_documents_split_ranges_and_protection_coupling(opened_documents):
    _shell, view, screen = opened_documents

    screen.action_select.select.setCurrentIndex(DOCUMENT_TASKS.index("split"))
    assert screen.split_mode.isVisibleTo(screen)
    assert screen.pages.isVisibleTo(screen)
    assert not screen.ranges.isVisibleTo(screen)

    screen.split_mode.select.setCurrentIndex(SPLIT_MODES.index("ranges"))
    assert not screen.pages.isVisibleTo(screen)
    assert screen.ranges.isVisibleTo(screen)

    screen.action_select.select.setCurrentIndex(DOCUMENT_TASKS.index("protect"))
    assert screen.metadata_group.isVisibleTo(screen)
    assert screen.protection.isVisibleTo(screen)
    assert not screen.output_password.isVisibleTo(screen)
    screen.protection.select.setCurrentIndex(PROTECTIONS.index("set"))
    assert screen.output_password.isVisibleTo(screen)
    assert screen.confirm.isVisibleTo(screen)
    assert screen.password_note.isVisibleTo(screen)
    assert screen.password_note.text() == "Enter a new PDF password."

    screen.show_password.switch.setChecked(True)
    screen._show_password(True)
    assert not screen.confirm.isVisibleTo(screen)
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
