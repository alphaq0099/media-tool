"""Archives: wrap the existing ZIP/CBZ/7z planner and verified runner."""
from __future__ import annotations

from typing import Any, Sequence

from ....planning import PlanRequest
from .._base import BuiltinBatchEngine


class ArchivesEngine(BuiltinBatchEngine):
    id = "archives"
    operation = "archives"

    def validate_request(self, request: PlanRequest) -> Sequence[str]:
        messages = []
        if request.archive_format not in ("zip", "cbz", "7z"):
            messages.append("Choose ZIP, 7z or CBZ.")
        if request.archive_format == "cbz" and request.archive_encrypt:
            messages.append("CBZ does not support encryption in comic readers.")
        if request.archive_mode not in ("combined", "separate"):
            messages.append("Choose one combined archive or one archive per input.")
        if request.archive_level not in (0, 1, 6, 9):
            messages.append("Choose a supported compression level.")
        if request.collision not in ("unique", "skip"):
            messages.append("Choose Skip or Use a unique name for conflicts.")
        if request.archive_format == "7z" or request.archive_encrypt:
            from ....tool_paths import resolve_tool
            if not resolve_tool("7z"):
                messages.append(
                    "7-Zip is required for 7z and encrypted ZIP archives. "
                    "Install 7-Zip or choose an unencrypted ZIP or CBZ.")
        return messages

    def _legacy_plan(self, records, request, cancelled):
        from ....zip_plan import plan_archives
        return plan_archives(records, request, cancelled)


def create_engine(record: Any = None) -> ArchivesEngine:
    return ArchivesEngine(record)
