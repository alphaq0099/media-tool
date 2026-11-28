"""Common adapter for the seven built-in engines."""
from __future__ import annotations

from typing import Any, Mapping, Sequence

from ...core.contracts import (
    EngineCancelled,
    EngineError,
    FileRecord,
    Issue,
    Plan,
    PlanItem,
    Severity,
)
from ... import jobs
from ...planning import OperationPlan, PlanCancelled, PlanRequest
from ._support import (
    build_request,
    legacy_record,
    plan_issues,
    plan_to_core,
    run_batch,
    run_item,
    settings_with_defaults,
    validate_specs,
)


class BuiltinBatchEngine:
    """A batch engine whose body is still the original planner/runner.

    Subclasses set ``id`` and ``operation`` and provide ``_legacy_plan`` and
    ``validate_request``. Job-level engines (rename, folders) set ``batch`` and
    return one synthetic plan item carrying every frozen spec, so the legacy
    all-or-nothing executor keeps its ordering and undo guarantees.
    """

    id = ""
    operation = ""
    title = ""
    batch = False

    def __init__(self, record: Any = None):
        self.record = record
        if not self.title:
            self.title = getattr(record, "name", self.id)

    # -- validation -----------------------------------------------------

    def validate(self, settings: Mapping[str, Any]) -> Sequence[Issue]:
        issues = validate_specs(self.record, settings)
        merged = settings_with_defaults(self.record, settings)
        try:
            request = build_request(self.operation, merged)
        except (TypeError, ValueError) as exc:
            issues.append(Issue(str(exc), Severity.ERROR))
            return issues
        for message in self.validate_request(request):
            issues.append(Issue(message, Severity.ERROR))
        return issues

    def validate_request(self, request: PlanRequest) -> Sequence[str]:
        return ()

    # -- planning -------------------------------------------------------

    def plan(self, inputs: Sequence[FileRecord], settings: Mapping[str, Any], ctx: Any) -> Plan:
        checks = list(self.validate(settings))
        if any(issue.severity is Severity.ERROR for issue in checks):
            return Plan(issues=tuple(checks))

        merged = settings_with_defaults(self.record, settings)
        try:
            request = build_request(self.operation, merged)
        except (TypeError, ValueError) as exc:
            return Plan(issues=(*checks, Issue(str(exc), Severity.ERROR)))

        records = tuple(legacy_record(record) for record in inputs)
        try:
            operation_plan = self._legacy_plan(records, request, ctx.cancelled)
        except (PlanCancelled, jobs.Cancelled) as exc:
            raise EngineCancelled(str(exc) or "Cancelled.") from exc
        except (OSError, ValueError, RuntimeError) as exc:
            return Plan(issues=(*checks, Issue(str(exc), Severity.ERROR)))

        result = (self.batch_plan(operation_plan, request) if self.batch
                  else plan_to_core(operation_plan))
        return Plan(items=result.items, issues=tuple(checks) + result.issues,
                    summary=result.summary, estimated_bytes=result.estimated_bytes)

    def _legacy_plan(self, records: Sequence[Any], request: PlanRequest,
                     cancelled: Any) -> OperationPlan:
        raise NotImplementedError

    def batch_plan(self, operation_plan: OperationPlan, request: PlanRequest) -> Plan:
        raise NotImplementedError

    # -- execution ------------------------------------------------------

    def run(self, item: PlanItem, ctx: Any) -> Any:
        data = item.data if isinstance(item.data, Mapping) else {}
        if data.get("batch"):
            return run_batch(str(data["batch"]), data.get("specs") or (),
                             str(data.get("title") or self.title), ctx)
        if not self.id:
            raise EngineError("This engine has no id.")
        return run_item(self.id, item, ctx)


def plan_batch(operation_plan: OperationPlan, *, adapter: str, title: str,
               specs: Sequence[Mapping[str, Any]], preview: Sequence[Mapping[str, Any]],
               source: Any, target: Any) -> Plan:
    """One core item for a job-level plan, with the per-entry preview in data."""
    issues = plan_issues(operation_plan)
    if any(issue.severity is Severity.ERROR for issue in issues) or not specs:
        return Plan(issues=issues, summary="No entries")
    if not any(item.status in ("Planned", "Ready") for item in operation_plan.items):
        return Plan(issues=issues, summary="No entries")
    estimated = sum(int(item.source.size or 0) for item in operation_plan.items
                    if item.status in ("Planned", "Ready"))
    item = PlanItem(
        source=source,
        target=target,
        size=estimated,
        note=title,
        data={
            "batch": adapter,
            "title": title,
            "specs": tuple(dict(spec) for spec in specs),
            "preview": tuple(dict(entry) for entry in preview),
        },
    )
    return Plan(items=(item,), issues=issues, summary=title, estimated_bytes=estimated)
