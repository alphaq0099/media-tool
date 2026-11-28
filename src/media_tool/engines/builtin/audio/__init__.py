"""Audio: wrap the existing FFmpeg conversion, edit, tag and level planners."""
from __future__ import annotations

from typing import Any, Sequence

from ....planning import PlanRequest
from .._base import BuiltinBatchEngine

ACTIONS = ("convert", "trim", "split", "join", "tags", "volume", "normalize")


class AudioEngine(BuiltinBatchEngine):
    id = "audio"
    operation = "audio"

    def validate_request(self, request: PlanRequest) -> Sequence[str]:
        from ....audio import FORMATS

        messages = []
        if request.extension not in FORMATS:
            messages.append("Choose MP3, M4A, FLAC, WAV or Opus.")
        if request.audio_action not in ACTIONS:
            messages.append("Choose a supported audio action.")
        if request.audio_tracks_mode not in ("all", "single", "custom"):
            messages.append("Choose a supported audio track selection.")
        try:
            from ....audio import validate_request
            validate_request(request)
        except ValueError as exc:
            messages.append(str(exc))
        return messages

    def _legacy_plan(self, records, request, cancelled):
        from ....audio import plan_audio
        return plan_audio(records, request, cancelled)


def create_engine(record: Any = None) -> AudioEngine:
    return AudioEngine(record)
