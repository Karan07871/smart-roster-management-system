"""Isolated monthly what-if runs using the production scheduler and validator."""

from collections import Counter
from dataclasses import dataclass
from datetime import date

from sqlalchemy import Engine, create_engine, delete, event, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from database import EmployeeAssignment, LeaveRequest, RosterEntry, _enable_sqlite_foreign_keys
from engine.scheduler import (
    Allocation, SolverStatus, StaffingRequirement, _load_inputs, generate_roster, load_staffing_overrides,
)
from engine.validator import Severity, _assess


@dataclass(frozen=True)
class Unavailability:
    employee_id: int
    start: date
    end: date


@dataclass(frozen=True)
class DemandChange:
    brand_id: int
    process_id: int
    increase: int = 0
    extra_weekdays: tuple[int, ...] = ()


@dataclass(frozen=True)
class Qualification:
    employee_id: int
    brand_id: int
    process_id: int


@dataclass(frozen=True)
class Scenario:
    unavailable: tuple[Unavailability, ...] = ()
    demand: tuple[DemandChange, ...] = ()
    qualifications: tuple[Qualification, ...] = ()


@dataclass(frozen=True)
class PlanImpact:
    label: str
    status: SolverStatus | None
    requirements: dict[StaffingRequirement, int | None]
    allocations: tuple[Allocation, ...] | None
    hard_errors: int | None
    preferences: int | None

    @property
    def required(self):
        return sum(row.minimum_staff for row in self.requirements)

    @property
    def uncovered(self):
        return sum(self.requirements.values()) if self.allocations is not None else None

    @property
    def covered(self):
        return self.required - self.uncovered if self.uncovered is not None else None

    @property
    def workload(self):
        return Counter(employee for employee, _ in {
            (row.employee_id, row.day) for row in self.allocations or ()
        })


@dataclass(frozen=True)
class ScenarioImpact:
    saved: PlanImpact | None
    baseline: PlanImpact
    retained: PlanImpact | None
    simulated: PlanImpact


def _impact(label, inputs, rows, status=None) -> PlanImpact:
    if rows is None:
        return PlanImpact(label, status, dict.fromkeys(inputs.demand), None, None, None)
    result = _assess(inputs, rows)
    return PlanImpact(label, status, {row: result.shortages.get(row, 0) for row in inputs.demand},
                      rows, sum(f.severity == Severity.ERROR for f in result.findings),
                      sum(f.severity == Severity.INFO for f in result.findings))


def requirement_changes(before: PlanImpact, after: PlanImpact) -> list[dict]:
    """Match demand by business key so a minimum change remains one comparison row."""
    def key(need):
        return need.day, need.brand_id, need.process_id, need.shift_name

    left = {key(need): (need, missing) for need, missing in before.requirements.items()}
    right = {key(need): (need, missing) for need, missing in after.requirements.items()}
    result = []
    for identifier in sorted(left.keys() | right.keys()):
        old, old_gap = left.get(identifier, (None, 0))
        new, new_gap = right.get(identifier, (None, 0))
        previous = old.minimum_staff if old else 0
        current = new.minimum_staff if new else 0
        if previous == current and old_gap == new_gap:
            continue
        need = new or old
        result.append({"Date": need.day, "Brand": need.brand_name, "Process": need.process_name, "Shift": need.shift_name,
                       "Baseline demand": previous, "Scenario demand": current,
                       "Baseline uncovered": old_gap, "Scenario uncovered": new_gap})
    return sorted(result, key=lambda row: (
        -abs(row["Scenario demand"] - row["Baseline demand"]),
        -abs((row["Scenario uncovered"] or 0) - (row["Baseline uncovered"] or 0)),
        row["Date"], row["Brand"], row["Process"],
    ))


def _apply_changes(session, inputs, scenario):
    first, last = date.fromordinal(inputs.first), date.fromordinal(inputs.last)
    leave_keys = set(session.execute(
        select(LeaveRequest.employee_id, LeaveRequest.start_date, LeaveRequest.end_date)
        .where(LeaveRequest.leave_type == "what_if_unavailable")
    ))
    for item in scenario.unavailable:
        if item.employee_id not in inputs.employees or not first <= item.start <= item.end <= last:
            raise ValueError("Scenario absences must identify an employee and dates within the planning month.")
        key = (item.employee_id, item.start, item.end)
        if key not in leave_keys:
            session.add(LeaveRequest(employee_id=item.employee_id, start_date=item.start, end_date=item.end,
                                     status="approved", leave_type="what_if_unavailable", reason="Scenario only"))
            leave_keys.add(key)
    overrides = load_staffing_overrides(session) if scenario.demand else {}
    for item in scenario.demand:
        rule = inputs.rules.get((item.brand_id, item.process_id))
        if rule is None or item.increase < 0 or any(day not in range(7) for day in item.extra_weekdays):
            raise ValueError("Select an existing rule, a nonnegative staffing increase, and valid weekdays.")
        rule.minimum_staff += item.increase
        for override in overrides.get(rule.id, {}).values():
            override.minimum_staff += item.increase
        rule.working_days = sorted(set(rule.working_days) | set(item.extra_weekdays))
    for item in dict.fromkeys(scenario.qualifications):
        if item.employee_id not in inputs.employees or (item.brand_id, item.process_id) not in inputs.rules:
            raise ValueError("A hypothetical qualification needs an employee and an existing brand-process rule.")
        key = (item.employee_id, item.brand_id, item.process_id)
        assignment = inputs.assignments.get(key)
        if assignment is None:
            assignment = EmployeeAssignment(employee_id=item.employee_id, brand_id=item.brand_id,
                                            process_id=item.process_id)
            session.add(assignment)
        assignment.active = True
        assignment.effective_from = first
        assignment.effective_to = last
    session.flush()


def _solve(session, inputs, year, month, region, time_limit, label):
    result = generate_roster(session, year, month, region=region, time_limit_seconds=time_limit)
    success = result.status in (SolverStatus.FEASIBLE, SolverStatus.OPTIMAL)
    return _impact(label, inputs, result.allocations if success else None, result.status)


def run_scenario(source: Engine, year: int, month: int, region: str, scenario: Scenario,
                 *, time_limit: float = 10) -> ScenarioImpact:
    """Copy SQLite into memory. Clear only that copy's selected month for both solves."""
    if source.dialect.name != "sqlite":
        raise ValueError("Scenario isolation currently requires SQLite.")
    sandbox = create_engine("sqlite://", poolclass=StaticPool)
    event.listen(sandbox, "connect", _enable_sqlite_foreign_keys)
    try:
        with source.connect() as original, sandbox.connect() as copy:
            original.connection.driver_connection.backup(copy.connection.driver_connection)
        with Session(sandbox) as session, session.begin():
            inputs = _load_inputs(session, year, month, region)
            rows = inputs.existing_in_month
            saved = _impact("Saved roster", inputs, rows) if rows else None
            session.execute(delete(RosterEntry).where(RosterEntry.roster_date.between(
                date.fromordinal(inputs.first), date.fromordinal(inputs.last))))
            baseline_inputs = _load_inputs(session, year, month, region)
            baseline = _solve(session, baseline_inputs, year, month, region, time_limit, "Baseline solve")
            _apply_changes(session, baseline_inputs, scenario)
            changed = _load_inputs(session, year, month, region)
            fixed_rows = rows if saved else baseline.allocations
            retained = _impact("Retained plan", changed, fixed_rows) if fixed_rows is not None else None
            simulated = _solve(session, changed, year, month, region, time_limit, "Scenario solve")
            return ScenarioImpact(saved, baseline, retained, simulated)
    finally:
        sandbox.dispose()
