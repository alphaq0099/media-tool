"""Documents: wrap the existing PDF/Office planner and verified runner."""
from __future__ import annotations

from typing import Any, Sequence

from ....planning import PlanRequest
from .._base import BuiltinBatchEngine


class DocumentsEngine(BuiltinBatchEngine):
    id = "documents"
    operation = "documents"

    def validate_request(self, request: PlanRequest) -> Sequence[str]:
        from ....documents import TASKS
        from ....private_values import resolve

        messages = []
        if request.document_task not in TASKS:
            messages.append("Choose a supported document task.")
        if request.collision not in ("unique", "skip"):
            messages.append("Choose Skip or Use a unique name for conflicts.")
        if not 36 <= request.document_dpi <= 600:
            messages.append("DPI must be between 36 and 600.")
        if not 1 <= request.document_quality <= 100:
            messages.append("Image quality must be between 1 and 100.")
        if request.document_rotation not in (90, 180, 270):
            messages.append("Choose a supported rotation.")
        if request.document_paper not in ("a4", "letter", "image"):
            messages.append("Choose A4, Letter or Image size.")
        if not 0 <= request.document_margin <= 50:
            messages.append("Margins must be 0–50 mm.")
        if request.document_metadata_mode not in ("keep", "edit", "remove"):
            messages.append("Choose a supported metadata policy.")
        if request.document_split_mode not in ("pages", "ranges"):
            messages.append("Choose Pages or Ranges for PDF splitting.")
        if request.document_protection not in ("keep", "set", "remove"):
            messages.append("Choose a supported password policy.")
        if request.document_protection == "set":
            try:
                secret = resolve(request.document_output_secret)
            except ValueError as exc:
                messages.append(str(exc))
            else:
                if not secret:
                    messages.append("Enter a nonempty output PDF password.")
        if not 36 <= request.document_image_dpi <= 300:
            messages.append("Image downsampling DPI must be between 36 and 300.")
        if request.document_compression not in ("lossless", "jpeg"):
            messages.append("Choose lossless cleanup or JPEG image compression.")
        for value in (request.document_title, request.document_author,
                      request.document_subject, request.document_keywords):
            if len(value) > 512 or "\0" in value:
                messages.append(
                    "Document metadata must be at most 512 characters per field "
                    "and contain no nulls.")
                break
        return messages

    def _legacy_plan(self, records, request, cancelled):
        from ....documents import plan_documents
        return plan_documents(records, request, cancelled)


def create_engine(record: Any = None) -> DocumentsEngine:
    return DocumentsEngine(record)
