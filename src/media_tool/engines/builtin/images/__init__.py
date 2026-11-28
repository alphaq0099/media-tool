"""Images: wrap the existing Pillow planner and verified runner."""
from __future__ import annotations

import re
from typing import Any, Sequence

from ....planning import PlanRequest
from ....resizing import validate_resize
from .._base import BuiltinBatchEngine


class ImagesEngine(BuiltinBatchEngine):
    id = "images"
    operation = "images"

    def validate_request(self, request: PlanRequest) -> Sequence[str]:
        messages = []
        if request.extension not in ("jpg", "png", "webp"):
            messages.append("Choose JPG, PNG or WebP.")
        if not 1 <= request.image_quality <= 100:
            messages.append("Image quality must be between 1 and 100.")
        if request.metadata not in ("remove", "preserve"):
            messages.append("Choose Remove or Preserve supported metadata.")
        if not re.fullmatch(r"#[0-9a-fA-F]{6}", request.alpha_background):
            messages.append("JPEG background must be a six-digit color, e.g. #ffffff.")
        try:
            validate_resize(request.resize_mode, request.resize_width, request.resize_height,
                            request.resize_percent)
        except ValueError as exc:
            messages.append(str(exc))
        return messages

    def _legacy_plan(self, records, request, cancelled):
        from ....images import plan_images
        return plan_images(records, request, cancelled)


def create_engine(record: Any = None) -> ImagesEngine:
    return ImagesEngine(record)
