"""Generate and preview monthly rosters with OR-Tools CP-SAT.

CompOff.comp_off_date records the earned date. Approved usage dates are
separate and block allocations when the optional usage table is installed.
"""

from __future__ import annotations

import argparse
import json
import os
from calendar import monthrange
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from datetime import date
from enum import StrEnum
from math import isfinite

from ortools.sat.python import cp_model
from sqlalchemy import Engine, inspect, select
from sqlalchemy.orm import Session, selectinload

from database import (
    BrandProcessRule,
    CompOff,
    CompOffUse,
    Employee,
    EmployeeAssignment,
    Holiday,
    LeaveRequest,
    RosterEntry,
    RosterEntryProcess,
    StaffingOverride,
    WeeklyOffPreference,
    get_engine,
)


class SolverStatus(StrEnum):
    OPTIMAL = "optimal"
    FEASIBLE = "feasible"
    INFEASIBLE = "infeasible"
    UNKNOWN = "unknown"
    MODEL_INVALID = "model_invalid"


@dataclass(frozen=True, order=True)
class Allocation:
    day: date
    employee_id: int
    brand_id: int
    shift_name: str
    process_ids: tuple[int, ...]


@dataclass(frozen=True, order=True)
class StaffingRequirement:
    day: date
    brand_id: int
    process_id: int
    shift_name: str
    minimum_staff: int
    brand_name: str
    process_name: str


@dataclass(frozen=True)
class Shortage:
    requirement: StaffingRequirement
    assigned_staff: int
    missing_staff: int
    confirmed_causes: tuple[str, ...]
    possible_causes: tuple[str, ...]


@dataclass(frozen=True)
class ScheduleResult:
    year: int
    month: int
    region: str
    status: SolverStatus
    allocations: tuple[Allocation, ...]  # New allocations only
    existing_allocations: tuple[Allocation, ...]  # Fixed allocations in the month
    shortages: tuple[Shortage, ...]
    required_staff: int
    full_coverage_possible: bool | None
    preference_violations: int
    issues: tuple[str, ...] = ()
    reviewed_demand: tuple[StaffingRequirement, ...] = ()


@dataclass
class _Inputs:
    first: int
    last: int
    employees: dict[int, Employee]
    demand: tuple[StaffingRequirement, ...]
    candidates: dict[StaffingRequirement, set[int]]
    exclusions: dict[StaffingRequirement, Counter[str]]
    existing: tuple[Allocation, ...]
    preferences: dict[tuple[int, int], int]
    rules: dict[tuple[int, int], BrandProcessRule]
    holidays: set[date]
    assignments: dict[tuple[int, int, int], EmployeeAssignment]
    approved_leave: dict[int, list[tuple[date, date]]]
    compensatory_leave: set[tuple[int, date]]

    @property
    def existing_in_month(self) -> tuple[Allocation, ...]:
        return tuple(row for row in self.existing if self.first <= row.day.toordinal() <= self.last)


def _assignment_active_on(assignment: EmployeeAssignment, day: date) -> bool:
    return assignment.active and assignment.effective_from <= day and (
        assignment.effective_to is None or day <= assignment.effective_to
    )


def _on_approved_leave(periods: list[tuple[date, date]], day: date) -> bool:
    return any(start <= day <= end for start, end in periods)


def load_staffing_overrides(session: Session) -> dict[int, dict[date | int, StaffingOverride]]:
    """Read overrides by rule and day key, including on unmigrated workspaces."""
    by_rule = defaultdict(dict)
    if inspect(session.connection()).has_table(StaffingOverride.__tablename__):
        for row in session.scalars(select(StaffingOverride)):
            key = row.specific_date if row.specific_date is not None else row.weekday
            by_rule[row.rule_id][key] = row
    return by_rule


def _effective_minimum(rule, day, holidays, overrides) -> int | None:
    """Resolve demand for this date. Closed dates have no requirement."""
    if day.weekday() not in rule.working_days or (
        day in holidays and rule.public_holiday_policy != "work"
    ):
        return None
    override = overrides.get(day) or overrides.get(day.weekday())
    return override.minimum_staff if override else rule.minimum_staff


def _load_inputs(session: Session, year: int, month: int, region: str) -> _Inputs:
    first = date(year, month, 1).toordinal()
    last = date(year, month, monthrange(year, month)[1]).toordinal()
    # Seven days on either side suffice for both weekly and consecutive limits.
    employees = {row.id: row for row in session.scalars(select(Employee).order_by(Employee.id))}
    existing = tuple(sorted(
        Allocation(row.roster_date, row.employee_id, row.brand_id, row.shift_name,
                   tuple(sorted(link.process_id for link in row.processes)))
        for row in session.scalars(
            select(RosterEntry).options(selectinload(RosterEntry.processes)).where(
                RosterEntry.roster_date.between(
                    date.fromordinal(max(1, first - 7)),
                    date.fromordinal(min(date.max.toordinal(), last + 7)),
                )
            )
        )
    ))
    holidays = set(session.scalars(select(Holiday.holiday_date).where(
        Holiday.region == region,
        Holiday.holiday_date.between(date.fromordinal(first), date.fromordinal(last)),
    )))
    rules = session.scalars(select(BrandProcessRule).options(
        selectinload(BrandProcessRule.brand), selectinload(BrandProcessRule.process)
    )).all()
    overrides = load_staffing_overrides(session)
    demand = tuple(sorted(
        StaffingRequirement(day, rule.brand_id, rule.process_id, rule.shift_name,
                            minimum, rule.brand.name, rule.process.name)
        for ordinal in range(first, last + 1)
        for day in (date.fromordinal(ordinal),)
        for rule in rules
        if (minimum := _effective_minimum(rule, day, holidays, overrides.get(rule.id, {}))) is not None
    ))
    assignments = defaultdict(list)
    for row in session.scalars(select(EmployeeAssignment)):
        assignments[row.brand_id, row.process_id].append(row)
    approved_leave = defaultdict(list)
    for row in session.scalars(select(LeaveRequest).where(
        LeaveRequest.status == "approved",
        LeaveRequest.start_date <= date.fromordinal(last),
        LeaveRequest.end_date >= date.fromordinal(first),
    )):
        approved_leave[row.employee_id].append((row.start_date, row.end_date))

    compensatory_leave = set()
    if inspect(session.connection()).has_table(CompOffUse.__tablename__):
        compensatory_leave = {(employee, taken_on) for employee, taken_on in session.execute(
            select(CompOff.employee_id, CompOffUse.taken_on)
            .join(CompOffUse, CompOffUse.comp_off_id == CompOff.id)
            .where(CompOff.status == "approved",
                   CompOffUse.taken_on.between(date.fromordinal(first), date.fromordinal(last)))
        )}

    candidates = {}
    exclusions = {}
    for need in demand:
        eligible = set()
        excluded = Counter()
        for row in assignments[need.brand_id, need.process_id]:
            if not employees[row.employee_id].is_active:
                excluded["inactive employee"] += 1
            elif not _assignment_active_on(row, need.day):
                excluded["assignment inactive or outside its effective dates"] += 1
            elif _on_approved_leave(approved_leave[row.employee_id], need.day):
                excluded["approved leave"] += 1
            elif (row.employee_id, need.day) in compensatory_leave:
                excluded["approved compensatory leave"] += 1
            else:
                eligible.add(row.employee_id)
        candidates[need] = eligible
        exclusions[need] = excluded

    preferences = {
        (row.employee_id, row.weekday): row.priority
        for row in session.scalars(select(WeeklyOffPreference))
    }
    return _Inputs(
        first, last, employees, demand, candidates, exclusions, existing, preferences,
        {(rule.brand_id, rule.process_id): rule for rule in rules}, holidays,
        {(row.employee_id, row.brand_id, row.process_id): row
         for group in assignments.values() for row in group},
        approved_leave, compensatory_leave,
    )


def _work_windows(inputs: _Inputs, employee: Employee):
    """Yield the date ranges and caps for every window touching the month."""
    monday = inputs.first - date.fromordinal(inputs.first).weekday()
    for start in range(monday, inputs.last + 1, 7):
        yield start, start + 7, employee.max_work_days_per_week, "weekly_limit"
    cap = employee.max_consecutive_work_days
    for start in range(inputs.first - cap, inputs.last + 1):
        yield start, start + cap + 1, cap, "consecutive_limit"


def _coverage(rows: tuple[Allocation, ...]) -> Counter:
    return Counter(
        (row.day, row.brand_id, row.shift_name, process_id)
        for row in rows for process_id in row.process_ids
    )


def _validate_allocations(inputs: _Inputs, new: tuple[Allocation, ...]) -> tuple[str, ...]:
    """Check work limits and eligibility directly from allocations."""
    eligible = {
        (need.day, need.brand_id, need.shift_name, need.process_id): inputs.candidates[need]
        for need in inputs.demand
    }
    days_worked = defaultdict(set)
    issues = []
    for row in inputs.existing + new:
        ordinal = row.day.toordinal()
        if ordinal in days_worked[row.employee_id]:
            issues.append(f"Employee {row.employee_id} is already allocated on {row.day}.")
        days_worked[row.employee_id].add(ordinal)
        if inputs.first <= ordinal <= inputs.last and (
            not row.process_ids or len(set(row.process_ids)) != len(row.process_ids)
            or any(row.employee_id not in eligible.get(
                (row.day, row.brand_id, row.shift_name, process_id), ()
            ) for process_id in row.process_ids)
        ):
            issues.append(f"Employee {row.employee_id} has an invalid allocation on {row.day}.")
    for employee_id, days in days_worked.items():
        employee = inputs.employees[employee_id]
        if any(sum(start <= day < end for day in days) > cap
               for start, end, cap, _ in _work_windows(inputs, employee)):
            issues.append(f"Employee {employee.employee_code} exceeds a weekly or consecutive work limit.")
    return tuple(issues)


def _build_model(inputs: _Inputs):
    model = cp_model.CpModel()
    fixed = {(row.employee_id, row.day): row for row in inputs.existing}
    grouped = defaultdict(list)
    for need in inputs.demand:
        for employee_id in sorted(inputs.candidates[need]):
            if (employee_id, need.day) not in fixed:
                grouped[need.day, employee_id, need.brand_id, need.shift_name].append(need)

    choices = {}
    by_employee_day = defaultdict(list)
    by_requirement = defaultdict(list)
    for (day, employee_id, brand_id, shift), needs in sorted(grouped.items()):
        row = Allocation(day, employee_id, brand_id, shift,
                         tuple(sorted(need.process_id for need in needs)))
        selected = model.new_bool_var(f"allocation_{len(choices)}")
        choices[row] = selected
        by_employee_day[employee_id, day.toordinal()].append(selected)
        for need in needs:
            by_requirement[need].append(selected)

    work = {key: sum(variables) for key, variables in by_employee_day.items()}
    for variables in by_employee_day.values():
        model.add_at_most_one(variables)
    work.update({(employee_id, day.toordinal()): 1 for employee_id, day in fixed})
    preference_cost = []
    fairness_cost = []
    soft_bound = 0
    month_days = inputs.last - inputs.first + 1
    ranks = sorted(set(inputs.preferences.values()), reverse=True)
    weights = {rank: index for index, rank in enumerate(ranks, start=1)}

    for employee in inputs.employees.values():
        for start, end, cap, _ in _work_windows(inputs, employee):
            model.add(sum(work.get((employee.id, day), 0) for day in range(start, end)) <= cap)
        days = [
            work.get((employee.id, day), 0) for day in range(inputs.first, inputs.last + 1)
        ]
        if not any((employee.id, day) in by_employee_day
                   for day in range(inputs.first, inputs.last + 1)):
            continue
        for ordinal, working in enumerate(days, start=inputs.first):
            rank = inputs.preferences.get((employee.id, date.fromordinal(ordinal).weekday()))
            if rank is not None:
                weight = weights[rank] * month_days
                preference_cost.append(weight * working)
                soft_bound += weight
        # Squared work days penalize assigning the next day to a busier employee.
        total = sum(days)
        squared = model.new_int_var(0, month_days ** 2, f"load_cost_{employee.id}")
        for day_count in range(month_days):
            model.add(squared >= (2 * day_count + 1) * total - day_count * (day_count + 1))
        fairness_cost.append(squared)
        soft_bound += month_days ** 2

    existing_coverage = _coverage(inputs.existing_in_month)
    shortages = []
    for index, need in enumerate(inputs.demand):
        already_assigned = existing_coverage[need.day, need.brand_id, need.shift_name, need.process_id]
        missing = model.new_int_var(0, need.minimum_staff, f"missing_{index}")
        model.add(missing + already_assigned + sum(by_requirement[need]) >= need.minimum_staff)
        shortages.append(missing)

    # One missing staff position outweighs every possible preference and workload cost.
    model.minimize((soft_bound + 1) * sum(shortages) + sum(preference_cost) + sum(fairness_cost))
    return model, choices, soft_bound


def _days_blocked_by_work_limits(inputs: _Inputs, rows: tuple[Allocation, ...]) -> set[tuple[int, int]]:
    worked_days = defaultdict(set)
    for row in rows:
        worked_days[row.employee_id].add(row.day.toordinal())
    capped = set()
    for employee_id, days in worked_days.items():
        for start, end, cap, _ in _work_windows(inputs, inputs.employees[employee_id]):
            if sum(start <= day < end for day in days) == cap:
                capped.update(
                    (employee_id, day) for day in range(start, end)
                    if inputs.first <= day <= inputs.last and day not in days
                )
    return capped


def _report_shortages(inputs: _Inputs, rows: tuple[Allocation, ...]) -> tuple[Shortage, ...]:
    assigned = _coverage(rows)
    allocated = {(row.employee_id, row.day): row for row in rows}
    fixed = {(row.employee_id, row.day): row for row in inputs.existing}
    fixed_caps = _days_blocked_by_work_limits(inputs, inputs.existing)
    roster_caps = _days_blocked_by_work_limits(inputs, inputs.existing + rows)
    shortages = []
    for need in inputs.demand:
        count = assigned[need.day, need.brand_id, need.shift_name, need.process_id]
        if count >= need.minimum_staff:
            continue
        eligible = inputs.candidates[need]
        fixed_conflicts = {
            employee_id for employee_id in eligible
            if (row := fixed.get((employee_id, need.day))) is not None
            and (row.brand_id != need.brand_id or row.shift_name != need.shift_name
                 or need.process_id not in row.process_ids)
        }
        fixed_limit = {
            employee_id for employee_id in eligible
            if (employee_id, need.day.toordinal()) in fixed_caps
        }
        available = eligible - fixed_conflicts - fixed_limit
        confirmed = []
        if len(available) < need.minimum_staff:
            confirmed.append(
                f"Only {len(available)} eligible staff available for this requirement "
                "after checking assignments, leave and fixed allocations."
            )
            exclusions = inputs.exclusions[need].copy()
            if fixed_conflicts:
                exclusions["conflicting fixed allocation"] = len(fixed_conflicts)
            if fixed_limit:
                exclusions["work limit reached by fixed allocations"] = len(fixed_limit)
            confirmed.extend(f"{number} excluded: {reason}." for reason, number in sorted(exclusions.items()))
        possible = []
        if count < len(available):
            if any((row := allocated.get((employee_id, need.day))) is not None
                   and (row.brand_id, row.shift_name) != (need.brand_id, need.shift_name)
                   for employee_id in available):
                possible.append("Eligible staff were allocated to competing work on this date.")
            if any((employee_id, need.day.toordinal()) in roster_caps for employee_id in available):
                possible.append("Adding eligible staff to this date would exceed a weekly or "
                                "consecutive work limit in the current roster.")
            if not possible:
                possible.append("The solver left this requirement short. "
                                "A different allocation mix may change which requirements are covered.")
        shortages.append(Shortage(need, count, need.minimum_staff - count,
                                  tuple(confirmed), tuple(possible)))
    return tuple(shortages)


def generate_roster(
    session: Session, year: int, month: int, *, region: str = "IN",
    time_limit_seconds: float = 15.0, workers: int | None = None,
) -> ScheduleResult:
    """Plan a month using a read session. Existing allocations are fixed."""
    if not isfinite(time_limit_seconds) or time_limit_seconds <= 0:
        raise ValueError("time_limit_seconds must be finite and positive.")
    if workers is None:
        try:
            workers = int(os.getenv("ROSTER_SOLVER_WORKERS", "2"))
        except ValueError as error:
            raise ValueError("ROSTER_SOLVER_WORKERS must be a positive integer.") from error
    if workers < 1:
        raise ValueError("The solver worker count must be positive.")
    with session.no_autoflush:
        inputs = _load_inputs(session, year, month, region)

    required_staff = sum(need.minimum_staff for need in inputs.demand)
    existing = inputs.existing_in_month
    issues = _validate_allocations(inputs, ())
    if issues:
        return ScheduleResult(year, month, region, SolverStatus.INFEASIBLE, (), existing,
                              (), required_staff, False, 0, issues)

    model, choices, soft_bound = _build_model(inputs)
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = time_limit_seconds
    solver.parameters.num_search_workers = workers
    outcome = solver.solve(model)
    status = SolverStatus(solver.status_name(outcome).lower())
    if status not in (SolverStatus.OPTIMAL, SolverStatus.FEASIBLE):
        return ScheduleResult(year, month, region, status, (), existing, (), required_staff,
                              False if status == SolverStatus.INFEASIBLE else None, 0)

    rows = tuple(row for row, chosen in choices.items() if solver.boolean_value(chosen))
    issues = _validate_allocations(inputs, rows)
    if issues:
        raise RuntimeError("Solver returned invalid allocations: " + " ".join(issues))
    all_rows = existing + rows
    shortages = _report_shortages(inputs, all_rows)
    full_coverage = None
    if not shortages:
        full_coverage = True
    elif status == SolverStatus.OPTIMAL or solver.best_objective_bound > soft_bound:
        full_coverage = False
    violations = sum((row.employee_id, row.day.weekday()) in inputs.preferences for row in all_rows)
    return ScheduleResult(year, month, region, status, rows, existing, shortages,
                          required_staff, full_coverage, violations, reviewed_demand=inputs.demand)


def preview_roster(result: ScheduleResult) -> dict:
    """Return a JSON-ready preview without touching the database."""
    preview = asdict(result)
    preview.pop("reviewed_demand")
    for key in ("allocations", "existing_allocations"):
        for row in preview[key]:
            row["day"] = row["day"].isoformat()
    for row in preview["shortages"]:
        row["requirement"]["day"] = row["requirement"]["day"].isoformat()
    return preview


def save_roster(result: ScheduleResult, *, engine: Engine | None = None) -> int:
    """Insert an accepted preview atomically. Existing allocations are never updated.

    SQLite takes a write reservation before revalidation so another writer cannot
    change eligibility or allocations between the checks and the insert.
    """
    if result.status not in (SolverStatus.OPTIMAL, SolverStatus.FEASIBLE):
        raise ValueError("Only a roster with a solver solution can be saved.")
    engine = engine if engine is not None else get_engine()
    with Session(engine) as session, session.begin():
        session.connection().exec_driver_sql("BEGIN IMMEDIATE")
        inputs = _load_inputs(session, result.year, result.month, result.region)
        if inputs.existing_in_month != result.existing_allocations:
            raise ValueError("The month's existing roster changed. Generate a new preview.")
        if any(not inputs.first <= row.day.toordinal() <= inputs.last for row in result.allocations):
            raise ValueError("An allocation falls outside the preview month.")
        issues = _validate_allocations(inputs, result.allocations)
        if issues:
            raise ValueError("The preview is no longer valid. " + " ".join(issues))
        current = _report_shortages(inputs, inputs.existing_in_month + result.allocations)
        if inputs.demand != result.reviewed_demand or (
            [(gap.requirement, gap.missing_staff) for gap in current]
            != [(gap.requirement, gap.missing_staff) for gap in result.shortages]
        ):
            raise ValueError("Staffing demand or shortages changed. Generate and approve a fresh preview.")
        session.add_all(
            RosterEntry(
                roster_date=row.day, employee_id=row.employee_id, brand_id=row.brand_id,
                shift_name=row.shift_name,
                processes=[RosterEntryProcess(process_id=process_id) for process_id in row.process_ids],
            )
            for row in result.allocations
        )
    return len(result.allocations)


def main() -> None:
    """Print a preview of the configured SQLite database."""
    parser = argparse.ArgumentParser(description=main.__doc__)
    parser.add_argument("year", type=int)
    parser.add_argument("month", type=int)
    parser.add_argument("--region", default="IN")
    parser.add_argument("--time-limit", type=float, default=15.0)
    args = parser.parse_args()
    with Session(get_engine()) as session:
        result = generate_roster(
            session, args.year, args.month, region=args.region, time_limit_seconds=args.time_limit
        )
    print(json.dumps(preview_roster(result), indent=2))


if __name__ == "__main__":
    main()
