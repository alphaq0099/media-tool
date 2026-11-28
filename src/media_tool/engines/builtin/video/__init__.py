"""Video: wrap the existing FFmpeg planner and verified runner."""
from __future__ import annotations

from typing import Any, Sequence

from ....planning import PlanRequest
from ....resizing import validate_resize
from ....video_formats import CONTAINERS, HEVC_QUALITY, VP9_QUALITY, output_format, validate_mode
from .._base import BuiltinBatchEngine


class VideoEngine(BuiltinBatchEngine):
    id = "video"
    operation = "video"

    def validate_request(self, request: PlanRequest) -> Sequence[str]:
        messages = []
        if request.video_action not in ("convert", "remux"):
            messages.append("Choose Convert video or Remux.")
        if request.extension not in CONTAINERS:
            messages.append("Choose MP4, MKV or WebM.")
        if request.video_mode not in ("quality", "target_size"):
            messages.append("Choose Quality or Target file size compression.")
        remux = request.video_action == "remux"
        if remux:
            if request.video_mode != "quality" or request.resize_mode != "none":
                messages.append(
                    "Remux copies video and audio unchanged; choose Convert video to resize "
                    "or set a target size.")
        else:
            try:
                output_format(request.video_codec, request.extension)
                validate_mode(request.video_codec, request.video_mode == "target_size")
            except ValueError as exc:
                messages.append(str(exc))
            if request.video_codec in ("hevc", "vp9"):
                qualities = HEVC_QUALITY if request.video_codec == "hevc" else VP9_QUALITY
                if request.video_crf not in qualities:
                    messages.append(
                        "Choose Low, Balanced, High or Best quality for the selected codec.")
        if not 16 <= request.video_crf <= 30:
            messages.append("Video quality must be between 16 and 30.")
        if request.video_preset not in ("superfast", "veryfast", "medium"):
            messages.append("Choose a supported encoding speed.")
        if not 1 <= request.video_threads <= 8:
            messages.append("CPU threads must be 1–8.")
        if not 0 <= request.video_audio <= 99:
            messages.append("Audio track must be 0–99.")
        try:
            validate_resize(request.resize_mode, request.resize_width, request.resize_height,
                            request.resize_percent)
        except ValueError as exc:
            messages.append(str(exc))
        if request.video_audio_mode not in ("single", "all", "custom", "none"):
            messages.append("Choose a supported audio track selection.")
        if request.video_subtitle_mode not in ("all", "custom", "none"):
            messages.append("Choose a supported subtitle track selection.")
        return messages

    def _legacy_plan(self, records, request, cancelled):
        from ....video import plan_video
        return plan_video(records, request, cancelled)


def create_engine(record: Any = None) -> VideoEngine:
    return VideoEngine(record)
