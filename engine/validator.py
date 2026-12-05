"""Validate monthly roster allocations without relying on the solver.

CompOff.comp_off_date is the earned-on date. Only recorded leave days block work.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from datetime import date
from enum import StrEnum

from sqlalchemy.orm import Session

from engine.scheduler import (
    Allocation,
    ScheduleResult,
    SolverStatus,
    StaffingRequirement,
    _assignment_active_on,
    _coverage,
    _Inputs,
    _load_inputs,
    _on_approved_leave,
    _work_windows,
)


class Severity(StrEnum):
    ERROR = "ERROR"
    WARNING = "WARNING"
    INFO = "INFO"


@dataclass(frozen=True)
class Finding:
    severity: Severity
    code: str
    explanation: str
    suggested_action: str
    day: date | None = None
    employee_id: int | None = None
    brand_id: int | None = None
    process_id: int | None = None
    shift_name: str | None = None
    window_start: date | None = None
    window_end: date | None = None
    crosses_month_boundary: bool = False
    required_staff: int | None = None
    assigned_staff: int | None = None


@dataclass(frozen=True)
class ValidationResult:
    year: int
    month: int
    region: str
    findings: tuple[Finding, ...]
    required_staff: int
    covered_staff: int

    @property
    def is_valid(self) -> bool:
        """Staffing warnings and preference findings do not invalidate a roster."""
        return all(finding.severity != Severity.ERROR for finding in self.findings)

    @property
    def fully_staffed(self) -> bool:
        return self.covered_staff == self.required_staff


@dataclass(frozen=True)
class _Assessment:
    findings: tuple[Finding, ...]
    valid_processes: dict[Allocation, tuple[int, ...]]
    shortages: dict[StaffingRequirement, int]


def _finding(row: Allocation, code: str, message: str, action: str, *,
             severity: Severity = Severity.ERROR, process_id: int | None = None) -> Finding:
    return Finding(severity, code, message, action, row.day, row.employee_id, row.brand_id,
                   process_id, row.shift_name)


def _check_allocation(inputs: _Inputs, row: Allocation) -> tuple[list[Finding], tuple[int, ...]]:
    findings = []
    employee = inputs.employees.get(row.employee_id)
    if employee is None or not employee.is_active:
        findings.append(_finding(
            row, "inactive_employee", "The employee does not exist or is inactive.",
            "Choose an active employee.",
        ))
    if _on_approved_leave(inputs.approved_leave.get(row.employee_id, []), row.day):
        findings.append(_finding(
            row, "approved_leave", "The employee has approved leave on this date.",
            "Remove the allocation and arrange coverage for the affected processes.",
        ))
    if (row.employee_id, row.day) in inputs.compensatory_leave:
        findings.append(_finding(
            row, "compensatory_leave", "The employee has approved compensatory leave on this date.",
            "Arrange coverage for the affected processes.",
        ))
    unavailable = bool(findings)
    if not row.process_ids or len(set(row.process_ids)) != len(row.process_ids):
        findings.append(_finding(
            row, "invalid_process_coverage", "An allocation needs at least one process and no duplicate links.",
            "Supply distinct process links for the selected brand and shift.",
        ))
        unavailable = True

    valid = []
    for process_id in sorted(set(row.process_ids)):
        process_findings = []
        rule = inputs.rules.get((row.brand_id, process_id))
        if rule is None:
            findings.append(_finding(
                row, "invalid_process_coverage", "The brand has no rule for this process.",
                "Remove the link or choose a process configured for the brand.", process_id=process_id,
            ))
            continue
        if row.shift_name != rule.shift_name:
            process_findings.append((
                "invalid_shift", f"This process requires the {rule.shift_name} shift.",
                "Use the configured shift and verify the other process links.",
            ))
        if row.day.weekday() not in rule.working_days:
            process_findings.append((
                "calendar_closed", "The process does not operate on this weekday.",
                "Remove the process link for this date.",
            ))
        if row.day in inputs.holidays and rule.public_holiday_policy == "closed":
            process_findings.append((
                "holiday_closed", "The process closes on this regional public holiday.",
                "Remove the process link for this holiday.",
            ))
        assignment = inputs.assignments.get((row.employee_id, row.brand_id, process_id))
        if assignment is None or not _assignment_active_on(assignment, row.day):
            process_findings.append((
                "invalid_assignment", "No active assignment qualifies the employee for this process on this date.",
                "Choose an employee with an effective assignment for this process.",
            ))
        findings.extend(
            _finding(row, code, message, action, process_id=process_id)
            for code, message, action in process_findings
        )
        if not unavailable and not process_findings:
            valid.append(process_id)
    return findings, tuple(valid)


def _work_limit_findings(inputs: _Inputs, rows: tuple[Allocation, ...]) -> list[Finding]:
    days = defaultdict(set)
    for row in rows:
        days[row.employee_id].add(row.day.toordinal())

    findings = []
    for employee_id, worked in sorted(days.items()):
        employee = inputs.employees.get(employee_id)
        if employee is None:
            continue
        for start, end, cap, code in _work_windows(inputs, employee):
            in_window = sorted(day for day in worked if start <= day < end)
            in_month = [day for day in in_window if inputs.first <= day <= inputs.last]
            if len(in_window) <= cap or not in_month:
                continue
            label = "Monday–Sunday weekly" if code == "weekly_limit" else "consecutive-day"
            findings.append(Finding(
                Severity.ERROR, code,
                f"{employee.employee_code} works {len(in_window)} days in this window, exceeding the {label} limit of {cap}.",
                "Move or remove enough allocations to bring this work window within the limit.",
                day=date.fromordinal(in_month[-1]), employee_id=employee_id,
                window_start=date.fromordinal(max(1, start)),
                window_end=date.fromordinal(min(date.max.toordinal(), end - 1)),
                crosses_month_boundary=len(in_month) != len(in_window),
            ))
    return findings


def _assess(inputs: _Inputs, rows: tuple[Allocation, ...]) -> _Assessment:
    findings = []
    valid_processes = {}
    month_rows = []
    for row in sorted(rows):
        if not inputs.first <= row.day.toordinal() <= inputs.last:
            findings.append(_finding(
                row, "outside_month", "The allocation is outside the requested month.",
                "Validate this allocation in its own month.",
            ))
        else:
            month_rows.append(row)

    counts = Counter((row.employee_id, row.day) for row in month_rows)
    for row in month_rows:
        issues, valid = _check_allocation(inputs, row)
        findings.extend(issues)
        if counts[row.employee_id, row.day] > 1:
            findings.append(_finding(
                row, "double_booking", "The employee has multiple allocations on this date.",
                "Keep one allocation and arrange coverage for the other work.",
            ))
            valid = ()
        valid_processes[row] = valid
        priority = inputs.preferences.get((row.employee_id, row.day.weekday()))
        if priority is not None:
            findings.append(_finding(
                row, "weekly_off_preference", f"The employee prefers this weekday off (priority {priority}).",
                "Consider another qualified employee if coverage can be preserved.", severity=Severity.INFO,
            ))

    boundary = tuple(row for row in inputs.existing if not inputs.first <= row.day.toordinal() <= inputs.last)
    findings.extend(_work_limit_findings(inputs, boundary + tuple(month_rows)))
    covered = _coverage(tuple(replace(row, process_ids=valid) for row, valid in valid_processes.items()))
    shortages = {}
    for need in inputs.demand:
        assigned = covered[need.day, need.brand_id, need.shift_name, need.process_id]
        if assigned < need.minimum_staff:
            shortages[need] = need.minimum_staff - assigned
            findings.append(Finding(
                Severity.WARNING, "staffing_shortage",
                f"{need.brand_name} {need.process_name} needs {need.minimum_staff} staff and has {assigned}.",
                "Find a qualified replacement or escalate the uncovered staffing requirement.",
                day=need.day, brand_id=need.brand_id, process_id=need.process_id, shift_name=need.shift_name,
                required_staff=need.minimum_staff, assigned_staff=assigned,
            ))
    return _Assessment(tuple(findings), valid_processes, shortages)


def daily_staffing_rows(demand, assessment):
    """Report validator-counted coverage for every operating requirement."""
    for need in demand:
        missing = assessment.shortages.get(need, 0)
        yield {
            "Date": need.day, "Brand": need.brand_name, "Process": need.process_name, "Shift": need.shift_name,
            "Required": need.minimum_staff, "Covered": need.minimum_staff - missing, "Uncovered": missing,
        }


def _result(inputs: _Inputs, rows: tuple[Allocation, ...], year: int, month: int, region: str) -> ValidationResult:
    assessment = _assess(inputs, rows)
    required = sum(need.minimum_staff for need in inputs.demand)
    return ValidationResult(year, month, region, assessment.findings, required,
                            required - sum(assessment.shortages.values()))


def validate_saved_roster(session: Session, year: int, month: int, *, region: str = "IN") -> ValidationResult:
    """Validate persisted allocations using current rules and adjacent dates."""
    with session.no_autoflush:
        inputs = _load_inputs(session, year, month, region)
    return _result(inputs, inputs.existing_in_month, year, month, region)


def validate_preview(session: Session, preview: ScheduleResult) -> ValidationResult:
    """Validate a solver preview against current rules and current saved work."""
    with session.no_autoflush:
        inputs = _load_inputs(session, preview.year, preview.month, preview.region)
    saved = inputs.existing_in_month
    result = _result(inputs, saved + preview.allocations, preview.year, preview.month, preview.region)
    findings = list(result.findings)
    if preview.existing_allocations != saved:
        findings.append(Finding(
            Severity.ERROR, "stale_preview", "Saved allocations changed since the preview was generated.",
            "Generate a new preview using the current roster.",
        ))
    if preview.status not in (SolverStatus.OPTIMAL, SolverStatus.FEASIBLE):
        findings.append(Finding(
            Severity.ERROR, "no_preview_solution", f"The preview has no solution ({preview.status}).",
            "Resolve any fixed conflicts or regenerate the roster.",
        ))
    elif inputs.demand != preview.reviewed_demand:
        findings.append(Finding(
            Severity.ERROR, "stale_staffing_review", "Staffing demand changed after this preview.",
            "Generate and approve a fresh preview.",
        ))
    return replace(result, findings=tuple(findings))
