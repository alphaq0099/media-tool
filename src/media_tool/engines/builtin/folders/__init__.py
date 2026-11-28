"""Folders: wrap the existing scan + one-level flatten planner and executor."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping, Sequence

from ....core.contracts import EngineCancelled, FileRecord, Issue, Plan, PlanItem, Severity
from .... import jobs
from ....planning import PlanCancelled
from .._base import BuiltinBatchEngine
from .._support import settings_with_defaults


class FoldersEngine(BuiltinBatchEngine):
    id = "folders"
    operation = "flatten"
    batch = True

    def validate(self, settings: Mapping[str, Any]) -> Sequence[Issue]:
        issues = list(super().validate(settings))
        merged = settings_with_defaults(self.record, settings)
        selected = merged.get("selected")
        if selected is not None and not isinstance(selected, (list, tuple)):
            issues.append(Issue("'selected' must be a list of immediate folders.", Severity.ERROR))
        return issues

    def plan(self, inputs: Sequence[FileRecord], settings: Mapping[str, Any], ctx: Any) -> Plan:
        checks = list(self.validate(settings))
        if any(issue.severity is Severity.ERROR for issue in checks):
            return Plan(issues=tuple(checks))

        merged = settings_with_defaults(self.record, settings)
        root = merged.get("root") or (inputs[0].path if inputs else "")
        if not root:
            checks.append(Issue("Choose a folder to flatten.", Severity.ERROR))
            return Plan(issues=tuple(checks))

        try:
            from ....folders import scan_folder
            from ....folder_moves import plan_flatten
            snapshot = scan_folder(root, ctx.cancelled)
            flatten = plan_flatten(
                snapshot,
                include_files=bool(merged.get("include_files", False)),
                collision=str(merged.get("collision", "skip")),
                remove_empty=bool(merged.get("remove_empty", True)),
                selected=merged.get("selected"),
                cancelled=ctx.cancelled,
            )
        except (PlanCancelled, jobs.Cancelled) as exc:
            raise EngineCancelled(str(exc) or "Cancelled.") from exc
        except (OSError, ValueError, RuntimeError) as exc:
            checks.append(Issue(str(exc), Severity.ERROR, Path(str(root))))
            return Plan(issues=tuple(checks))

        issues = list(checks)
        preview = []
        for move in flatten.items:
            severity = (Severity.ERROR if move.status == "Conflict" else
                        Severity.WARNING if move.status == "Skipped" else None)
            if severity is not None:
                issues.append(Issue(f"{Path(move.source).name}: {move.reason}",
                                    severity, Path(move.source), move.status.casefold()))
            preview.append({
                "source": move.source,
                "target": move.output,
                "status": move.status,
                "reason": move.reason,
            })
        if any(issue.severity is Severity.ERROR for issue in issues):
            return Plan(issues=tuple(issues), summary="")
        ready = sum(move.status == "Ready" for move in flatten.items)
        if not ready:
            issues.append(Issue("This folder has no entries to flatten.", Severity.WARNING))
            return Plan(issues=tuple(issues), summary="")

        specs = flatten.specs
        title = f"Flatten {ready} entr{'ies' if ready != 1 else 'y'}"
        item = PlanItem(
            source=Path(root), target=Path(root), note=title,
            data={"batch": "flatten", "title": title, "specs": tuple(specs),
                  "preview": tuple(preview)},
        )
        return Plan(items=(item,), issues=tuple(issues), summary=title)


def create_engine(record: Any = None) -> FoldersEngine:
    return FoldersEngine(record)
