"""Rename: wrap the existing preview and job-level rename executor."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Sequence

from ....core.contracts import Issue, Plan, Severity
from ....planning import OperationPlan, PlanRequest
from .._base import BuiltinBatchEngine, plan_batch
from .._support import plan_issues, plan_summary


def _rename_spec(item: Any, queued: bool) -> dict[str, Any]:
    record = item.source
    return {
        "source": record.path,
        "output": item.output,
        "identity": [record.device, record.inode, record.size, record.modified_ns],
        "parent": str(Path(record.path).parent),
        "parent_identity": list(item.parent_identity or ()),
        "name": record.name,
        "initial_state": "queued" if queued else "skipped",
        "initial_message": item.reason,
    }


class RenameEngine(BuiltinBatchEngine):
    id = "rename"
    operation = "rename"
    batch = True

    def validate_request(self, request: PlanRequest) -> Sequence[str]:
        messages = []
        if request.rename_style not in ("sequence", "random", "clean"):
            messages.append("Choose a supported naming style.")
        if request.separator not in (" ", "_", "-"):
            messages.append("Choose space, underscore or hyphen as the separator.")
        if request.collision not in ("unique", "skip"):
            messages.append("Choose Skip or Use a unique name for conflicts.")
        try:
            from ....renaming import plan_rename
            plan_rename((), request)
        except ValueError as exc:
            messages.append(str(exc))
        return messages

    def _legacy_plan(self, records, request, cancelled):
        from ....renaming import plan_rename
        return plan_rename(records, request, cancelled)

    def batch_plan(self, operation_plan: OperationPlan, request: PlanRequest) -> Plan:
        issues = list(plan_issues(operation_plan))
        if any(issue.severity is Severity.ERROR for issue in issues):
            return Plan(issues=tuple(issues), summary=plan_summary(operation_plan))

        specs: list[dict[str, Any]] = []
        preview: list[dict[str, Any]] = []
        for item in operation_plan.items:
            queued = item.status == "Planned"
            if queued and not item.parent_identity:
                issues.append(Issue(
                    f"{item.source.name}: the folder identity is missing. Preview again.",
                    Severity.ERROR, Path(item.source.path)))
                continue
            specs.append(_rename_spec(item, queued))
            preview.append({
                "source": item.source.path,
                "target": item.output,
                "status": item.status,
                "reason": item.reason,
            })
        if any(issue.severity is Severity.ERROR for issue in issues):
            return Plan(issues=tuple(issues), summary=plan_summary(operation_plan))
        if not any(entry["status"] == "Planned" for entry in preview):
            issues.append(Issue("This preview has no names to change.", Severity.WARNING))
            return Plan(issues=tuple(issues), summary=plan_summary(operation_plan))

        try:
            from ....renaming import validate_specs
            validate_specs(specs)
        except ValueError as exc:
            issues.append(Issue(str(exc), Severity.ERROR))
            return Plan(issues=tuple(issues), summary=plan_summary(operation_plan))

        first = operation_plan.items[0].source.path
        parent = Path(first).parent
        planned = sum(entry["status"] == "Planned" for entry in preview)
        title = f"Rename {planned} file{'s' if planned != 1 else ''}"
        return plan_batch(operation_plan, adapter="rename", title=title, specs=specs,
                          preview=preview, source=parent, target=parent)


def create_engine(record: Any = None) -> RenameEngine:
    return RenameEngine(record)
